from __future__ import annotations

import pytest

from eimemory.contracts.code_incident_provenance import (
    CONTROLLED_DRILL_DETECTOR,
    CONTROLLED_DRILL_ORIGIN,
    controlled_drill_provenance,
    is_controlled_drill,
    provenance_snapshot,
    qualification_provenance,
    qualifying_origin,
)
from eimemory.governance.evolution.code_evolution_test_plans import (
    CONTROLLED_VERIFICATION_TEST_PLAN_ID,
    protected_test_plan,
)
from eimemory.governance.evolution.code_evolution_transaction import (
    CodeEvolutionTransactionError,
    _bounded_verification_health_edge_allowed,
    qualification_report,
)
from eimemory.governance.l5.l5_reader import _controlled_drill_bounded_verification


def test_controlled_drill_provenance_asserts_verified_negatives() -> None:
    snapshot = controlled_drill_provenance()
    facts = snapshot["facts"]
    assert facts["origin"] == CONTROLLED_DRILL_ORIGIN
    assert facts["detector"] == CONTROLLED_DRILL_DETECTOR
    assert facts["known_before_detection"] is False
    assert facts["prior_user_reported"] is False
    assert facts["manual_bootstrap"] is False
    qualified = qualification_provenance(facts)
    assert qualified["known_before_detection"] is False
    assert is_controlled_drill(facts) is True
    assert qualifying_origin(facts) is True


def test_provenance_snapshot_rejects_unknown_origin() -> None:
    with pytest.raises(ValueError, match="incident_provenance_facts_invalid"):
        provenance_snapshot({"origin": "synthetic_pass", "detector": CONTROLLED_DRILL_DETECTOR,
                             "known_before_detection": False, "prior_user_reported": False,
                             "manual_bootstrap": False})


def test_qualification_report_accepts_controlled_drill() -> None:
    report = qualification_report(
        {
            "origin": CONTROLLED_DRILL_ORIGIN,
            "detector": CONTROLLED_DRILL_DETECTOR,
            "known_before_detection": False,
            "prior_user_reported": False,
            "manual_bootstrap": False,
            "qualifying_terminal_outcome": "succeeded_sedimented",
            "observation_valid": True,
        },
        current_lineage={"ok": True, "compatible": True},
    )
    assert report["checks"]["system_origin"] is True
    assert report["qualification_basis"] == "controlled_drill"
    assert report["qualifies_for_product_completion"] is True


def test_submit_proposal_accepts_controlled_drill_origin(tmp_path) -> None:
    from eimemory.api.runtime import Runtime
    from eimemory.governance.evolution.code_evolution_transaction import CodeEvolutionTransactionManager

    runtime = Runtime.create(root=tmp_path)
    with pytest.raises(CodeEvolutionTransactionError) as exc:
        CodeEvolutionTransactionManager(runtime).submit_proposal(
            {
                "schema_version": "code_implementation_proposal.v2",
                "proposal_only": True,
                "transaction_id": "tx-1",
                "origin": CONTROLLED_DRILL_ORIGIN,
                "known_before_detection": False,
                "prior_user_reported": False,
                "manual_bootstrap": False,
            },
            scope={"tenant_id": "t", "agent_id": "a", "workspace_id": "w", "user_id": "u"},
        )
    assert "origin invalid" not in str(exc.value)


def test_bounded_health_edge_requires_verified_drill() -> None:
    organic = {
        "origin": "system_detector",
        "detector": "eimemory.l5_control_plane_wiring.v1",
        "base_commit": "a" * 40,
        "candidate_commit": "a" * 40,
        "deployed_commit": "a" * 40,
        "payload": {
            "bounded_verification": True,
            "current_release_bound": True,
            "qualification_basis": "controlled_drill",
        },
    }
    assert _bounded_verification_health_edge_allowed(organic, None) is False
    drill = {
        "origin": CONTROLLED_DRILL_ORIGIN,
        "detector": CONTROLLED_DRILL_DETECTOR,
        "base_commit": "a" * 40,
        "candidate_commit": "a" * 40,
        "deployed_commit": "a" * 40,
        "payload": {
            "bounded_verification": True,
            "current_release_bound": True,
            "qualification_basis": "controlled_drill",
        },
    }
    assert _bounded_verification_health_edge_allowed(drill, None) is True


def test_bounded_verification_evidence_helper_requires_receipt_tags() -> None:
    row = {
        "origin": CONTROLLED_DRILL_ORIGIN,
        "detector": CONTROLLED_DRILL_DETECTOR,
        "base_commit": "a" * 40,
        "candidate_commit": "a" * 40,
        "deployed_commit": "a" * 40,
    }
    assert _controlled_drill_bounded_verification(row, {"payload": {}, "base_commit": "a" * 40, "candidate_commit": "a" * 40}) is False
    receipt = {
        "base_commit": "a" * 40,
        "candidate_commit": "a" * 40,
        "payload": {
            "qualification_basis": "controlled_drill",
            "bounded_verification": True,
            "current_release_bound": True,
        },
    }
    assert _controlled_drill_bounded_verification(row, receipt) is True


def test_controlled_verification_plan_is_bounded_and_registered() -> None:
    plan = protected_test_plan(CONTROLLED_VERIFICATION_TEST_PLAN_ID)
    assert plan is not None
    assert plan.full_suite_required is True
    full_suite = dict(plan.phases)["full_suite"]
    assert "tests" not in full_suite
    assert "tests/test_controlled_verification_evolution.py" in full_suite
    assert all(path.startswith("tests/") and path.endswith(".py") for path in full_suite)


def test_dry_run_fails_closed_without_standing_grant(tmp_path) -> None:
    from eimemory.api.runtime import Runtime
    from eimemory.governance.evolution.controlled_verification_evolution import (
        run_controlled_verification_evolution,
    )

    runtime = Runtime.create(root=tmp_path)
    report = run_controlled_verification_evolution(
        runtime,
        scope={"tenant_id": "default", "agent_id": "a", "workspace_id": "w", "user_id": "u"},
        profile_key="l5.default",
        repo_root=tmp_path,
        apply=False,
    )
    assert report["ok"] is False
    assert report["qualification_basis"] == "controlled_drill"
    assert report["reason"] in {
        "standing_grant_not_configured",
        "standing_grant_unverified:ValueError",
        "repository_root_unavailable:ValueError",
        "git_identity_unavailable:CalledProcessError",
        "git_identity_unavailable:FileNotFoundError",
    }


def test_official_current_release_digest_fails_closed_without_receipt(tmp_path) -> None:
    from eimemory.api.runtime import Runtime
    from eimemory.governance.evolution.controlled_verification_evolution import (
        official_current_release_deployment_digest,
    )

    runtime = Runtime.create(root=tmp_path)
    report = official_current_release_deployment_digest(
        runtime,
        {"tenant_id": "default", "agent_id": "a", "workspace_id": "w", "user_id": "u"},
        expected_commit="a" * 40,
    )
    assert report["ok"] is False
    assert report["digest"] == ""
    assert report["reason"]


def test_current_release_bound_drill_helper_requires_tags() -> None:
    from eimemory.governance.evolution.controlled_verification_evolution import (
        is_current_release_bound_drill,
    )

    assert is_current_release_bound_drill({
        "origin": CONTROLLED_DRILL_ORIGIN,
        "detector": CONTROLLED_DRILL_DETECTOR,
        "bounded_verification": True,
        "current_release_bound": True,
    }) is True
    assert is_current_release_bound_drill({
        "origin": "system_detector",
        "detector": CONTROLLED_DRILL_DETECTOR,
        "bounded_verification": True,
        "current_release_bound": True,
    }) is False
    assert is_current_release_bound_drill({
        "origin": CONTROLLED_DRILL_ORIGIN,
        "detector": CONTROLLED_DRILL_DETECTOR,
        "payload": {"bounded_verification": True, "current_release_bound": True},
    }) is True



def test_controlled_verification_plan_files_are_not_deny_self() -> None:
    from eimemory.governance.evolution.code_evolution_path_policy import (
        DEFAULT_DENIED_PATH_GLOBS,
        path_allowed_for_evolution,
    )
    from eimemory.governance.evolution.code_evolution_test_plans import (
        CONTROLLED_VERIFICATION_TEST_PLAN,
    )

    plan = CONTROLLED_VERIFICATION_TEST_PLAN
    assert plan.allowed_files == ("eimemory/governance/l5/l5_reader.py",)
    for path in plan.allowed_files:
        ok, reason = path_allowed_for_evolution(
            path,
            allowed_path_globs=plan.allowed_path_globs,
            denied_path_globs=DEFAULT_DENIED_PATH_GLOBS,
            exact_allow_files=(),
        )
        assert ok is True, f"{path} blocked: {reason}"
        assert plan.allows_path(path) is True



def test_resumable_verified_drill_requires_verified_unconsumed_state(tmp_path) -> None:
    from eimemory.governance.evolution.controlled_verification_evolution import (
        _resumable_verified_drill,
    )

    class _Store:
        def list_verification_receipts(self, transaction_id):
            return []

    class _Manager:
        store = _Store()

    existing = {
        "transaction_id": "tx-resume",
        "terminal": 0,
        "current_state": "FULL_SUITE_VERIFIED",
        "origin": CONTROLLED_DRILL_ORIGIN,
        "detector": CONTROLLED_DRILL_DETECTOR,
        "policy_digest": "a" * 64,
        "authorization_digest": "",
        "terminal_receipt_digest": "",
        "payload": {"current_release_bound": True, "bounded_verification": True},
    }
    assert _resumable_verified_drill(existing, manager=_Manager(), policy_path=tmp_path / "missing.json") is None
    existing["authorization_digest"] = "b" * 64
    assert _resumable_verified_drill(existing, manager=_Manager(), policy_path=tmp_path / "missing.json") is None
