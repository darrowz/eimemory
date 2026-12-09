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

    # Live controlled-drill terminal receipts historically nested the same tags
    # under payload.payload; the reader must still recognize that shape.
    nested_receipt = {
        "base_commit": "a" * 40,
        "candidate_commit": "a" * 40,
        "payload": {
            "outcome": "succeeded_sedimented",
            "payload": {
                "qualification_basis": "controlled_drill",
                "bounded_verification": True,
                "current_release_bound": True,
                "observation_valid": True,
                "deployment_receipt_digest": "c" * 64,
                "candidate_pushed_and_deployed": False,
            },
        },
    }
    assert _controlled_drill_bounded_verification(row, nested_receipt) is True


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


def test_complete_observing_controlled_drill_sediments_without_candidate_push(tmp_path, monkeypatch):
    from contextlib import closing
    from types import SimpleNamespace

    from eimemory.contracts.code_incident_provenance import (
        CONTROLLED_DRILL_DETECTOR,
        CONTROLLED_DRILL_ORIGIN,
    )
    from eimemory.governance.evolution.controlled_verification_evolution import (
        complete_observing_controlled_drill,
    )
    from eimemory.governance.evolution.code_evolution_transaction import CodeEvolutionTransactionManager
    from eimemory.storage.runtime_store import RuntimeStore

    commit = "5" * 40
    receipt = "6" * 64
    with closing(RuntimeStore(tmp_path / "runtime")) as store:
        manager = CodeEvolutionTransactionManager(store, owner_id="observe-complete-test")
        manager.create_detected(
            {
                "transaction_id": "observing-controlled-drill",
                "idempotency_key": "idem-observing-controlled-drill",
                "scope": {
                    "tenant_id": "tenant",
                    "agent_id": "agent",
                    "workspace_id": "workspace",
                    "user_id": "user",
                },
                "incident": {
                    "incident_id": f"controlled-verification:{commit}",
                    "incident_class": "l5.control_plane_wiring",
                },
                "repository": {
                    "root": "/repo",
                    "remote": "origin",
                    "ref": "master",
                    "base_commit": commit,
                },
                "origin": CONTROLLED_DRILL_ORIGIN,
                "detector": CONTROLLED_DRILL_DETECTOR,
                "known_before_detection": False,
                "prior_user_reported": False,
                "manual_bootstrap": False,
                "payload": {
                    "bounded_verification": True,
                    "current_release_bound": True,
                    "qualification_basis": "controlled_drill",
                    "scope": {
                        "tenant_id": "tenant",
                        "agent_id": "agent",
                        "workspace_id": "workspace",
                        "user_id": "user",
                    },
                },
            }
        )
        for state in (
            "DIAGNOSED",
            "PROVIDER_RESOLVED",
            "PATCH_PROPOSED",
            "PATCH_VALIDATED",
            "CANDIDATE_MATERIALIZED",
            "FOCUSED_VERIFIED",
            "REGRESSION_VERIFIED",
            "FULL_SUITE_VERIFIED",
            "POLICY_AUTHORIZED",
            "COMMIT_INTENT",
            "COMMITTED",
            "PUSH_INTENT",
            "PUSHED",
            "DEPLOY_INTENT",
            "DEPLOYED_VERIFIED",
            "HEALTHY",
            "OBSERVING",
        ):
            manager.transition("observing-controlled-drill", state)
        manager.update_metadata(
            "observing-controlled-drill",
            updates={
                "authorization_digest": "a" * 64,
                "policy_digest": "b" * 64,
                "candidate_commit": commit,
                "deployed_commit": commit,
            },
        )
        monkeypatch.setattr(
            "eimemory.governance.evolution.controlled_verification_evolution.official_current_release_deployment_digest",
            lambda *args, **kwargs: {"ok": True, "digest": receipt, "receipt_id": "rec_test"},
        )
        monkeypatch.setattr(
            "eimemory.governance.evolution.code_evolution_effects.sample_code_evolution_observation",
            lambda *args, **kwargs: {
                "ok": True,
                "health_ok": True,
                "deployment_receipt_digest": receipt,
                "commit": commit,
                "sample_key": "phase-0",
            },
        )
        result = complete_observing_controlled_drill(
            store,
            transaction_id="observing-controlled-drill",
            owner_id="observe-complete-test",
        )
        assert result["ok"] is True
        assert result["status"] == "succeeded_sedimented"
        row = manager.store.get_transaction("observing-controlled-drill")
        assert int(row.get("terminal") or 0) == 1
        assert row["current_state"] == "SUCCEEDED_SEDIMENTED"
        terminal = manager.store.get_terminal_receipt("observing-controlled-drill")
        assert terminal["outcome"] == "succeeded_sedimented"
        payload = terminal.get("payload") if isinstance(terminal.get("payload"), dict) else {}
        nested = payload.get("payload") if isinstance(payload.get("payload"), dict) else payload
        assert nested.get("candidate_pushed_and_deployed") is False
        assert nested.get("current_release_bound") is True
        # New receipts also expose qualification facts at the receipt top-level.
        assert payload.get("observation_valid") is True
        assert payload.get("deployment_receipt_digest") == receipt
        assert payload.get("candidate_pushed_and_deployed") is False


def test_terminal_receipt_qualification_facts_reads_nested_controlled_drill_payload() -> None:
    from eimemory.governance.l5.l5_reader import (
        _qualifying_ledger_evidence_error,
        _terminal_receipt_qualification_facts,
    )

    nested = {
        "qualification_basis": "controlled_drill",
        "bounded_verification": True,
        "current_release_bound": True,
        "observation_valid": True,
        "deployment_receipt_digest": "d" * 64,
        "candidate_pushed_and_deployed": False,
    }
    receipt = {
        "transaction_id": "tx-nested",
        "outcome": "succeeded_sedimented",
        "observation_digest": "e" * 64,
        "payload": {
            "outcome": "succeeded_sedimented",
            "observation_digest": "e" * 64,
            "payload": nested,
        },
    }
    facts = _terminal_receipt_qualification_facts(receipt)
    assert facts["observation_valid"] is True
    assert facts["deployment_receipt_digest"] == "d" * 64
    assert facts["qualification_basis"] == "controlled_drill"
    # Flat organic shape still wins when nested tags are absent.
    flat = {"payload": {"observation_valid": True, "deployment_receipt_digest": "f" * 64}}
    assert _terminal_receipt_qualification_facts(flat)["deployment_receipt_digest"] == "f" * 64
