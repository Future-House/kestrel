"""Live verification hooks for Claude Code, Codex, Gemini CLI and OpenCode.

Run ``python -m kestrel.integrations.command_hooks --help`` for the hook command.
Project-local settings install these adapters through Kestrel.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Literal

from kestrel.integrations.advice import advisory_text
from kestrel.integrations.codex_session import (
    codex_patch_targets,
    read_codex_audit,
    save_codex_audit,
)
from kestrel.integrations.gemini_session import save_gemini_audit
from kestrel.integrations.git_trailers import record_active_session
from kestrel.models.observation import Observation, RecordRef
from kestrel.verification import Project, audit
from kestrel.verification.builtins import BUILTINS

Harness = Literal["claude-code", "codex", "gemini", "opencode"]
_EVENTS = {
    "SessionStart": "session_start",
    "SessionEnd": "session_shutdown",
    "PreToolUse": "tool_call",
    "PostToolUse": "tool_result",
    "PostToolUseFailure": "tool_result",
    "AfterTool": "tool_result",
    "UserPromptSubmit": "user",
    "PreCompact": "before_compaction",
    "PostCompact": "compaction",
    "SubagentStart": "subagent_start",
    "SubagentStop": "subagent_stop",
    "Stop": "agent_stop",
    "PermissionRequest": "permission_request",
}
_MAX_INPUT = 1_048_576
# Claude Code cancels the managed hook at five seconds and keeps no record of its command.
_CLAUDE_DEADLINE_SECONDS = 4.0
_UNAVAILABLE = (
    "Kestrel audit unavailable. Run `kestrel verify audit` "
    "on the configured project to diagnose."
)
# Claude Code tools that change one named file, and the input field holding its path.
CLAUDE_WRITE_PATHS = {
    "Write": "file_path", "Edit": "file_path", "MultiEdit": "file_path",
    "NotebookEdit": "notebook_path",
}


def observe_hook(raw: bytes, *, harness: Harness) -> Observation:
    """Project one hook delivery; the caller must retain its bytes for RecordRef.

    The digest scopes identity to this exact delivery and source session. A Stop
    hook is a completion boundary, not evidence that the session has closed.
    Inputs, outputs, paths, and error text remain in the caller's source record.
    """
    event = json.loads(raw)
    if not isinstance(event, dict):
        raise ValueError("expected a hook object")
    session_id = event.get("session_id")
    kind = event.get("hook_event_name")
    if harness not in ("claude-code", "codex", "gemini", "opencode"):
        raise ValueError("unsupported harness")
    if (
        not isinstance(session_id, str)
        or not session_id
        or not isinstance(kind, str)
        or kind not in _EVENTS
    ):
        raise ValueError("missing session identity or unsupported hook event")
    digest = hashlib.sha256(raw).hexdigest()
    tool_id = event.get("tool_use_id")
    tool_name = event.get("tool_name")
    failed = True if kind == "PostToolUseFailure" else False if kind == "PostToolUse" else None
    if harness == "gemini" and kind == "AfterTool":
        response = event.get("tool_response")
        failed = bool(response.get("error")) if isinstance(response, dict) else None
    return Observation(
        id=f"{harness}:{session_id}:{digest}",
        parent_id=None,
        record=RecordRef(line=1, sha256=digest),
        kind=_EVENTS[kind],
        tool_call_id=tool_id if isinstance(tool_id, str) else None,
        tool_name=tool_name if isinstance(tool_name, str) else None,
        failed=failed,
    )


def feedback_hook(
    raw: bytes,
    project_path: Path,
    *,
    harness: Harness,
    require_project_cwd: bool = False,
    advisory: bool = False,
    approval: Path | None = None,
) -> tuple[Observation, dict]:
    """Return a common observation and optional harness-specific model feedback.

    Only successful structured file changes are scoped by path. Codex requires
    explicit locality and a matching native completion in the live rollout.
    No shell command is parsed to guess which artifacts it changed.
    """
    observation = observe_hook(raw, harness=harness)
    event = json.loads(raw)
    post_event = "AfterTool" if harness == "gemini" else "PostToolUse"
    if event["hook_event_name"] != post_event or observation.failed is not False:
        return observation, {}
    tool = observation.tool_name
    if harness == "claude-code" and tool not in CLAUDE_WRITE_PATHS:
        return observation, {}
    if harness == "codex" and tool != "apply_patch":
        return observation, {}
    if (harness == "gemini" and tool != "write_file") or (
        harness == "opencode" and tool != "write"
    ):
        return observation, {}
    native = observation
    observation = native.model_copy(
        update={
            "kind": "verification",
            "origin": "kestrel_reported",
            "id": native.id + ":verification",
            "failed": None,
        }
    )
    start = time.perf_counter()
    try:
        receipt = None
        if harness == "codex":
            try:
                targets, receipt = codex_patch_targets(event, project_path)
            except (OSError, ValueError, KeyError, TypeError, RuntimeError):
                observation.monitor_outcome = "unavailable"
                if not advisory:
                    return observation, {}
                return observation, {
                    "hookSpecificOutput": {
                        "hookEventName": "PostToolUse",
                        "additionalContext": (
                            "Kestrel audit unavailable: "
                            "Codex did not establish a local patch target. "
                            "Run `kestrel audit` on the local project."
                        ),
                    }
                }
        # The project is selected by the operator, never by model/tool payloads.
        resolved = project_path if harness == "codex" else project_path.resolve()
        root = resolved.parent
        if harness != "codex":
            tool_input = event.get("tool_input")
            key = CLAUDE_WRITE_PATHS[tool] if harness == "claude-code" else "file_path"
            if not isinstance(tool_input, dict) or not isinstance(tool_input.get(key), str):
                raise ValueError("missing changed path")
            cwd = Path(event["cwd"])
            if not cwd.is_absolute():
                raise ValueError("hook cwd must be absolute")
            if (require_project_cwd or harness in {"gemini", "opencode"}) and (
                resolved != project_path or not cwd.resolve().is_relative_to(root)
            ):
                return native, {}
            # Match audit's lexical routing; evidence capture separately resolves
            # symlinks and rejects paths outside the authorized project.
            target = Path(os.path.abspath(cwd / tool_input[key]))
            if not target.is_relative_to(root) or not target.resolve().is_relative_to(root):
                return native, {}
        if harness in {"gemini", "opencode"}:
            if harness == "gemini":
                response = event.get("tool_response")
                display = response.get("returnDisplay") if isinstance(response, dict) else None
                reported_path = display.get("filePath") if isinstance(display, dict) else None
            else:
                reported_path = event.get("completed_path")
            if (
                not isinstance(reported_path, str)
                or not Path(reported_path).is_absolute()
                or Path(os.path.abspath(reported_path)) != target
            ):
                return native, {}
        result = read_codex_audit(receipt) if receipt is not None else None
        if result is None:
            if approval is None:
                project = Project.model_validate_json(resolved.read_bytes())
            else:
                from kestrel.verification.run import check_approval, project_version

                try:
                    project, version = project_version(project_path)
                    check_approval(approval, project_path, version)
                except (OSError, ValueError):
                    observation.monitor_outcome = "unavailable"
                    observation.monitor_reason = "protocol_approval_mismatch"
                    if not advisory:
                        return observation, {}
                    return observation, {
                        "hookSpecificOutput": {
                            "hookEventName": post_event,
                            "additionalContext": (
                                "Kestrel audit skipped. The project or approval receipt no longer "
                                "matches. Ask the operator to review the protocol and approve it."
                            ),
                        }
                    }
            if harness == "codex":
                watched = {
                    root / path
                    for subject in project.subjects
                    for path in subject.evidence.values()
                }
                matched = [path for path in targets if path in watched]
                if len(matched) != 1:
                    return observation, {}
                target = matched[0]
            changed = None if target == resolved else target.relative_to(root)
            result = audit(project, root, BUILTINS, changed_path=changed)
            if receipt is not None and result.findings:
                result = save_codex_audit(receipt, result)
        observation.audit = result
        observation.monitor_outcome = (
            "checked" if observation.audit.findings else "no_matching_subject"
        )
        if not advisory:
            return observation, {}
        message = advisory_text(result)
        if message is None:
            return observation, {}
    except (OSError, ValueError, KeyError, RuntimeError):
        observation.monitor_outcome = "unavailable"
        if not advisory:
            return observation, {}
        message = _UNAVAILABLE
    finally:
        observation.probe_elapsed_seconds = time.perf_counter() - start
    specific = {"additionalContext": message}
    if harness != "gemini":
        specific["hookEventName"] = post_event
    return observation, {"hookSpecificOutput": specific}


def protocol_draft_hook(raw: bytes, project: Path) -> dict:
    """Ask Claude to draft a protocol only in its explicitly configured project."""
    event = json.loads(raw)
    if (
        not isinstance(event, dict)
        or event.get("hook_event_name") != "SessionStart"
        or event.get("source") != "startup"
        or event.get("cwd") != str(project.parent)
        or project.exists()
        or project.is_symlink()
    ):
        return {}
    instruction = (
        "Kestrel protocol draft requested. For the research request in this session, first "
        "write kestrel.verify.json using the native file tool. Use "
        "schema_version kestrel.verification_project/v1, objective, protocol (id, integer version "
        "starting at 1, and requirements), outputs (primary artifacts verified by requirements), "
        "and subjects (id, kind, evidence). For each requirement use id, obligation, applies_to "
        "(matching the subject kind), verifier, and level (required or recommended). Evidence "
        "must be an object mapping the verifier's role names to workspace-relative file strings. "
        "Outputs is a list of workspace-relative file strings. Use only registered verifiers "
        "and no extra schema fields. Available verifier IDs: " + ", ".join(sorted(BUILTINS)) +
        ". For numeric_reproduction/v1 use evidence roles reported, reproduced and metrics. "
        "Keep manual review obligations in your response, outside the executable manifest. "
        "Fix the scope and tolerances before "
        "analysis. After writing the manifest, stop and ask the scientist to approve the draft. "
        "Do not run the analysis, create results, or claim approval in this drafting session."
    )
    return {
        "kestrel.protocol_start/v1": "draft_requested",
        "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": instruction},
    }


def _claude_deadline(advisory: bool) -> threading.Lock:
    """Report an unfinished audit and exit before Claude Code cancels the hook.

    Whichever side acquires the returned lock writes the only response.
    """
    answered = threading.Lock()

    def expire() -> None:
        if not answered.acquire(blocking=False):
            return
        response = {
            "kestrel.monitor/v1": {"outcome": "unavailable", "reason": "audit_interrupted"}
        }
        if advisory:
            response["hookSpecificOutput"] = {
                "hookEventName": "PostToolUse", "additionalContext": _UNAVAILABLE,
            }
        try:
            print(json.dumps(response), flush=True)
        finally:
            os._exit(0)  # The audit thread may be blocked and cannot be stopped.

    timer = threading.Timer(_CLAUDE_DEADLINE_SECONDS, expire)
    timer.daemon = True
    timer.start()
    return answered


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--harness", choices=("claude-code", "codex", "gemini", "opencode", "antigravity"),
        required=True,
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--project", type=Path)
    source.add_argument("--proposal-registry", type=Path)
    parser.add_argument("--require-project-cwd", action="store_true")
    parser.add_argument("--draft-protocol", action="store_true")
    parser.add_argument("--handoff-sha256")
    parser.add_argument("--approval", type=Path)
    parser.add_argument("--proposal-reviews", type=Path)
    parser.add_argument(
        "--mode",
        choices=("record", "advisory"),
        default="record",
        help="Record findings without model feedback, or explicitly send advice.",
    )
    args = parser.parse_args()
    advisory = args.mode == "advisory"
    answered = None
    try:
        raw = sys.stdin.buffer.read(_MAX_INPUT + 1)
        if len(raw) > _MAX_INPUT:
            if args.harness == "codex" and args.handoff_sha256 is not None:
                print(json.dumps({
                    "systemMessage": "Kestrel verification incomplete. Codex hook input exceeded "
                    "the capture limit.",
                }))
                return
            raise ValueError("hook input exceeds limit")
        if args.handoff_sha256 is not None:
            if args.project is None:
                raise ValueError("A handoff check requires a registered project.")
            if args.harness == "codex":
                from kestrel.integrations.codex_handoff import handoff_hook

                response = handoff_hook(
                    raw, args.project, args.handoff_sha256, args.approval, advisory=advisory,
                )
            elif args.harness == "claude-code":
                from kestrel.integrations.claude_handoff import handoff_hook

                response = handoff_hook(raw, args.project, args.handoff_sha256, args.approval)
            else:
                raise ValueError("Unsupported handoff harness.")
            print(json.dumps(response))
            return
        if args.proposal_registry is not None:
            from kestrel.integrations.codex_proposals import dispatch

            try:
                response = dispatch(raw, args.proposal_registry) if args.harness == "codex" else {}
            except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
                print("Kestrel proposal review unavailable. Inspect the native hook log.",
                      file=sys.stderr)
                response = {}
            print(json.dumps(response))
            return
        if args.proposal_reviews is not None:
            from kestrel.integrations.rerun_review import review_hook

            if args.harness not in {"claude-code", "codex", "antigravity"}:
                raise ValueError("Unsupported desktop proposal review harness.")
            try:
                response = review_hook(raw, args.project, args.proposal_reviews, args.harness)
            except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
                print("Kestrel proposal review unavailable. Inspect the native hook log.",
                      file=sys.stderr)
                response = {}
            print(json.dumps(response))
            return
        if args.approval is not None and (
            args.harness not in {"claude-code", "codex"} or args.draft_protocol
        ):
            raise ValueError("An approval belongs to Claude Code or Codex live auditing.")
        if args.draft_protocol:
            draft = protocol_draft_hook(raw, args.project) if args.harness == "claude-code" else {}
            print(json.dumps(draft))
            return
        if args.harness == "gemini" and (
            not advisory or os.environ.get("KESTREL_GEMINI_LOCAL") != "1"
        ):
            # Linking the receipt requires a model-facing marker. ACP locality is unknown.
            print("{}")
            return
        if args.harness == "claude-code":
            answered = _claude_deadline(advisory)
        try:
            session_id = json.loads(raw)["session_id"]
            if isinstance(session_id, str):
                record_active_session(args.project.parent, args.harness, session_id)
        except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
            pass  # Commit trailers are optional bookkeeping and never affect the audit.
        observation, response = feedback_hook(
            raw,
            args.project,
            harness=args.harness,
            require_project_cwd=args.require_project_cwd,
            advisory=advisory,
            approval=args.approval,
        )
        if observation.monitor_outcome == "checked":
            if args.harness in {"claude-code", "opencode"}:
                response["kestrel.audit/v1"] = observation.audit.model_dump(mode="json")
            elif args.harness == "gemini":
                try:
                    marker = save_gemini_audit(
                        json.loads(raw), hashlib.sha256(raw).hexdigest(), observation.audit
                    )
                except (OSError, ValueError, TypeError, KeyError, RuntimeError):
                    pass  # The native write and the live advisory are still valid.
                else:
                    specific = response.setdefault("hookSpecificOutput", {})
                    advice = specific.get("additionalContext")
                    specific["additionalContext"] = f"{advice}\n{marker}" if advice else marker
        elif observation.monitor_outcome and args.harness == "claude-code":
            # Without a receipt, an audit that could not run looks like an uninstrumented write.
            response["kestrel.monitor/v1"] = {
                "outcome": observation.monitor_outcome, "reason": observation.monitor_reason,
            }
    except (ValueError, TypeError):
        # Exit zero without exposing malformed source payloads or blocking work.
        response = {}
    if answered is not None:
        answered.acquire()  # Waits only for the deadline response, which ends the process.
    print(json.dumps(response))


if __name__ == "__main__":
    main()
