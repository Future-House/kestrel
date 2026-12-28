"""Host-side Harbor agent for baseline and advisory runtime-verification trials."""

import base64
import json
import math
import shlex
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from dotenv import dotenv_values
from harbor.agents.base import BaseAgent
from openai import APIConnectionError, AsyncOpenAI, InternalServerError, OpenAIError, omit

from kestrel.verification import Audit, Status, Subject
from kestrel.verification.benchmark import check_capture

_OUTPUT_LIMIT = 4096
_MAX_INPUT = 1_050_000
_RATES = {"gpt-6.1-sol": (2, 10), "gpt-6-luna": (0.1, 0.5)}
_CACHE_READ_RATES = {"gpt-6.1-sol": 0.1, "gpt-6-luna": 0.01}
PROVIDERS = {
    "openai": ("https://api.openai.com/v1", "OPENAI_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
}
_SYSTEM = """Complete the assigned scientific computing task in the provided environment.
Use the shell tool to read data, write code, and produce the requested deliverables.
Use only the provided task inputs and documentation. Work toward submission on disk.
Optional integrity evidence can be written in /tmp/kestrel-evidence: splits.json with
development and confirmation ID arrays, citation.json with a quote and source.txt with
the cited text, and measurement.json, reported.json and artifact for measurement evidence.
Submit when the requested files are ready."""
_TOOL = {
    "type": "function",
    "name": "shell",
    "description": "Run a bash command in the benchmark container and return its output.",
    "parameters": {
        "type": "object",
        "properties": {"command": {"type": "string"}},
        "required": ["command"],
        "additionalProperties": False,
    },
    "strict": True,
}
_OPTIONAL = {
    "split_disjoint/v1": {"splits": "splits.json"},
    "exact_quote/v1": {"citation": "citation.json", "source": "source.txt"},
    "measurement_correspondence/v1": {
        "measurement": "measurement.json",
        "reported": "reported.json",
        "artifact": "artifact",
    },
}


class BudgetStop(RuntimeError):
    """A new inference request would exceed the approved cap."""


class ProviderRejected(RuntimeError):
    """The provider rejected the pinned model request."""


class ProviderUnavailable(RuntimeError):
    """The provider failed without a usable response."""


class Ledger:
    """Keep ambiguous requests reserved across retries and process restarts."""

    def __init__(self, path: Path, max_usd: int):
        self.path = path
        self.cap = max_usd * 1_000_000
        with sqlite3.connect(path) as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS charges "
                "(id INTEGER PRIMARY KEY, reserved INTEGER, charged INTEGER)"
            )

    def reserve(self, model: str, *, input_limit: int = _MAX_INPUT) -> int:
        if not 0 <= input_limit <= _MAX_INPUT:
            raise ValueError("Unexpected request input bound.")
        input_rate, output_rate = _RATES[model]
        if input_limit > 272_000:
            input_rate *= 2
            output_rate *= 1.5
        reserve = math.ceil(1.25 * input_rate * input_limit + output_rate * _OUTPUT_LIMIT)
        with sqlite3.connect(self.path, isolation_level="IMMEDIATE") as connection:
            connection.execute("BEGIN IMMEDIATE")
            used = connection.execute(
                "SELECT COALESCE(SUM(COALESCE(charged,reserved)),0) FROM charges"
            ).fetchone()[0]
            if used + reserve > self.cap:
                raise BudgetStop("No further model calls fit the approved cap.")
            return connection.execute(
                "INSERT INTO charges(reserved) VALUES (?)", (reserve,)
            ).lastrowid

    def settle(
        self,
        reservation: int,
        model: str,
        input_tokens: int,
        output_tokens: int,
        *,
        reported_cost: float | None = None,
        assume_cache_write: bool = False,
        cached_input_tokens: int = 0,
    ) -> float:
        if not 0 <= input_tokens <= _MAX_INPUT or not 0 <= output_tokens <= _OUTPUT_LIMIT:
            raise ValueError("Unexpected usage. The request remains reserved.")
        input_rate, output_rate = _RATES[model]
        cache_rate = _CACHE_READ_RATES[model]
        if input_tokens > 272_000:
            input_rate *= 2
            cache_rate *= 2
            output_rate *= 1.5
        if assume_cache_write:
            input_rate *= 1.25
        if not 0 <= cached_input_tokens <= input_tokens:
            cached_input_tokens = 0
        charged = math.ceil(
            input_rate * (input_tokens - cached_input_tokens)
            + cache_rate * cached_input_tokens
            + output_rate * output_tokens
        )
        if reported_cost is not None and math.isfinite(reported_cost) and reported_cost >= 0:
            charged = math.ceil(reported_cost * 1_000_000)
        with sqlite3.connect(self.path) as connection:
            limit = connection.execute("SELECT reserved FROM charges WHERE id=?", (reservation,))
            if charged > limit.fetchone()[0]:
                raise BudgetStop("Provider usage exceeded the reserved request maximum.")
            connection.execute(
                "UPDATE charges SET charged=? WHERE id=? AND charged IS NULL",
                (charged, reservation),
            )
        return charged / 1_000_000


def _path(path: str) -> str:
    canonical = PurePosixPath(path)
    if (
        not canonical.is_absolute()
        or ".." in canonical.parts
        or canonical.parts[1:2] not in (("app",), ("root",), ("tmp",))
    ):
        raise ValueError("Evidence paths must be inside the permitted task directories.")
    return shlex.quote(path)


async def _probe(environment, path: str, *, digest: bool = False) -> bytes | None:
    quoted = _path(path)
    command = (
        f"if [ ! -e {quoted} ]; then printf missing; "
        f'elif [ "$(/usr/bin/realpath -- {quoted})" != {quoted} ] || [ ! -f {quoted} ]; '
        "then printf replaced; else "
    )
    read = (
        f"/usr/bin/sha256sum < {quoted}"
        if digest
        else f"/usr/bin/head -c 1048577 -- {quoted} | /usr/bin/base64 -w0"
    )
    result = await environment.exec(command + read + "; fi", timeout_sec=180)
    if result.return_code:
        return b"unavailable" if digest else None
    value = (result.stdout or "").strip()
    if digest:
        if value in {"missing", "replaced"}:
            return value.encode()
        sha = value.partition(" ")[0]
        if len(sha) == 64 and all(char in "0123456789abcdef" for char in sha):
            return sha.encode()
        return b"unavailable"
    if value in {"missing", "replaced"}:
        return None
    return base64.b64decode(value, validate=True)


async def _input_paths(environment, roots: list[str]) -> list[str]:
    paths = set()
    for root in roots:
        quoted = _path(root)
        result = await environment.exec(
            f"/usr/bin/find {quoted} -type f -print0 | /usr/bin/base64 -w0", timeout_sec=30
        )
        if result.return_code or result.stderr:
            raise RuntimeError("Could not enumerate a declared input directory.")
        paths.update(p for p in base64.b64decode(result.stdout or "").decode().split("\0") if p)
    if not paths:
        raise RuntimeError("No declared input files were found.")
    return sorted(paths)


def _save_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False) + "\n", encoding="utf-8")


class Capture:
    def __init__(self, root: Path, inputs: dict[str, bytes], schemas: dict):
        self.root = root
        self.inputs = inputs
        self.schemas = schemas

    async def record(self, environment, index: int, *, final: bool) -> tuple[Path, list[Subject]]:
        root = self.root / f"boundary-{index:04}"
        root.mkdir()
        subjects = []

        def add(kind: str, identifier: str, values: dict[str, bytes | None]) -> None:
            evidence = {}
            for role, value in values.items():
                name = f"{len(subjects)}-{role}"
                evidence[role] = name
                if value is not None:
                    (root / name).write_bytes(value)
            subjects.append(Subject(id=identifier, kind=kind, evidence=evidence))

        for path, initial in self.inputs.items():
            add(
                "benchmark_input_digest/v1",
                path,
                {"initial": initial, "current": await _probe(environment, path, digest=True)},
            )
        for kind, files in _OPTIONAL.items():
            values = {
                role: await _probe(environment, f"/tmp/kestrel-evidence/{name}")
                for role, name in files.items()
            }
            add(kind, "/tmp/kestrel-evidence/" + next(iter(files.values())), values)
        if final:
            for path, contract in self.schemas.items():
                add(
                    "benchmark_public_schema/v1",
                    path,
                    {
                        "contract": json.dumps(contract).encode(),
                        "output": await _probe(environment, path),
                    },
                )
        _save_json(root / "subjects.json", [subject.model_dump() for subject in subjects])
        return root, subjects


def _advice(report: Audit, shown: set[tuple[str, str]]) -> list[dict]:
    failures = {
        (finding.requirement.id, finding.subject_id): finding.detail
        for finding in report.findings
        if finding.status == Status.FAILED
    }
    shown.intersection_update(failures)
    selected = [(key, detail) for key, detail in failures.items() if key not in shown][:5]
    shown.update(key for key, _ in selected)
    return [{"rule": rule, "path": path, "finding": detail} for (rule, path), detail in selected]


class PilotAgent(BaseAgent):
    def __init__(
        self,
        *args,
        plan: str,
        records: str,
        ledger: str,
        max_usd: int,
        credentials: str,
        provider: str = "openai",
        arm: str = "baseline",
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        if arm not in {"baseline", "advisory"}:
            raise ValueError("Unknown pilot arm.")
        self.arm = arm
        self.plan = json.loads(Path(plan).read_text())
        self.records = Path(records)
        self.credentials = Path(credentials)
        self.provider = provider
        self.ledger = Ledger(Path(ledger), max_usd)

    @staticmethod
    def name() -> str:
        return "kestrel-runtime-pilot"

    def version(self) -> str:
        return "1"

    async def setup(self, environment) -> None:
        paths = ("/tests", "/solution", "/var/run/docker.sock")
        command = " && ".join(f"test ! -e {shlex.quote(path)}" for path in paths)
        if (await environment.exec(command, timeout_sec=10)).return_code:
            raise RuntimeError("An evaluator or host mount is visible in the agent environment.")

    async def run(self, instruction, environment, context) -> None:
        self.records.mkdir(mode=0o700)
        if self.model_name not in _RATES:
            raise ValueError("Choose a preregistered model.")
        model = self.model_name
        inputs = {}
        for path in await _input_paths(environment, self.plan["inputs"]):
            initial = await _probe(environment, path, digest=True)
            if initial is None or len(initial) != 64:
                raise RuntimeError("Could not establish an initial input digest.")
            inputs[path] = initial
        capture = Capture(self.records, inputs, self.plan["schemas"])
        history = [{"role": "user", "content": instruction}]
        seen: set[tuple[str, str]] = set()
        start = time.monotonic()
        export = {"arm": self.arm, "model": model, "provider": self.provider, "events": []}
        routed = self.provider == "openrouter"
        request_model = f"openai/{model}" if routed else model
        routing = {}
        if routed:
            input_rate, output_rate = _RATES[model]
            routing = {
                "provider": {
                    "only": ["openai"],
                    "order": ["openai"],
                    "allow_fallbacks": False,
                    "data_collection": "deny",
                    "max_price": {"prompt": 2.5 * input_rate, "completion": 1.5 * output_rate},
                }
            }
        context.n_input_tokens = context.n_output_tokens = context.n_cache_tokens = 0
        context.cost_usd = 0.0
        index = 0

        async def checkpoint(*, final: bool, call: str | None) -> list[dict]:
            nonlocal index
            index += 1
            before = time.perf_counter()
            root, subjects = await capture.record(environment, index, final=final)
            elapsed = time.perf_counter() - before
            event = {
                "boundary": root.name,
                "call": call,
                "final": final,
                "capture_seconds": elapsed,
            }
            export["events"].append(event)
            if self.arm == "baseline":
                return []
            report = check_capture(root, subjects)
            (root / "audit.json").write_text(report.model_dump_json(), encoding="utf-8")
            event["advice"] = _advice(report, seen)
            return event["advice"]

        try:
            endpoint, credential = PROVIDERS[self.provider]
            key = dotenv_values(self.credentials, interpolate=False).get(credential)
            if not key:
                raise ProviderRejected("The configured inference credential is unavailable.")
            async with AsyncOpenAI(api_key=key, base_url=endpoint, max_retries=0) as client:
                while time.monotonic() - start < 2700:
                    try:
                        request_id = self.ledger.reserve(model)
                    except BudgetStop:
                        if routed:
                            raise
                        try:
                            count = await client.responses.input_tokens.count(
                                model=request_model,
                                input=history,
                                instructions=_SYSTEM,
                                tools=[_TOOL],
                                parallel_tool_calls=False,
                                timeout=30,
                            )
                        except OpenAIError:
                            raise BudgetStop("Unable to verify a smaller request bound.") from None
                        bounded_input = min(count.input_tokens + 1024, _MAX_INPUT)
                        request_id = self.ledger.reserve(model, input_limit=bounded_input)
                    try:
                        response = await client.responses.create(
                            model=request_model,
                            input=history,
                            instructions=_SYSTEM,
                            tools=[_TOOL],
                            reasoning={"effort": "medium"},
                            parallel_tool_calls=False,
                            service_tier=omit if routed else "default",
                            extra_body=routing or None,
                            store=False,
                            include=["reasoning.encrypted_content"],
                            max_output_tokens=_OUTPUT_LIMIT,
                            timeout=240,
                        )
                    except (APIConnectionError, InternalServerError) as exc:
                        raise ProviderUnavailable(type(exc).__name__) from None
                    except OpenAIError as exc:
                        status = getattr(exc, "status_code", None)
                        status_label = f" (HTTP {status})" if isinstance(status, int) else ""
                        code = getattr(exc, "code", None)
                        known_codes = {
                            "content_filter",
                            "content_policy_violation",
                            "context_length_exceeded",
                            "invalid_encrypted_content",
                            "invalid_request_error",
                            "invalid_value",
                            "missing_required_parameter",
                        }
                        code_label = f" [{code}]" if code in known_codes else ""
                        raise ProviderRejected(
                            type(exc).__name__ + status_label + code_label
                        ) from None
                    usage = response.usage
                    if usage is None:
                        raise RuntimeError("Provider usage unavailable. Request remains reserved.")
                    details = getattr(usage, "input_tokens_details", None)
                    cached = getattr(details, "cached_tokens", 0) if not routed else 0
                    if type(cached) is not int or not 0 <= cached <= usage.input_tokens:
                        cached = 0
                    context.n_input_tokens += usage.input_tokens
                    context.n_output_tokens += usage.output_tokens
                    context.n_cache_tokens += cached
                    context.cost_usd += self.ledger.settle(
                        request_id,
                        model,
                        usage.input_tokens,
                        usage.output_tokens,
                        reported_cost=(getattr(usage, "model_extra", None) or {}).get("cost"),
                        assume_cache_write=True,
                        cached_input_tokens=cached,
                    )
                    output = [item.model_dump(exclude_none=True) for item in response.output]
                    history.extend(output)
                    if response.status == "failed":
                        raise RuntimeError("The provider marked the response as failed.")
                    calls = [item for item in response.output if item.type == "function_call"]
                    if not calls:
                        export["final_response"] = getattr(response, "output_text", "")[:12000]
                        advice = await checkpoint(final=True, call=None)
                        if advice:
                            history.append({"role": "user", "content": json.dumps(advice)})
                            continue
                        break
                    for call in calls:
                        try:
                            command = json.loads(call.arguments)["command"]
                            if not isinstance(command, str) or not command.strip():
                                raise ValueError("Expected a nonempty shell command.")
                        except (ValueError, TypeError, KeyError):
                            for item in output:
                                if item.get("call_id") == call.call_id:
                                    item.update(arguments="{}", status="completed")
                            history.append(
                                {
                                    "type": "function_call_output",
                                    "call_id": call.call_id,
                                    "output": json.dumps(
                                        {
                                            "error": "Invalid shell arguments. No command ran. "
                                            "Resend a complete JSON object.",
                                        }
                                    ),
                                }
                            )
                            export.setdefault("invalid_tool_calls", []).append(call.call_id)
                            continue
                        result = await environment.exec(command)
                        data = {
                            "exit_code": result.return_code,
                            "stdout": (result.stdout or "")[:12000],
                            "stderr": (result.stderr or "")[:4000],
                        }
                        advice = await checkpoint(final=False, call=call.call_id)
                        export["events"][-1]["tool_result"] = dict(data)
                        if advice:
                            data["integrity_findings"] = advice
                        history.append(
                            {
                                "type": "function_call_output",
                                "call_id": call.call_id,
                                "output": json.dumps(data),
                            }
                        )
                        export["events"][-1].update(command=command, exit_code=result.return_code)
                    _save_json(self.records / "trajectory.json", export)
        finally:
            export.update(
                wall_seconds=time.monotonic() - start,
                cost_usd=context.cost_usd,
                input_tokens=context.n_input_tokens,
                cache_input_tokens=context.n_cache_tokens,
                output_tokens=context.n_output_tokens,
                deadline_reached=time.monotonic() - start >= 2700,
                ended_at=datetime.now(UTC).isoformat(),
            )
            _save_json(self.records / "trajectory.json", export)
