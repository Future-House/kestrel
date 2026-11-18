"""User-level Kestrel config (``~/.kestrel/config.yaml``): who the scientist is.

The ``actor`` is stamped on every scientific approval made through the API. It is set once with
``kestrel config set actor expert:<handle>``, read once at server startup, never defaulted and
never settable per request. Override the file location with ``KESTREL_CONFIG`` (tests do).
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml

from kestrel.api.files import atomic_write_text

CONFIG_KEYS = ("actor",)
ACTOR_PATTERN = re.compile(r"^expert:[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
ACTOR_UNSET_HELP = (
    "No actor configured. Scientific approvals are stamped with your identity; set it once with "
    "`kestrel config set actor expert:<your-handle>` and restart the server."
)


class ConfigError(ValueError):
    pass


def config_path() -> Path:
    env = os.environ.get("KESTREL_CONFIG")
    return Path(env).expanduser() if env else Path.home() / ".kestrel" / "config.yaml"


def load_config() -> dict[str, Any]:
    p = config_path()
    if not p.is_file():
        return {}
    raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ConfigError(f"{p}: expected a mapping")
    return raw


def validate_actor(value: str) -> str:
    if not ACTOR_PATTERN.fullmatch(value):
        raise ConfigError(
            f"actor must look like expert:<handle> (letters, digits, . _ -); got {value!r}"
        )
    return value


def get_value(key: str) -> Any:
    if key not in CONFIG_KEYS:
        raise ConfigError(f"unknown config key {key!r}; known: {', '.join(CONFIG_KEYS)}")
    return load_config().get(key)


def set_value(key: str, value: str) -> Path:
    from kestrel.agent_session import refuse_in_agent_session

    refuse_in_agent_session("config set")  # an agent must not choose who "the scientist" is
    if key not in CONFIG_KEYS:
        raise ConfigError(f"unknown config key {key!r}; known: {', '.join(CONFIG_KEYS)}")
    if key == "actor":
        validate_actor(value)
    cfg = load_config()
    cfg[key] = value
    p = config_path()
    atomic_write_text(p, yaml.safe_dump(cfg, sort_keys=True))
    return p


def read_actor() -> str | None:
    """The configured actor, or None (never defaulted). Invalid values count as unset."""
    v = load_config().get("actor")
    if isinstance(v, str) and ACTOR_PATTERN.fullmatch(v):
        return v
    return None
