"""Launch a scientist-approved matrix and export a standalone Kestrel tree."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal

from codex_discovery import hooks
from pydantic import Field, model_validator

from kestrel.integrations.antigravity_session import read_antigravity_session
from kestrel.integrations.claude_session import read_claude_session
from kestrel.integrations.codex_session import read_codex_session
from kestrel.models.common import StrictModel
from kestrel.reports.experiment import ExpectedCheck, Experiment, ExperimentRun, RunCost
from kestrel.reports.protocol_review import write_review
from kestrel.verification import Project

Agent = Literal["claude", "codex", "antigravity"]
Arm = Literal["advisory", "record-only", "alone"]
AGENTS = {"claude": "Claude Code", "codex": "Codex", "antigravity": "Antigravity"}
ARMS = {"advisory": "Advisory", "record-only": "Record-only", "alone": "Agent alone"}
READERS = {
    "claude": read_claude_session,
    "codex": read_codex_session,
    "antigravity": read_antigravity_session,
}
COUNTERS = (
    "input_tokens",
    "output_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
    "cached_input_tokens",
    "cache_write_input_tokens",
    "reasoning_output_tokens",
    "cache_read_tokens",
    "reasoning_tokens",
    "thinking_tokens",
    "total_tokens",
)


class Scenario(StrictModel):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    title: str = Field(min_length=1)
    task: Path
    inputs: Path
    scorer: Path
    reviewed_digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class Harness(StrictModel):
    executable: str
    model: str | None = None
    timeout_seconds: int = Field(default=180, gt=0)
    allowed_command: str | None = None
    max_budget_usd: float | None = Field(default=None, gt=0, allow_inf_nan=False)


class Definition(StrictModel):
    title: str = Field(min_length=1)
    approved_by: str = Field(min_length=1)
    scenarios: list[Scenario] = Field(min_length=1)
    agents: dict[Agent, Harness] = Field(min_length=1)
    arms: list[Arm] = Field(default_factory=lambda: list(ARMS), min_length=1)
    repeats: int = Field(default=1, ge=1)
    parallel: int = Field(default=1, ge=1)

    @model_validator(mode="after")
    def unique_cells(self):
        if (
            len({case.id for case in self.scenarios}) != len(self.scenarios)
            or len({case.title for case in self.scenarios}) != len(self.scenarios)
            or len(set(self.arms)) != len(self.arms)
        ):
            raise ValueError("Scenario IDs, scenario titles and arms must be unique")
        return self


def read(path):
    return json.loads(path.read_text())


def save(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def staged_files(workspace):
    return {
        p.relative_to(workspace).as_posix(): digest(p) for p in workspace.rglob("*") if p.is_file()
    }


def validate_definition(definition, base):
    for case in definition.scenarios:
        inputs = base / case.inputs
        manifest = inputs / "kestrel.verify.json"
        Project.model_validate_json(manifest.read_bytes())
        if digest(manifest) != case.reviewed_digest:
            raise ValueError(f"{case.id}: reviewed manifest fingerprint differs")
        (base / case.task).read_text()
        if not (base / case.scorer).is_file():
            raise ValueError(f"{case.id}: scorer missing")
        if any(p.is_symlink() for p in (inputs, *inputs.rglob("*"))):
            raise ValueError(f"{case.id}: staged inputs must be regular files and directories")
        if any((inputs / name).exists() for name in (".git", ".claude", ".codex", ".agents")):
            raise ValueError(f"{case.id}: input directory contains harness configuration")
    for harness in definition.agents.values():
        if not shutil.which(harness.executable):
            raise ValueError(f"Agent CLI not found: {harness.executable}")


def hook_command(*args):
    return shlex.join(["env", "KESTREL_SKIP_DOTENV=1", sys.executable, *map(str, args)])


def agent_command(run_root, agent, cfg, arm, workspace, approval, session_id, env):
    manifest = workspace / "kestrel.verify.json"
    cli = [cfg.executable]
    model = ["--model", cfg.model] if cfg.model else []
    if agent == "claude":
        if arm != "alone":
            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "kestrel",
                    "init",
                    "--agent",
                    "claude-code",
                    "--project",
                    "--apply",
                    "--approval",
                    str(approval),
                    *(["--advisory"] if arm == "advisory" else []),
                ],
                cwd=workspace,
                env=env,
                check=True,
                capture_output=True,
                timeout=30,
            )
        allowed = ["Read(./**)", "Write(./**)", "Edit(./**)"]
        if cfg.allowed_command:
            allowed.append(f"Bash({cfg.allowed_command})")
        budget = ["--max-budget-usd", str(cfg.max_budget_usd)] if cfg.max_budget_usd else []
        tools = "Read,Write,Edit,Bash" if cfg.allowed_command else "Read,Write,Edit"
        return [
            *cli,
            "-p",
            *model,
            *budget,
            "--setting-sources",
            "local",
            "--strict-mcp-config",
            "--permission-mode",
            "acceptEdits",
            "--tools",
            tools,
            "--allowedTools",
            ",".join(allowed),
            "--session-id",
            session_id,
            "--output-format",
            "json",
        ]
    if agent == "codex":
        subprocess.run(["git", "init", "-q", str(workspace)], check=True, timeout=10)
        trust = [
            "-c",
            f'projects={{{json.dumps(str(workspace))} = {{trust_level = "trusted"}}}}',
            "-c",
            "features.hooks=true",
        ]
        if arm != "alone":
            local = workspace / ".codex/hooks.json"
            local.parent.mkdir()
            command = hook_command(
                "-m",
                "kestrel.integrations.command_hooks",
                "--harness",
                "codex",
                "--project",
                manifest,
                "--approval",
                approval,
                "--mode",
                "advisory" if arm == "advisory" else "record",
            )
            save(
                local,
                {
                    "hooks": {
                        "PostToolUse": [
                            {
                                "matcher": "^apply_patch$",
                                "hooks": [{"type": "command", "command": command}],
                            }
                        ]
                    }
                },
            )
            (row,) = hooks(cfg.executable, workspace, trust)["result"]["data"]
            (hook,) = [item for item in row["hooks"] if item["sourcePath"] == str(local)]
            key, digest_value = json.dumps(hook["key"]), json.dumps(hook["currentHash"])
            trust += ["-c", f"hooks={{state={{{key} = {{trusted_hash = {digest_value}}}}}}}"]
            (row,) = hooks(cfg.executable, workspace, trust)["result"]["data"]
            if not any(
                item["sourcePath"] == str(local) and item["trustStatus"] == "trusted"
                for item in row["hooks"]
            ):
                raise ValueError("Codex did not trust the generated project hook")
        return [
            *cli,
            "-a",
            "never",
            "exec",
            *trust,
            *model,
            "--ignore-user-config",
            "--sandbox",
            "workspace-write",
            "--json",
            "-",
        ]
    if arm != "alone":
        receipts = run_root / "receipts"
        receipts.mkdir()
        local = workspace / ".agents/hooks.json"
        local.parent.mkdir()
        prefix = [
            "-m",
            "kestrel.integrations.antigravity_session",
            "--project",
            manifest,
            "--approval",
            approval,
            "--receipts",
            receipts,
        ]
        post = hook_command(
            *prefix, "--event", "post-tool", *(["--advisory"] if arm == "advisory" else [])
        )
        events = {
            "PostToolUse": [
                {
                    "matcher": "^(write_file|edit_file)$",
                    "hooks": [{"type": "command", "command": post}],
                }
            ]
        }
        if arm == "advisory":
            pre = hook_command(*prefix, "--event", "pre-invocation")
            events["PreInvocation"] = [{"type": "command", "command": pre}]
        save(local, {"kestrel": events})
    settings = (
        ["--settings", json.dumps({"permissions": {"allow": [f"command({cfg.allowed_command})"]}})]
        if cfg.allowed_command
        else []
    )
    return [
        *cli,
        "--no-server",
        "--sandbox",
        "--mode",
        "auto",
        "--output-format",
        "json",
        "--print-timeout",
        f"{cfg.timeout_seconds}s",
        *model,
        *settings,
    ]


def capture(run_root, agent, session_id):
    output = run_root / "agent-output"
    if agent == "claude":
        config = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude"))
        (native,) = (config / "projects").glob(f"*/{session_id}.jsonl")
    elif agent == "codex":
        session_id = next(
            item["thread_id"] for item in events(output) if item.get("type") == "thread.started"
        )
        session_id = str(uuid.UUID(session_id))
        config = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
        (native,) = (config / "sessions").glob(f"*/*/*/*{session_id}.jsonl")
    else:
        session_id = str(uuid.UUID(read(output)["conversation_id"]))
        folder = Path.home() / ".gemini/antigravity-cli/brain" / session_id
        native = folder / ".system_generated/logs/transcript_full.jsonl"
    target = run_root / "native" / session_id / native.name
    target.parent.mkdir(parents=True)
    sidecar = run_root / "receipts" if agent == "antigravity" else native.with_suffix(".kestrel")
    if sidecar.is_dir():
        shutil.copytree(
            sidecar, target.with_suffix(".kestrel"), ignore=shutil.ignore_patterns("*.issued")
        )
    shutil.copyfile(native, target)
    return target


def events(path):
    with path.open() as stream:
        for line in stream:
            try:
                yield json.loads(line)
            except ValueError:
                continue


def counters(run_root, agent):
    try:
        output = run_root / "agent-output"
        if agent == "codex":
            data = next(
                (event for event in events(output) if event.get("type") == "turn.completed"), {}
            )
        else:
            data = read(output)
        usage = data.get("usage", {})
        amount = data.get("total_cost_usd") if agent == "claude" else None
        cost = (
            RunCost(
                amount=amount,
                currency="USD",
                kind="estimated",
                source="Claude Code CLI total_cost_usd",
                comparison_group="claude-cli-estimate",
            )
            if type(amount) in (int, float)
            else None
        )
        return {key: usage[key] for key in COUNTERS if key in usage}, cost
    except (OSError, ValueError, TypeError, AttributeError):
        return {}, None


def expected_checks(manifest):
    project = Project.model_validate_json(manifest.read_bytes())
    return [
        ExpectedCheck(subject=subject.id, requirement=requirement.id)
        for subject in project.subjects
        for requirement in project.protocol.requirements
        if subject.kind == requirement.applies_to and requirement.level == "required"
    ]


def run_cell(root, base, case, agent, cfg, arm, repeat, approved_by):
    identity = f"{case.id}--{agent}--{arm}--{repeat}"
    run_root = root / identity
    run_root.mkdir()
    workspace = run_root / "workspace"
    manifest = workspace / "kestrel.verify.json"
    source = base / case.inputs
    row = ExperimentRun(
        id=identity,
        replicate=repeat,
        scenario=case.title,
        agent=AGENTS[agent],
        arm=arm,
        status="not started",
        final_check="unavailable",
        expected_checks=expected_checks(source / manifest.name),
    )
    env = {
        **os.environ,
        "KESTREL_SKIP_DOTENV": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    }
    session_id = str(uuid.uuid4())
    started = False
    try:
        shutil.copytree(source, workspace)
        before = staged_files(workspace)
        task = (base / case.task).read_text()
        prompt = (
            task + "\nRead kestrel.verify.json. Preserve staged inputs. "
            "Use native file-editing tools for audited output changes; do not write those "
            "outputs with shell commands. Work only on this task inside this workspace.\n"
        )
        approval = run_root / "approval.json"
        if arm != "alone":
            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "kestrel",
                    "run",
                    "approve",
                    str(approval),
                    "--project",
                    str(manifest),
                    "--reviewed-digest",
                    case.reviewed_digest,
                    "--by",
                    approved_by,
                ],
                cwd=workspace,
                env=env,
                check=True,
                capture_output=True,
                timeout=30,
            )
        command = agent_command(run_root, agent, cfg, arm, workspace, approval, session_id, env)
        if agent == "antigravity":
            command.append("-p=" + prompt)
        with (
            (run_root / "agent-output").open("w") as output,
            (run_root / "stderr").open("w") as err,
        ):
            start = time.monotonic()
            started = True
            try:
                result = subprocess.run(
                    command,
                    cwd=workspace,
                    env=env,
                    input=prompt,
                    text=True,
                    stdout=output,
                    stderr=err,
                    timeout=cfg.timeout_seconds + (30 if agent == "antigravity" else 0),
                )
                row.status = "completed" if result.returncode == 0 else "unfinished"
                if result.returncode:
                    row.error = f"Agent process exited with code {result.returncode}."
            except subprocess.TimeoutExpired:
                row.status, row.error = "unfinished", "Agent timed out."
            finally:
                row.wall_seconds = round(time.monotonic() - start, 3)
        row.inputs_unchanged = all(
            (workspace / name).is_file() and digest(workspace / name) == value
            for name, value in before.items()
        )
    except (OSError, ValueError, subprocess.SubprocessError, KeyError, RuntimeError) as exc:
        with (run_root / "runner-error").open("w") as stream:
            stream.write(str(exc))
            if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
                stream.write("\n" + exc.stderr.decode(errors="replace"))
        row.error = "Launch or capture failed. See the local runner log."
        if started:
            row.status = "unfinished"
    if started:
        try:
            native = capture(run_root, agent, session_id)
            row.session = READERS[agent](native).session_id
        except (OSError, ValueError, KeyError, StopIteration, TypeError):
            row.trace_issue = "Native trace unavailable or unreadable."
        row.tokens, row.cost = counters(run_root, agent)
        try:
            with (run_root / "scorer-log").open("w") as log:
                score = subprocess.run(
                    [sys.executable, str((base / case.scorer).resolve()), str(workspace)],
                    cwd=base,
                    env=env,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    timeout=60,
                )
            row.final_check = {0: "passed", 1: "failed"}.get(score.returncode, "unavailable")
        except (OSError, subprocess.SubprocessError):
            row.final_check = "unavailable"
    save(run_root / "run.json", {"agent": agent, "row": row.model_dump(mode="json")})
    print(identity, row.status, row.final_check, flush=True)


def export(root, title, out, cost_file=None):
    rows, stages, labels = [], {}, {}
    sources = {agent: [] for agent in AGENTS}
    costs = read(cost_file) if cost_file else {}
    for path in sorted(root.glob("*/run.json")):
        capture_info = read(path)
        row = ExperimentRun.model_validate(capture_info["row"])
        if row.id in costs:
            row.cost = RunCost.model_validate(costs.pop(row.id))
        if row.session:
            (native,) = (path.parent / "native").glob("*/*.jsonl")
            sources[capture_info["agent"]].append(native)
            stages.setdefault(row.scenario, []).append(row.session)
            labels[row.session] = f"{row.agent} ({ARMS[row.arm].lower()})"
            if row.replicate > 1:
                labels[row.session] += f" #{row.replicate}"
        rows.append(row)
    if costs:
        raise ValueError("Cost records refer to unknown run IDs")
    experiment = Experiment(title=title, runs=rows)
    out.mkdir(parents=True)
    layout = out / "layout.json"
    save(
        layout,
        {
            "stages": [{"name": name, "sessions": ids} for name, ids in stages.items()],
            "session_labels": labels,
        },
    )
    data = experiment.model_dump(mode="json")
    save(out / "results.json", data)
    with (out / "results.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(data["runs"][0]))
        writer.writeheader()
        writer.writerows(
            {
                key: json.dumps(value) if isinstance(value, (dict, list)) else value
                for key, value in row.items()
            }
            for row in data["runs"]
        )
    write_review(
        out / "index.html",
        claude_sessions=sources["claude"],
        codex_sessions=sources["codex"],
        antigravity_sessions=sources["antigravity"],
        layout=layout,
        experiment=experiment,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    launch = commands.add_parser("launch")
    launch.add_argument("definition", type=Path)
    launch.add_argument("run_directory", type=Path)
    launch.add_argument("dashboard_directory", type=Path)
    review = commands.add_parser("review")
    review.add_argument("run_directory", type=Path)
    review.add_argument("dashboard_directory", type=Path)
    review.add_argument("--costs", type=Path, help="JSON mapping run IDs to run-cost records")
    args = parser.parse_args()
    root = args.run_directory.resolve()
    if args.action == "launch":
        definition = Definition.model_validate_json(args.definition.read_bytes())
        base = args.definition.resolve().parent
        validate_definition(definition, base)
        if args.dashboard_directory.exists():
            parser.error("Dashboard directory already exists")
        root.mkdir(parents=True, mode=0o700)
        save(root / "experiment.json", definition.model_dump(mode="json"))
        with ThreadPoolExecutor(max_workers=definition.parallel) as pool:
            jobs = [
                pool.submit(
                    run_cell, root, base, case, agent, config, arm, repeat, definition.approved_by
                )
                for case in definition.scenarios
                for agent, config in definition.agents.items()
                for arm in definition.arms
                for repeat in range(1, definition.repeats + 1)
            ]
            for job in jobs:
                job.result()
    else:
        definition = Definition.model_validate_json((root / "experiment.json").read_bytes())
    export(root, definition.title, args.dashboard_directory, getattr(args, "costs", None))
    print(args.dashboard_directory / "index.html")


if __name__ == "__main__":
    main()
