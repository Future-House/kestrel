"""Generic LLM designer (arm G): one prompted call selects tasks from the same candidate pools.

It receives exactly the information the composer receives (request + full pool items),
so differences reflect method, not data access. Live calls require explicit opt-in
(``allow_paid_api``); tests use ``ReplayLLMClient`` with recorded responses.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Protocol

from kestrel.designers.base import (
    Availability,
    DesignContext,
    DesignerInfo,
    DesignerKind,
    DesignerUnavailable,
    EvalDesigner,
    request_pools,
)
from kestrel.models import (
    Construct,
    DesignRequest,
    EvaluationArtifact,
    GenerationRecord,
    SelectionProcedure,
)

PROMPT_ID = "generic-llm-select/v1"

PROMPT_TEMPLATE = """You are designing an evaluation of a scientific AI agent.

Researcher request (JSON):
{request_json}

Candidate tasks (JSON list; each has pool_id and item_id):
{candidates_json}

Select at most {target} candidate tasks that best measure the requested capabilities.
Respond with ONLY a JSON object of the form:
{{"constructs": [{{"id": str, "name": str, "description": str, "capability_ids": [str]}}],
  "selected": [{{"pool_item": "<pool_id>/<item_id>", "construct_ids": [str]}}],
  "known_gaps": [str]}}
"""


class LLMClient(Protocol):
    model: str
    sampling: dict

    def complete(self, prompt: str) -> str: ...


def prompt_sha(prompt: str) -> str:
    return hashlib.sha256(prompt.encode()).hexdigest()


class ReplayLLMClient:
    """Returns recorded responses from ``<dir>/<sha256(prompt)>.txt``. Never calls a network."""

    def __init__(self, directory: str | Path, model: str = "replay"):
        self.directory = Path(directory)
        self.model = model
        self.sampling: dict = {"replay": True}

    def complete(self, prompt: str) -> str:
        p = self.directory / f"{prompt_sha(prompt)}.txt"
        if not p.exists():
            raise FileNotFoundError(f"No recorded response {p.name} in {self.directory}")
        return p.read_text()


class LiteLLMClient:  # pragma: no cover - live API, never run in tests
    def __init__(self, model: str, temperature: float = 0.0, max_tokens: int = 4000, seed: int = 0):
        self.model = model
        self.sampling = {"temperature": temperature, "max_tokens": max_tokens, "seed": seed}

    def complete(self, prompt: str) -> str:
        import litellm

        resp = litellm.completion(
            model=self.model, messages=[{"role": "user", "content": prompt}], **self.sampling
        )
        return resp.choices[0].message.content


def build_prompt(request: DesignRequest, ctx: DesignContext) -> str:
    cands = [
        {"pool_id": p.pool_id, "pool_license": p.license, **it.model_dump(mode="json")}
        for p in request_pools(request, ctx)
        for it in p.items
    ]
    return PROMPT_TEMPLATE.format(
        request_json=request.model_dump_json(indent=1),
        candidates_json=json.dumps(cands, indent=1, sort_keys=True),
        target=request.target_num_tasks,
    )


def _extract_json(text: str) -> dict:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("LLM response contained no JSON object")
    return json.loads(m.group())


class GenericLLMDesigner(EvalDesigner):
    def __init__(self, client: LLMClient | None = None, *, live: bool = False):
        self.client = client
        self.live = live
        self.info = DesignerInfo(
            name="generic-llm",
            version=PROMPT_ID,
            kind=DesignerKind.LLM,
            description="Single prompted LLM call selecting tasks from candidate pools.",
            requires_network=live,
            requires_paid_api=live,
        )

    def availability(self, ctx: DesignContext) -> Availability:
        if self.client is None:
            return Availability(
                False, "No LLM client configured (use --llm-replay or --llm-model)."
            )
        if self.live and not ctx.allow_paid_api:
            return Availability(False, "Live LLM calls require --allow-paid-api.")
        return Availability(True)

    def design(self, request: DesignRequest, ctx: DesignContext) -> EvaluationArtifact:
        av = self.availability(ctx)
        if not av.available or self.client is None:
            raise DesignerUnavailable(av.reason)
        t0 = time.perf_counter()
        prompt = build_prompt(request, ctx)
        raw = self.client.complete(prompt)
        data = _extract_json(raw)
        pools = {p.pool_id: p for p in request_pools(request, ctx)}
        tasks, sources, invalid = [], {}, []
        for sel in data.get("selected", [])[: request.target_num_tasks]:
            pool_id, _, item_id = str(sel.get("pool_item", "")).partition("/")
            pool = pools.get(pool_id)
            item = next((i for i in pool.items if i.item_id == item_id), None) if pool else None
            if item is None:
                invalid.append(str(sel.get("pool_item")))
                continue
            tasks.append(pool.item_to_task(item, list(sel.get("construct_ids", []))))
            sources[pool_id] = pool.to_source()
        gaps = list(data.get("known_gaps", []))
        if invalid:
            gaps.append(f"LLM selected unknown items (dropped): {invalid}")
        return EvaluationArtifact(
            case_id=request.case_id,
            title=f"Generic LLM evaluation for {request.case_id}",
            constructs=[Construct.model_validate(c) for c in data.get("constructs", [])],
            tasks=tasks,
            sources=list(sources.values()),
            selection=SelectionProcedure(method="llm_selection", params={"prompt_id": PROMPT_ID}),
            generation=GenerationRecord(
                designer=self.info.name,
                designer_version=self.info.version,
                models=[self.client.model],
                prompt_ids=[PROMPT_ID],
                sampling=self.client.sampling,
                wall_time_seconds=time.perf_counter() - t0,
                manual_interventions=0,
            ),
            known_gaps=gaps,
            extra={"prompt_sha256": prompt_sha(prompt), "raw_response": raw},
        )
