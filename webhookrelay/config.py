"""Relay configuration, loaded from a JSON file.

Secrets can be given inline (handy for tests) or as ``env:NAME`` so the real
value lives in the environment, never in the config file or the repo.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")


class ConfigError(ValueError):
    pass


@dataclass
class SourceConfig:
    name: str
    secrets: list[str]
    target: str
    tolerance: int = 300
    max_attempts: int = 8
    event_id_header: str = "Webhook-Id"
    event_id_field: str = "id"


@dataclass
class RelayConfig:
    sources: dict[str, SourceConfig]
    admin_token: str
    db_path: str = "relay.db"
    max_body_bytes: int = 256 * 1024
    backoff_base: float = 2.0
    backoff_cap: float = 3600.0
    timeout: float = 10.0
    extra: dict = field(default_factory=dict)


def _secret(value: str, where: str) -> str:
    if value.startswith("env:"):
        name = value[4:]
        resolved = os.environ.get(name)
        if not resolved:
            raise ConfigError(f"{where}: environment variable {name} is not set")
        value = resolved
    if len(value) < 16:
        raise ConfigError(f"{where}: secret must be at least 16 characters")
    return value


def parse_config(data: dict) -> RelayConfig:
    if not isinstance(data.get("sources"), dict) or not data["sources"]:
        raise ConfigError("config needs at least one source under 'sources'")
    sources = {}
    for name, raw in data["sources"].items():
        if not _NAME.match(name):
            raise ConfigError(f"bad source name {name!r}: use lowercase letters, digits, - and _")
        secrets = raw.get("secrets")
        if not isinstance(secrets, list) or not secrets:
            raise ConfigError(f"source {name}: 'secrets' must be a non-empty list")
        target = raw.get("target", "")
        if not target.startswith(("http://", "https://")):
            raise ConfigError(f"source {name}: 'target' must be an http(s) URL")
        max_attempts = int(raw.get("max_attempts", 8))
        if not 1 <= max_attempts <= 50:
            raise ConfigError(f"source {name}: max_attempts must be 1..50")
        tolerance = int(raw.get("tolerance", 300))
        if not 30 <= tolerance <= 3600:
            raise ConfigError(f"source {name}: tolerance must be 30..3600 seconds")
        sources[name] = SourceConfig(
            name=name,
            secrets=[_secret(s, f"source {name}") for s in secrets],
            target=target,
            tolerance=tolerance,
            max_attempts=max_attempts,
            event_id_header=raw.get("event_id_header", "Webhook-Id"),
            event_id_field=raw.get("event_id_field", "id"),
        )
    admin = data.get("admin_token")
    if not isinstance(admin, str):
        raise ConfigError("admin_token is required")
    return RelayConfig(
        sources=sources,
        admin_token=_secret(admin, "admin_token"),
        db_path=data.get("db_path", "relay.db"),
        max_body_bytes=int(data.get("max_body_bytes", 256 * 1024)),
        backoff_base=float(data.get("backoff_base", 2.0)),
        backoff_cap=float(data.get("backoff_cap", 3600.0)),
        timeout=float(data.get("timeout", 10.0)),
    )


def load_config(path: str | Path) -> RelayConfig:
    return parse_config(json.loads(Path(path).read_text(encoding="utf-8")))
