from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from eimemory.governance.evolution import code_automation_policy as policy_api
from eimemory.governance.evolution import code_automation_policy_owner as owner
from eimemory.governance.evolution.code_automation_policy_issue import issue_code_automation_policy
from eimemory.governance.evolution.code_evolution_test_plans import protected_test_plan

STANDING_GRANT_ROUTES = (
    ("deployment.runtime_commit_drift", "eimemory.runtime_identity_drift.v1", "deployment.runtime-identity-drift.v1"),
    ("release.closure_internal_failure", "eimemory.release_closure_failure.v1", "release.closure-self-repair.v1"),
    ("release.closure_report_failure", "eimemory.release_closure_failure.v1", "release.closure-report-repair.v1"),
    ("code.system_repair_policy_stale", "eimemory.system_code_repair_failure.v1", "code.incident-routing-repair.v1"),
    ("memory.recall_quality_wiring", "eimemory.recall_quality_wiring.v1", "memory.recall-quality-wiring.v1"),
    ("capability.evolution_wiring", "eimemory.capability_evolution_wiring.v1", "capability.evolution-wiring.v1"),
    ("l5.control_plane_wiring", "eimemory.l5_control_plane_wiring.v1", "l5.control-plane-wiring.v1"),
)


def _init_clean_git_copy(tmp_path: Path, extra_files: tuple[str, ...] = ()) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "deploy").mkdir()
    (repo / "deploy" / "install_immutable_release.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    for rel in extra_files:
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# stub\n", encoding="utf-8")
    subprocess.run(["git", "init", "-b", "master"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "remote", "add", "origin", "https://example.com/repo.git"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    return repo


@pytest.mark.parametrize("incident_class,detector_id,test_plan_id", STANDING_GRANT_ROUTES)
def test_all_standing_grant_routes_pass_strict_policy_loader(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    incident_class: str,
    detector_id: str,
    test_plan_id: str,
) -> None:
    plan = protected_test_plan(test_plan_id)
    repo = _init_clean_git_copy(tmp_path, extra_files=plan.allowed_files)
    monkeypatch.setenv("EIMEMORY_TRUSTED_REPOSITORY_ROOT", str(repo))
    issued = issue_code_automation_policy(
        repo_root=repo,
        incident_class=incident_class,
        detector_id=detector_id,
        test_plan_id=test_plan_id,
        effects_mode="full",
        incident_digest="a" * 64,
    )
    assert issued["ok"] is True, issued
    policy_path = tmp_path / f"{incident_class}.json"
    policy_path.write_text(json.dumps(issued["policy"], indent=2) + "\n", encoding="utf-8")
    os.chmod(policy_path, 0o600)
    loaded = policy_api.load_code_automation_policy(path=policy_path)
    assert loaded["ok"] is True, loaded
    assert loaded["policy_digest"] == policy_api._policy_digest(issued["policy"])


def test_prevalidate_issued_policy_rejects_invalid_policy_without_touching_destination(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = tmp_path / "owner-state"
    state.mkdir(mode=0o700)
    repo = _init_clean_git_copy(tmp_path)
    monkeypatch.setenv("EIMEMORY_TRUSTED_REPOSITORY_ROOT", str(repo))
    bad_policy = {"schema_version": "code_automation_policy.v2", "policy_id": "bad"}
    raw = json.dumps(bad_policy, indent=2) + "\n"
    intent = {
        "policy_bytes": raw,
        "policy_digest": policy_api._policy_digest(bad_policy),
    }
    with pytest.raises(ValueError, match="issued_policy_validation_failed:"):
        owner._prevalidate_issued_policy(state, intent)
    assert list(state.iterdir()) == []


def test_find_orphaned_owner_intent_matches_exact_bytes_and_rejects_manual_policy(tmp_path: Path) -> None:
    state = tmp_path / "owner-state"
    state.mkdir(mode=0o700)
    dest = tmp_path / "code-automation-policy.v2.json"
    policy = {"schema_version": "code_automation_policy.v2", "policy_id": "native-incident-abc"}
    raw = json.dumps(policy, indent=2) + "\n"
    digest = policy_api._policy_digest(policy)
    dest.write_text(raw, encoding="utf-8")
    os.chmod(dest, 0o600)

    # Without a matching intent file, destination is treated as manual (None).
    assert owner._find_orphaned_owner_intent(state, dest, digest) is None

    # With an exact matching intent file (no published.json), it is recovered.
    intent_key = "3" * 64
    intent = {
        "schema": "code_automation_policy_intent.v1",
        "intent_key": intent_key,
        "policy_digest": digest,
        "policy_bytes": raw,
    }
    intent_path = state / f"{intent_key}.json"
    intent_path.write_text(json.dumps(intent, indent=2) + "\n", encoding="utf-8")
    os.chmod(intent_path, 0o600)
    recovered = owner._find_orphaned_owner_intent(state, dest, digest)
    assert recovered is not None
    assert recovered["intent_key"] == intent_key

    # If destination bytes were manually altered, recovery refuses.
    dest.write_text(raw + " ", encoding="utf-8")
    assert owner._find_orphaned_owner_intent(state, dest, digest) is None
