"""``KestrelBuilderDesigner``: the builder agent behind the ``EvalDesigner`` interface.

Not in ``default_registry()``. Live use requires ``DesignContext.allow_paid_api``, a configured
generator model that differs from the judge model and from every model the AUT declares, the
``builder`` extra, and an HF client. Tests use a ``ScriptedBuilderAgent`` (no model) with the
recorded-HF fixture.

Flow: session + ``BuilderEnv`` -> LDP ``RolloutManager`` rollout -> the accepted recipe is
written to ``<work_dir>/builder/<case>/recipe.yaml`` -> ``replay_and_verify`` (offline, from the
episode's cache) builds the artifact of record -> the builder's ``GenerationRecord`` (models,
prompt id/hash, sampling, cost, steps) replaces the replay's. The review gate in ``bench``
then decides whether the artifact may run.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import threading
import time
from pathlib import Path
from typing import Any

from kestrel.builder.core import (
    BUILDER_VERSION,
    PROMPT_ID,
    BuilderBudget,
    BuilderSession,
    aut_models,
    initial_prompt,
)
from kestrel.designers.base import (
    Availability,
    DesignContext,
    DesignerInfo,
    DesignerKind,
    DesignerUnavailable,
    EvalDesigner,
)
from kestrel.models import DesignRequest, EvaluationArtifact, GenerationRecord


def _run_async(coro):
    """Run a coroutine from sync code, also when an event loop is already running."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    box: dict[str, Any] = {}

    def target() -> None:
        try:
            box["value"] = asyncio.run(coro)
        except BaseException as exc:  # re-raised below
            box["error"] = exc

    t = threading.Thread(target=target)
    t.start()
    t.join()
    if "error" in box:
        raise box["error"]
    return box["value"]


class KestrelBuilderDesigner(EvalDesigner):
    def __init__(
        self,
        *,
        model: str | None = None,
        judge_model: str | None = None,
        aut_model: str | None = None,
        agent=None,
        client=None,
        sandbox=None,
        budget: BuilderBudget | None = None,
        meter=None,
        temperature: float | None = 0.0,
        max_tokens_per_call: int = 4096,
        max_model_retries: int | None = None,
        task_brief: str | None = None,
    ):
        self.model = model
        self.judge_model = judge_model
        self.aut_model = aut_model
        self.scripted_agent = agent
        self.client = client
        self.sandbox = sandbox
        self.budget = budget or BuilderBudget()
        self.meter = meter
        self.task_brief = task_brief
        self.sampling = {"temperature": temperature, "max_tokens_per_call": max_tokens_per_call}
        if max_model_retries is not None:
            self.sampling["max_model_retries"] = max_model_retries
        self.info = DesignerInfo(
            name="kestrel-builder",
            version=BUILDER_VERSION,
            kind=DesignerKind.KESTREL_BUILDER,
            description="LLM builder agent (Aviary env + LDP agent) writing replayable recipes "
            "from pinned HF data; deterministic verifier + scientist review gate.",
            requires_network=agent is None,
            requires_paid_api=agent is None,
        )

    # ------------------------------------------------------------ availability

    def availability(self, ctx: DesignContext) -> Availability:
        if self.scripted_agent is not None:  # scripted: no model, no paid API
            ok = self.client is not None
            return Availability(ok, "" if ok else "no HF client configured")
        if not self.model:
            return Availability(False, "no generator model configured (--builder-model)")
        if not ctx.allow_paid_api:
            return Availability(False, "live builder calls require --allow-paid-api")
        if self.client is None:
            return Availability(False, "no HF client configured")
        try:
            import ldp  # noqa: F401
            import lmi  # noqa: F401
        except ImportError:
            return Availability(False, "install the 'builder' extra")
        return Availability(True)

    def model_separation(self, request: DesignRequest) -> dict[str, Any]:
        """Generator, judge, and AUT models must differ (checked, recorded)."""
        auts = aut_models(request) | ({self.aut_model} if self.aut_model else set())
        gen = self.model
        problems = []
        if gen and self.judge_model and gen == self.judge_model:
            problems.append(f"generator model {gen!r} equals the judge model")
        if gen and gen in auts:
            problems.append(f"generator model {gen!r} is used by the agent under test")
        return {
            "generator": gen,
            "judge": self.judge_model,
            "aut": sorted(auts),
            "distinct": not problems,
            "problems": problems,
        }

    # ------------------------------------------------------------ design

    def _agent(self):
        if self.scripted_agent is not None:
            return self.scripted_agent
        from kestrel.builder.agents import make_live_agent  # pragma: no cover - live

        return make_live_agent(  # pragma: no cover - live
            self.model,
            temperature=self.sampling["temperature"],
            max_tokens=self.sampling["max_tokens_per_call"],
            max_model_retries=self.sampling.get("max_model_retries"),
        )

    def design(self, request: DesignRequest, ctx: DesignContext) -> EvaluationArtifact:
        av = self.availability(ctx)
        if not av.available:
            raise DesignerUnavailable(av.reason)
        models = self.model_separation(request)
        if not models["distinct"]:
            raise DesignerUnavailable("; ".join(models["problems"]))
        from ldp.alg import RolloutManager

        from kestrel.builder.env import BuilderEnv
        from kestrel.recipes import dump_recipe
        from kestrel.recipes.verifier import replay_and_verify
        from kestrel.sandbox import select_sandbox

        meter = self.meter
        if meter is None and self.scripted_agent is None:  # pragma: no cover - live
            from kestrel.builder.core import LMIMeter

            meter = LMIMeter()
        sandbox = self.sandbox or select_sandbox()
        wd = Path(ctx.work_dir) / "builder" / request.case_id
        wd.mkdir(parents=True, exist_ok=True)
        session = BuilderSession(
            request,
            ctx,
            client=self.client,
            sandbox=sandbox,
            work_dir=wd,
            budget=self.budget,
            meter=meter,
            generator_model=self.model,
            task_brief=self.task_brief,
        )
        t0 = time.perf_counter()
        env = BuilderEnv(session)
        rollout = RolloutManager(self._agent(), catch_agent_failures=True, catch_env_failures=True)
        trajs = _run_async(
            rollout.sample_trajectories(environments=[env], max_steps=self.budget.max_steps)
        )
        if not session.done:
            session.stop(f"rollout ended without submission after {session.steps} steps")
        failures = [
            str(t.metadata.get("exception") or "")
            for t in trajs
            if getattr(t, "failed", False) or t.metadata.get("exception")
        ]
        prompt_sha = "sha256:" + hashlib.sha256(initial_prompt(session).encode()).hexdigest()
        log = {
            **session.summary(),
            "models": models,
            "prompt_id": PROMPT_ID,
            "prompt_sha256": prompt_sha,
            "sandbox_backend": getattr(sandbox, "name", None),
            "rollout_failures": [f for f in failures if f],
        }
        (wd / "builder_log.json").write_text(json.dumps(log, indent=1, default=str) + "\n")
        if session.accepted is None and (session.log.stop_reason or "").startswith("gave_up:"):
            raise DesignerUnavailable(
                f"builder reported no suitable data ({session.log.stop_reason[8:].strip()[:300]}) "
                f"(log: {wd / 'builder_log.json'})"
            )
        if session.accepted is None:
            raise RuntimeError(
                f"builder produced no accepted recipe: {session.log.stop_reason} "
                f"(log: {wd / 'builder_log.json'})"
            )
        recipe_path = wd / "recipe.yaml"
        dump_recipe(session.accepted, recipe_path)
        res = replay_and_verify(
            session.accepted,
            license_allowlist=ctx.license_allowlist,
            cache_dir=session.cache_dir,
            offline=True,
            sandbox=sandbox,
            recipe_uri=str(recipe_path.resolve()),
        )
        scripted = self.scripted_agent is not None
        gen = GenerationRecord(
            designer=self.info.name,
            designer_version=self.info.version,
            models=[] if scripted else [self.model],
            prompt_ids=[] if scripted else [PROMPT_ID],
            sampling={} if scripted else dict(self.sampling),
            wall_time_seconds=round(time.perf_counter() - t0, 3),
            cost_usd=round(session.meter.usd(), 6),
            manual_interventions=0,
            notes=(
                f"scripted agent {getattr(self.scripted_agent, 'name', '')} (no model)"
                if scripted
                else f"generator={self.model}; judge={self.judge_model}; aut={models['aut']}"
            )
            + f"; {session.steps} steps; stop={session.log.stop_reason or 'accepted'}",
        )
        art = res.artifact
        extra = {
            **art.extra,
            "builder": {
                k: log[k]
                for k in (
                    "steps",
                    "stop_reason",
                    "rows_sampled",
                    "bytes_sampled",
                    "cost_usd",
                    "tokens",
                    "violations",
                    "hosts_contacted",
                    "submissions",
                    "models",
                    "prompt_id",
                    "prompt_sha256",
                    "sandbox_backend",
                    "budget",
                )
            },
        }
        return art.model_copy(update={"generation": gen, "extra": extra})
