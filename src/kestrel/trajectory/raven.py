"""Explicit, post-session Raven-1 evaluation via OpenRouter Decisions."""

import hashlib
import json
import math
import time
from collections.abc import Callable, Sequence
from typing import Literal
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from pydantic import ValidationError

from kestrel.models.common import StrictModel
from kestrel.models.evidence import Digest, Text
from kestrel.models.usage import CostAmount, CostKind, TokenCounts
from kestrel.trajectory.atif import Citation, Projection, Question, digest_json
from kestrel.trajectory.evaluation import Evaluation, Judgment

ENDPOINT = "https://openrouter.ai/api/v1/decisions"
MODEL = "langchain/raven-1"
PUBLIC_TEST_MODEL = "langchain/raven-1:free"
MAX_REQUEST_BYTES = 40_000_000
MAX_RESPONSE_BYTES = 8_000_000


class ExternalApproval(StrictModel):
    purpose: Literal["openrouter_raven"]
    request_sha256: Digest
    consent_ref: Text


class RavenError(RuntimeError):
    """Provider errors exclude request and response bodies."""

    def __init__(self, message: str, *, http_status: int | None = None, reason: str | None = None):
        super().__init__(message)
        self.http_status = http_status
        self.reason = reason


def _http_failure(exc: HTTPError) -> RavenError:
    reason = None
    try:
        error = json.loads(exc.read(8192)).get("error", {})
        message = error.get("message", "").lower()
        if (
            "data policy" in message
            or "data policies" in message
            or "zero data retention" in message
        ):
            reason = "provider_data_policy"
        elif "no endpoints" in message or "no providers" in message:
            reason = "no_eligible_endpoint"
    except (AttributeError, OSError, ValueError, RecursionError):
        pass
    finally:
        exc.close()
    return RavenError(f"Raven HTTP {exc.code}", http_status=exc.code, reason=reason)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _post(payload: bytes, api_key: str, timeout: float) -> dict:
    request = Request(
        ENDPOINT,
        data=payload,
        method="POST",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
    )
    try:
        with build_opener(_NoRedirect()).open(request, timeout=timeout) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except HTTPError as exc:
        raise _http_failure(exc) from None
    except (URLError, OSError, ValueError):
        raise RavenError("Raven connection failed; delivery and billing may be unknown") from None
    if len(raw) > MAX_RESPONSE_BYTES:
        raise RavenError("Raven response too large")
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        raise RavenError("Raven returned invalid JSON") from None


def prepare_request(
    projection: Projection,
    questions: Sequence[Question],
    *,
    public_test: bool = False,
) -> tuple[bytes, str]:
    """Return the exact outgoing bytes and a digest for a separate disclosure decision."""
    if not 1 <= len(questions) <= 10 or len({q.id for q in questions}) != len(questions):
        raise ValueError("provide one to ten questions with unique IDs")
    state = projection.state
    if (
        not str(state.get("schema_version", "")).startswith("ATIF-v")
        or not isinstance(state.get("steps"), list)
        or not state["steps"]
        or state.get("subagent_trajectories")
        or "messages" in state
    ):
        raise ValueError("provide one nonempty ATIF trajectory per request")
    payload = json.dumps(
        {
            "model": PUBLIC_TEST_MODEL if public_test else MODEL,
            "provider": {"zdr": not public_test, "allow_fallbacks": False},
            "state": state,
            "questions": {
                q.id: q.model_dump(mode="json", exclude={"id", "version"}, exclude_none=True)
                for q in questions
            },
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode()
    if len(payload) > MAX_REQUEST_BYTES:
        raise ValueError("Raven request exceeds 40 MB")
    return payload, "sha256:" + hashlib.sha256(payload).hexdigest()


def load_request(
    payload: bytes,
    versions: dict[str, int],
) -> tuple[dict, list[Question], str, bool]:
    """Read an exact Kestrel request for one of the two supported routing policies."""
    document = json.loads(payload)
    questions = [
        Question.model_validate({**value, "id": key, "version": versions[key]})
        for key, value in document["questions"].items()
    ]
    state = document["state"]
    public_test = document.get("model") == PUBLIC_TEST_MODEL
    expected, digest = prepare_request(
        Projection(state, {}, ()), questions, public_test=public_test
    )
    if expected != payload or versions.keys() != document["questions"].keys():
        raise ValueError("request differs from the canonical Raven payload")
    return state, questions, digest, public_test


def _number(value, maximum=math.inf):
    if type(value) in (int, float) and 0 <= value <= maximum and value != math.inf:
        return value
    return None


def _judgment(question: Question, answer, projection: Projection) -> Judgment:
    def empty(status):
        return Judgment(question=question, status=status)

    if answer is None:
        return empty("unavailable")
    if not isinstance(answer, dict):
        return empty("invalid_response")
    kind = answer.get("type")
    if kind == "refusal":
        return empty("abstained")
    if kind != question.type:
        return empty("invalid_response")
    value = answer.get(kind)
    if kind == "choice":
        if not isinstance(value, str) or value not in question.criteria:
            return empty("invalid_response")
    elif _number(value, 1 if kind == "noul" else len(question.criteria) - 1) is None:
        return empty("invalid_response")
    probabilities = answer.get("probabilities")
    if not isinstance(probabilities, dict) or any(
        _number(val, 1) is None for val in probabilities.values()
    ):
        probabilities = None
    result = Judgment(
        question=question,
        status="answered",
        value=value,
        confidence=_number(answer.get("confidence"), 1),
        probabilities=probabilities,
    )
    evidence = answer.get("evidence", [])
    if not isinstance(evidence, list):
        result.unresolved_citations += 1
        return result
    for passage in evidence:
        sources = passage.get("sources") if isinstance(passage, dict) else None
        if not isinstance(sources, list) or not sources:
            result.unresolved_citations += 1
            continue
        for source in sources:
            try:
                location = projection.locate(Citation.model_validate(source))
            except (ValidationError, ValueError):
                result.unresolved_citations += 1
            else:
                result.supporting.append(location)
    return result


def evaluate(
    projection: Projection,
    questions: Sequence[Question],
    *,
    api_key: str,
    approval: ExternalApproval | None = None,
    public_test: bool = False,
    timeout: float = 60,
    transport: Callable[[bytes, str, float], dict] | None = None,
) -> Evaluation:
    """Send a reviewed request once. A failed POST can still have incurred charges."""
    payload, digest = prepare_request(projection, questions, public_test=public_test)
    if approval is None or approval.request_sha256 != digest:
        raise ValueError("matching explicit Raven disclosure approval is required")
    if not api_key.strip() or not 0 < timeout < math.inf:
        raise ValueError("supply an OpenRouter key and a finite positive timeout")

    # Resolve citations on the exact transmitted snapshot, not mutable caller data.
    state = json.loads(payload)["state"]
    submitted = Projection(
        state,
        dict(projection.anchors),
        projection.limitations,
        tuple(link.model_copy(deep=True) for link in projection.sources),
    )
    question_snapshot = [q.model_copy(deep=True) for q in questions]
    before = time.monotonic()
    response = (transport or _post)(payload, api_key, timeout)
    elapsed = time.monotonic() - before
    if not isinstance(response, dict) or not isinstance(response.get("answers"), dict):
        raise RavenError("Raven response has no answers object")
    usage = response.get("usage", {})
    usage = usage if isinstance(usage, dict) else {}
    metadata = {
        target: response[source]
        for source, target in (("id", "request_id"), ("model", "model"), ("provider", "provider"))
        if isinstance(response.get(source), str) and api_key not in response[source]
    }
    counts = {
        target: usage[source]
        for source, target in (("input_tokens", "input"), ("output_tokens", "output"))
        if type(usage.get(source)) is int and usage[source] >= 0
    }
    amount = _number(usage.get("cost"))
    return Evaluation(
        input_sha256=digest_json(state),
        request_sha256=digest,
        origin="model_judgment",
        method="openrouter/decisions",
        latency_seconds=elapsed,
        **metadata,
        tokens=TokenCounts(**counts) if counts else None,
        cost=CostAmount(
            amount=amount,
            currency="openrouter_credit",
            kind=CostKind.PROVIDER_OBSERVED,
            attribution_scope="evaluation_request",
        )
        if amount is not None
        else None,
        limitations=(
            *submitted.limitations,
            *(
                ("Public-test routing does not require zero data retention.",)
                if public_test
                else ()
            ),
            "Provider probabilities are uncalibrated.",
            "Resolved citations identify locations; scientific support is unverified.",
        ),
        judgments=[
            _judgment(question, response["answers"].get(question.id), submitted)
            for question in question_snapshot
        ],
    )
