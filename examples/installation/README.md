# Install Kestrel and connect Pi

Kestrel's distribution is `fhkestrel`. It provides the `kestrel` executable and bundles its Pi TypeScript adapter. Python 3.11 or newer is required. Neither Pi nor optional Kestrel SDKs are needed to audit artifacts or read a saved Pi trajectory.

## Install a wheel

From a Kestrel checkout, build a wheel with `uv build --wheel`. Set `wheel` to the absolute path of the resulting `.whl` and run these commands from a project directory outside the checkout:

```sh
uv tool install "$wheel"
kestrel verify --help
```

The installer also works with `pipx install "$wheel"` or `python -m pip install "$wheel"` in a Python environment. The base wheel includes everything needed for Pi integration; add extras only for workflows that use them. For example, `uv tool install "${wheel}[review]"` includes Excel support.

## Connect Pi

Install [Pi](https://github.com/earendil-works/pi) and make sure `pi` and `kestrel` are on `PATH`. The managed integration is tested with Pi 1.8.0. It uses Pi's [user extension discovery](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/extensions.md) and does not change `settings.json`.

For a `uv tool` installation from the wheel, run the integration commands through `uv tool run`:

```sh
integration() { uv tool run --from "$wheel" python -m kestrel.installation "$@"; }
integration init             # Preview the destination and scope.
integration init --apply     # Authorize installing or updating the extension.
integration status
```

If Kestrel is installed in the Python environment you are using, run `python -m kestrel.installation` in place of `integration`. For pipx on macOS or Linux, use `"$(pipx environment --value PIPX_LOCAL_VENVS)/fhkestrel/bin/python" -m kestrel.installation`. Pi is the only supported target; `init --agent pi` selects it explicitly.

Start Pi as usual. You do not need `-e` or a project manifest to load the extension. Pi records sessions with its own capture settings; if session storage is enabled, use `integration status` from the same launch directory to find the default session folder, then run `kestrel verify trajectory /path/to/session.jsonl` on a saved session. If you override the session directory through Pi settings or launch options, use that directory instead. Reports may include private research details; review them before sharing.

The installed extension does not enable live audits by itself. For a trusted project with an explicit verification protocol, `integration status` locates the nearest `kestrel.verify.json` up to the Git root (including worktrees) or the home directory. A standalone project can place the manifest in any ancestor within that boundary. Status discovers the path without interpreting it or authorizing it. Pass that path to `pi --kestrel-project /path/to/kestrel.verify.json` to enable audits of matching writes and edits. A project without a manifest can still use saved-session reporting.

## Inspect, update, or remove

The extension is installed user-wide at `~/.pi/agent/extensions/futurehouse-kestrel.ts`, or under `PI_CODING_AGENT_DIR` if set. Set that environment variable to the same directory you use with Pi's `--agent-dir` if you launch Pi with a custom profile. The installer does not create project-local extensions, change capture settings, or migrate previously configured extension copies. Stop any explicit loading of the same adapter before restarting Pi.

`integration status` shows executable paths, the managed file's state, and the default session directory for the current working directory. Use `pi --offline --help` to confirm that the running Pi profile exposes `--kestrel-project`. `kestrel verify pi-extension` prints the bundled source path for inspection.

After installing a new Kestrel wheel, point `wheel` at the new wheel and run `integration init` followed by `integration init --apply` if it proposes an update. Identical content is left alone. If an install fails before publishing its staged file, retry after correcting the reported error. If setup reports a modified or occupied destination, inspect it and move your copy aside before retrying; Kestrel does not overwrite or remove it.

```sh
integration uninstall          # Preview removal.
integration uninstall --apply  # Remove the unmodified managed file.
uv tool uninstall fhkestrel     # Optional: remove the Python tool as well.
```

Removal leaves other Pi extensions, settings, and sessions in place. Restart Pi after changing the installation. Claude Code, Codex, and OpenCode use different hook or plugin formats and are not configured by this installer.
