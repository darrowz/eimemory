"""Official RPC/nightly recall profiles for CLI and in-process runtimes.

Ad-hoc ``eimemory doctor`` and L5 reads that only inherit ``runtime.env`` would
otherwise construct a SQLite-only engine, fail current controlled-acceptance
reverification, and hide a newer compatible release lineage behind an older
evidence-free attestation.  Load the same optional profile order as systemd
``EnvironmentFile=-`` entries on the RPC/nightly units.  Missing files are
skipped; a present unsafe or unreadable file fails closed instead of silently
selecting SQLite.  This does not change RelevanceAdmission policy; it only
applies already-provisioned profiles.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import shlex
import stat
from typing import Mapping, MutableMapping


MAX_ENV_BYTES = 64 * 1024
KEY_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
RUNTIME_RECALL_KEYS = frozenset(
    {"EIMEMORY_POSTGRES_" + suffix for suffix in (
        "VECTOR_ENABLED", "VECTOR_DSN", "VECTOR_DIMENSION", "VECTOR_SCHEMA", "VECTOR_TABLE",
        "CONNECT_TIMEOUT_SECONDS", "STATEMENT_TIMEOUT_MS", "POOL_SIZE", "QUEUE_BOUND",
        "MAX_INDEX_LAG_SECONDS", "FAILURE_THRESHOLD", "COOLDOWN_SECONDS", "TOP_K_MAX",
        "CACHE_ENTRIES", "CACHE_TTL_SECONDS", "PROJECTION_TEXT_CHARS", "SYNC_LEASE_SECONDS",
        "PROJECTION_MEMORY_ONLY", "EVIDENCE_FRAGMENTS", "IDENTITY_REFRESH_TTL_SECONDS",
        "MAINTENANCE_ENABLED")}
    | {"EIMEMORY_EMBEDDINGS_" + suffix for suffix in (
        "PROVIDER", "BASE_URL", "API_KEY", "MODEL", "DIMENSIONS", "FINGERPRINT",
        "MAX_BATCH", "MAX_TEXT_CHARS", "MAX_REQUEST_BYTES", "MAX_RESPONSE_BYTES",
        "TIMEOUT_SECONDS", "FAILURE_THRESHOLD", "COOLDOWN_SECONDS", "QUEUE_TIMEOUT_SECONDS")}
    | {"EIMEMORY_RERANKER_" + suffix for suffix in (
        "ENABLED", "PROVIDER", "BASE_URL", "API_KEY", "MODEL", "TIMEOUT_SECONDS",
        "MAX_CANDIDATES", "MAX_TEXT_CHARS", "FAILURE_THRESHOLD", "COOLDOWN_SECONDS",
        "URL", "REVISION", "TEXT_CHARS", "MIN_SCORE", "CALIBRATION")}
    | {"EIMEMORY_CALLER_ASSISTED_RECALL_ENABLED", "EIMEMORY_CALLER_ASSISTED_RECALL_REQUIRED",
       "EIMEMORY_RECALL_LLM_COMMAND", "EIMEMORY_RECALL_EXPECTED_MODEL",
       "EIMEMORY_RECALL_MODEL_THINKING", "EIMEMORY_RECALL_GATEWAY_POOL",
       "EIMEMORY_RECALL_GATEWAY_PREWARM", "EIMEMORY_RECALL_BUDGET_SECONDS",
       "EIMEMORY_CAPTURE_ORIGINAL_QUERY", "EIMEMORY_CAPTURE_QUERY_SCOPES"}
)


class GovernanceEnvironmentError(RuntimeError):
    """Raised when the governance environment file is unsafe or ambiguous."""


def load_allowlisted_environment(
    path: str | Path,
    *,
    base_environment: Mapping[str, str] | None,
    optional: bool,
    allowed_keys: frozenset[str],
) -> dict[str, str]:
    target = Path(path)
    environment = dict(os.environ if base_environment is None else base_environment)
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(target, flags)
    except FileNotFoundError:
        if optional:
            return environment
        raise GovernanceEnvironmentError("governance environment file is missing") from None
    except OSError as exc:
        raise GovernanceEnvironmentError("governance environment file cannot be opened safely") from exc
    try:
        with os.fdopen(descriptor, "rb", closefd=True) as handle:
            metadata = os.fstat(handle.fileno())
            if not stat.S_ISREG(metadata.st_mode):
                raise GovernanceEnvironmentError("governance environment file must be a regular non-symlink file")
            if metadata.st_size > MAX_ENV_BYTES:
                raise GovernanceEnvironmentError("governance environment file exceeds size limit")
            if os.name == "posix":
                allowed_owners = {0, os.geteuid()}
                if metadata.st_uid not in allowed_owners or metadata.st_mode & 0o022:
                    raise GovernanceEnvironmentError("governance environment file ownership or mode is unsafe")
            raw = handle.read(MAX_ENV_BYTES + 1)
        text = raw.decode("utf-8")
    except (OSError, UnicodeError) as exc:
        raise GovernanceEnvironmentError("governance environment file cannot be read as UTF-8") from exc
    if len(raw) > MAX_ENV_BYTES or "\x00" in text:
        raise GovernanceEnvironmentError("governance environment file contains invalid data")

    seen: set[str] = set()
    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise GovernanceEnvironmentError(f"governance environment line {line_number} is not an assignment")
        key, raw_value = line.split("=", 1)
        key = key.strip()
        if KEY_PATTERN.fullmatch(key) is None:
            raise GovernanceEnvironmentError(f"governance environment line {line_number} has an invalid key")
        if key in seen:
            raise GovernanceEnvironmentError(f"governance environment key is duplicated: {key}")
        seen.add(key)
        value = parse_env_value(raw_value.strip(), line_number=line_number)
        if key in allowed_keys:
            environment[key] = value
    return environment


def parse_env_value(raw_value: str, *, line_number: int) -> str:
    if not raw_value:
        return ""
    lexer = shlex.shlex(raw_value, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        parts = list(lexer)
    except ValueError as exc:
        raise GovernanceEnvironmentError(f"governance environment line {line_number} has invalid quoting") from exc
    if len(parts) != 1:
        raise GovernanceEnvironmentError(f"governance environment line {line_number} must contain one quoted value")
    return parts[0]


def load_runtime_recall_environment(
    config_directory: str | Path, root: str | Path, *,
    base_environment: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Load the RPC/nightly recall profiles in their original order.

    Routing and RPC credentials remain outside this allowlist. Missing optional
    profiles have the same semantics as systemd EnvironmentFile=-; unsafe or
    unreadable present profiles fail the gate instead of selecting SQLite.
    """
    config, data = Path(config_directory), Path(root)
    if not config.is_absolute() or not data.is_absolute():
        raise GovernanceEnvironmentError("runtime recall profile roots must be absolute")
    environment = dict(os.environ if base_environment is None else base_environment)
    for path in (config / "postgres.env", config / "embedding.env", config / "reranker.env",
                 data / "state/vector-serving.env", data / "state/caller-recall.env", config / "recall.env"):
        environment = load_allowlisted_environment(
            path, base_environment=environment, optional=True, allowed_keys=RUNTIME_RECALL_KEYS,
        )
    return environment


def apply_runtime_recall_environment(
    *,
    config_directory: str | Path | None,
    root: str | Path | None,
    environ: MutableMapping[str, str] | None = None,
) -> tuple[str, ...]:
    """Merge official recall profiles into ``environ`` (default: ``os.environ``).

    Returns the allowlisted keys whose values changed. An empty or unset
    config/data root is a no-op so tests and non-production CLIs are unchanged.
    """
    config_raw = str(config_directory or "").strip()
    root_raw = str(root or "").strip()
    if not config_raw or not root_raw:
        return ()
    target: MutableMapping[str, str] = os.environ if environ is None else environ
    loaded = load_runtime_recall_environment(
        config_raw, root_raw, base_environment=target,
    )
    changed: list[str] = []
    for key in sorted(RUNTIME_RECALL_KEYS):
        if key not in loaded:
            continue
        if target.get(key) != loaded[key]:
            changed.append(key)
        target[key] = loaded[key]
    return tuple(changed)


__all__ = [
    "GovernanceEnvironmentError",
    "KEY_PATTERN",
    "MAX_ENV_BYTES",
    "RUNTIME_RECALL_KEYS",
    "apply_runtime_recall_environment",
    "load_allowlisted_environment",
    "load_runtime_recall_environment",
    "parse_env_value",
]
