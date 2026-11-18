"""``python -m kestrel.api --runs-dir .kestrel/runs`` : serve the read-only local API (and UI).

Binds to loopback only; non-loopback hosts are refused (there is no override).
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

LOOPBACK_BIND = ("127.0.0.1", "::1", "localhost")
DEFAULT_PORT = 8765


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="python -m kestrel.api", description="Kestrel local read-only API and UI."
    )
    p.add_argument("--runs-dir", type=Path, default=Path(".kestrel/runs"))
    p.add_argument("--host", default="127.0.0.1", help="Loopback only: 127.0.0.1, ::1, localhost.")
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument(
        "--ui-dir",
        type=Path,
        default=None,
        help="Built UI bundle (ui/dist). Default: ui/dist if it exists.",
    )
    p.add_argument(
        "--dev-origin",
        action="append",
        default=None,
        help="Allowed CORS origin (loopback URLs only; repeatable). Default: Vite dev server.",
    )
    p.add_argument(
        "--workspace",
        type=Path,
        default=None,
        help="Serve a workspace (kestrel workspace init). Refused inside a Kestrel git checkout.",
    )
    p.add_argument(
        "--allow-writes",
        action="store_true",
        help="Enable panel writes (needs --workspace). Default: read-only.",
    )
    p.add_argument(
        "--chat",
        choices=("replay", "ldp", "pi"),
        default=None,
        help="Chat engine. 'replay' = recorded events (offline); 'ldp' = in-process LDP "
        "(needs --allow-chat); 'pi' = optional Pi adapter (needs --allow-chat; never run "
        "against real Pi here).",
    )
    p.add_argument(
        "--allow-chat",
        action="store_true",
        help="Permit LIVE chat sessions (they spend model tokens). Required for --chat ldp|pi.",
    )
    p.add_argument("--chat-replay-dir", type=Path, default=None, help="Replay fixtures (JSONL).")
    p.add_argument(
        "--chat-replay-delay-ms", type=int, default=0, help="Delay between replayed events."
    )
    args = p.parse_args(argv)
    if args.workspace is not None:
        from kestrel.api.workspace import WorkspaceError, refuse_inside_checkout

        try:
            refuse_inside_checkout(args.workspace)
        except WorkspaceError as exc:
            p.error(str(exc))
    if args.allow_writes and args.workspace is None:
        p.error("--allow-writes needs --workspace")
    if args.chat and args.workspace is None:
        p.error("--chat needs --workspace")
    if args.chat in ("ldp", "pi") and not args.allow_chat:
        p.error(
            f"--chat {args.chat} is live and spends model tokens: add --allow-chat (the UI will "
            "still ask you to confirm the budget per session). Use --chat replay for the "
            "offline demo."
        )
    if args.allow_chat and args.chat not in ("ldp", "pi"):
        p.error("--allow-chat only applies to --chat ldp or --chat pi")
    if args.host not in LOOPBACK_BIND:
        p.error(f"--host must be a loopback address {LOOPBACK_BIND}; got {args.host!r}")
    if not 0 < args.port < 65536:
        p.error("--port out of range")
    for origin in args.dev_origin or []:
        if not origin.startswith(("http://127.0.0.1:", "http://localhost:", "http://[::1]:")):
            p.error(f"--dev-origin must be a loopback http origin; got {origin!r}")
    if args.ui_dir is None and Path("ui/dist/index.html").is_file():
        args.ui_dir = Path("ui/dist")
    return args


def build_config(args: argparse.Namespace):  # -> uvicorn.Config (lazy import)
    try:
        import uvicorn

        from kestrel.api.app import DEFAULT_DEV_ORIGINS, Settings, create_app
    except ImportError as exc:  # pragma: no cover - depends on installed extras
        raise SystemExit(
            f"The local API needs the 'api' extra: pip install 'fhkestrel[api]' ({exc})"
        ) from None
    from kestrel.api.config import read_actor

    settings = Settings(
        runs_dir=args.runs_dir,
        ui_dir=args.ui_dir,
        dev_origins=tuple(args.dev_origin or DEFAULT_DEV_ORIGINS),
        workspace=args.workspace,
        allow_writes=args.allow_writes,
        actor=read_actor() if args.workspace else None,  # read once, at startup
        chat=args.chat,
        allow_chat=args.allow_chat,
        chat_replay_dir=args.chat_replay_dir,
        chat_replay_delay_ms=args.chat_replay_delay_ms,
    )
    return uvicorn.Config(
        create_app(settings),
        host=args.host,
        port=args.port,
        log_level="info",
        server_header=False,
        proxy_headers=False,
    )


def settings_actor_missing() -> bool:
    from kestrel.api.config import read_actor

    return read_actor() is None


def main(argv: Sequence[str] | None = None) -> int:
    from kestrel.envfile import load_kestrel_env

    load_kestrel_env()
    args = parse_args(argv)
    config = build_config(args)
    import uvicorn

    mode = "read+write" if args.allow_writes else "read-only"
    where = f"workspace: {args.workspace}" if args.workspace else f"runs: {args.runs_dir}"
    print(
        f"Kestrel API ({mode}) on http://{args.host}:{args.port}  {where}"
        + (f"  ui: {args.ui_dir}" if args.ui_dir else "  ui: none")
        + (f"  chat: {args.chat}" if args.chat else ""),
        file=sys.stderr,
    )
    if args.workspace and args.allow_writes and settings_actor_missing():
        print(
            "warning: no actor configured; scientific approvals will be refused. "
            "Run `kestrel config set actor expert:<handle>` and restart.",
            file=sys.stderr,
        )
    uvicorn.Server(config).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
