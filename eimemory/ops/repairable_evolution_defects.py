"""System detectors for official, codeable diagnostic defects.

These routes do not fire on official evidence waits. Missing natural recall
samples, an empty hypothesis queue, smoke-only quality, or an L5 assessment
that is still awaiting receipts are not defects and must not be invented.
The detectors read the current-release official nightly diagnostics; they
never fabricate labels, incidents, or terminal receipts.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
import json
import re
from typing import Any

from eimemory.contracts.code_incident_provenance import native_detection_provenance
from eimemory.models.records import RecordEnvelope, ScopeRef


REPORT_SCHEMA = "repairable_evolution_defects.v1"
CURRENT_SCHEMA = "repairable_evolution_current.v1"
CURRENT_SOURCE = "eimemory.repairable_evolution_defects.observation"
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")

RECALL_CLASS = "memory.recall_quality_wiring"
RECALL_SOURCE = "eimemory.recall_quality_wiring"
RECALL_DETECTOR_ID = RECALL_SOURCE + ".v1"

CAPABILITY_CLASS = "capability.evolution_wiring"
CAPABILITY_SOURCE = "eimemory.capability_evolution_wiring"
CAPABILITY_DETECTOR_ID = CAPABILITY_SOURCE + ".v1"

L5_CLASS = "l5.control_plane_wiring"
L5_SOURCE = "eimemory.l5_control_plane_wiring"
L5_DETECTOR_ID = L5_SOURCE + ".v1"

CLASS_SPECS = {
    L5_CLASS: {
        "source": L5_SOURCE,
        "detector_id": L5_DETECTOR_ID,
        "steps": ("native_l5_assessment", "l5_loop"),
        "title": "Official L5 diagnostics reported a repairable control-plane defect",
        "summary": (
            "The current-release official nightly diagnostics recorded a failed "
            "L5 control-plane or loop step that is not an evidence wait. Repair "
            "the attested wiring or reader defect without inventing receipts, "
            "lowering thresholds, or treating an awaiting-evidence assessment "
            "as a completed loop."
        ),
    },
    RECALL_CLASS: {
        "source": RECALL_SOURCE,
        "detector_id": RECALL_DETECTOR_ID,
        "steps": ("production_recall", "recall_quality_gate", "quality_gap_intake"),
        "title": "Official recall-quality diagnostics reported a repairable defect",
        "summary": (
            "The current-release official nightly diagnostics recorded a failed "
            "recall-quality or production-recall step that is not an evidence "
            "wait. Repair the attested evaluator, contract, or retrieval defect. "
            "Do not invent natural samples, treat smoke as judged quality, or "
            "lower the quality-gate thresholds."
        ),
    },
    CAPABILITY_CLASS: {
        "source": CAPABILITY_SOURCE,
        "detector_id": CAPABILITY_DETECTOR_ID,
        "steps": ("dynamic_capability_evolution", "capability_hypothesis_producer"),
        "title": "Official capability-evolution diagnostics reported a repairable defect",
        "summary": (
            "The current-release official nightly diagnostics recorded a failed "
            "capability-evolution or hypothesis-producer step that is not an "
            "evidence wait. Repair the attested producer, knowledge-link, or "
            "evolution-wiring defect. Do not invent hypotheses or knowledge links."
        ),
    },
}

PRIORITY = (L5_CLASS, RECALL_CLASS, CAPABILITY_CLASS)
ACCEPTANCE_REQUIREMENTS = (
    "do_not_lower_quality_or_l5_thresholds",
    "do_not_invent_natural_samples_hypotheses_or_receipts",
    "smoke_or_incomplete_evidence_is_not_a_defect",
    "official_tests_and_deploy_acceptance_required",
    "max_transactions_remain_one",
)


def _digest(value: Mapping[str, Any]) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return sha256(raw).hexdigest()


def _exact_scope(scope: ScopeRef | Mapping[str, Any]) -> ScopeRef:
    if isinstance(scope, ScopeRef):
        return scope
    exact = ScopeRef.from_dict(dict(scope))
    if asdict(exact) != dict(scope):
        raise ValueError("repairable_evolution_exact_scope_required")
    return exact


def _instant(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() != timezone.utc.utcoffset(parsed):
        raise ValueError("repairable_evolution_observation_time_invalid")
    return parsed


def compact_official_diagnostics(diagnostics: Mapping[str, Any] | None) -> dict[str, Any]:
    """Keep only official actionability fields; never invent a report."""
    if not isinstance(diagnostics, Mapping):
        return {}
    if diagnostics.get("schema") != "nightly_execution_diagnostics.v1":
        return {}
    def _codes(key: str) -> list[str]:
        raw = diagnostics.get(key)
        if not isinstance(raw, list):
            return []
        return [str(item) for item in raw if isinstance(item, str) and item]
    compact = {
        "schema": "nightly_execution_diagnostics.v1",
        "execution_ok": diagnostics.get("execution_ok") if type(diagnostics.get("execution_ok")) is bool else None,
        "failed_steps": _codes("failed_steps"),
        "evidence_waits": _codes("evidence_waits"),
        "natural_evidence_waits": _codes("natural_evidence_waits"),
        "l5_evidence_waits": _codes("l5_evidence_waits"),
        "first_failed_step": str(diagnostics.get("first_failed_step") or ""),
        "recall_quality_acceptance_basis": str(diagnostics.get("recall_quality_acceptance_basis") or ""),
        "natural_recall_quality_accepted": diagnostics.get("natural_recall_quality_accepted")
            if type(diagnostics.get("natural_recall_quality_accepted")) is bool else None,
    }
    for key in ("dynamic_capability_evolution", "native_l5_assessment",
                "recall_quality_evidence", "natural_recall_quality_evidence"):
        value = diagnostics.get(key)
        if isinstance(value, dict):
            compact[key] = value
    return compact


def repairable_failed_steps(diagnostics: Mapping[str, Any] | None) -> tuple[str, ...]:
    """Official failed target steps that are not evidence waits."""
    compact = compact_official_diagnostics(diagnostics)
    if not compact:
        return ()
    waits = set(compact["evidence_waits"]) | set(compact["natural_evidence_waits"]) | set(compact["l5_evidence_waits"])
    wanted = {step for spec in CLASS_SPECS.values() for step in spec["steps"]}
    return tuple(step for step in compact["failed_steps"] if step in wanted and step not in waits)


def selected_repairable_class(diagnostics: Mapping[str, Any] | None) -> tuple[str, tuple[str, ...]]:
    failed = set(repairable_failed_steps(diagnostics))
    for kind in PRIORITY:
        steps = tuple(step for step in CLASS_SPECS[kind]["steps"] if step in failed)
        if steps:
            return kind, steps
    return "", ()


def detect_repairable_evolution_defects(
    official_diagnostics: Mapping[str, Any] | None,
    *,
    release_commit: str,
    detected_at: str,
) -> dict[str, Any]:
    """Classify official diagnostics; emit at most one bounded incident."""
    commit = str(release_commit or "").strip().lower()
    if _COMMIT_RE.fullmatch(commit) is None:
        raise ValueError("expected_commit must be a full Git SHA")
    _instant(detected_at)
    compact = compact_official_diagnostics(official_diagnostics)
    kind, steps = selected_repairable_class(compact)
    source_facts = native_detection_provenance(
        CLASS_SPECS[kind]["detector_id"] if kind else RECALL_DETECTOR_ID
    )
    observation = {
        "schema": REPORT_SCHEMA,
        "detected_at": detected_at,
        "release_commit": commit,
        "official_diagnostics": compact,
        "selected_class": kind,
        "selected_steps": list(steps),
        "source_facts_digest": source_facts["digest"],
    }
    incident = None
    if kind:
        spec = CLASS_SPECS[kind]
        identity = {key: value for key, value in observation.items() if key != "detected_at"}
        identity["detector"] = spec["detector_id"]
        digest = _digest(identity)
        incident = {
            "incident_id": f"incident-{kind.replace('.', '-')}-{digest[:24]}",
            "incident_digest": digest,
            "incident_class": kind,
            "title": spec["title"],
            "summary": spec["summary"],
            "diagnostic_codes": [f"{kind}:{step}" for step in steps],
            "acceptance_requirements": list(ACCEPTANCE_REQUIREMENTS),
        }
        source_facts = native_detection_provenance(spec["detector_id"])
        observation["source_facts_digest"] = source_facts["digest"]
        # Keep the digest bound to the post-detector facts.
        identity["source_facts_digest"] = source_facts["digest"]
        digest = _digest({key: value for key, value in {**observation, "detector": spec["detector_id"]}.items()
                          if key != "detected_at"})
        incident["incident_id"] = f"incident-{kind.replace('.', '-')}-{digest[:24]}"
        incident["incident_digest"] = digest
    return {
        **observation,
        "ok": incident is None,
        "status": "failure_detected" if incident else (
            "non_actionable" if compact else "unavailable"
        ),
        "reason": "" if incident or compact else "official_diagnostics_unavailable",
        "origin": "system_detector",
        "detector": (CLASS_SPECS[kind]["detector_id"] if kind else RECALL_DETECTOR_ID),
        **source_facts["facts"],
        "source_facts": source_facts,
        "observation_valid": True,
        "incident": incident,
    }


def validate_repairable_evolution_report(report: Any) -> bool:
    """Recompute the native observation; labels alone are insufficient."""
    if not isinstance(report, Mapping):
        return False
    try:
        _instant(str(report["detected_at"]))
        expected = detect_repairable_evolution_defects(
            report.get("official_diagnostics"),
            release_commit=str(report.get("release_commit") or ""),
            detected_at=str(report["detected_at"]),
        )
        return all(report.get(key) == value for key, value in expected.items())
    except (KeyError, TypeError, ValueError):
        return False


def load_current_release_nightly_diagnostics(runtime: Any, *, scope: ScopeRef) -> dict[str, Any]:
    """Read the official current-release nightly diagnostics; never invent one."""
    from eimemory.governance.evidence_contract import current_release_identity
    from eimemory.governance.learning.supervisor import build_supervisor_contract

    release = current_release_identity(runtime, scope)
    if release is None or not getattr(release, "complete", False):
        return {}
    try:
        contract = build_supervisor_contract(runtime, scope=scope, commands=("nightly",))
    except (AttributeError, TypeError, ValueError, RuntimeError, OSError):
        return {}
    nightly = ((contract or {}).get("runs") or {}).get("nightly") or {}
    commit = str(nightly.get("release_commit") or "").strip().lower()
    if commit != str(release.commit).strip().lower():
        return {}
    return compact_official_diagnostics(nightly.get("nightly_diagnostics"))


def current_observation_record_id(scope: ScopeRef | Mapping[str, Any], expected_commit: str) -> str:
    commit = str(expected_commit or "").strip().lower()
    if _COMMIT_RE.fullmatch(commit) is None:
        raise ValueError("expected_commit must be a full Git SHA")
    return "repairable-evolution-current-" + _digest({
        "schema": CURRENT_SCHEMA, "scope": asdict(_exact_scope(scope)), "expected_commit": commit,
    })


def current_repairable_evolution_incident(
    store: Any, *, scope: ScopeRef | Mapping[str, Any], expected_commit: str,
    incident_class: str,
) -> str | None:
    """Return the current digest, healthy ``''``, or unknown ``None``."""
    scope_ref = _exact_scope(scope)
    commit = str(expected_commit or "").strip().lower()
    try:
        current_id = current_observation_record_id(scope_ref, commit)
        record = store.get_by_id(current_id, scope=scope_ref, exact_scope=True)
    except (AttributeError, TypeError, ValueError, RuntimeError, OSError):
        return None
    if record is None:
        return ""
    report = (record.content or {}).get("report")
    if (getattr(record, "source", None) != CURRENT_SOURCE
            or getattr(record, "kind", None) != "reflection"
            or not validate_repairable_evolution_report(report)
            or report.get("release_commit") != commit):
        return None
    incident = report.get("incident")
    if not isinstance(incident, Mapping):
        return ""
    if incident.get("incident_class") != incident_class:
        return ""
    digest = str(incident.get("incident_digest") or "")
    return digest or None


def inspect_repairable_evolution_defects(
    runtime: Any,
    *,
    scope: ScopeRef | Mapping[str, Any],
    detected_at: str,
    official_diagnostics: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Read official diagnostics and persist at most one idempotent incident."""
    from eimemory.governance.evidence_contract import current_release_identity
    from eimemory.governance.evolution.managed_code_incident_proof import bind_native_activation

    scope_ref = _exact_scope(scope)
    release = current_release_identity(runtime, scope_ref)
    if release is None:
        return {"ok": False, "status": "unavailable", "reason": "current_release_identity_unavailable"}
    diagnostics = official_diagnostics
    if diagnostics is None:
        diagnostics = load_current_release_nightly_diagnostics(runtime, scope=scope_ref)
    report = detect_repairable_evolution_defects(
        diagnostics, release_commit=release.commit, detected_at=detected_at,
    )
    current_id = current_observation_record_id(scope_ref, report["release_commit"])

    def persist(sqlite: Any) -> tuple[dict[str, Any], list[RecordEnvelope], list[Any]]:
        previous = sqlite.get_by_id(current_id, scope=scope_ref, exact_scope=True)
        if previous is not None:
            physical = sqlite.list_records_by_sources_exact_scope(
                scope=scope_ref, sources=[CURRENT_SOURCE], kinds=["reflection"],
                record_ids=[current_id], limit=2)
            previous_report = (previous.content or {}).get("report")
            if (len(physical) != 1 or physical[0].to_dict() != previous.to_dict()
                    or not validate_repairable_evolution_report(previous_report)):
                raise ValueError("repairable_evolution_current_observation_conflict")
            previous_time = _instant(previous_report["detected_at"])
            observed_time = _instant(report["detected_at"])
            previous_identity = {k: v for k, v in previous_report.items() if k != "detected_at"}
            observed_identity = {k: v for k, v in report.items() if k != "detected_at"}
            if observed_time < previous_time:
                if previous_identity == observed_identity:
                    incident = previous_report.get("incident")
                    return ({**previous_report,
                             "incident_record_id": incident["incident_id"] if incident else "",
                             "current_observation_record_id": current_id}, [], [])
                return ({"ok": False, "status": "unavailable",
                         "reason": "repairable_evolution_observation_superseded"}, [], [])
            if observed_time == previous_time:
                if previous_identity != observed_identity:
                    raise ValueError("repairable_evolution_same_time_observation_conflict")
                incident = previous_report.get("incident")
                return ({**previous_report,
                         "incident_record_id": incident["incident_id"] if incident else "",
                         "current_observation_record_id": current_id}, [], [])
        changed: list[RecordEnvelope] = []
        incident = report.get("incident")
        if isinstance(incident, Mapping):
            spec = CLASS_SPECS[incident["incident_class"]]
            existing = sqlite.get_by_id(incident["incident_id"], scope=scope_ref, exact_scope=True)
            if existing is not None:
                physical = sqlite.list_records_by_sources_exact_scope(
                    scope=scope_ref, sources=[spec["source"]], kinds=["incident"],
                    record_ids=[incident["incident_id"]], limit=2)
                existing_report = existing.content.get("detector_report")
                if (len(physical) != 1 or physical[0].to_dict() != existing.to_dict()
                        or existing.scope != scope_ref or existing.kind != "incident"
                        or existing.source != spec["source"]
                        or not validate_repairable_evolution_report(existing_report)
                        or any(existing.content.get(key) != value for key, value in incident.items())
                        or existing.meta.get("incident_digest") != incident["incident_digest"]):
                    raise ValueError("repairable_evolution_incident_identity_conflict")
            else:
                record = RecordEnvelope.create(
                    kind="incident",
                    title=str(incident["title"]),
                    summary=str(incident["summary"]),
                    detail="Official current-release diagnostics reported a repairable, codeable defect.",
                    content={**dict(incident), "detector_report": report},
                    tags=["code-evolution", "repairable-evolution", "system-detected"],
                    source=spec["source"],
                    scope=scope_ref,
                    status="active",
                    provenance={
                        "origin": "system_detector",
                        "detector": spec["detector_id"],
                        **report["source_facts"]["facts"],
                    },
                    meta={
                        "idempotency_key": f"repairable-evolution:v1:{incident['incident_digest']}",
                        "incident_class": incident["incident_class"],
                        "incident_digest": incident["incident_digest"],
                        "observation_valid": True,
                    },
                )
                record.record_id = str(incident["incident_id"])
                bind_native_activation(record)
                sqlite.upsert(record, commit=False)
                changed.append(record)
        observation = RecordEnvelope.create(
            kind="reflection", title="Current official repairable-evolution observation",
            scope=scope_ref, source=CURRENT_SOURCE, status="active",
            content={"schema": CURRENT_SCHEMA, "report": report, "report_digest": _digest(report)},
            provenance={"origin": "system_detector",
                        "detector": report["detector"]},
            meta={"observation_valid": True},
        )
        observation.record_id = current_id
        if previous is not None:
            observation.time.created_at = previous.time.created_at
        sqlite.upsert(observation, commit=False)
        changed.append(observation)
        return ({**report, "incident_record_id": incident["incident_id"] if incident else "",
                 "current_observation_record_id": current_id}, changed, [])

    result = runtime.store.mutate_records_atomically(persist)
    if result.get("incident_record_id"):
        from eimemory.governance.evolution.managed_code_incident_proof import observe_managed_incident
        original = runtime.store.get_by_id(result["incident_record_id"], scope=scope_ref)
        result["managed_incident_proof"] = observe_managed_incident(runtime, scope=scope_ref, record=original)
    return result
