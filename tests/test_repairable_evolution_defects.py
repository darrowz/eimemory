"""Official repairable-evolution triggers stay evidence-bound and fail closed."""

from __future__ import annotations

from copy import deepcopy

from eimemory.ops.repairable_evolution_defects import (
    CAPABILITY_CLASS,
    L5_CLASS,
    RECALL_CLASS,
    compact_official_diagnostics,
    detect_repairable_evolution_defects,
    repairable_failed_steps,
    validate_repairable_evolution_report,
)
from eimemory.governance.evolution.code_automation_policy_incidents import _ROUTES
from eimemory.governance.evolution.code_automation_policy_grant import SUPPORTED_CLASSES
from eimemory.governance.evolution.code_evolution_test_plans import (
    CAPABILITY_EVOLUTION_WIRING_TEST_PLAN_ID,
    L5_CONTROL_PLANE_WIRING_TEST_PLAN_ID,
    RECALL_QUALITY_WIRING_TEST_PLAN_ID,
    allowed_files_for_incident,
    path_allowed_for_incident,
    protected_test_plan_digest,
)


COMMIT = "a" * 40
DETECTED_AT = "2026-12-02T08:00:00+00:00"

WAIT_DIAGNOSTICS = {
    "schema": "nightly_execution_diagnostics.v1",
    "execution_ok": True,
    "failed_steps": [],
    "first_failed_step": "",
    "evidence_waits": [
        "production_recall",
        "l5_loop",
        "dynamic_capability_evolution",
        "recall_quality_gate",
    ],
    "l5_evidence_waits": ["native_l5_assessment"],
    "natural_evidence_waits": ["production_recall", "recall_quality_gate"],
    "recall_quality_acceptance_basis": "not_accepted",
    "natural_recall_quality_accepted": False,
    "natural_recall_quality_evidence": {
        "schema": "recall_quality_evidence.v1",
        "evaluation_contract": "known_item_smoke.v1",
        "execution_ok": True,
        "formal_business_evidence": False,
        "status": "insufficient",
        "sample_count": 10,
    },
    "dynamic_capability_evolution": {
        "candidate_hypothesis_counts": [0],
        "reason_counts": {"hypothesis_missing_or_ambiguous": 1},
        "result_count": 1,
    },
    "native_l5_assessment": {
        "archive_verified": True,
        "control_plane_ok": False,
        "execution_ok": True,
        "product_l5_complete": False,
        "status": "incomplete",
    },
}


def _failed(*steps: str, base: dict | None = None) -> dict:
    report = deepcopy(base or WAIT_DIAGNOSTICS)
    waits = {"evidence_waits", "natural_evidence_waits", "l5_evidence_waits"}
    for key in waits:
        report[key] = [item for item in report.get(key, []) if item not in steps]
    report["failed_steps"] = list(steps)
    report["first_failed_step"] = steps[0] if steps else ""
    report["execution_ok"] = False
    return report


def test_official_evidence_waits_do_not_create_incidents():
    assert repairable_failed_steps(WAIT_DIAGNOSTICS) == ()
    report = detect_repairable_evolution_defects(
        WAIT_DIAGNOSTICS, release_commit=COMMIT, detected_at=DETECTED_AT,
    )
    assert report["ok"] is True
    assert report["status"] == "non_actionable"
    assert report["incident"] is None
    assert report["selected_class"] == ""
    assert validate_repairable_evolution_report(report)


def test_missing_or_foreign_diagnostics_are_unavailable_not_incidents():
    for payload in (None, {}, {"schema": "not-official.v1", "failed_steps": ["production_recall"]}):
        report = detect_repairable_evolution_defects(
            payload, release_commit=COMMIT, detected_at=DETECTED_AT,
        )
        assert report["ok"] is True
        assert report["status"] == "unavailable"
        assert report["incident"] is None
        assert report["reason"] == "official_diagnostics_unavailable"
        assert validate_repairable_evolution_report(report)


def test_failed_recall_quality_step_is_repairable_and_recomputable():
    diagnostics = _failed("production_recall", "recall_quality_gate")
    diagnostics["natural_recall_quality_evidence"] = {
        "schema": "recall_quality_evidence.v1",
        "evaluation_contract": "judged_relevance.v1",
        "execution_ok": True,
        "formal_business_evidence": True,
        "status": "failed",
        "sample_count": 12,
    }
    report = detect_repairable_evolution_defects(
        diagnostics, release_commit=COMMIT, detected_at=DETECTED_AT,
    )
    assert report["ok"] is False
    assert report["status"] == "failure_detected"
    incident = report["incident"]
    assert incident["incident_class"] == RECALL_CLASS
    assert incident["diagnostic_codes"] == [
        "memory.recall_quality_wiring:production_recall",
        "memory.recall_quality_wiring:recall_quality_gate",
    ]
    assert "do_not_invent_natural_samples_hypotheses_or_receipts" in incident["acceptance_requirements"]
    assert validate_repairable_evolution_report(report)
    tampered = deepcopy(report)
    tampered["official_diagnostics"]["failed_steps"] = []
    assert validate_repairable_evolution_report(tampered) is False


def test_failed_capability_and_l5_steps_select_priority_and_do_not_use_waits():
    l5 = detect_repairable_evolution_defects(
        _failed("native_l5_assessment", "dynamic_capability_evolution"),
        release_commit=COMMIT, detected_at=DETECTED_AT,
    )
    assert l5["incident"]["incident_class"] == L5_CLASS
    assert l5["selected_steps"] == ["native_l5_assessment"]
    capability = detect_repairable_evolution_defects(
        _failed("dynamic_capability_evolution", "capability_hypothesis_producer"),
        release_commit=COMMIT, detected_at=DETECTED_AT,
    )
    assert capability["incident"]["incident_class"] == CAPABILITY_CLASS
    assert set(capability["selected_steps"]) == {
        "dynamic_capability_evolution", "capability_hypothesis_producer",
    }
    # A failed step that remains listed as an official wait must not be selected.
    conflicted = _failed("production_recall")
    conflicted["evidence_waits"].append("production_recall")
    conflicted["natural_evidence_waits"].append("production_recall")
    report = detect_repairable_evolution_defects(
        conflicted, release_commit=COMMIT, detected_at=DETECTED_AT,
    )
    assert report["incident"] is None
    assert report["status"] == "non_actionable"


def test_routes_grants_and_test_plans_are_aligned():
    assert set(SUPPORTED_CLASSES) <= set(_ROUTES)
    for kind, plan_id in (
        (RECALL_CLASS, RECALL_QUALITY_WIRING_TEST_PLAN_ID),
        (CAPABILITY_CLASS, CAPABILITY_EVOLUTION_WIRING_TEST_PLAN_ID),
        (L5_CLASS, L5_CONTROL_PLANE_WIRING_TEST_PLAN_ID),
    ):
        source, registered = _ROUTES[kind]
        assert registered == plan_id
        assert source + ".v1"
        assert protected_test_plan_digest(plan_id)
        assert allowed_files_for_incident(kind, test_plan_id=plan_id)
        assert path_allowed_for_incident(kind, allowed_files_for_incident(kind)[0], test_plan_id=plan_id)
        assert not path_allowed_for_incident(kind, "tests/test_repairable_evolution_defects.py", test_plan_id=plan_id)


def test_compact_official_diagnostics_drops_unknown_schemas():
    assert compact_official_diagnostics({"schema": "other.v1", "failed_steps": ["l5_loop"]}) == {}
    compact = compact_official_diagnostics(WAIT_DIAGNOSTICS)
    assert compact["schema"] == "nightly_execution_diagnostics.v1"
    assert "production_recall" in compact["natural_evidence_waits"]
