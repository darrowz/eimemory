from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone

import pytest
import json

from eimemory.adapters.hermes.code_implementation import BINDING_ID, REVISION_ID
from eimemory.api.runtime import Runtime
from eimemory.governance import code_evolution_effects as effects_module
from eimemory.governance.code_evolution_effects import (
    CandidateMaterialization,
    CodeEvolutionEffectOwner,
    DeploymentResult,
    ProductionEffectAdapter,
    VerificationResult,
    _l5_observation_semantics,
    _porcelain_changed_paths,
    _verification_environment,
    validated_file_updates,
)
from eimemory.governance.code_evolution_test_plans import protected_test_plan_digest
from eimemory.governance.code_evolution_transaction import CodeEvolutionTransactionManager
from eimemory.storage.code_evolution_store import digest_json

# Collected through this existing CI-registered module.
from tests.code_deployment_job_cases import *  # noqa: F403


TX_ID = "tx-protected-effects"
SCOPE = {"tenant_id": "tenant", "agent_id": "agent", "workspace_id": "workspace", "user_id": "user"}


@pytest.mark.parametrize("changed_field", ["", "implementation_digest", "catalog_snapshot_digest"])
def test_live_provider_authority_accepts_refresh_but_not_contract_change(monkeypatch, changed_field):
    transaction = {
        **SCOPE, "advertisement_id": "original", "advertisement_digest": "a" * 64,
        "implementation_digest": "b" * 64, "catalog_case_id": "case", "catalog_snapshot_digest": "c" * 64,
    }
    live = {
        "ok": True, "advertisement_fresh": True, "advertisement_digest": "d" * 64,
        "implementation_digest": "b" * 64, "catalog_case_id": "case", "catalog_snapshot_digest": "c" * 64,
    }
    if changed_field:
        live[changed_field] = "f" * 64
    seen = []
    monkeypatch.setattr(
        "eimemory.governance.l5_reader._historical_advertisement_evidence_error",
        lambda _capabilities, **kwargs: seen.append(kwargs["transaction_row"]["advertisement_digest"]) or "",
    )
    error = effects_module._live_provider_authority_error(
        SimpleNamespace(capabilities=object()), transaction, live,
    )
    assert bool(error) is bool(changed_field)
    if not changed_field:
        assert seen == ["a" * 64]


def test_live_provider_authority_rejects_unproven_original_ad(monkeypatch):
    transaction = {**SCOPE, "implementation_digest": "a" * 64, "catalog_case_id": "case", "catalog_snapshot_digest": "b" * 64}
    live = {**transaction, "ok": True, "advertisement_fresh": True, "advertisement_digest": "c" * 64}
    monkeypatch.setattr(
        "eimemory.governance.l5_reader._historical_advertisement_evidence_error",
        lambda *_args, **_kwargs: "terminal_advertisement_identity_mismatch",
    )
    assert effects_module._live_provider_authority_error(
        SimpleNamespace(capabilities=object()), transaction, live,
    ) == "terminal_advertisement_identity_mismatch"


def test_observation_clock_starts_after_health_and_keeps_installer_receipt_deadline(tmp_path):
    runtime = Runtime.create(root=tmp_path / "runtime")
    manager = _ready_manager(runtime)
    try:
        for state in ("CANDIDATE_MATERIALIZED", "FOCUSED_VERIFIED", "REGRESSION_VERIFIED", "FULL_SUITE_VERIFIED", "POLICY_AUTHORIZED", "COMMIT_INTENT", "COMMITTED", "PUSH_INTENT", "PUSHED", "DEPLOY_INTENT", "DEPLOYED_VERIFIED", "HEALTHY"):
            manager.transition(TX_ID, state)
        old_start = datetime.now(timezone.utc) - timedelta(hours=2)
        receipt_deadline = (old_start + timedelta(hours=8)).isoformat(timespec="seconds")
        tx = manager.update_metadata(TX_ID, updates={
            "observation_started_at": old_start.isoformat(timespec="seconds"),
            "observation_deadline": receipt_deadline,
        })
        owner = CodeEvolutionEffectOwner(runtime, owner_id="effect-test", adapter=_RecordingAdapter(tmp_path / "candidate"), policy_loader=_policy, policy_consumer=lambda **_kwargs: {})
        tx = owner._start_observing(TX_ID, tx, _policy())
        start = datetime.fromisoformat(tx["observation_started_at"])
        end = datetime.fromisoformat(tx["payload"]["observation_effective_deadline"])
        assert tx["current_state"] == "OBSERVING"
        assert start > old_start + timedelta(hours=1)
        assert end - start >= timedelta(hours=8)
        assert tx["observation_deadline"] == receipt_deadline
    finally:
        runtime.close()


def test_porcelain_changed_paths_preserves_first_line_status_column() -> None:
    output = (
        b" M deploy/runtime_identity_policy.py\n"
        b" M tests/test_runtime_identity_policy.py\n"
    )

    assert _porcelain_changed_paths(output) == {
        "deploy/runtime_identity_policy.py",
        "tests/test_runtime_identity_policy.py",
    }


def test_verification_environment_redirects_explicit_pycompile_outputs() -> None:
    environment = _verification_environment()

    assert environment["PYTHONPYCACHEPREFIX"] == "/tmp/pycache"
    assert environment["TMPDIR"] == "/tmp/temp"
    assert environment["TMP"] == environment["TEMP"] == "/tmp/temp"
    assert environment["XDG_CACHE_HOME"] == "/tmp/cache"


def test_verifier_only_exposes_trusted_python_installation(tmp_path, monkeypatch):
    home = tmp_path / "private-home"
    prefix = home / "uv" / "python-version"
    binary = prefix / "bin" / "python"
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"interpreter")
    (home / "credentials").write_text("must remain hidden")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(effects_module, "_trusted_python", lambda: binary)

    def probe(argv, **kwargs):
        assert argv[:4] == [str(binary), "-I", "-S", "-B"]
        assert kwargs["env"] == _verification_environment()
        assert kwargs["check"] is True and kwargs["timeout"] == 10
        return SimpleNamespace(stdout=json.dumps({"base_prefix": str(prefix), "base_executable": str(binary)}).encode())

    monkeypatch.setattr(effects_module.subprocess, "run", probe)
    assert effects_module._verification_runtime_mounts([str(binary), "-m", "pytest"]) == [(prefix, prefix)]
    with pytest.raises(ValueError, match="identity_mismatch"):
        effects_module._verification_runtime_mounts([str(home / "untrusted-python")])


def test_verifier_rejects_reexposing_home_as_python_prefix(tmp_path, monkeypatch):
    home = tmp_path / "private-home"
    binary = home / "bin" / "python"
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"interpreter")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(effects_module, "_trusted_python", lambda: binary)
    monkeypatch.setattr(effects_module.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        stdout=json.dumps({"base_prefix": str(home), "base_executable": str(binary)}).encode()))
    with pytest.raises(ValueError, match="prefix_not_isolated"):
        effects_module._verification_runtime_mounts([str(binary)])


@pytest.mark.skipif(__import__("os").name == "nt", reason="POSIX venv symlink layout")
def test_verifier_preserves_uv_alias_without_mounting_surrounding_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    prefix = home / "uv" / "cpython-3.11.16"
    binary = prefix / "bin" / "python3.11"
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"interpreter")
    alias = prefix.parent / "cpython-3.11"
    alias.symlink_to(prefix, target_is_directory=True)
    executable = tmp_path / "repo" / ".venv" / "bin" / "python"
    executable.parent.mkdir(parents=True)
    executable.symlink_to(alias / "bin" / binary.name)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(effects_module, "_trusted_python", lambda: executable)
    monkeypatch.setattr(effects_module.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        stdout=json.dumps({"base_prefix": str(prefix), "base_executable": str(binary)}).encode()))
    assert set(effects_module._verification_runtime_mounts([str(executable)])) == {(prefix, prefix), (prefix, alias)}


@pytest.mark.parametrize("fails", [False, True])
def test_verification_owns_disk_scratch_and_cleans_only_it(tmp_path, monkeypatch, fails):
    import tempfile
    real_temporary_directory = tempfile.TemporaryDirectory
    scratch_paths = []
    sentinel = tmp_path / "keep"
    sentinel.write_text("retain")
    def allocate(*, prefix, dir):
        assert dir == "/var/tmp"
        owner = real_temporary_directory(prefix=prefix, dir=tmp_path)
        scratch_paths.append(Path(owner.name))
        return owner
    monkeypatch.setattr(effects_module.tempfile, "TemporaryDirectory", allocate)
    original_is_file = Path.is_file
    monkeypatch.setattr(Path, "is_file", lambda path: True if str(path) in {"/usr/bin/bwrap", "\\usr\\bin\\bwrap"} else original_is_file(path))
    monkeypatch.setenv("TMPDIR", str(tmp_path / "untrusted"))
    def run(argv, **kwargs):
        scratch = scratch_paths[-1]
        assert scratch.is_dir()
        assert all((scratch / name).is_dir() for name in ("home", "temp", "cache", "pycache"))
        assert ["--bind", str(scratch), "/tmp"] == argv[argv.index("--bind"):argv.index("--bind") + 3]
        assert kwargs["env"]["TMPDIR"] == "/tmp/temp"
        assert "--unshare-net" in argv
        assert "--unshare-pid" in argv
        assert any(argv[index:index + 2] == ["--tmpfs", "/run"] for index in range(len(argv) - 1))
        if fails:
            raise RuntimeError("verification interrupted")
        return 0, b"verification log retained"
    monkeypatch.setattr(effects_module, "_run_bounded_process", run)
    adapter = ProductionEffectAdapter()
    candidate = CandidateMaterialization(tmp_path / "candidate", "a" * 64, ())
    if fails:
        with pytest.raises(RuntimeError, match="interrupted"):
            adapter.verify(candidate, phase="full_suite", argv=["python", "-m", "pytest"], heartbeat=lambda: None)
    else:
        result = adapter.verify(candidate, phase="full_suite", argv=["python", "-m", "pytest"], heartbeat=lambda: None)
        assert result.output == b"verification log retained"
    assert scratch_paths and all(not path.exists() for path in scratch_paths)
    assert sentinel.read_text() == "retain"


def test_materialization_binds_base_tree_to_all_policy_protected_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_commit = "a" * 40
    protected = (
        "eimemory/governance/release_closure.py",
        "eimemory/ops/release_closure_failure.py",
    )
    observed: dict[str, object] = {}

    def fake_git(_root, *args):
        if args[:2] == ("remote", "get-url"):
            return "https://example.invalid/eimemory.git"
        if args[0] == "rev-parse":
            return base_commit
        raise AssertionError(args)

    def fake_digest(_root, commit, paths, *, git_blob_reader):
        observed.update(commit=commit, paths=tuple(paths), reader=git_blob_reader)
        return "0" * 64

    monkeypatch.setattr(effects_module, "_git", fake_git)
    monkeypatch.setattr(effects_module, "remote_url_digest", lambda _url: "b" * 64)
    monkeypatch.setattr(effects_module, "protected_paths_digest_at_commit", fake_digest)
    transaction = {
        "transaction_id": "tx-policy-tree-scope",
        "repository_root": "/dev-project/eimemory",
        "repository_remote": "origin",
        "repository_ref": "master",
        "base_commit": base_commit,
        "base_tree_digest": "1" * 64,
    }
    policy = {
        "repository": {"remote_url_digest": "b" * 64},
        "patch": {"allowed_files": list(protected)},
    }
    updates = [
        {
            "path": protected[1],
            "prior_sha256": "c" * 64,
            "content": "changed\n",
        }
    ]

    with pytest.raises(ValueError, match="base_tree_digest_mismatch"):
        ProductionEffectAdapter().materialize(transaction, policy, updates)

    assert observed["commit"] == base_commit
    assert observed["paths"] == protected


def test_push_leases_actual_ancestor_remote_head(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    remote_sha = "1" * 40
    base_commit = "2" * 40
    candidate_commit = "3" * 40
    calls: list[tuple[str, ...]] = []
    remote_reads = iter((remote_sha, candidate_commit))

    def fake_git(_root, *args):
        if args[:2] == ("remote", "get-url"):
            return "https://example.invalid/eimemory.git"
        if args[:2] == ("ls-remote", "--heads"):
            return f"{next(remote_reads)}\trefs/heads/master"
        raise AssertionError(args)

    def fake_run_git(_root, *args):
        calls.append(tuple(args))
        return None

    monkeypatch.setattr(effects_module, "_git", fake_git)
    monkeypatch.setattr(effects_module, "_run_git", fake_run_git)
    monkeypatch.setattr(effects_module, "remote_url_digest", lambda _url: "a" * 64)

    result = ProductionEffectAdapter().push(
        transaction={},
        policy={"repository": {"remote_url_digest": "a" * 64}},
        candidate_commit=candidate_commit,
        base_commit=base_commit,
        remote="origin",
        branch="master",
    )

    assert calls == [
        ("merge-base", "--is-ancestor", remote_sha, base_commit),
        (
            "push",
            f"--force-with-lease=refs/heads/master:{remote_sha}",
            "origin",
            f"{candidate_commit}:refs/heads/master",
        ),
    ]
    assert result == {"remote_sha": candidate_commit}


def _proposal(*, updates: list[dict] | None = None) -> dict:
    return {
        "schema_version": "code_implementation_proposal.v2",
        "transaction_id": TX_ID,
        "proposal_only": True,
        "qualifying": True,
        "test_only_provider": False,
        "origin": "system_detector",
        "detector": "detector.l5",
        "known_before_detection": False,
        "prior_user_reported": False,
        "manual_bootstrap": False,
        "profile_key": "l5.default:v1",
        "incident": {
            "incident_id": "incident-protected-effects",
            "incident_class": "l5.product_completion_semantic_misreport",
            "incident_digest": "a" * 64,
        },
        "repository": {
            "repository_root": "/dev-project/eimemory",
            "repository_remote": "origin",
            "repository_ref": "master",
            "remote_url_digest": "b" * 64,
            "base_commit": "c" * 40,
            "base_tree_digest": "d" * 64,
        },
        "provider": {
            "capability_id": "code.implementation",
            "revision_id": REVISION_ID,
            "binding_id": BINDING_ID,
            "provider_kind": "hermes",
            "provider_instance_id": "hermes.eimemory.code-implementation.production",
            "operation": "propose_patch_v2",
            "implementation_digest": "e" * 64,
        },
        "file_updates": updates
        if updates is not None
        else [
            {
                "path": "eimemory/governance/l5/l5_reader.py",
                "prior_sha256": "f" * 64,
                "content": "bounded candidate\n",
            }
        ],
        "proposal_digest": "1" * 64,
        "patch_digest": "1" * 64,
        "advertisement": {"advertisement_id": "advertisement-v2", "advertisement_digest": "2" * 64},
        "catalog": {"catalog_case_id": "hongtu_code_implementation_v2", "catalog_snapshot_digest": "3" * 64},
        "test_plan": {
            "id": "l5.product-completion-reporting.v1",
            "digest": protected_test_plan_digest("l5.product-completion-reporting.v1"),
        },
    }


def _policy() -> dict:
    return {
        "ok": True,
        "policy_digest": "6" * 64,
        "policy_path": "/policy.json",
        "repository": {
            "root": "/dev-project/eimemory",
            "remote": "origin",
            "branch": "master",
            "base_commit": "c" * 40,
            "base_tree_digest": "d" * 64,
        },
        "patch": {
            "allowed_files": ["eimemory/governance/l5/l5_reader.py"],
            "max_files": 1,
            "max_file_bytes": 49_152,
            "max_total_bytes": 49_152,
            "max_changed_lines": 80,
            "max_diff_bytes": 262_144,
        },
        "verification": {
            "test_plan_id": "l5.product-completion-reporting.v1",
            "test_plan_digest": protected_test_plan_digest("l5.product-completion-reporting.v1"),
            "full_suite_required": True,
        },
        "effects": {"commit": True, "push": True, "deployment": True, "rollback": True, "sedimentation": True},
        "deployment": {
            "installer_digest": "7" * 64,
            "current_link": "/opt/eimemory/current",
            "health_url": "http://127.0.0.1:8091/health",
            "observation_seconds": 28_800,
        },
    }


def _ready_manager(runtime: Runtime) -> CodeEvolutionTransactionManager:
    proposal = _proposal()
    manager = CodeEvolutionTransactionManager(runtime, owner_id="effect-test")
    manager.create_detected(
        {
            "transaction_id": TX_ID,
            "idempotency_key": f"code-evolution:{TX_ID}",
            "scope": SCOPE,
            "incident": proposal["incident"],
            "origin": proposal["origin"],
            "detector": proposal["detector"],
            "known_before_detection": False,
            "prior_user_reported": False,
            "manual_bootstrap": False,
            "repository": proposal["repository"],
            "provider": proposal["provider"],
            "profile_key": proposal["profile_key"],
            "advertisement_id": proposal["advertisement"]["advertisement_id"],
            "advertisement_digest": proposal["advertisement"]["advertisement_digest"],
            "catalog_case_id": proposal["catalog"]["catalog_case_id"],
            "catalog_snapshot_digest": proposal["catalog"]["catalog_snapshot_digest"],
            "proposal_digest": proposal["proposal_digest"],
            "patch_digest": proposal["patch_digest"],
            "candidate_tree_digest": "",
            "payload": proposal,
        }
    )
    for state in ("DIAGNOSED", "PROVIDER_RESOLVED", "PATCH_PROPOSED", "PATCH_VALIDATED"):
        manager.transition(TX_ID, state)
    execution_material = {
        "transaction_id": TX_ID,
        "proposal_digest": proposal["proposal_digest"],
        "patch_digest": proposal["patch_digest"],
        "production_eligible": True,
        "apply": True,
        "effects_enabled": True,
    }
    manager.update_metadata(
        TX_ID,
        payload_updates={
            "effect_execution_authorized": True,
            "candidate_materialization_intent": True,
            "effect_execution_authorization_digest": digest_json(execution_material),
        },
    )
    return manager


class _RecordingAdapter:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.calls: list[str] = []
        self.fail_phase = ""
        self.fail_deploy = False
        self.landed_on_failed_deploy = False

    def materialize(self, transaction, policy, updates):
        self.calls.append("materialize")
        return CandidateMaterialization(self.root, "8" * 64, tuple(item["path"] for item in updates))

    def verify(self, candidate, *, phase, argv, heartbeat):
        heartbeat()
        self.calls.append(f"verify:{phase}")
        status = 1 if phase == self.fail_phase else 0
        return VerificationResult(status, 1 if status == 0 else 0, 1 if status else 0, 0, f"{phase} output".encode())

    def commit(self, candidate, *, transaction_id, base_commit, allowed_files):
        self.calls.append("commit")
        return "9" * 40

    def push(self, *, transaction, policy, candidate_commit, base_commit, remote, branch):
        self.calls.append("push")
        return {"remote_sha": candidate_commit}

    def deploy(self, runtime, *, transaction, policy, verification_receipt_digests, observation_deadline, heartbeat):
        heartbeat()
        self.calls.append("deploy")
        evidence = {"ok": not self.fail_deploy}
        if self.fail_deploy and self.landed_on_failed_deploy:
            evidence["commit"] = "9" * 40
        return DeploymentResult(not self.fail_deploy, "a" * 64, "9" * 40, "1.11.25", evidence)

    def rollback(self, runtime, *, transaction, policy, heartbeat):
        heartbeat()
        self.calls.append("rollback")
        return {"ok": True, "commit": transaction["base_commit"], "receipt_digest": "b" * 64}

    def cleanup(self, candidate):
        self.calls.append("cleanup")


@pytest.mark.parametrize(
    "updates",
    [
        [{"path": "../escape.py", "prior_sha256": "f" * 64, "content": "x"}],
        [{"path": "/absolute.py", "prior_sha256": "f" * 64, "content": "x"}],
        [{"path": "not-allowed.py", "prior_sha256": "f" * 64, "content": "x"}],
        [
            {"path": "eimemory/governance/l5_reader.py", "prior_sha256": "f" * 64, "content": "x"},
            {"path": "eimemory/governance/l5_reader.py", "prior_sha256": "f" * 64, "content": "y"},
        ],
    ],
)
def test_validated_file_updates_reject_untrusted_or_duplicate_paths(updates) -> None:
    transaction = {"payload": {**_proposal(), "file_updates": updates}}
    with pytest.raises(ValueError):
        validated_file_updates(transaction, _policy())


def test_effect_owner_progresses_exact_success_path_to_observation(tmp_path) -> None:
    runtime = Runtime.create(root=tmp_path / "runtime")
    manager = _ready_manager(runtime)
    adapter = _RecordingAdapter(tmp_path / "candidate")

    def consume(*, path, transaction_id, expected_digest, store):
        material = {"transaction_id": transaction_id, "policy_digest": expected_digest}
        authorization_digest = digest_json(material)
        return {
            "ok": True,
            **manager.store.consume_policy(
                transaction_id=transaction_id,
                policy_digest=expected_digest,
                authorization_receipt_digest=authorization_digest,
                payload={"authorization_material": material, "authorized_policy": _policy()},
            ),
        }

    result = CodeEvolutionEffectOwner(
        runtime,
        owner_id="effect-test",
        adapter=adapter,
        policy_loader=lambda: _policy(),
        policy_consumer=consume,
    ).execute(TX_ID)

    transaction = manager.store.get_transaction(TX_ID)
    assert result["ok"] is True
    assert result["applied"] is True
    assert transaction["current_state"] == "OBSERVING"
    assert transaction["candidate_commit"] == "9" * 40
    assert transaction["deployed_commit"] == "9" * 40
    assert transaction["payload"]["deployment_receipt_digest"] == "a" * 64
    assert transaction["payload"]["candidate_pushed_and_deployed"] is True
    assert len(manager.store.list_verification_receipts(TX_ID)) == 3
    assert adapter.calls == [
        "materialize",
        "verify:focused",
        "verify:regression",
        "verify:full_suite",
        "commit",
        "push",
        "deploy",
        "cleanup",
    ]
    runtime.close()


def test_effect_owner_restores_candidate_after_verification_failure(tmp_path) -> None:
    runtime = Runtime.create(root=tmp_path / "runtime")
    manager = _ready_manager(runtime)
    adapter = _RecordingAdapter(tmp_path / "candidate")
    adapter.fail_phase = "regression"

    result = CodeEvolutionEffectOwner(
        runtime,
        owner_id="effect-test",
        adapter=adapter,
        policy_loader=lambda: _policy(),
        policy_consumer=lambda **_kwargs: pytest.fail("policy must not be consumed"),
    ).execute(TX_ID)

    assert result["ok"] is False
    assert result["blocked_reason"] == "code_evolution_regression_verification_failed"
    assert manager.store.get_transaction(TX_ID)["current_state"] == "ABORTED_CANDIDATE_RESTORED"
    assert adapter.calls[-1] == "cleanup"
    runtime.close()


def test_effect_owner_resumes_after_focused_receipt_without_reexecuting_phase(tmp_path) -> None:
    runtime = Runtime.create(root=tmp_path / "runtime")
    manager = _ready_manager(runtime)
    manager.record_result(
        TX_ID,
        step="candidate_materialization",
        result_state="CANDIDATE_MATERIALIZED",
        updates={"candidate_tree_digest": "8" * 64},
    )
    manager.store.add_verification_receipt(
        TX_ID,
        {
            "verification_kind": "focused",
            "base_commit": "c" * 40,
            "patch_digest": "1" * 64,
            "candidate_tree_digest": "8" * 64,
            "test_plan_id": "l5.product-completion-reporting.v1",
            "test_plan_digest": protected_test_plan_digest("l5.product-completion-reporting.v1"),
            "exit_status": 0,
            "result": "pass",
        },
    )
    manager.transition(TX_ID, "FOCUSED_VERIFIED")
    adapter = _RecordingAdapter(tmp_path / "candidate")

    def consume(*, transaction_id, expected_digest, **_kwargs):
        material = {"transaction_id": transaction_id, "policy_digest": expected_digest}
        authorization_digest = digest_json(material)
        return {
            "ok": True,
            **manager.store.consume_policy(
                transaction_id=transaction_id,
                policy_digest=expected_digest,
                authorization_receipt_digest=authorization_digest,
                payload={"authorization_material": material, "authorized_policy": _policy()},
            ),
        }

    result = CodeEvolutionEffectOwner(
        runtime,
        owner_id="effect-test",
        adapter=adapter,
        policy_loader=lambda: _policy(),
        policy_consumer=consume,
    ).execute(TX_ID)

    assert result["ok"] is True
    assert "verify:focused" not in adapter.calls
    assert adapter.calls[:3] == ["materialize", "verify:regression", "verify:full_suite"]
    runtime.close()


def test_effect_owner_continues_recovered_committed_state_to_observation(tmp_path) -> None:
    runtime = Runtime.create(root=tmp_path / "runtime")
    manager = _ready_manager(runtime)
    manager.record_result(
        TX_ID,
        step="candidate_materialization",
        result_state="CANDIDATE_MATERIALIZED",
        updates={"candidate_tree_digest": "8" * 64},
    )
    for phase, state in (
        ("focused", "FOCUSED_VERIFIED"),
        ("regression", "REGRESSION_VERIFIED"),
        ("full_suite", "FULL_SUITE_VERIFIED"),
    ):
        manager.store.add_verification_receipt(
            TX_ID,
            {
                "verification_kind": phase,
                "base_commit": "c" * 40,
                "patch_digest": "1" * 64,
                "candidate_tree_digest": "8" * 64,
                "test_plan_id": "l5.product-completion-reporting.v1",
                "test_plan_digest": protected_test_plan_digest("l5.product-completion-reporting.v1"),
                "exit_status": 0,
                "result": "pass",
            },
        )
        manager.record_result(TX_ID, step=f"verification:{phase}", result_state=state)
    material = {"transaction_id": TX_ID, "policy_digest": _policy()["policy_digest"]}
    authorization_digest = digest_json(material)
    manager.store.consume_policy(
        transaction_id=TX_ID,
        policy_digest=_policy()["policy_digest"],
        authorization_receipt_digest=authorization_digest,
        payload={"authorization_material": material, "authorized_policy": _policy()},
    )
    manager.record_result(TX_ID, step="policy_authorization", result_state="POLICY_AUTHORIZED")
    manager.begin_intent(TX_ID, step="commit", intent_state="COMMIT_INTENT")
    manager.record_result(
        TX_ID,
        step="commit",
        result_state="COMMITTED",
        updates={"candidate_commit": "9" * 40, "prior_commit": "c" * 40},
    )
    adapter = _RecordingAdapter(tmp_path / "candidate")

    result = CodeEvolutionEffectOwner(
        runtime,
        owner_id="effect-test",
        adapter=adapter,
        policy_loader=lambda: pytest.fail("authorized policy snapshot must be reused"),
        policy_consumer=lambda **_kwargs: pytest.fail("policy must not be consumed twice"),
    ).execute(TX_ID)

    assert result["ok"] is True
    assert manager.store.get_transaction(TX_ID)["current_state"] == "OBSERVING"
    assert adapter.calls == ["push", "deploy"]
    runtime.close()


def test_effect_owner_resumes_after_policy_consumption_crash_from_atomic_snapshot(tmp_path) -> None:
    runtime = Runtime.create(root=tmp_path / "runtime")
    manager = _ready_manager(runtime)
    first_adapter = _RecordingAdapter(tmp_path / "candidate-first")

    def consume_then_crash(*, transaction_id, expected_digest, **_kwargs):
        material = {"transaction_id": transaction_id, "policy_digest": expected_digest}
        manager.store.consume_policy(
            transaction_id=transaction_id,
            policy_digest=expected_digest,
            authorization_receipt_digest=digest_json(material),
            payload={"authorization_material": material, "authorized_policy": _policy()},
        )
        raise RuntimeError("simulated_process_crash")

    with pytest.raises(RuntimeError, match="simulated_process_crash"):
        CodeEvolutionEffectOwner(
            runtime,
            owner_id="effect-test",
            adapter=first_adapter,
            policy_loader=lambda: _policy(),
            policy_consumer=consume_then_crash,
        ).execute(TX_ID)

    interrupted = manager.store.get_transaction(TX_ID)
    assert interrupted["current_state"] == "FULL_SUITE_VERIFIED"
    assert interrupted["authorization_digest"]
    assert interrupted["payload"]["authorized_policy"]["policy_digest"] == _policy()["policy_digest"]

    second_adapter = _RecordingAdapter(tmp_path / "candidate-second")
    resumed = CodeEvolutionEffectOwner(
        runtime,
        owner_id="effect-test",
        adapter=second_adapter,
        policy_loader=lambda: pytest.fail("durable authorized policy must be reused"),
        policy_consumer=lambda **_kwargs: pytest.fail("policy must not be consumed twice"),
    ).execute(TX_ID)

    assert resumed["ok"] is True
    assert manager.store.get_transaction(TX_ID)["current_state"] == "OBSERVING"
    runtime.close()


def test_deploy_failure_cannot_claim_clean_rollback_while_storage_marker_exists(tmp_path) -> None:
    runtime = Runtime.create(root=tmp_path / "runtime")
    manager = _ready_manager(runtime)
    marker = tmp_path / "runtime" / "state" / "storage-release-transaction.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text('{"phase":"rollback_validated"}', encoding="utf-8")
    adapter = _RecordingAdapter(tmp_path / "candidate")
    adapter.fail_deploy = True
    adapter.landed_on_failed_deploy = True

    def consume(*, transaction_id, expected_digest, **_kwargs):
        material = {"transaction_id": transaction_id, "policy_digest": expected_digest}
        return {
            "ok": True,
            **manager.store.consume_policy(
                transaction_id=transaction_id,
                policy_digest=expected_digest,
                authorization_receipt_digest=digest_json(material),
                payload={"authorization_material": material, "authorized_policy": _policy()},
            ),
        }

    result = CodeEvolutionEffectOwner(
        runtime,
        owner_id="effect-test",
        adapter=adapter,
        policy_loader=lambda: _policy(),
        policy_consumer=consume,
    ).execute(TX_ID)

    assert result["blocked_reason"] == "code_evolution_rollback_state_unknown"
    assert manager.store.get_transaction(TX_ID)["current_state"] == "RECOVERY_QUARANTINED"
    runtime.close()


def test_deploy_failure_without_landing_does_not_claim_healthy_rollback(tmp_path) -> None:
    runtime = Runtime.create(root=tmp_path / "runtime")
    manager = _ready_manager(runtime)
    adapter = _RecordingAdapter(tmp_path / "candidate")
    adapter.fail_deploy = True

    def consume(*, transaction_id, expected_digest, **_kwargs):
        material = {"transaction_id": transaction_id, "policy_digest": expected_digest}
        return {
            "ok": True,
            **manager.store.consume_policy(
                transaction_id=transaction_id,
                policy_digest=expected_digest,
                authorization_receipt_digest=digest_json(material),
                payload={"authorization_material": material, "authorized_policy": _policy()},
            ),
        }

    result = CodeEvolutionEffectOwner(
        runtime,
        owner_id="effect-test",
        adapter=adapter,
        policy_loader=lambda: _policy(),
        policy_consumer=consume,
    ).execute(TX_ID)

    transaction = manager.store.get_transaction(TX_ID)
    assert result["blocked_reason"] == "code_evolution_deploy_unlanded"
    assert transaction["current_state"] == "ABORTED_CANDIDATE_RESTORED"
    assert transaction.get("deployed_commit") in {"", None}
    receipt = manager.store.get_terminal_receipt(TX_ID) or {}
    assert receipt.get("outcome") == "aborted_candidate_restored"
    assert "rollback" in adapter.calls
    runtime.close()


def _observation_transaction(**updates) -> dict:
    return {
        "profile_key": "l5.default:v1", "transaction_id": TX_ID,
        "current_state": "OBSERVING", "base_commit": "a" * 40,
        "candidate_commit": "b" * 40, "deployed_commit": "b" * 40,
        "origin": "system_detector", "known_before_detection": False,
        "prior_user_reported": False, "manual_bootstrap": False,
        **updates,
    }


def _pending_observation_report() -> dict:
    gaps = [
        "terminal_receipt_unbound",
        "transaction_evidence_unverified",
        "no_qualifying_terminal_receipt",
        "nonterminal_transaction_exists",
        "observation_not_valid",
    ]
    return {
        "schema": "l5.reader.v4",
        "schema_version": "l5_readiness.v4",
        "report_type": "l5_readiness_report",
        "reader_mode": "v3",
        "profile_key": "l5.default:v1",
        "ok": False,
        "product_l5_complete": False,
        "completion_status": "incomplete",
        "status": "incomplete",
        "control_plane_ok": True,
        "control_plane_status": "ready",
        "axes": {
            "capability_ready": True,
            "adapter_ready": True,
            "deployment_assurance": "ready",
        },
        "code_evolution": {
            "provider_ready": True,
            "catalog_ready": True,
            "advertisement_fresh": True,
            "transaction_verified": False,
            "current_lineage_compatible": True,
            "gaps": gaps,
        },
        "transaction_evidence": {**_observation_transaction(), "nonterminal": True, "quarantined": False},
        "gaps": gaps,
    }


def test_l5_observation_semantics_accept_only_incident_specific_pending_gap() -> None:
    report = _pending_observation_report()
    gaps = report["gaps"]
    accepted, accepted_measure = _l5_observation_semantics(
        report,
        _observation_transaction(),
    )
    broken = {
        **report,
        "control_plane_ok": False,
        "gaps": [*gaps, "raw_control_plane_not_ready"],
        "code_evolution": {
            **report["code_evolution"],
            "gaps": [*gaps, "raw_control_plane_not_ready"],
        },
    }
    rejected, rejected_measure = _l5_observation_semantics(
        broken,
        _observation_transaction(),
    )

    assert accepted is True
    assert all(accepted_measure["checks"].values())
    assert rejected is False
    assert rejected_measure["checks"]["control_plane"] is False
    assert rejected_measure["checks"]["gaps_incident_specific"] is False



def test_controlled_drill_observation_allows_maturity_pending_control_plane() -> None:
    """New binding maturity lag must not deadlock a current-release drill."""

    report = _pending_observation_report()
    gaps = [*report["gaps"], "raw_control_plane_not_ready"]
    report = {
        **report,
        "control_plane_ok": False,
        "control_plane_status": "degraded",
        "axes": {**report["axes"], "capability_ready": False},
        "gaps": gaps,
        "code_evolution": {**report["code_evolution"], "gaps": gaps},
        "assessment": {
            "ok": False,
            "status": "degraded",
            "gaps": [{
                "capability_id": "code.implementation",
                "capability_revision_id": "code.implementation:v2",
                "provider_binding_id": "binding.hermes.code-implementation." + ("a" * 64),
                "reason": "projected_maturity_below_profile_requirement",
                "required_maturity": "reliable",
                "actual_maturity": "evaluated",
            }],
        },
    }
    transaction = _observation_transaction(
        origin="controlled_drill",
        detector="eimemory.controlled_verification_evolution.v1",
        capability_id="code.implementation",
        revision_id="code.implementation:v2",
        binding_id="binding.hermes.code-implementation." + ("a" * 64),
    )
    report["transaction_evidence"].update(transaction)
    accepted, measure = _l5_observation_semantics(report, transaction)
    assert accepted is True
    assert measure["checks"]["control_plane"] is True
    assert measure["checks"]["gaps_incident_specific"] is True

    # Unrelated control-plane failure still rejects.
    bad = {
        **report,
        "assessment": {
            "ok": False,
            "status": "degraded",
            "gaps": [{
                "capability_id": "code.implementation",
                "capability_revision_id": "code.implementation:v2",
                "provider_binding_id": transaction["binding_id"],
                "reason": "no_observation_evidence",
            }],
        },
    }
    rejected, rejected_measure = _l5_observation_semantics(bad, transaction)
    assert rejected is False
    assert rejected_measure["checks"]["gaps_incident_specific"] is False

@pytest.mark.parametrize("axis,declared,expected", [
    ("neutral", {"ok": None, "required": False, "blocking": False}, True),
    ("neutral", {}, False),
    ("neutral", {"ok": False, "required": True, "blocking": True}, False),
    ("blocked", {"ok": None, "required": False, "blocking": False}, False),
    ("unknown", {"ok": None, "required": False, "blocking": False}, False),
])
def test_observation_accepts_only_explicit_nonblocking_portable_deployment_axis(axis, declared, expected):
    report = _pending_observation_report()
    report["axes"]["deployment_assurance"] = axis
    report["assessment"] = {"deployment_assurance": declared}
    accepted, _ = _l5_observation_semantics(report, _observation_transaction())
    assert accepted is expected


def test_observation_rejects_other_active_transaction():
    report = _pending_observation_report()
    accepted, _ = _l5_observation_semantics(report, _observation_transaction(transaction_id="another-tx"))
    assert accepted is False


def _maintenance_observation():
    transaction = _observation_transaction(
        origin="user_reported", known_before_detection=True, prior_user_reported=True,
    )
    report = _pending_observation_report()
    report["transaction_evidence"].update(transaction)
    report["gaps"].extend([
        "incident_known_before_system_detection", "incident_not_system_originated",
        "incident_prior_knowledge_unproven", "incident_not_user_reported_unproven",
    ])
    return transaction, report


def test_known_user_maintenance_can_be_observed_without_claiming_autonomous_l5():
    transaction, report = _maintenance_observation()
    accepted, measure = _l5_observation_semantics(report, transaction)
    assert accepted is True
    assert all(measure["checks"].values())
    assert report["product_l5_complete"] is False
    assert report["code_evolution"]["transaction_verified"] is False
    assert "incident_not_system_originated" in report["gaps"]


@pytest.mark.parametrize("field", ["known_before_detection", "prior_user_reported", "manual_bootstrap"])
def test_observation_accepts_sqlite_boolean_provenance_without_losing_source(field):
    transaction, report = _maintenance_observation()
    transaction[field] = int(transaction[field])
    assert _l5_observation_semantics(report, transaction)[0] is True


@pytest.mark.parametrize("mutation", [
    "missing_provenance", "malformed_provenance", "mismatched_provenance", "unknown_origin", "malformed_origin",
    "missing_known_gap", "unearned_bootstrap_gap", "unrelated_gap", "wrong_base", "wrong_candidate",
    "wrong_profile", "wrong_state", "wrong_deployed", "provider_down", "health_degraded",
])
def test_maintenance_observation_still_rejects_unproven_or_unhealthy_evidence(mutation):
    transaction, report = _maintenance_observation()
    if mutation == "missing_provenance":
        transaction.pop("known_before_detection")
    elif mutation == "malformed_provenance":
        transaction["prior_user_reported"] = "true"
    elif mutation == "mismatched_provenance":
        report["transaction_evidence"]["known_before_detection"] = False
    elif mutation == "unknown_origin":
        transaction["origin"] = report["transaction_evidence"]["origin"] = "unknown"
    elif mutation == "malformed_origin":
        transaction["origin"] = report["transaction_evidence"]["origin"] = []
    elif mutation == "missing_known_gap":
        report["gaps"].remove("incident_prior_knowledge_unproven")
    elif mutation == "unearned_bootstrap_gap":
        report["gaps"].append("manual_bootstrap_nonqualifying")
    elif mutation == "unrelated_gap":
        report["gaps"].append("current_lineage_incompatible")
    elif mutation.startswith("wrong_"):
        key = {"wrong_base": "base_commit", "wrong_candidate": "candidate_commit",
               "wrong_deployed": "deployed_commit", "wrong_profile": "profile_key",
               "wrong_state": "current_state"}[mutation]
        report["transaction_evidence"][key] = "different"
    elif mutation == "provider_down":
        report["code_evolution"]["provider_ready"] = False
    elif mutation == "health_degraded":
        report["control_plane_ok"] = False
    assert _l5_observation_semantics(report, transaction)[0] is False


def test_system_observation_rejects_silently_defaulted_provenance():
    report = _pending_observation_report()
    transaction = _observation_transaction()
    report["transaction_evidence"].pop("manual_bootstrap")
    assert _l5_observation_semantics(report, transaction)[0] is False


@pytest.mark.parametrize("fault",["encoding-without-proof","v4-extra-domain","evidence-proof-without-source"])
def test_observation_cannot_downgrade_or_mix_a_managed_envelope_into_legacy(fault):
    report=_pending_observation_report();transaction=_observation_transaction()
    if fault=="encoding-without-proof":transaction["transaction_schema_version"]="code_evolution_transaction.v4"
    elif fault=="v4-extra-domain":report["qualification_domain"]="registered_code_defect_knowledge.v1"
    else:report["transaction_evidence"]["managed_incident_proof"]={"untrusted":True}
    assert _l5_observation_semantics(report,transaction)[0] is False


def test_managed_observation_uses_actual_hmac_readback_and_preserves_late_unknown(tmp_path,monkeypatch):
    """Run the real issuer/readback fixture; only its root transport is doubled.

    Other health/receipt/window axes below are explicit consumer fixtures. This
    verifies their domain contract, not an actual deployment or eight hours.
    """
    from tests import test_managed_code_incident_proof as proof_tests
    from eimemory.governance.l5 import l5_product_completion as completion
    from eimemory.governance.evolution.managed_code_incident_proof import qualification_evidence
    original=completion.build_product_completion
    seen=[]
    def checked(assessment,*,provider=None,transaction=None,current_lineage=None):
        result=original(assessment,provider=provider,transaction=transaction,current_lineage=current_lineage)
        if "managed_incident_proof" in (transaction or {}):
            owner={**_observation_transaction(),**transaction,"current_state":"OBSERVING",
                "nonterminal":True,"evidence_verified":False,"observation_valid":False,
                "terminal_receipt_digest":"","profile_key":"l5.default:v1"}
            pending=original(assessment,provider=provider,transaction=owner,current_lineage=current_lineage)
            report={**_pending_observation_report(),**pending,"schema":"l5.reader.v5",
                "transaction_evidence":{**owner,"quarantined":False},
                "assessment":{"deployment_assurance":{"ok":None,"required":False,"blocking":False}}}
            # These are operational consumer dimensions, independent of the
            # real HMAC/source authority exercised by this fixture.
            report["axes"].update(capability_ready=True,adapter_ready=True,deployment_assurance="ready")
            try:
                qualified=qualification_evidence(owner)
                expected=True
            except (TypeError,ValueError,RuntimeError,OSError):
                qualified=None;expected=False
            accepted,measure=_l5_observation_semantics(report,owner)
            assert accepted is expected,measure
            assert report["transaction_evidence"]["known_before_detection"] is None
            assert report["global_provenance"]["known_before_detection"] is None
            assert report["product_l5_complete"] is False
            if qualified:
                assert measure["checks"]["managed_provenance"] is True
                assert report["managed_provenance"]==qualified["facts"]
                for field in ("qualification_domain","qualification_key_semantics"):
                    damaged={**report,field:"untrusted"}
                    assert _l5_observation_semantics(damaged,owner)[0] is False
                stripped={**report,"schema":"l5.reader.v4","schema_version":"l5_readiness.v4"}
                assert _l5_observation_semantics(stripped,owner)[0] is False
                changed={**report,"transaction_evidence":{**owner,"known_before_detection":False}}
                assert _l5_observation_semantics(changed,owner)[0] is False
            seen.append((accepted,None if not qualified else qualified["facts"]["known_before_detection"]))
        return result
    monkeypatch.setattr(completion,"build_product_completion",checked)
    proof_tests.test_issuer_real_hmac_original_bytes_and_readback_not_only_a_flag(tmp_path,monkeypatch)
    assert (True,False) in seen and (True,None) in seen and (False,None) in seen


@pytest.mark.parametrize("deployment_ok", [True, False])
def test_observation_uses_transaction_profile_and_still_requires_live_deployment(monkeypatch, deployment_ok):
    from eimemory.governance.evidence_contract import ReleaseIdentity
    from eimemory.governance.evolution import code_evolution_observation as clock_module

    clocks = iter(["2026-01-01T00:00:00+00:00", "2026-01-01T01:00:00+00:00", "2026-01-01T01:15:00+00:00"])
    monkeypatch.setattr(clock_module,"native_observation_clock",lambda:dict(schema="code_observation_clock.v1",
        wall_utc=next(clocks),boot_id="fixture-boot",monotonic_ns=1),raising=False)

    report = _pending_observation_report()
    report["profile_key"] = "custom.profile:v7"
    report["axes"]["deployment_assurance"] = "neutral"
    report["assessment"] = {"deployment_assurance": {"ok": None, "required": False, "blocking": False}}
    transaction = {**SCOPE, **_observation_transaction(profile_key="custom.profile:v7", deployed_commit="a" * 40)}
    report["transaction_evidence"].update(transaction)
    calls = []
    monkeypatch.setattr("eimemory.governance.evidence_contract.current_release_identity", lambda *_args: ReleaseIdentity(commit="a" * 40, version="test", receipt_id="receipt", session_id="receipt"))
    monkeypatch.setattr("eimemory.governance.l5_reader.build_l5_effective_report", lambda _runtime, **kwargs: calls.append(kwargs) or report)
    monkeypatch.setattr("eimemory.adapters.hermes.code_implementation.resolve_code_implementation_provider", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(effects_module, "_live_provider_authority_error", lambda *_args: "")
    def inspect(_runtime, **kwargs):
        assert kwargs["transaction_id"] == TX_ID
        assert kwargs["expected_commit"] == "a" * 40
        return {"ok": deployment_ok, "deployment_receipt_digest": "b" * 64}
    monkeypatch.setattr("eimemory.governance.deployment_receipt.inspect_immutable_deployment", inspect)
    catalog = object()
    sample = effects_module.sample_code_evolution_observation(
        SimpleNamespace(capability_catalog=catalog), transaction=transaction
    )
    assert calls[0]["profile_key"] == transaction["profile_key"]
    assert calls[0]["reader_mode"] == "v3"
    assert calls[0]["catalog"] is catalog
    assert sample["health_ok"] is deployment_ok
    assert sample["hard_failure"] is not deployment_ok

    # A 15-minute watcher samples the 1h phase twenty times before 6h.
    # These are new measurements, not retries of the first phase receipt.
    transaction["observation_started_at"] = "2026-01-01T00:00:00+00:00"
    first = effects_module.sample_code_evolution_observation(
        SimpleNamespace(), transaction=transaction, observed_at="2099-01-01T01:00:00+00:00",
    )
    later = effects_module.sample_code_evolution_observation(
        SimpleNamespace(), transaction=transaction, observed_at="2026-01-01T01:15:00+00:00",
    )
    assert first["sample_key"] != later["sample_key"]
    assert first["observed_at"]=="2026-01-01T01:00:00+00:00"
    assert first["claimed_observed_at"]=="2099-01-01T01:00:00+00:00"


def test_missing_bwrap_maps_to_verification_sandbox_unavailable(tmp_path, monkeypatch) -> None:
    adapter = ProductionEffectAdapter()
    real_is_file = Path.is_file

    def fake_is_file(self: Path) -> bool:
        if str(self) == "/usr/bin/bwrap":
            return False
        return real_is_file(self)

    monkeypatch.setattr(Path, "is_file", fake_is_file)
    result = adapter.verify(
        CandidateMaterialization(tmp_path, "a" * 64, ("eimemory/governance/l5_reader.py",)),
        phase="focused",
        argv=["python", "-m", "pytest", "-q"],
        heartbeat=lambda: None,
    )
    assert result.exit_status == 126
    assert result.output == b"verification_sandbox_unavailable"


def test_controlled_drill_observation_semantics_keep_detector() -> None:
    from eimemory.contracts.code_incident_provenance import (
        CONTROLLED_DRILL_DETECTOR,
        CONTROLLED_DRILL_ORIGIN,
    )

    transaction = _observation_transaction(
        origin=CONTROLLED_DRILL_ORIGIN,
        detector=CONTROLLED_DRILL_DETECTOR,
    )
    report = _pending_observation_report()
    report["transaction_evidence"].update(transaction)
    accepted, measure = _l5_observation_semantics(report, transaction)
    assert accepted is True
    assert measure["checks"]["gaps_incident_specific"] is True
    assert "incident_not_system_originated" not in report["gaps"]


def test_discover_verification_shards_balances_test_files_and_skips_helpers(tmp_path) -> None:
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    (tests_dir / "conftest.py").write_text("# helper\n", encoding="utf-8")
    (tests_dir / "helper_shell.py").write_text("# helper\n", encoding="utf-8")
    for idx, size in enumerate((5000, 3000, 2000, 1000, 500, 200)):
        (tests_dir / f"test_case_{idx}.py").write_text("#" * size, encoding="utf-8")
    sub = tests_dir / "nested"
    sub.mkdir()
    (sub / "extra_test.py").write_text("#" * 1500, encoding="utf-8")

    shards = effects_module._discover_verification_shards(
        tmp_path,
        ["/usr/bin/python3", "-B", "-m", "pytest", "-q", "--strict-markers", "tests"],
        workers=3,
    )
    assert len(shards) == 3
    prefix = ["/usr/bin/python3", "-B", "-m", "pytest", "-q", "--strict-markers"]
    collected = []
    for shard in shards:
        assert shard[: len(prefix)] == prefix
        collected.extend(shard[len(prefix) :])
    assert sorted(collected) == sorted(
        [f"tests/test_case_{idx}.py" for idx in range(6)] + ["tests/nested/extra_test.py"]
    )
    assert effects_module._discover_verification_shards(
        tmp_path,
        ["/usr/bin/python3", "-B", "-m", "pytest", "-q", "--strict-markers", "tests"],
        workers=1,
    ) == []


@pytest.mark.parametrize("fail_shard", [None, 1, 124])
def test_sharded_full_suite_verification_isolates_scratch_and_aggregates(
    tmp_path, monkeypatch, fail_shard
) -> None:
    import tempfile

    candidate_root = tmp_path / "candidate"
    tests_dir = candidate_root / "tests"
    tests_dir.mkdir(parents=True)
    for idx in range(4):
        (tests_dir / f"test_part_{idx}.py").write_text(f"def test_{idx}(): assert True\n", encoding="utf-8")

    real_temporary_directory = tempfile.TemporaryDirectory
    scratch_roots: list[Path] = []

    def allocate(*, prefix, dir):
        assert dir == "/var/tmp"
        owner = real_temporary_directory(prefix=prefix, dir=tmp_path)
        scratch_roots.append(Path(owner.name))
        return owner

    monkeypatch.setattr(effects_module.tempfile, "TemporaryDirectory", allocate)
    original_is_file = Path.is_file
    monkeypatch.setattr(
        Path,
        "is_file",
        lambda path: True if str(path) in {"/usr/bin/bwrap", "\\usr\\bin\\bwrap"} else original_is_file(path),
    )
    monkeypatch.setattr(effects_module, "_verification_runtime_mounts", lambda _argv: [])
    monkeypatch.setenv("EIMEMORY_VERIFICATION_WORKERS", "2")

    seen_binds: list[str] = []

    def fake_run(argv, **kwargs):
        bind_idx = argv.index("--bind")
        shard_scratch = Path(argv[bind_idx + 1])
        seen_binds.append(str(shard_scratch))
        assert shard_scratch.is_dir()
        assert all((shard_scratch / name).is_dir() for name in ("home", "temp", "cache", "pycache"))
        assert argv[bind_idx + 2] == "/tmp"
        assert "--unshare-net" in argv
        assert "--unshare-pid" in argv
        shard_num = int(shard_scratch.name.split("-")[-1])
        if fail_shard == 1 and shard_num == 1:
            return 1, b"FAILED tests/test_part_1.py::test_1\n1 failed, 1 passed in 0.12s\n"
        if fail_shard == 124 and shard_num == 1:
            return 124, b"timed out\n"
        return 0, b"2 passed, 1 skipped in 0.10s\n"

    monkeypatch.setattr(effects_module, "_run_bounded_process", fake_run)
    adapter = ProductionEffectAdapter()
    candidate = CandidateMaterialization(candidate_root, "a" * 64, ())
    result = adapter.verify(
        candidate,
        phase="full_suite",
        argv=["/usr/bin/python3", "-B", "-m", "pytest", "-q", "--strict-markers", "tests"],
        heartbeat=lambda: None,
    )

    assert len(seen_binds) == 2
    assert len(set(seen_binds)) == 2
    assert scratch_roots and all(not path.exists() for path in scratch_roots)
    if fail_shard is None:
        assert result.exit_status == 0
        assert result.passed_count == 4
        assert result.failed_count == 0
        assert result.skipped_count == 2
    elif fail_shard == 1:
        assert result.exit_status == 1
        assert result.passed_count == 3
        assert result.failed_count == 1
        assert result.output.startswith(b"=== verification shard 2/2 exit=1 ===")
    else:
        assert result.exit_status == 124
        assert result.output.startswith(b"=== verification shard 2/2 exit=124 ===")


def test_production_commit_succeeds_without_global_gitconfig(tmp_path, monkeypatch):
    import subprocess

    repo = tmp_path / "repo"
    repo.mkdir()
    empty_home = tmp_path / "empty-home"
    empty_home.mkdir()
    for key in (
        "EIMEMORY_GIT_AUTHOR_NAME",
        "EIMEMORY_GIT_AUTHOR_EMAIL",
        "EIMEMORY_GIT_COMMITTER_NAME",
        "EIMEMORY_GIT_COMMITTER_EMAIL",
        "GIT_AUTHOR_NAME",
        "GIT_AUTHOR_EMAIL",
        "GIT_COMMITTER_NAME",
        "GIT_COMMITTER_EMAIL",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HOME", str(empty_home))

    seed_env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(empty_home),
        "GIT_AUTHOR_NAME": "seed",
        "GIT_AUTHOR_EMAIL": "seed@localhost",
        "GIT_COMMITTER_NAME": "seed",
        "GIT_COMMITTER_EMAIL": "seed@localhost",
    }
    subprocess.run(["git", "init"], cwd=repo, env=seed_env, check=True, capture_output=True)
    # Force GPG signing on in local config to verify headless commit disables it.
    subprocess.run(["git", "config", "commit.gpgsign", "true"], cwd=repo, env=seed_env, check=True, capture_output=True)
    target = repo / "canary.py"
    target.write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "canary.py"], cwd=repo, env=seed_env, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "commit", "-m", "base"],
        cwd=repo,
        env=seed_env,
        check=True,
        capture_output=True,
    )
    base_commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, env=seed_env, check=True, capture_output=True, text=True
    ).stdout.strip()

    target.write_text("x = 2\n", encoding="utf-8")
    adapter = ProductionEffectAdapter()
    candidate = CandidateMaterialization(repo, "b" * 64, ("canary.py",))
    tx_id = "tx-no-gitconfig-001"
    candidate_commit = adapter.commit(
        candidate,
        transaction_id=tx_id,
        base_commit=base_commit,
        allowed_files=("canary.py",),
    )
    assert len(candidate_commit) == 40
    meta = subprocess.run(
        ["git", "show", "-s", "--format=%an|%ae|%cn|%ce", candidate_commit],
        cwd=repo,
        env=seed_env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert meta == "eimemory-automation|eimemory-automation@localhost|eimemory-automation|eimemory-automation@localhost"

    # Also verify operator-configured env override works portably.
    monkeypatch.setenv("EIMEMORY_GIT_AUTHOR_NAME", "ops-bot")
    monkeypatch.setenv("EIMEMORY_GIT_AUTHOR_EMAIL", "ops-bot@example.invalid")
    target.write_text("x = 3\n", encoding="utf-8")
    second_commit = adapter.commit(
        candidate,
        transaction_id="tx-no-gitconfig-002",
        base_commit=candidate_commit,
        allowed_files=("canary.py",),
    )
    meta2 = subprocess.run(
        ["git", "show", "-s", "--format=%an|%ae|%cn|%ce", second_commit],
        cwd=repo,
        env=seed_env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert meta2 == "ops-bot|ops-bot@example.invalid|ops-bot|ops-bot@example.invalid"


def test_commit_and_push_subprocess_error_fails_closed(tmp_path):
    import subprocess

    def make_consumer(mgr):
        def consume(*, path, transaction_id, expected_digest, store):
            material = {"transaction_id": transaction_id, "policy_digest": expected_digest}
            authorization_digest = digest_json(material)
            return {
                "ok": True,
                **mgr.store.consume_policy(
                    transaction_id=transaction_id,
                    policy_digest=expected_digest,
                    authorization_receipt_digest=authorization_digest,
                    payload={"authorization_material": material, "authorized_policy": _policy()},
                ),
            }
        return consume

    runtime = Runtime.create(root=tmp_path / "runtime-commit-err")
    try:
        manager = _ready_manager(runtime)

        class FailingCommitAdapter(_RecordingAdapter):
            def commit(self, candidate, *, transaction_id, base_commit, allowed_files):
                raise subprocess.CalledProcessError(128, ["git", "commit"], stderr=b"Author identity unknown")

        owner = CodeEvolutionEffectOwner(
            runtime,
            owner_id="effect-test",
            adapter=FailingCommitAdapter(tmp_path / "candidate"),
            policy_loader=_policy,
            policy_consumer=make_consumer(manager),
        )
        result = owner.execute(TX_ID)
        assert result["ok"] is False
        assert result["blocked_reason"] == "code_evolution_commit_awaiting_reconciliation"
        tx = manager.store.get_transaction(TX_ID)
        assert tx["current_state"] == "COMMIT_INTENT"
    finally:
        runtime.close()

    runtime2 = Runtime.create(root=tmp_path / "runtime-push-err")
    try:
        manager2 = _ready_manager(runtime2)

        class FailingPushAdapter(_RecordingAdapter):
            def push(self, *, transaction, policy, candidate_commit, base_commit, remote, branch):
                raise subprocess.CalledProcessError(128, ["git", "ls-remote"], stderr=b"network error")

        owner2 = CodeEvolutionEffectOwner(
            runtime2,
            owner_id="effect-test",
            adapter=FailingPushAdapter(tmp_path / "candidate2"),
            policy_loader=_policy,
            policy_consumer=make_consumer(manager2),
        )
        result2 = owner2.execute(TX_ID)
        assert result2["ok"] is False
        assert result2["blocked_reason"] == "code_evolution_push_awaiting_reconciliation:CalledProcessError"
        tx2 = manager2.store.get_transaction(TX_ID)
        assert tx2["current_state"] == "PUSH_INTENT"
    finally:
        runtime2.close()


def test_lease_loss_and_db_lock_preserve_candidate_worktree(tmp_path, monkeypatch):
    import sqlite3 as _sqlite3
    from eimemory.storage.code_evolution_store import CodeEvolutionConflict

    def make_consumer(mgr):
        def consume(*, path, transaction_id, expected_digest, store):
            material = {"transaction_id": transaction_id, "policy_digest": expected_digest}
            authorization_digest = digest_json(material)
            return {
                "ok": True,
                **mgr.store.consume_policy(
                    transaction_id=transaction_id,
                    policy_digest=expected_digest,
                    authorization_receipt_digest=authorization_digest,
                    payload={"authorization_material": material, "authorized_policy": _policy()},
                ),
            }
        return consume

    # Case 1: another worker took over the lease during verification heartbeat.
    runtime1 = Runtime.create(root=tmp_path / "runtime-lease-lost")
    try:
        manager1 = _ready_manager(runtime1)
        cleaned1 = []

        class HeartbeatAdapter(_RecordingAdapter):
            def verify(self, candidate, *, phase, argv, heartbeat):
                heartbeat()
                return super().verify(candidate, phase=phase, argv=argv, heartbeat=heartbeat)

            def cleanup(self, candidate):
                cleaned1.append(candidate.worktree_path)
                super().cleanup(candidate)

        adapter1 = HeartbeatAdapter(tmp_path / "candidate-lease-lost")
        owner1 = CodeEvolutionEffectOwner(
            runtime1,
            owner_id="effect-worker-1",
            adapter=adapter1,
            policy_loader=_policy,
            policy_consumer=make_consumer(manager1),
        )
        monkeypatch.setattr(
            owner1.manager,
            "renew_lease",
            lambda _tx: (_ for _ in ()).throw(CodeEvolutionConflict("lease taken over")),
        )
        result1 = owner1.execute(TX_ID)
        assert result1["ok"] is False
        assert result1["blocked_reason"] == "code_evolution_lease_lost"
        assert cleaned1 == []
    finally:
        runtime1.close()

    # Case 2: exhausted SQLite database is locked during verification heartbeat.
    runtime2 = Runtime.create(root=tmp_path / "runtime-db-locked")
    try:
        manager2 = _ready_manager(runtime2)
        cleaned2 = []

        class LockedHeartbeatAdapter(_RecordingAdapter):
            def verify(self, candidate, *, phase, argv, heartbeat):
                heartbeat()
                return super().verify(candidate, phase=phase, argv=argv, heartbeat=heartbeat)

            def cleanup(self, candidate):
                cleaned2.append(candidate.worktree_path)
                super().cleanup(candidate)

        adapter2 = LockedHeartbeatAdapter(tmp_path / "candidate-db-locked")
        owner2 = CodeEvolutionEffectOwner(
            runtime2,
            owner_id="effect-worker-2",
            adapter=adapter2,
            policy_loader=_policy,
            policy_consumer=make_consumer(manager2),
        )
        monkeypatch.setattr(
            owner2.manager,
            "renew_lease",
            lambda _tx: (_ for _ in ()).throw(_sqlite3.OperationalError("database is locked")),
        )
        result2 = owner2.execute(TX_ID)
        assert result2["ok"] is False
        assert result2["blocked_reason"] == "code_evolution_lease_renewal_db_locked"
        assert cleaned2 == []
    finally:
        runtime2.close()
