"""Trusted production capability catalog for the Hongtu embodied runtime.

The bootstrap is installed as package metadata so normal Runtime owners load a
sealed, code-backed evaluation catalog.  Executors emit aggregate evidence
only: recalled payloads, secrets, and executable inputs never cross the catalog
boundary.
"""

from __future__ import annotations

import os
import time

from collections.abc import Mapping
from typing import Any

from eimemory.evaluation.capability_catalog import CatalogCase

EXECUTOR_ID = "hongtu.eval.memory-recall"
EXECUTOR_REVISION = "v1"
HERMES_CASE_ID = "hongtu_memory_recall_hermes_v3"
OPENCLAW_CASE_ID = "hongtu_memory_recall_openclaw_v1"
CASE_ID = HERMES_CASE_ID
CAPABILITY_ID = "memory.recall"
HERMES_BINDING_ID = "binding.hermes.memory-recall:v1"
OPENCLAW_BINDING_ID = "binding.openclaw.memory-recall:v1"
_SCOPE_KEYS = ("tenant_id", "agent_id", "workspace_id", "user_id")


def _deployment_scope() -> dict[str, str]:
    """The deployment's canonical primary scope (env/settings, never hard-coded)."""
    from eimemory.identity import default_operator_user_id, hongtu_scope

    tenant = os.environ.get("EIMEMORY_TENANT_ID", "default").strip() or "default"
    scope = hongtu_scope({"tenant_id": tenant, "user_id": default_operator_user_id()})
    return {key: str(scope[key]) for key in _SCOPE_KEYS}


def _configured_probe_scope(base: dict[str, str]) -> dict[str, str] | None:
    """EIMEMORY_MEMORY_RECALL_PROBE_SCOPE (JSON) or settings ``memory_recall_probe_scope``."""
    import json

    raw: Any = os.environ.get("EIMEMORY_MEMORY_RECALL_PROBE_SCOPE", "").strip()
    if raw:
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    else:
        try:
            from eimemory.identity import _installation_settings

            raw = _installation_settings().get("memory_recall_probe_scope")
        except Exception:  # noqa: BLE001 - settings are optional
            raw = None
    if not isinstance(raw, Mapping):
        return None
    merged = {key: str(raw.get(key) or base[key]).strip() for key in _SCOPE_KEYS}
    return merged if all(merged.values()) else None


def _discovered_probe_scope(base: dict[str, str]) -> dict[str, str] | None:
    """The agent's activated per-agent dataset scope (its real traffic scope)."""
    import json
    from pathlib import Path

    root = os.environ.get("EIMEMORY_ROOT", "").strip()
    if not root:
        try:
            from eimemory.identity import _settings_text

            root = _settings_text("root")
        except Exception:  # noqa: BLE001
            root = ""
    if not root:
        return None
    base_dir = Path(root) / "evaluation" / "agents" / base["agent_id"]
    try:
        pointer = json.loads((base_dir / "production_recall.current.json").read_text(encoding="utf-8"))
        dataset = json.loads((base_dir / str(pointer.get("relative_path") or "")).read_text(encoding="utf-8"))
    except (OSError, ValueError, AttributeError):
        return None
    scope = dataset.get("scope") if isinstance(dataset, dict) else None
    if not isinstance(scope, Mapping):
        return None
    from eimemory.identity import canonical_agent_id

    found = {key: str(scope.get(key) or "").strip() for key in _SCOPE_KEYS}
    if not all(found.values()) or canonical_agent_id(found["agent_id"]) != base["agent_id"]:
        return None
    found["agent_id"] = base["agent_id"]
    return found


def _runtime_scope() -> dict[str, str]:
    """Probe scope: configured, else the agent's per-agent traffic scope, else deployment scope."""
    base = _deployment_scope()
    return _configured_probe_scope(base) or _discovered_probe_scope(base) or base


RUNTIME_SCOPE = _runtime_scope()


def _probe_query(env_name: str, default: str) -> str:
    """Operator-configurable probe query: env, then settings key, then trusted default."""
    value = os.environ.get(env_name, "").strip()
    if not value:
        try:
            from eimemory.identity import _settings_text

            value = str(_settings_text(env_name.removeprefix("EIMEMORY_").lower()) or "").strip()
        except Exception:  # noqa: BLE001 - settings are optional
            value = ""
    return value[:256] if value else default


def _scope_dict(value: object) -> dict[str, str]:
    raw: Mapping[str, Any]
    if isinstance(value, Mapping):
        raw = value
    else:
        to_dict = getattr(value, "to_dict", None)
        serialized = to_dict() if callable(to_dict) else None
        if isinstance(serialized, Mapping):
            raw = serialized
        else:
            raw = {
                "tenant_id": getattr(value, "tenant_id", "default"),
                "agent_id": getattr(value, "agent_id", ""),
                "workspace_id": getattr(value, "workspace_id", ""),
                "user_id": getattr(value, "user_id", ""),
            }
    return {
        "tenant_id": str(raw.get("tenant_id") or "default"),
        "agent_id": str(raw.get("agent_id") or ""),
        "workspace_id": str(raw.get("workspace_id") or ""),
        "user_id": str(raw.get("user_id") or ""),
    }


def evaluate_memory_recall(
    input_data: dict[str, Any],
    fixture: dict[str, Any],
    runtime: Any,
) -> dict[str, Any]:
    """Exercise the real recall engine and emit bounded structural evidence."""

    query = str(input_data.get("query") or "").strip()
    expected_scope = _scope_dict(fixture.get("scope"))
    catalog_case_id = str(fixture.get("catalog_case_id") or "").strip()
    raw_limit = input_data.get("limit", 8)
    if not query:
        raise ValueError("query is required")
    if expected_scope != RUNTIME_SCOPE:
        raise ValueError("catalog fixture scope is not the Hongtu production scope")
    if catalog_case_id not in {HERMES_CASE_ID, OPENCLAW_CASE_ID}:
        raise ValueError("catalog fixture case identity is invalid")
    if isinstance(raw_limit, bool) or not isinstance(raw_limit, int):
        raise ValueError("limit must be an integer")
    limit = max(1, min(8, raw_limit))

    memory = getattr(runtime, "memory", None)
    recall = getattr(memory, "recall", None)
    if not callable(recall):
        raise RuntimeError("runtime memory recall is unavailable")

    # Retry once only when the recall engine reports a transient
    # retrieval_status == "unavailable" (e.g. SQLite lock contention /
    # read-deadline exhaustion under concurrent nightly maintenance). Genuine
    # empty results ("no_evidence") are never retried, and persistent
    # unavailability still fails with result_count=0.
    bundle = None
    for attempt in range(2):
        bundle = recall(
            query=query,
            scope=dict(expected_scope),
            task_context={
                "task_type": "catalog.memory_recall_probe",
                "recall_profile": "precision",
                "catalog_case_id": catalog_case_id,
            },
            limit=limit,
        )
        explanation = getattr(bundle, "explanation", None)
        status = explanation.get("retrieval_status") if isinstance(explanation, Mapping) else None
        if status != "unavailable" or attempt == 1:
            break
        time.sleep(0.5)
    lanes = (
        tuple(getattr(bundle, "items", ()) or ()),
        tuple(getattr(bundle, "rules", ()) or ()),
        tuple(getattr(bundle, "reflections", ()) or ()),
    )
    records = tuple(record for lane in lanes for record in lane)
    confidence = float(getattr(bundle, "confidence", 0.0) or 0.0)
    lane_counts = tuple(len(lane) for lane in lanes)
    scope_isolated = all(_scope_dict(getattr(record, "scope", None)) == expected_scope for record in records)

    return {
        "execution_ok": True,
        "result_count": len(records),
        "max_lane_count": max(lane_counts, default=0),
        "scope_isolated": scope_isolated,
        "confidence_bounded": 0.0 <= confidence <= 1.0,
        "payload_redacted": True,
    }


def _recall_case(
    *,
    case_id: str,
    binding_id: str,
    query: str,
    revision: str,
    executor_contract_digest: str,
) -> CatalogCase:
    return CatalogCase(
        case_id=case_id,
        capability_id=CAPABILITY_ID,
        executor_id=EXECUTOR_ID,
        executor_revision=EXECUTOR_REVISION,
        executor_contract_digest=executor_contract_digest,
        input_data={"query": query, "limit": 8},
        fixture={"scope": dict(RUNTIME_SCOPE), "catalog_case_id": case_id},
        expected_invariants=[
            {"field": "execution_ok", "op": "eq", "value": True},
            {"field": "result_count", "op": "min", "value": 1},
            {"field": "result_count", "op": "max", "value": 24},
            {"field": "max_lane_count", "op": "max", "value": 8},
            {"field": "scope_isolated", "op": "eq", "value": True},
            {"field": "confidence_bounded", "op": "eq", "value": True},
            {"field": "payload_redacted", "op": "eq", "value": True},
        ],
        binding_selector={"binding_ids": [binding_id]},
        resource_budget={
            "timeout_seconds": 30,
            "max_memory_mb": 256,
            "max_artifact_bytes": 262_144,
        },
        revision=revision,
    )


def install(bootstrap: Any) -> None:
    """Register the trusted production catalog through the sealed bootstrap."""

    registration = bootstrap.register_executor(
        executor_id=EXECUTOR_ID,
        revision=EXECUTOR_REVISION,
        handler=evaluate_memory_recall,
        contract_descriptor={
            "operation": "memory.recall",
            "evidence": "aggregate-only",
            "scope": "hongtu/embodied/darrow",
            "side_effect_class": "none",
        },
    )
    bootstrap.register_case(
        _recall_case(
            case_id=HERMES_CASE_ID,
            binding_id=HERMES_BINDING_ID,
            query=_probe_query("EIMEMORY_MEMORY_RECALL_PROBE_QUERY", "eimemory Hermes 商务助理"),
            revision="v3",
            executor_contract_digest=registration.contract_digest,
        )
    )
    # The code implementation case is registered through this same sealed
    # application catalog.  It is proposal-only and remains unavailable to
    # normal runtime execution until the production Hermes provider is live.
    from eimemory.evaluation.hongtu_code_implementation import install_code_implementation_catalog

    install_code_implementation_catalog(bootstrap)
    bootstrap.register_case(
        _recall_case(
            case_id=OPENCLAW_CASE_ID,
            binding_id=OPENCLAW_BINDING_ID,
            query=_probe_query("EIMEMORY_MEMORY_RECALL_OPENCLAW_PROBE_QUERY", "eimemory OpenClaw 自主学习"),
            revision="v1",
            executor_contract_digest=registration.contract_digest,
        )
    )


__all__ = [
    "CAPABILITY_ID",
    "CASE_ID",
    "HERMES_BINDING_ID",
    "HERMES_CASE_ID",
    "OPENCLAW_BINDING_ID",
    "OPENCLAW_CASE_ID",
    "EXECUTOR_ID",
    "EXECUTOR_REVISION",
    "RUNTIME_SCOPE",
    "evaluate_memory_recall",
    "install",
]
