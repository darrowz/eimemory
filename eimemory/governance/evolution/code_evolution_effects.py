"""Protected external-effect owner for strict code-evolution transactions.

Only this module constructs Git, verification, and immutable-deployment
effects. Proposal/provider payloads remain data: they can select a registered
test plan and provide bounded file contents, but cannot supply commands,
environment variables, repository coordinates, or secrets.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import sqlite3
import os
from pathlib import Path, PurePosixPath
import re
import stat
from concurrent.futures import ThreadPoolExecutor
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Protocol

from eimemory.governance.evolution.code_automation_policy import (
    CODE_AUTOMATION_POLICY_DEFAULT_PATH,
    CODE_AUTOMATION_POLICY_PATH_ENV,
    consume_code_automation_policy,
    load_code_automation_policy,
)
from eimemory.governance.evolution.code_evolution_test_plans import (
    allowed_files_for_incident,
    build_test_plan_argv,
    protected_test_plan,
    protected_test_plan_digest,
)
from eimemory.governance.evolution.code_evolution_repository import (
    protected_paths_digest_at_commit,
    remote_url_digest,
)
from eimemory.governance.release.deployment_receipt import (
    default_deployment_current_link,
    default_deployment_health_url,
    verify_and_record_deployment,
)
from eimemory.models.records import ScopeRef
from eimemory.storage.code_evolution_store import CodeEvolutionConflict, digest_json, utc_now


class _CodeEvolutionLeaseLost(RuntimeError):
    """Raised internally when a worker loses its transaction lease or cannot renew due to DB lock."""


def _is_transient_sqlite_lock_error(exc: sqlite3.OperationalError) -> bool:
    message = str(exc).lower()
    return "locked" in message or "busy" in message


def _safe_get_transaction(store: Any, transaction_id: str) -> Mapping[str, Any] | None:
    try:
        return store.get_transaction(transaction_id)
    except Exception:
        return None


from eimemory.config.trusted import (
    trusted_branch as resolve_trusted_branch,
    trusted_branch_allowed,
    trusted_remote as resolve_trusted_remote,
    trusted_repository_root,
)


def _trusted_root() -> Path:
    override = globals().get("TRUSTED_REPOSITORY_ROOT")
    if override is not None and not callable(override):
        return Path(override)
    return trusted_repository_root()


def _trusted_remote() -> str:
    override = globals().get("TRUSTED_REMOTE")
    if isinstance(override, str) and override:
        return override
    return resolve_trusted_remote()


def _trusted_branch() -> str:
    override = globals().get("TRUSTED_BRANCH")
    if isinstance(override, str) and override:
        return override
    return resolve_trusted_branch()


# Lazy aliases for tests that monkeypatch module-level names. Reading these
# attributes resolves from env/settings; assignment still works for monkeypatch.
def __getattr__(name: str):
    if name == "TRUSTED_REPOSITORY_ROOT":
        return trusted_repository_root()
    if name == "TRUSTED_REMOTE":
        return resolve_trusted_remote()
    if name == "TRUSTED_BRANCH":
        return resolve_trusted_branch()
    raise AttributeError(name)

_HEX40 = re.compile(r"^[0-9a-f]{40}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_SAFE_TRANSACTION = re.compile(r"^[A-Za-z0-9._:-]{1,160}$")


@dataclass(frozen=True, slots=True)
class CandidateMaterialization:
    root: Path
    tree_digest: str
    allowed_files: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class VerificationResult:
    exit_status: int
    passed_count: int
    failed_count: int
    skipped_count: int
    output: bytes


@dataclass(frozen=True, slots=True)
class DeploymentResult:
    ok: bool
    receipt_digest: str
    deployed_commit: str
    version: str
    evidence: Mapping[str, Any]


class EffectAdapter(Protocol):
    def materialize(self, transaction: Mapping[str, Any], policy: Mapping[str, Any], updates: Sequence[Mapping[str, str]]) -> CandidateMaterialization: ...
    def verify(self, candidate: CandidateMaterialization, *, phase: str, argv: Sequence[str], heartbeat: Callable[[], Any]) -> VerificationResult: ...
    def commit(self, candidate: CandidateMaterialization, *, transaction_id: str, base_commit: str, allowed_files: Sequence[str]) -> str: ...
    def push(self, *, transaction: Mapping[str, Any], policy: Mapping[str, Any], candidate_commit: str, base_commit: str, remote: str, branch: str) -> Mapping[str, Any]: ...
    def deploy(self, runtime: Any, *, transaction: Mapping[str, Any], policy: Mapping[str, Any], verification_receipt_digests: Sequence[str], observation_deadline: str, heartbeat: Callable[[], Any]) -> DeploymentResult: ...
    def rollback(self, runtime: Any, *, transaction: Mapping[str, Any], policy: Mapping[str, Any], heartbeat: Callable[[], Any]) -> Mapping[str, Any]: ...
    def cleanup(self, candidate: CandidateMaterialization) -> None: ...


def validated_file_updates(transaction: Mapping[str, Any], policy: Mapping[str, Any]) -> list[dict[str, str]]:
    """Return normalized file updates after strict plan and size validation."""

    from eimemory.governance.evolution.code_evolution_path_policy import path_allowed_for_evolution

    proposal = _proposal(transaction)
    updates = proposal.get("file_updates")
    patch = policy.get("patch") if isinstance(policy.get("patch"), Mapping) else {}
    verification = policy.get("verification") if isinstance(policy.get("verification"), Mapping) else {}
    test_plan = proposal.get("test_plan") if isinstance(proposal.get("test_plan"), Mapping) else {}
    plan_id = str(test_plan.get("id") or "")
    plan = protected_test_plan(plan_id)
    if (
        plan is None
        or str(test_plan.get("digest") or "") != plan.digest
        or str(verification.get("test_plan_id") or "") != plan_id
        or str(verification.get("test_plan_digest") or "") != plan.digest
    ):
        raise ValueError("protected_test_plan_mismatch")
    if plan.allowed_files != allowed_files_for_incident(
        str(transaction.get("incident_class") or ""),
        test_plan_id=plan_id,
    ):
        raise ValueError("incident_test_plan_mismatch")
    if not isinstance(updates, list) or not updates:
        raise ValueError("file_updates_required")
    policy_files = tuple(str(item) for item in patch.get("allowed_files") or ())
    policy_globs = tuple(str(item) for item in patch.get("allowed_path_globs") or ())
    policy_denied = tuple(str(item) for item in patch.get("denied_path_globs") or ()) or None
    if policy_globs:
        if policy_files:
            for pinned in policy_files:
                if not plan.allows_path(pinned):
                    raise ValueError("policy_allowed_files_mismatch")
        elif not plan.allowed_path_globs:
            raise ValueError("policy_allowed_files_mismatch")
    elif policy_files != plan.allowed_files:
        raise ValueError("policy_allowed_files_mismatch")
    max_files = int(patch.get("max_files") or 0)
    max_file_bytes = int(patch.get("max_file_bytes") or 0)
    max_total_bytes = int(patch.get("max_total_bytes") or 0)
    upper_bound = len(policy_files) if policy_files else 4
    if not 1 <= len(updates) <= max_files <= upper_bound:
        raise ValueError("file_update_count_invalid")
    normalized: list[dict[str, str]] = []
    seen: set[str] = set()
    total_bytes = 0
    for raw in updates:
        if not isinstance(raw, Mapping) or set(raw) != {"path", "prior_sha256", "content"}:
            raise ValueError("file_update_fields_invalid")
        relative = str(raw.get("path") or "").replace("\\", "/")
        pure = PurePosixPath(relative)
        if (
            not relative
            or pure.is_absolute()
            or ".." in pure.parts
            or "." in pure.parts
            or relative in seen
        ):
            raise ValueError("file_update_path_not_allowed")
        if policy_files and relative not in policy_files:
            raise ValueError("file_update_path_not_allowed")
        if not plan.allows_path(relative):
            raise ValueError("file_update_path_not_allowed")
        if policy_globs:
            ok, _reason = path_allowed_for_evolution(
                relative,
                allowed_path_globs=policy_globs,
                denied_path_globs=policy_denied,
                exact_allow_files=policy_files,
            )
            if not ok:
                raise ValueError("file_update_path_not_allowed")
        elif relative not in policy_files:
            raise ValueError("file_update_path_not_allowed")
        prior = str(raw.get("prior_sha256") or "").strip().lower()
        content = raw.get("content")
        if _HEX64.fullmatch(prior) is None or not isinstance(content, str):
            raise ValueError("file_update_identity_invalid")
        encoded = content.replace("\r\n", "\n").encode("utf-8")
        if not encoded or len(encoded) > max_file_bytes:
            raise ValueError("file_update_size_invalid")
        total_bytes += len(encoded)
        if total_bytes > max_total_bytes:
            raise ValueError("file_update_total_size_invalid")
        seen.add(relative)
        normalized.append({"path": relative, "prior_sha256": prior, "content": encoded.decode("utf-8")})
    return normalized


class CodeEvolutionEffectOwner:
    """Drive one ledger transaction through protected external effects."""

    EMERGENCY_BRAKE_REASONS: frozenset[str] = frozenset({"kill_switch_present"})

    def __init__(self, runtime: Any, *, owner_id: str, adapter: EffectAdapter, policy_loader: Callable[[], dict[str, Any]], policy_consumer: Callable[..., dict[str, Any]]) -> None:
        from eimemory.governance.evolution.code_evolution_transaction import CodeEvolutionTransactionManager

        self.runtime = runtime
        self.manager = CodeEvolutionTransactionManager(runtime, owner_id=owner_id)
        self.adapter = adapter
        self.policy_loader = policy_loader
        self.policy_consumer = policy_consumer

    def _snapshot_emergency_brake(self, policy: Mapping[str, Any]) -> str:
        switch = str(policy.get("kill_switch_path") or "")
        if switch and Path(switch).exists():
            return "kill_switch_present"
        return ""

    def execute(self, transaction_id: str) -> dict[str, Any]:
        from eimemory.governance.evolution.code_evolution_transaction import (
            FORWARD_EFFECT_STATES,
            ReconciliationDecision,
            effect_execution_authorized,
        )

        self.manager.acquire_lease(transaction_id)
        candidate: CandidateMaterialization | None = None
        candidate_cleaned = False
        preserve_candidate_for_recovery = False
        lease_owned = True

        def cleanup_candidate() -> None:
            nonlocal candidate_cleaned
            if not lease_owned:
                return
            if candidate is not None and not candidate_cleaned:
                self.adapter.cleanup(candidate)
                candidate_cleaned = True

        def heartbeat() -> None:
            nonlocal lease_owned
            try:
                self.manager.renew_lease(transaction_id)
            except CodeEvolutionConflict as exc:
                lease_owned = False
                raise _CodeEvolutionLeaseLost("code_evolution_lease_lost") from exc
            except sqlite3.OperationalError as exc:
                lease_owned = False
                if _is_transient_sqlite_lock_error(exc):
                    raise _CodeEvolutionLeaseLost("code_evolution_lease_renewal_db_locked") from exc
                raise

        try:
            transaction = self.manager.store.get_transaction(transaction_id)
            if transaction is None:
                return _blocked(transaction_id, "code_evolution_transaction_not_found")
            if not effect_execution_authorized(transaction):
                return _blocked(transaction_id, "code_evolution_effect_execution_not_authorized", transaction)
            gap_error = _dynamic_patch_authority_error(self.runtime, transaction)
            if gap_error:
                if transaction.get("current_state") == "PATCH_VALIDATED":
                    transaction = self.manager.effect_disabled(transaction_id, step=gap_error)
                return _blocked(transaction_id, gap_error, transaction)
            post_commit_states = {"COMMITTED", "PUSH_INTENT", "PUSHED", "DEPLOY_INTENT", "DEPLOYED_VERIFIED", "HEALTHY"}
            if transaction.get("current_state") not in FORWARD_EFFECT_STATES:
                return _blocked(transaction_id, "code_evolution_effect_state_invalid", transaction)
            payload = transaction.get("payload") if isinstance(transaction.get("payload"), Mapping) else {}
            authorized_policy = payload.get("authorized_policy") if isinstance(payload.get("authorized_policy"), Mapping) else {}
            using_snapshot = bool(
                str(transaction.get("authorization_digest") or "")
                and str(authorized_policy.get("policy_digest") or "") == str(transaction.get("policy_digest") or "")
            )
            policy = dict(authorized_policy) if using_snapshot else self.policy_loader()
            if using_snapshot:
                brake_reason = self._snapshot_emergency_brake(policy)
                if brake_reason:
                    policy = {**policy, "ok": False, "status": "blocked", "reason": brake_reason}
            if policy.get("ok") is not True:
                if transaction.get("current_state") in post_commit_states:
                    current = transaction
                elif transaction.get("current_state") == "PATCH_VALIDATED":
                    current = self.manager.effect_disabled(transaction_id, step=str(policy.get("reason") or "machine_policy_blocked"))
                else:
                    current = self._abort_candidate(transaction_id, reason=str(policy.get("reason") or "machine_policy_blocked"), evidence_digest=digest_json(policy))
                return _blocked(transaction_id, str(policy.get("reason") or "machine_policy_blocked"), current)
            gap_error = _dynamic_patch_authority_error(self.runtime, transaction, policy=policy)
            if gap_error:
                if transaction.get("current_state") == "PATCH_VALIDATED":
                    transaction = self.manager.effect_disabled(transaction_id, step=gap_error)
                return _blocked(transaction_id, gap_error, transaction)
            effects = policy.get("effects") if isinstance(policy.get("effects"), Mapping) else {}
            # Per-effect gating: commit must be enabled to enter forward side effects.
            # push/deployment/rollback/sedimentation are checked at their steps so
            # commit+push without deployment (middle state) is a valid policy.
            if effects.get("commit") is not True:
                if transaction.get("current_state") in post_commit_states:
                    current = transaction
                elif transaction.get("current_state") == "PATCH_VALIDATED":
                    current = self.manager.effect_disabled(transaction_id, step="policy_commit_disabled")
                else:
                    current = self._abort_candidate(transaction_id, reason="policy_commit_disabled", evidence_digest=digest_json(effects))
                return _blocked(transaction_id, "code_evolution_policy_commit_disabled", current)
            if transaction.get("current_state") in post_commit_states:
                preserve_candidate_for_recovery = True
                return self._continue_post_commit(transaction_id, transaction, policy, heartbeat)
            if isinstance(self.adapter, ProductionEffectAdapter):
                authority_error = _live_proposal_authority_error(self.runtime, transaction)
                if authority_error:
                    if transaction.get("current_state") == "PATCH_VALIDATED":
                        current = self.manager.effect_disabled(transaction_id, step=authority_error)
                    else:
                        current = self._abort_candidate(transaction_id, reason=authority_error, evidence_digest=digest_json({"reason": authority_error}))
                    return _blocked(transaction_id, authority_error, current)
            try:
                updates = validated_file_updates(transaction, policy)
                candidate = self.adapter.materialize(transaction, policy, updates)
            except (OSError, RuntimeError, TypeError, ValueError, subprocess.SubprocessError) as exc:
                if transaction.get("current_state") == "PATCH_VALIDATED":
                    current = self.manager.effect_disabled(transaction_id, step=f"candidate_materialization:{type(exc).__name__}")
                else:
                    current = self._abort_candidate(transaction_id, reason="candidate_materialization_failed", evidence_digest=digest_json({"error": type(exc).__name__}))
                return _blocked(transaction_id, "code_evolution_candidate_materialization_failed", current)
            if _HEX64.fullmatch(candidate.tree_digest) is None:
                cleanup_candidate()
                if transaction.get("current_state") == "PATCH_VALIDATED":
                    current = self.manager.effect_disabled(transaction_id, step="candidate_tree_digest_invalid")
                else:
                    current = self._abort_candidate(transaction_id, reason="candidate_tree_digest_invalid", evidence_digest=digest_json({"candidate_tree_digest": candidate.tree_digest}))
                return _blocked(transaction_id, "code_evolution_candidate_tree_digest_invalid", current)
            if transaction.get("current_state") == "PATCH_VALIDATED":
                transaction = self.manager.record_result(
                    transaction_id,
                    step="candidate_materialization",
                    result_state="CANDIDATE_MATERIALIZED",
                    output_data={"candidate_tree_digest": candidate.tree_digest, "allowed_files": list(candidate.allowed_files)},
                    updates={"candidate_tree_digest": candidate.tree_digest},
                )
            elif str(transaction.get("candidate_tree_digest") or "") != candidate.tree_digest:
                cleanup_candidate()
                return _blocked(transaction_id, "code_evolution_candidate_tree_identity_conflict", transaction)
            proposal = _proposal(transaction)
            test_plan = proposal.get("test_plan") if isinstance(proposal.get("test_plan"), Mapping) else {}
            plan_id = str(test_plan.get("id") or "")
            receipt_digests: list[str] = []
            state_order = {
                "CANDIDATE_MATERIALIZED": 0,
                "FOCUSED_VERIFIED": 1,
                "REGRESSION_VERIFIED": 2,
                "FULL_SUITE_VERIFIED": 3,
                "POLICY_AUTHORIZED": 4,
                "COMMIT_INTENT": 5,
            }
            existing_receipts = {
                str(item.get("verification_kind") or ""): item
                for item in self.manager.store.list_verification_receipts(transaction_id)
            }
            for phase, state in (("focused", "FOCUSED_VERIFIED"), ("regression", "REGRESSION_VERIFIED"), ("full_suite", "FULL_SUITE_VERIFIED")):
                existing = existing_receipts.get(phase)
                if existing is not None:
                    if existing.get("result") != "pass" or int(existing.get("exit_status", 1)) != 0:
                        cleanup_candidate()
                        terminal = self._abort_candidate(transaction_id, reason=f"{phase}_verification_failed", evidence_digest=str(existing.get("receipt_digest") or ""))
                        return _blocked(transaction_id, f"code_evolution_{phase}_verification_failed", terminal)
                    receipt_digests.append(str(existing.get("receipt_digest") or ""))
                    if state_order.get(str(transaction.get("current_state") or ""), -1) < state_order[state]:
                        transaction = self.manager.record_result(transaction_id, step=f"verification:{phase}", result_state=state, output_data={"receipt_digest": existing.get("receipt_digest")})
                    continue
                argv = build_test_plan_argv(plan_id, phase, candidate_python=_trusted_python())
                started = utc_now()
                heartbeat()
                verification = self.adapter.verify(candidate, phase=phase, argv=argv, heartbeat=heartbeat)
                heartbeat()
                artifact = self.manager.store.store_artifact(
                    transaction_id,
                    artifact_kind=f"verification_log_{phase}",
                    artifact_schema="code_evolution_verification_log.v1",
                    data=bytes(verification.output[: 1024 * 1024]),
                )
                receipt = self.manager.store.add_verification_receipt(
                    transaction_id,
                    {
                        "verification_kind": phase,
                        "base_commit": str(transaction.get("base_commit") or ""),
                        "patch_digest": str(transaction.get("patch_digest") or ""),
                        "candidate_tree_digest": candidate.tree_digest,
                        "test_plan_id": plan_id,
                        "test_plan_digest": protected_test_plan_digest(plan_id),
                        "command_digest": digest_json(list(argv)),
                        "environment_digest": digest_json({"python": str(_trusted_python()), "cwd": str(candidate.root)}),
                        "verifier_id": "eimemory.protected-test-plan",
                        "verifier_revision": "v1",
                        "started_at": started,
                        "finished_at": utc_now(),
                        "exit_status": int(verification.exit_status),
                        "test_count": int(verification.passed_count + verification.failed_count + verification.skipped_count),
                        "passed_count": int(verification.passed_count),
                        "failed_count": int(verification.failed_count),
                        "skipped_count": int(verification.skipped_count),
                        "result": "pass" if verification.exit_status == 0 else "fail",
                        "log_artifact_digest": str(artifact.get("sha256") or ""),
                    },
                )
                if verification.exit_status != 0:
                    cleanup_candidate()
                    if int(verification.exit_status) == 126:
                        abort_reason = "verification_sandbox_unavailable"
                        blocked_reason = "verification_sandbox_unavailable"
                    else:
                        abort_reason = f"{phase}_verification_failed"
                        blocked_reason = f"code_evolution_{phase}_verification_failed"
                    terminal = self._abort_candidate(transaction_id, reason=abort_reason, evidence_digest=str(receipt.get("receipt_digest") or ""))
                    return _blocked(transaction_id, blocked_reason, terminal)
                receipt_digests.append(str(receipt["receipt_digest"]))
                transaction = self.manager.record_result(transaction_id, step=f"verification:{phase}", result_state=state, output_data={"receipt_digest": receipt["receipt_digest"]})

            # Verification may take hours. Reload the hypothesis/suite after
            # testing, before one-shot authorization or a commit intent.
            gap_error = _dynamic_patch_authority_error(self.runtime, transaction, policy=policy)
            if gap_error:
                if transaction.get("current_state") == "COMMIT_INTENT":
                    preserve_candidate_for_recovery = True
                    return _blocked(transaction_id, gap_error, transaction)
                cleanup_candidate()
                terminal = self._abort_candidate(transaction_id, reason=gap_error,
                    evidence_digest=digest_json({"reason": gap_error}))
                return _blocked(transaction_id, gap_error, terminal)
            if not str(transaction.get("authorization_digest") or ""):
                consumed = self.policy_consumer(
                    path=str(policy.get("policy_path") or ""),
                    transaction_id=transaction_id,
                    expected_digest=str(policy.get("policy_digest") or ""),
                    store=getattr(self.runtime, "store", self.runtime),
                )
                if consumed.get("ok") is not True:
                    cleanup_candidate()
                    terminal = self._abort_candidate(transaction_id, reason=str(consumed.get("reason") or "policy_consumption_failed"), evidence_digest=digest_json(consumed))
                    return _blocked(transaction_id, str(consumed.get("reason") or "policy_consumption_failed"), terminal)
                transaction = self.manager.store.get_transaction(transaction_id) or transaction
                persisted_payload = transaction.get("payload") if isinstance(transaction.get("payload"), Mapping) else {}
                persisted_policy = persisted_payload.get("authorized_policy") if isinstance(persisted_payload.get("authorized_policy"), Mapping) else {}
                if str(persisted_policy.get("policy_digest") or "") != str(policy.get("policy_digest") or ""):
                    cleanup_candidate()
                    return _blocked(transaction_id, "code_evolution_authorized_policy_snapshot_missing", transaction)
            if transaction.get("current_state") == "FULL_SUITE_VERIFIED":
                transaction = self.manager.record_result(transaction_id, step="policy_authorization", result_state="POLICY_AUTHORIZED", output_data={"policy_digest": policy.get("policy_digest")})

            heartbeat()
            gap_error = _dynamic_patch_authority_error(self.runtime, transaction, policy=policy)
            if gap_error:
                if transaction.get("current_state") == "COMMIT_INTENT":
                    preserve_candidate_for_recovery = True
                    return _blocked(transaction_id, gap_error, transaction)
                cleanup_candidate()
                terminal = self._abort_candidate(transaction_id, reason=gap_error,
                    evidence_digest=digest_json({"reason": gap_error}))
                return _blocked(transaction_id, gap_error, terminal)
            if isinstance(self.adapter, ProductionEffectAdapter) and _complete_worktree_digest(candidate.root) != candidate.tree_digest:
                cleanup_candidate()
                terminal = self._abort_candidate(
                    transaction_id,
                    reason="candidate_tree_changed_during_verification",
                    evidence_digest=digest_json({"candidate_tree_digest": candidate.tree_digest}),
                )
                return _blocked(transaction_id, "code_evolution_candidate_tree_changed_during_verification", terminal)
            if transaction.get("current_state") != "COMMIT_INTENT":
                self.manager.begin_intent(transaction_id, step="commit", intent_state="COMMIT_INTENT", input_data={"base_commit": transaction.get("base_commit"), "candidate_tree_digest": candidate.tree_digest})
            preserve_candidate_for_recovery = True
            try:
                candidate_commit = self.adapter.commit(candidate, transaction_id=transaction_id, base_commit=str(transaction.get("base_commit") or ""), allowed_files=candidate.allowed_files)
                if _HEX40.fullmatch(candidate_commit) is None:
                    raise ValueError("candidate_commit_invalid")
            except (OSError, RuntimeError, TypeError, ValueError, subprocess.SubprocessError):
                current = self.manager.store.get_transaction(transaction_id) or {}
                return _blocked(transaction_id, "code_evolution_commit_awaiting_reconciliation", current)
            heartbeat()
            transaction = self.manager.record_result(transaction_id, step="commit", result_state="COMMITTED", output_data={"candidate_commit": candidate_commit}, updates={"candidate_commit": candidate_commit, "prior_commit": str(transaction.get("base_commit") or "")})

            if effects.get("push") is not True:
                cleanup_candidate()
                return {
                    "ok": True,
                    "applied": True,
                    "blocked_reason": "policy_push_disabled",
                    "stopped_at": "COMMITTED",
                    "transaction_id": transaction_id,
                    "transaction": transaction,
                    "candidate_commit": candidate_commit,
                }
            gap_error = _dynamic_patch_authority_error(self.runtime, transaction, policy=policy)
            if gap_error:
                return _blocked(transaction_id, gap_error, transaction)
            self.manager.begin_intent(transaction_id, step="push", intent_state="PUSH_INTENT", input_data={"base_commit": transaction.get("base_commit"), "candidate_commit": candidate_commit})
            heartbeat()
            try:
                push = self.adapter.push(transaction=transaction, policy=policy, candidate_commit=candidate_commit, base_commit=str(transaction.get("base_commit") or ""), remote=_trusted_remote(), branch=_trusted_branch())
            except (OSError, RuntimeError, TypeError, ValueError, subprocess.SubprocessError) as exc:
                current = self.manager.store.get_transaction(transaction_id) or {}
                return _blocked(transaction_id, f"code_evolution_push_awaiting_reconciliation:{type(exc).__name__}", current)
            heartbeat()
            if str(push.get("remote_sha") or "") != candidate_commit:
                quarantined = self.manager.reconcile(transaction_id, step="push", decision=ReconciliationDecision("quarantine", "push_effect_state_unknown", quarantine_required=True, evidence_digest=digest_json(push)))
                return _blocked(transaction_id, "code_evolution_push_state_unknown", quarantined)
            transaction = self.manager.record_result(transaction_id, step="push", result_state="PUSHED", output_data={"remote_sha": candidate_commit})

            if effects.get("deployment") is not True:
                cleanup_candidate()
                return {
                    "ok": True,
                    "applied": True,
                    "blocked_reason": "policy_deployment_disabled",
                    "stopped_at": "PUSHED",
                    "transaction_id": transaction_id,
                    "transaction": transaction,
                    "candidate_commit": candidate_commit,
                }
            gap_error = _dynamic_patch_authority_error(self.runtime, transaction, policy=policy)
            if gap_error:
                return _blocked(transaction_id, gap_error, transaction)
            observation_seconds = int((policy.get("deployment") or {}).get("observation_seconds") or 0)
            started_at = datetime.now(timezone.utc)
            deadline = (started_at + timedelta(seconds=observation_seconds)).isoformat(timespec="seconds")
            transaction = self.manager.update_metadata(
                transaction_id,
                payload_updates={"verification_receipt_digests": receipt_digests},
                updates={"observation_started_at": started_at.isoformat(timespec="seconds"), "observation_deadline": deadline},
            )
            transaction = self.manager.begin_intent(transaction_id, step="deployment", intent_state="DEPLOY_INTENT", input_data={"candidate_commit": candidate_commit, "observation_deadline": deadline})
            deployment = self.adapter.deploy(self.runtime, transaction=transaction, policy=policy, verification_receipt_digests=receipt_digests, observation_deadline=deadline, heartbeat=heartbeat)
            heartbeat()
            if deployment.evidence.get("pending") is True:
                return _deployment_pending(transaction_id, deployment.evidence, self.manager.store.get_transaction(transaction_id))
            if not deployment.ok or deployment.deployed_commit != candidate_commit or _HEX64.fullmatch(deployment.receipt_digest) is None:
                result = self._rollback_after_deploy_failure(transaction_id, policy, deployment.evidence, heartbeat=heartbeat)
                cleanup_candidate()
                return result
            deployment_payload = dict(transaction.get("payload") or {})
            deployment_payload.update(
                {
                    "deployment_receipt_digest": deployment.receipt_digest,
                    "candidate_pushed_and_deployed": True,
                    "deployment_version": deployment.version,
                }
            )
            transaction = self.manager.record_result(
                transaction_id,
                step="deployment",
                result_state="DEPLOYED_VERIFIED",
                output_data={"deployment_receipt_digest": deployment.receipt_digest, "version": deployment.version},
                updates={"deployed_commit": candidate_commit, "payload_json": deployment_payload},
            )
            transaction = self.manager.record_result(transaction_id, step="health", result_state="HEALTHY", output_data={"deployment_receipt_digest": deployment.receipt_digest})
            transaction = self._start_observing(transaction_id, transaction, policy)
            cleanup_candidate()
            auto_issue = _maybe_offer_next_policy(transaction, policy)
            return {"ok": True, "applied": True, "blocked_reason": "", "transaction_id": transaction_id, "transaction": transaction, "deployment_receipt_digest": deployment.receipt_digest, "observation_deadline": transaction["payload"]["observation_effective_deadline"], "next_policy_issue": auto_issue}
        except _CodeEvolutionLeaseLost as exc:
            lease_owned = False
            return _blocked(transaction_id, str(exc), _safe_get_transaction(self.manager.store, transaction_id))
        except CodeEvolutionConflict:
            lease_owned = False
            return _blocked(transaction_id, "code_evolution_lease_lost", _safe_get_transaction(self.manager.store, transaction_id))
        except sqlite3.OperationalError as exc:
            lease_owned = False
            if _is_transient_sqlite_lock_error(exc):
                return _blocked(transaction_id, "code_evolution_db_locked", None)
            raise
        finally:
            if lease_owned and not preserve_candidate_for_recovery:
                cleanup_candidate()
            if lease_owned:
                try:
                    self.manager.release_lease(transaction_id)
                except (CodeEvolutionConflict, sqlite3.OperationalError):
                    pass

    def _continue_post_commit(
        self,
        transaction_id: str,
        transaction: Mapping[str, Any],
        policy: Mapping[str, Any],
        heartbeat: Callable[[], Any],
    ) -> dict[str, Any]:
        """Continue a reconciled forward effect without replaying prior phases."""

        from eimemory.governance.evolution.code_evolution_transaction import ReconciliationDecision

        current = dict(transaction)
        candidate_commit = str(current.get("candidate_commit") or "")
        if _HEX40.fullmatch(candidate_commit) is None:
            return _blocked(transaction_id, "code_evolution_recovered_candidate_commit_invalid", current)
        receipts = self.manager.store.list_verification_receipts(transaction_id)
        receipt_digests = [
            str(item.get("receipt_digest") or "")
            for item in receipts
            if item.get("result") == "pass" and int(item.get("exit_status", 1)) == 0
        ]
        if len(receipt_digests) != 3 or len(set(receipt_digests)) != 3:
            return _blocked(transaction_id, "code_evolution_recovered_verification_receipts_invalid", current)
        state = str(current.get("current_state") or "")
        effects = policy.get("effects") if isinstance(policy.get("effects"), Mapping) else {}
        if state in {"COMMITTED", "PUSH_INTENT"} and isinstance(self.adapter, ProductionEffectAdapter):
            authority_error = _live_proposal_authority_error(self.runtime, current)
            if authority_error:
                return _blocked(transaction_id, authority_error, current)
        if state == "COMMITTED":
            if effects.get("push") is not True:
                _cleanup_recovered_worktree(current)
                return {
                    "ok": True,
                    "applied": True,
                    "blocked_reason": "policy_push_disabled",
                    "stopped_at": "COMMITTED",
                    "transaction_id": transaction_id,
                    "transaction": current,
                    "candidate_commit": candidate_commit,
                    "resumed": True,
                }
            current = self.manager.begin_intent(
                transaction_id,
                step="push",
                intent_state="PUSH_INTENT",
                input_data={"base_commit": current.get("base_commit"), "candidate_commit": candidate_commit},
            )
            state = "PUSH_INTENT"
        if state == "PUSH_INTENT":
            heartbeat()
            gap_error = _dynamic_patch_authority_error(self.runtime, current, policy=policy)
            if gap_error:
                return _blocked(transaction_id, gap_error, current)
            try:
                push = self.adapter.push(
                    transaction=current,
                    policy=policy,
                    candidate_commit=candidate_commit,
                    base_commit=str(current.get("base_commit") or ""),
                    remote=_trusted_remote(),
                    branch=_trusted_branch(),
                )
            except (OSError, RuntimeError, TypeError, ValueError, subprocess.SubprocessError) as exc:
                current = self.manager.store.get_transaction(transaction_id) or {}
                return _blocked(transaction_id, f"code_evolution_push_awaiting_reconciliation:{type(exc).__name__}", current)
            heartbeat()
            if str(push.get("remote_sha") or "") != candidate_commit:
                quarantined = self.manager.reconcile(
                    transaction_id,
                    step="push",
                    decision=ReconciliationDecision(
                        "quarantine",
                        "push_effect_state_unknown",
                        quarantine_required=True,
                        evidence_digest=digest_json(push),
                    ),
                )
                return _blocked(transaction_id, "code_evolution_push_state_unknown", quarantined)
            current = self.manager.record_result(
                transaction_id,
                step="push",
                result_state="PUSHED",
                output_data={"remote_sha": candidate_commit},
            )
            state = "PUSHED"
        if state == "PUSHED":
            if effects.get("deployment") is not True:
                _cleanup_recovered_worktree(current)
                return {
                    "ok": True,
                    "applied": True,
                    "blocked_reason": "policy_deployment_disabled",
                    "stopped_at": "PUSHED",
                    "transaction_id": transaction_id,
                    "transaction": current,
                    "candidate_commit": candidate_commit,
                    "resumed": True,
                }
            started_at = datetime.now(timezone.utc)
            observation_seconds = int((policy.get("deployment") or {}).get("observation_seconds") or 0)
            deadline = (started_at + timedelta(seconds=observation_seconds)).isoformat(timespec="seconds")
            current = self.manager.update_metadata(
                transaction_id,
                payload_updates={"verification_receipt_digests": receipt_digests},
                updates={
                    "observation_started_at": started_at.isoformat(timespec="seconds"),
                    "observation_deadline": deadline,
                },
            )
            current = self.manager.begin_intent(
                transaction_id,
                step="deployment",
                intent_state="DEPLOY_INTENT",
                input_data={"candidate_commit": candidate_commit, "observation_deadline": deadline},
            )
            state = "DEPLOY_INTENT"
        if state == "DEPLOY_INTENT":
            deadline = str(current.get("observation_deadline") or "")
            heartbeat()
            gap_error = _dynamic_patch_authority_error(self.runtime, current, policy=policy)
            if gap_error:
                return _blocked(transaction_id, gap_error, current)
            deployment = self.adapter.deploy(
                self.runtime,
                transaction=current,
                policy=policy,
                verification_receipt_digests=receipt_digests,
                observation_deadline=deadline,
                heartbeat=heartbeat,
            )
            heartbeat()
            if deployment.evidence.get("pending") is True:
                return _deployment_pending(transaction_id, deployment.evidence, self.manager.store.get_transaction(transaction_id))
            if not deployment.ok or deployment.deployed_commit != candidate_commit or _HEX64.fullmatch(deployment.receipt_digest) is None:
                return self._rollback_after_deploy_failure(transaction_id, policy, deployment.evidence)
            deployment_payload = dict(current.get("payload") or {})
            deployment_payload.update(
                {
                    "deployment_receipt_digest": deployment.receipt_digest,
                    "candidate_pushed_and_deployed": True,
                    "deployment_version": deployment.version,
                }
            )
            current = self.manager.record_result(
                transaction_id,
                step="deployment",
                result_state="DEPLOYED_VERIFIED",
                output_data={"deployment_receipt_digest": deployment.receipt_digest, "version": deployment.version},
                updates={"deployed_commit": candidate_commit, "payload_json": deployment_payload},
            )
            state = "DEPLOYED_VERIFIED"
        payload = current.get("payload") if isinstance(current.get("payload"), Mapping) else {}
        receipt_digest = str(payload.get("deployment_receipt_digest") or "")
        if state == "DEPLOYED_VERIFIED":
            if str(current.get("deployed_commit") or "") != candidate_commit or _HEX64.fullmatch(receipt_digest) is None:
                return _blocked(transaction_id, "code_evolution_recovered_deployment_evidence_invalid", current)
            current = self.manager.record_result(
                transaction_id,
                step="health",
                result_state="HEALTHY",
                output_data={"deployment_receipt_digest": receipt_digest},
            )
            state = "HEALTHY"
        if state == "HEALTHY":
            if (payload.get("managed_deployment_jobs") or {}).get("deploy"):
                from eimemory.governance.evolution.code_deployment_job import pending, post_resume_business_error
                active = pending(self.runtime, current)
                if active is not None:
                    return _deployment_pending(transaction_id, active, current)
                error = post_resume_business_error(self.runtime, current)
                if error:
                    quarantined = self.manager.reconcile(transaction_id, step="post_resume_business",
                        decision=ReconciliationDecision("quarantine", error, quarantine_required=True,
                            evidence_digest=digest_json({"reason": error})))
                    return _blocked(transaction_id, error, quarantined)
            current = self._start_observing(transaction_id, current, policy)
            _cleanup_recovered_worktree(current)
            return {
                "ok": True,
                "applied": True,
                "blocked_reason": "",
                "transaction_id": transaction_id,
                "transaction": current,
                "deployment_receipt_digest": receipt_digest,
                "observation_deadline": current["payload"]["observation_effective_deadline"],
                "resumed": True,
            }
        return _blocked(transaction_id, "code_evolution_forward_resume_state_invalid", current)

    def _start_observing(self, transaction_id, transaction, policy):
        """Start the real clock after verified deployment, including recovery.

        The installer-bound deadline remains immutable receipt evidence.  The
        effective observation deadline cannot precede 8 hours after HEALTHY.
        """
        from eimemory.governance.evolution.code_evolution_observation import OBSERVATION_HOURS, parse_observation_time

        started_at = datetime.now(timezone.utc)
        duration = max(OBSERVATION_HOURS * 3600, int((policy.get("deployment") or {}).get("observation_seconds") or 0))
        deadline = started_at + timedelta(seconds=duration)
        receipt_deadline = parse_observation_time(str(transaction.get("observation_deadline") or ""))
        if receipt_deadline is not None:
            deadline = max(deadline, receipt_deadline)
        window = {
            "observation_started_at": started_at.isoformat(timespec="seconds"),
            "observation_effective_deadline": deadline.isoformat(timespec="seconds"),
            # The watcher may start after the first 15-minute phase. Anchor
            # coverage at its first actual sample, never fabricate phase zero.
            "observation_anchor_pending": True,
        }
        payload = {**dict(transaction.get("payload") or {}), **window}
        return self.manager.record_result(
            transaction_id, step="observation", result_state="OBSERVING", output_data=window,
            updates={"observation_started_at": window["observation_started_at"], "payload_json": payload},
        )

    def _abort_candidate(self, transaction_id: str, *, reason: str, evidence_digest: str) -> dict[str, Any]:
        current = self.manager.store.get_transaction(transaction_id) or {}
        self.manager.terminalize(
            transaction_id,
            {
                "outcome": "aborted_candidate_restored",
                "incident_digest": str(current.get("incident_digest") or ""),
                "provider_digest": str(current.get("implementation_digest") or ""),
                "policy_digest": str(current.get("policy_digest") or ""),
                "authorization_digest": str(current.get("authorization_digest") or ""),
                "base_commit": str(current.get("base_commit") or ""),
                "candidate_commit": str(current.get("candidate_commit") or ""),
                "evidence_digest": evidence_digest or digest_json({"reason": reason}),
                "reason": reason,
                "created_at": utc_now(),
            },
            terminal_state="ABORTED_CANDIDATE_RESTORED",
        )
        return self.manager.store.get_transaction(transaction_id) or {}

    def execute_rollback(self, transaction_id: str) -> dict[str, Any]:
        """Execute a durable rollback intent with the protected adapter."""

        from eimemory.governance.evolution.code_evolution_transaction import (
            effect_execution_authorized,
            reconcile_rollback,
        )

        self.manager.acquire_lease(transaction_id)
        lease_owned = True

        def rollback_heartbeat() -> None:
            nonlocal lease_owned
            try:
                self.manager.renew_lease(transaction_id)
            except CodeEvolutionConflict as exc:
                lease_owned = False
                raise _CodeEvolutionLeaseLost("code_evolution_lease_lost") from exc
            except sqlite3.OperationalError as exc:
                lease_owned = False
                if _is_transient_sqlite_lock_error(exc):
                    raise _CodeEvolutionLeaseLost("code_evolution_lease_renewal_db_locked") from exc
                raise

        try:
            transaction = self.manager.store.get_transaction(transaction_id)
            if transaction is None:
                return _blocked(transaction_id, "code_evolution_transaction_not_found")
            if not effect_execution_authorized(transaction) or transaction.get("current_state") != "ROLLBACK_INTENT":
                return _blocked(transaction_id, "code_evolution_rollback_not_authorized", transaction)
            payload = transaction.get("payload") if isinstance(transaction.get("payload"), Mapping) else {}
            policy = payload.get("authorized_policy") if isinstance(payload.get("authorized_policy"), Mapping) else {}
            if (
                policy.get("ok") is not True
                or str(policy.get("policy_digest") or "") != str(transaction.get("policy_digest") or "")
                or not isinstance(policy.get("effects"), Mapping)
                or policy["effects"].get("rollback") is not True
            ):
                return _blocked(transaction_id, "code_evolution_rollback_policy_invalid", transaction)
            rollback = self.adapter.rollback(
                self.runtime,
                transaction=transaction,
                policy=policy,
                heartbeat=rollback_heartbeat,
            )
            if rollback.get("pending") is True:
                return _deployment_pending(transaction_id, rollback, self.manager.store.get_transaction(transaction_id))
            decision = reconcile_rollback(
                {
                    "current_commit": str(rollback.get("commit") or ""),
                    "prior_commit": str(transaction.get("prior_commit") or transaction.get("base_commit") or ""),
                    "receipt_valid": rollback.get("ok") is True and _HEX64.fullmatch(str(rollback.get("receipt_digest") or "")) is not None,
                    "health_ok": rollback.get("ok") is True,
                    "storage_clean": _storage_release_state(self.runtime) == "clean",
                }
            )
            terminal = self.manager.reconcile(
                transaction_id,
                step="rollback",
                decision=decision,
                success_state="ROLLED_BACK_HEALTHY" if decision.status == "rolled_back_healthy" else None,
            )
            if decision.status == "rolled_back_healthy":
                _cleanup_recovered_worktree(transaction)
                return {"ok": True, "applied": True, "status": "rolled_back_healthy", "transaction_id": transaction_id, "transaction": terminal}
            return _blocked(transaction_id, "code_evolution_rollback_state_unknown", terminal)
        except _CodeEvolutionLeaseLost as exc:
            lease_owned = False
            return _blocked(transaction_id, str(exc), _safe_get_transaction(self.manager.store, transaction_id))
        except CodeEvolutionConflict:
            lease_owned = False
            return _blocked(transaction_id, "code_evolution_lease_lost", _safe_get_transaction(self.manager.store, transaction_id))
        except sqlite3.OperationalError as exc:
            lease_owned = False
            if _is_transient_sqlite_lock_error(exc):
                return _blocked(transaction_id, "code_evolution_db_locked", None)
            raise
        finally:
            if lease_owned:
                try:
                    self.manager.release_lease(transaction_id)
                except (CodeEvolutionConflict, sqlite3.OperationalError):
                    pass

    def _rollback_after_deploy_failure(self, transaction_id: str, policy: Mapping[str, Any], deployment_evidence: Mapping[str, Any], *, heartbeat: Callable[[], Any] | None = None) -> dict[str, Any]:
        from eimemory.governance.evolution.code_evolution_transaction import reconcile_rollback

        transaction = self.manager.begin_intent(transaction_id, step="rollback", intent_state="ROLLBACK_INTENT", input_data={"deployment_evidence_digest": digest_json(deployment_evidence)})
        rollback = self.adapter.rollback(self.runtime, transaction=transaction, policy=policy, heartbeat=heartbeat or (lambda: self.manager.renew_lease(transaction_id)))
        if rollback.get("pending") is True:
            return _deployment_pending(transaction_id, rollback, self.manager.store.get_transaction(transaction_id))
        if not _candidate_release_landed(transaction, deployment_evidence):
            restoration = reconcile_rollback(
                {
                    "current_commit": str(rollback.get("commit") or ""),
                    "prior_commit": str(transaction.get("prior_commit") or transaction.get("base_commit") or ""),
                    "receipt_valid": rollback.get("ok") is True and _HEX64.fullmatch(str(rollback.get("receipt_digest") or "")) is not None,
                    "health_ok": rollback.get("ok") is True,
                    "storage_clean": _storage_release_state(self.runtime) == "clean",
                }
            )
            if restoration.status != "rolled_back_healthy":
                terminal = self.manager.reconcile(
                    transaction_id, step="rollback", decision=restoration, success_state=None,
                )
                return _blocked(transaction_id, "code_evolution_rollback_state_unknown", terminal)
            current = self.manager.store.get_transaction(transaction_id) or transaction
            terminal = self.manager.terminalize(
                transaction_id,
                {
                    "outcome": "aborted_candidate_restored",
                    "incident_digest": str(current.get("incident_digest") or ""),
                    "provider_digest": str(current.get("implementation_digest") or ""),
                    "policy_digest": str(current.get("policy_digest") or ""),
                    "authorization_digest": str(current.get("authorization_digest") or ""),
                    "base_commit": str(current.get("base_commit") or ""),
                    "candidate_commit": str(current.get("candidate_commit") or ""),
                    "evidence_digest": digest_json(deployment_evidence),
                    "reason": "deploy_unlanded",
                    "created_at": utc_now(),
                },
                terminal_state="ABORTED_CANDIDATE_RESTORED",
            )
            return _blocked(transaction_id, "code_evolution_deploy_unlanded", terminal)
        candidate = str(transaction.get("candidate_commit") or "")
        if str(transaction.get("deployed_commit") or "") != candidate:
            self.manager.update_metadata(
                transaction_id,
                payload_updates={"candidate_pushed_and_deployed": True},
                updates={"deployed_commit": candidate},
            )
        decision = reconcile_rollback(
            {
                "current_commit": str(rollback.get("commit") or ""),
                "prior_commit": str(transaction.get("prior_commit") or transaction.get("base_commit") or ""),
                "receipt_valid": rollback.get("ok") is True and _HEX64.fullmatch(str(rollback.get("receipt_digest") or "")) is not None,
                "health_ok": rollback.get("ok") is True,
                "storage_clean": _storage_release_state(self.runtime) == "clean",
            }
        )
        terminal = self.manager.reconcile(transaction_id, step="rollback", decision=decision, success_state="ROLLED_BACK_HEALTHY" if decision.status == "rolled_back_healthy" else None)
        reason = "code_evolution_deployment_rolled_back" if decision.status == "rolled_back_healthy" else "code_evolution_rollback_state_unknown"
        return _blocked(transaction_id, reason, terminal)


class ProductionEffectAdapter:
    """Fixed production implementation; no caller-provided argv or env."""

    def materialize(self, transaction, policy, updates) -> CandidateMaterialization:
        transaction_id = str(transaction.get("transaction_id") or "")
        if _SAFE_TRANSACTION.fullmatch(transaction_id) is None:
            raise ValueError("transaction_id_path_unsafe")
        repository_root = Path(str(transaction.get("repository_root") or ""))
        if repository_root.resolve() != _trusted_root().resolve():
            raise ValueError("repository_root_untrusted")
        if str(transaction.get("repository_remote") or "") != _trusted_remote():
            raise ValueError("repository_remote_untrusted")
        if not trusted_branch_allowed(str(transaction.get("repository_ref") or "")):
            raise ValueError("repository_ref_untrusted")
        actual_remote_url = _git(_trusted_root(), "remote", "get-url", _trusted_remote())
        policy_remote_digest = str((policy.get("repository") or {}).get("remote_url_digest") or "")
        if remote_url_digest(actual_remote_url) != policy_remote_digest:
            raise ValueError("repository_remote_url_digest_mismatch")
        base_commit = str(transaction.get("base_commit") or "")
        if _HEX40.fullmatch(base_commit) is None or _git(_trusted_root(), "rev-parse", f"{base_commit}^{{commit}}") != base_commit:
            raise ValueError("base_commit_unavailable")
        protected_files = tuple(
            str(item) for item in (policy.get("patch") or {}).get("allowed_files") or ()
        )
        if not protected_files:
            protected_files = tuple(str(item["path"]) for item in updates)
        if protected_paths_digest_at_commit(
            _trusted_root(),
            base_commit,
            protected_files,
            git_blob_reader=lambda root, commit, relative: _git_bytes(root, "show", f"{commit}:{relative}"),
        ) != str(transaction.get("base_tree_digest") or ""):
            raise ValueError("base_tree_digest_mismatch")
        worktree_root = _trusted_root() / ".worktrees"
        worktree_root.mkdir(parents=True, exist_ok=True)
        worktree_root_metadata = worktree_root.lstat()
        if not stat.S_ISDIR(worktree_root_metadata.st_mode) or stat.S_ISLNK(worktree_root_metadata.st_mode):
            raise ValueError("candidate_worktree_root_untrusted")
        worktree = worktree_root / f"code-evolution-{transaction_id}"
        if worktree.exists():
            if worktree.is_symlink():
                raise ValueError("candidate_worktree_symlink_rejected")
            if str(worktree.resolve()) not in _registered_worktrees():
                raise ValueError("candidate_worktree_not_registered")
            if _git(worktree, "rev-parse", "HEAD") != base_commit:
                raise ValueError("candidate_worktree_identity_conflict")
        else:
            _run_git(_trusted_root(), "worktree", "add", "--detach", str(worktree), base_commit)
        try:
            for update in updates:
                target = worktree / update["path"]
                _validate_regular_path_chain(worktree, target)
                metadata = target.lstat()
                if not stat.S_ISREG(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
                    raise ValueError("candidate_target_not_regular")
                prior_bytes = target.read_bytes().replace(b"\r\n", b"\n")
                candidate_bytes = update["content"].encode("utf-8")
                if sha256(prior_bytes).hexdigest() != update["prior_sha256"] and prior_bytes != candidate_bytes:
                    raise ValueError("candidate_prior_digest_mismatch")
                if prior_bytes != candidate_bytes:
                    descriptor = os.open(target, os.O_WRONLY | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0))
                    try:
                        with os.fdopen(descriptor, "wb", closefd=False) as handle:
                            handle.write(candidate_bytes)
                            handle.flush()
                            os.fsync(handle.fileno())
                    finally:
                        os.close(descriptor)
            status_output = _git_bytes(
                worktree,
                "status",
                "--porcelain=v1",
                "--untracked-files=all",
            )
            changed_paths = _porcelain_changed_paths(status_output)
            if changed_paths != {item["path"] for item in updates}:
                raise ValueError("candidate_worktree_dirty_scope_mismatch")
            diff = _git_bytes(worktree, "diff", "--binary", "--", *[item["path"] for item in updates])
            patch = policy["patch"]
            if not diff:
                raise ValueError("candidate_patch_empty")
            if len(diff) > int(patch["max_diff_bytes"]):
                raise ValueError("candidate_diff_too_large")
            changed_lines = sum(1 for line in diff.splitlines() if line[:1] in {b"+", b"-"} and not line.startswith((b"+++", b"---")))
            if changed_lines > int(patch["max_changed_lines"]):
                raise ValueError("candidate_changed_lines_exceeded")
            return CandidateMaterialization(worktree, _complete_worktree_digest(worktree), tuple(item["path"] for item in updates))
        except Exception:
            if worktree.exists() and not worktree.is_symlink():
                _run_git(_trusted_root(), "worktree", "remove", "--force", str(worktree))
            raise

    def verify(self, candidate, *, phase, argv, heartbeat) -> VerificationResult:
        sandbox = Path("/usr/bin/bwrap")
        if not sandbox.is_file():
            # Exit 126 is mapped by the owner to verification_sandbox_unavailable.
            return VerificationResult(126, 0, 1, 0, b"verification_sandbox_unavailable")
        # The owner, never the candidate or inherited environment, allocates
        # disk-backed scratch. Only this private tree is writable as /tmp.
        # Logs remain in the returned result and are persisted by the owner.
        shards = (
            _discover_verification_shards(candidate.root, argv, workers=_verification_workers())
            if str(phase or "").strip().lower() == "full_suite"
            else []
        )
        with tempfile.TemporaryDirectory(prefix="eimemory-verification-", dir="/var/tmp") as directory:
            scratch = Path(directory)
            if shards:
                return self._verify_sharded_in_scratch(
                    candidate,
                    argv=argv,
                    shards=shards,
                    heartbeat=heartbeat,
                    sandbox=sandbox,
                    scratch=scratch,
                )
            for name in ("home", "temp", "cache", "pycache"):
                (scratch / name).mkdir(mode=0o700)
            return self._verify_in_scratch(candidate, argv=argv, heartbeat=heartbeat, sandbox=sandbox, scratch=scratch)

    def _verify_in_scratch(self, candidate, *, argv, heartbeat, sandbox, scratch) -> VerificationResult:
        runtime_mounts = _verification_runtime_mounts(argv)
        sandbox_argv = _build_sandbox_argv(
            sandbox=sandbox,
            scratch=scratch,
            candidate_root=candidate.root,
            runtime_mounts=runtime_mounts,
            argv=argv,
        )
        exit_status, output = _run_bounded_process(
            sandbox_argv,
            cwd=candidate.root,
            env=_verification_environment(),
            heartbeat=heartbeat,
        )
        counts = _parse_pytest_counts(output)
        if counts is not None:
            return VerificationResult(exit_status, counts[0], counts[1], counts[2], output)
        return VerificationResult(exit_status, int(exit_status == 0), int(exit_status != 0), 0, output)

    def _verify_sharded_in_scratch(
        self,
        candidate,
        *,
        argv,
        shards: Sequence[Sequence[str]],
        heartbeat,
        sandbox: Path,
        scratch: Path,
    ) -> VerificationResult:
        runtime_mounts = _verification_runtime_mounts(argv)
        env = _verification_environment()
        shard_count = len(shards)
        per_shard_limit = max(64 * 1024, (1024 * 1024) // max(1, shard_count))
        heartbeat_lock = threading.Lock()
        last_heartbeat = [0.0]

        def guarded_heartbeat() -> None:
            now = time.monotonic()
            with heartbeat_lock:
                if now - last_heartbeat[0] < 15.0:
                    return
                last_heartbeat[0] = now
                heartbeat()

        def run_shard(index: int, shard_argv: Sequence[str]) -> tuple[int, int, bytes]:
            shard_scratch = scratch / f"shard-{index}"
            shard_scratch.mkdir(mode=0o700)
            for name in ("home", "temp", "cache", "pycache"):
                (shard_scratch / name).mkdir(mode=0o700)
            sandbox_argv = _build_sandbox_argv(
                sandbox=sandbox,
                scratch=shard_scratch,
                candidate_root=candidate.root,
                runtime_mounts=runtime_mounts,
                argv=shard_argv,
            )
            rc, out = _run_bounded_process(
                sandbox_argv,
                cwd=candidate.root,
                env=env,
                heartbeat=guarded_heartbeat,
                output_limit=per_shard_limit,
            )
            return index, rc, out

        results: list[tuple[int, int, bytes]] = []
        with ThreadPoolExecutor(max_workers=shard_count, thread_name_prefix="eim-verify") as pool:
            futures = [pool.submit(run_shard, idx, shard_argv) for idx, shard_argv in enumerate(shards)]
            for future in futures:
                results.append(future.result())
        results.sort(key=lambda item: item[0])

        exit_status = 0
        for _idx, rc, _out in results:
            if rc == 124:
                exit_status = 124
                break
            if rc != 0 and exit_status == 0:
                exit_status = rc

        parsed = [_parse_pytest_counts(out) for _idx, _rc, out in results]
        if all(item is not None for item in parsed):
            passed = sum(item[0] for item in parsed if item is not None)
            failed = sum(item[1] for item in parsed if item is not None)
            skipped = sum(item[2] for item in parsed if item is not None)
        else:
            passed = sum(1 for _idx, rc, _out in results if rc == 0)
            failed = sum(1 for _idx, rc, _out in results if rc != 0)
            skipped = 0

        # Prioritize failing shards first so failure diagnostics are never truncated.
        ordered = [item for item in results if item[1] != 0] + [item for item in results if item[1] == 0]
        chunks: list[bytes] = []
        for idx, rc, out in ordered:
            header = f"=== verification shard {idx + 1}/{shard_count} exit={rc} ===\n".encode("utf-8")
            chunks.append(header + out + (b"" if out.endswith(b"\n") else b"\n"))
        combined = b"".join(chunks)[: 1024 * 1024]
        return VerificationResult(exit_status, passed, failed, skipped, combined)

    def commit(self, candidate, *, transaction_id, base_commit, allowed_files) -> str:
        head = _git(candidate.root, "rev-parse", "HEAD")
        if head != base_commit:
            message = _git(candidate.root, "show", "-s", "--format=%B", head)
            parent = _git(candidate.root, "rev-parse", f"{head}^")
            if parent == base_commit and f"Code-Evolution-Transaction: {transaction_id}" in message:
                return head
            raise ValueError("candidate_commit_identity_conflict")
        _run_git(candidate.root, "add", "--", *allowed_files)
        _run_git(candidate.root, "-c", "commit.gpgsign=false", "commit", "-m", f"fix: autonomous bounded code evolution\n\nCode-Evolution-Transaction: {transaction_id}")
        candidate_commit = _git(candidate.root, "rev-parse", "HEAD")
        if _git(candidate.root, "rev-parse", f"{candidate_commit}^") != base_commit:
            raise ValueError("candidate_commit_parent_mismatch")
        changed = tuple(filter(None, _git(candidate.root, "diff-tree", "--no-commit-id", "--name-only", "-r", candidate_commit).splitlines()))
        if set(changed) != set(allowed_files):
            raise ValueError("candidate_commit_scope_mismatch")
        return candidate_commit

    def push(self, *, transaction, policy, candidate_commit, base_commit, remote, branch):
        if remote != _trusted_remote() or not trusted_branch_allowed(branch):
            raise ValueError("push_coordinates_untrusted")
        actual_remote_url = _git(_trusted_root(), "remote", "get-url", _trusted_remote())
        expected_remote_digest = str((policy.get("repository") or {}).get("remote_url_digest") or transaction.get("remote_url_digest") or "")
        if remote_url_digest(actual_remote_url) != expected_remote_digest:
            raise ValueError("push_remote_url_digest_mismatch")
        remote_line = _git(_trusted_root(), "ls-remote", "--heads", remote, f"refs/heads/{branch}")
        remote_sha = remote_line.split()[0] if remote_line else ""
        if _HEX40.fullmatch(remote_sha) is None:
            raise ValueError("push_remote_head_invalid")
        try:
            _run_git(_trusted_root(), "merge-base", "--is-ancestor", remote_sha, base_commit)
        except subprocess.CalledProcessError as exc:
            raise ValueError("push_remote_not_ancestor") from exc
        try:
            _run_git(
                _trusted_root(),
                "push",
                f"--force-with-lease=refs/heads/{branch}:{remote_sha}",
                remote,
                f"{candidate_commit}:refs/heads/{branch}",
            )
        except subprocess.CalledProcessError:
            # The command result is not authoritative: transport can fail after
            # the remote accepted the update.  Re-read the branch and let the
            # exact candidate SHA decide whether the effect landed.
            pass
        remote_line = _git(_trusted_root(), "ls-remote", "--heads", remote, f"refs/heads/{branch}")
        return {"remote_sha": remote_line.split()[0] if remote_line else ""}

    def deploy(self, runtime, *, transaction, policy, verification_receipt_digests, observation_deadline, heartbeat):
        from eimemory.governance.evolution.code_deployment_job import handoff
        evidence = handoff(runtime, transaction, policy, operation="deploy")
        if evidence.get("pending") is True:
            return DeploymentResult(False, "", "", "", evidence)
        result = evidence["result"]
        self._verify_managed_result(runtime, transaction, policy, result, operation="deploy")
        return DeploymentResult(result.get("ok") is True, str(result.get("receipt_digest") or ""),
            str(result.get("commit") or ""), str(result.get("version") or ""), {**result, **evidence})

    def rollback(self, runtime, *, transaction, policy, heartbeat):
        from eimemory.governance.evolution.code_deployment_job import handoff
        evidence = handoff(runtime, transaction, policy, operation="rollback")
        if evidence.get("pending") is not True:
            self._verify_managed_result(runtime, transaction, policy, evidence["result"], operation="rollback")
        return evidence if evidence.get("pending") is True else {**evidence["result"], **evidence}

    def _verify_managed_result(self, runtime, transaction, policy, result, *, operation):
        """A user-owned JSON result can never replace physical native evidence."""
        if result.get("ok") is not True:
            return
        key = ((transaction.get("payload") or {}).get("managed_deployment_jobs") or {}).get(operation)
        if key:
            from eimemory.governance.evolution.code_deployment_job import managed_validation_report
            native_receipt, native_transport = managed_validation_report(key, "receipt", heartbeat=lambda: None)
            if (native_receipt != result.get("receipt") or native_transport["exit_status"] != 0
                or native_transport["artifact_digest"] != result.get("validation_artifact_digest")):
                raise ValueError("deployment_job_native_receipt_validation_changed")
        from eimemory.governance.release.deployment_receipt import inspect_immutable_deployment
        target = str(transaction["candidate_commit"] if operation == "deploy" else transaction.get("prior_commit") or transaction["base_commit"])
        receipt = result.get("receipt") if isinstance(result.get("receipt"), Mapping) else {}
        from eimemory.governance.release.evidence_contract import verified_deployment_receipt_identity, same_scope
        record = runtime.store.get_by_id(str(receipt.get("promotion_request_id") or ""), scope=ScopeRef.from_dict(_transaction_scope(transaction)))
        identity = verified_deployment_receipt_identity(record) if record is not None else None
        actual = inspect_immutable_deployment(runtime, scope=_transaction_scope(transaction), repo=_trusted_root(),
            current_link=policy["deployment"]["current_link"], health_url=policy["deployment"]["health_url"],
            expected_commit=target, transaction_id=str(transaction["transaction_id"]) if operation == "deploy" else "")
        if (actual.get("ok") is not True or result.get("commit") != target
            or result.get("verifier_commit") != target or result.get("verifier_exit") != 0
            or result.get("receipt_digest") != digest_json(receipt)
            or receipt.get("ok") is not True or receipt.get("commit") != target
            or not receipt.get("promotion_request_id")
            or identity is None or identity.commit != target or identity.version != result.get("version")
            or not same_scope(record.scope if record is not None else None, _transaction_scope(transaction))
            or (operation == "deploy" and (receipt.get("strict_transaction") is not True
                or receipt.get("transaction_id") != transaction["transaction_id"]
                or actual.get("deployment_receipt_digest") != result.get("receipt_digest")))):
            raise ValueError("deployment_job_physical_receipt_readback_failed")

    def run_managed_installer(self, runtime, *, transaction, policy, operation, job_key):
        """Called only by the independent job after closing all DB handles.

        Storage quiescence and its normal recovery remain inside the original
        installer. No transaction heartbeat writes through the migration cut.
        """
        installer = _trusted_root() / "deploy" / "install_immutable_release.sh"
        if sha256(installer.read_bytes()).hexdigest() != str(policy["deployment"]["installer_digest"]):
            return {"ok": False, "commit": "", "receipt_digest": "", "reason": "installer_digest_mismatch"}
        target = str(transaction["candidate_commit"] if operation == "deploy" else transaction.get("prior_commit") or transaction["base_commit"])
        env = (_deployment_environment(runtime, transaction=transaction,
            verification_receipt_digests=sorted(transaction["payload"]["verification_receipt_digests"]),
            observation_deadline=transaction["observation_deadline"], lineage=_code_evolution_lineage(transaction))
            if operation == "deploy" else _owner_effect_environment(runtime, transaction))
        env["EIMEMORY_RUNTIME_TRANSITION_JOB"] = job_key
        exit_status, output = _run_bounded_process(["bash", str(installer), target],
            cwd=_trusted_root(), env=env, heartbeat=lambda: None)
        from eimemory.governance.evolution.code_deployment_job import JOBS_ROOT, _exclusive_blob
        _exclusive_blob(JOBS_ROOT / job_key / "installer-output.bin", output)
        if exit_status != 0:
            return {"ok": False, "commit": "", "receipt_digest": "", "reason": "immutable_installer_failed",
                    "installer_exit": exit_status, "output_digest": sha256(output).hexdigest()}
        # This verifier executes the TARGET release's code and interpreter, not
        # this base controller's Runtime under a forged candidate identity.
        current = Path(policy["deployment"]["current_link"])
        release = current.resolve(strict=True)
        if release.name != target or release.parent.name != "releases":
            raise ValueError("deployment_job_current_release_mismatch")
        from eimemory.governance.evolution.code_deployment_job import managed_validation_report
        receipt, transport = managed_validation_report(job_key, 'receipt', heartbeat=lambda: None)
        if current.resolve(strict=True) != release:
            raise ValueError('deployment_job_current_release_changed')
        valid = (transport['exit_status'] == 0 and receipt.get('ok') is True
            and receipt.get('commit') == target and bool(receipt.get('promotion_request_id'))
            and (operation != 'deploy' or (receipt.get('strict_transaction') is True
                and receipt.get('transaction_id') == transaction['transaction_id'])))
        return {'ok': valid, 'commit': str(receipt.get('commit') or ''),
            'version': str(receipt.get('version') or ''), 'receipt_digest': digest_json(receipt) if valid else '',
            'receipt': receipt, 'verifier_commit': target, 'verifier_exit': transport['exit_status'],
            'validation_artifact_digest': transport['artifact_digest'], 'validation_native_transport': transport,
            'output_digest': sha256(output).hexdigest()}

    def run_post_resume_business(self, runtime, *, transaction, policy, job_key, heartbeat):
        # Fixed PID1 child executes target gates with ALL release source RO;
        # the installer's controller namespace must remain writable for staging.
        from eimemory.governance.evolution.code_deployment_job import managed_validation_report
        current = Path(policy['deployment']['current_link'])
        release = current.resolve(strict=True)
        if release.parent.name != 'releases' or release.name != transaction['candidate_commit']:
            raise ValueError('post_resume_current_release_mismatch')
        report, transport = managed_validation_report(job_key, 'post_resume', heartbeat=heartbeat)
        if current.resolve(strict=True) != release:
            raise ValueError('post_resume_current_release_changed')
        report['native_transport'] = transport
        if transport['exit_status'] != 0:
            report.update(ok=False, business_qualified=False)
        return report

    def cleanup(self, candidate):
        if candidate.root.exists():
            _run_git(_trusted_root(), "worktree", "remove", "--force", str(candidate.root))



def _maybe_offer_next_policy(transaction: Mapping[str, Any], policy: Mapping[str, Any]) -> dict[str, Any]:
    """Opt-in next-round policy issue after deploy+health (AUTO_ISSUE env)."""
    try:
        from eimemory.governance.evolution.code_automation_policy_issue import maybe_auto_issue_next_policy

        incident = policy.get("incident") if isinstance(policy.get("incident"), Mapping) else {}
        verification = policy.get("verification") if isinstance(policy.get("verification"), Mapping) else {}
        return maybe_auto_issue_next_policy(
            repo_root=str((policy.get("repository") or {}).get("root") or transaction.get("repository_root") or ""),
            incident_class=str(incident.get("class") or transaction.get("incident_class") or ""),
            detector_id=str(incident.get("detector_id") or ""),
            test_plan_id=str(verification.get("test_plan_id") or ""),
            effects_mode="all-disabled",
        )
    except Exception as exc:  # never break the success path
        return {"ok": False, "reason": f"auto_issue_failed:{type(exc).__name__}", "skipped": True}


def execute_code_evolution_effects(runtime: Any, *, transaction_id: str, owner_id: str) -> dict[str, Any]:
    policy_path = os.environ.get(CODE_AUTOMATION_POLICY_PATH_ENV) or str(CODE_AUTOMATION_POLICY_DEFAULT_PATH)
    return CodeEvolutionEffectOwner(
        runtime,
        owner_id=owner_id,
        adapter=ProductionEffectAdapter(),
        policy_loader=lambda: load_code_automation_policy(path=policy_path),
        policy_consumer=consume_code_automation_policy,
    ).execute(transaction_id)




def execute_code_evolution_rollback(runtime: Any, *, transaction_id: str, owner_id: str) -> dict[str, Any]:
    policy_path = os.environ.get(CODE_AUTOMATION_POLICY_PATH_ENV) or str(CODE_AUTOMATION_POLICY_DEFAULT_PATH)
    return CodeEvolutionEffectOwner(
        runtime,
        owner_id=owner_id,
        adapter=ProductionEffectAdapter(),
        policy_loader=lambda: load_code_automation_policy(path=policy_path),
        policy_consumer=consume_code_automation_policy,
    ).execute_rollback(transaction_id)


def sample_code_evolution_observation(
    runtime: Any,
    *,
    transaction: Mapping[str, Any],
    observed_at: str = "",
) -> dict[str, Any]:
    """Build one bounded sample from live receipt and L5 reader authorities."""

    from eimemory.governance.release.evidence_contract import current_release_identity, release_identity_payload
    from eimemory.governance.l5.l5_reader import build_l5_effective_report
    from eimemory.governance.evolution.code_evolution_observation import observation_phase, parse_observation_time
    from eimemory.governance.evolution.code_evolution_provider_authority import (
        resolve_provider_authority, transaction_provider_authority, verify_provider_authority,
    )
    from eimemory.governance.release.deployment_receipt import inspect_immutable_deployment

    checked_at = utc_now()
    scope = _transaction_scope(transaction)
    profile_key = str(transaction.get("profile_key") or "").strip()
    if not profile_key:
        return {"ok": False, "reason": "observation_profile_required"}
    expected_commit = str(transaction.get("deployed_commit") or transaction.get("candidate_commit") or "")
    payload = transaction.get("payload") if isinstance(transaction.get("payload"), Mapping) else {}
    if (payload.get("managed_deployment_jobs") or {}).get("deploy"):
        from eimemory.governance.evolution.code_deployment_job import observation_completion_error
        error = observation_completion_error(transaction)
        if error:
            return {"ok": False, "reason": error, "hard_failure": True}
    phase_start = str(transaction.get("observation_started_at") or checked_at)
    if payload.get("observation_anchor_pending") is True and not payload.get("observation_samples"):
        phase_start = checked_at
    phase = max(
        0,
        observation_phase(
            parse_observation_time(phase_start),
            parse_observation_time(checked_at),
        ),
    )
    # Phases classify coverage, not measurement identity. Repeated watch ticks
    # within (for example) the 24h phase must still record health changes.
    sample_key = f"phase-{phase}:{checked_at}"
    try:
        release = current_release_identity(runtime, scope)
        authority = transaction_provider_authority(transaction)
        provider_scope = scope
        if authority is not None:
            authority = verify_provider_authority(runtime, authority, owner_scope=scope, profile_key=profile_key)
            provider_scope = authority['provider_scope']
        # Match the official readiness façade: pass the runtime capability
        # catalog so lineage attestation can re-verify under the same contract
        # release-closure recorded (including legacy_compatibility fallback).
        # Omitting the catalog made current-release-bound drills fail observation
        # with current_lineage_incompatible while CLI l5-readiness stayed green.
        report = build_l5_effective_report(
            runtime,
            scope=scope,
            runtime_scope=provider_scope,
            profile_key=profile_key,
            reader_mode="v3",
            persist=False,
            repo_root=str(_trusted_root()),
            limit=500,
            catalog=getattr(runtime, "capability_catalog", None),
        )
        provider = resolve_provider_authority(
            runtime,
            owner_scope=scope,
            checked_at=checked_at,
            probe=True,
            snapshot=authority,
        )
        from eimemory.governance.evolution.controlled_verification_evolution import (
            is_current_release_bound_drill,
            official_current_release_deployment_digest,
        )
        bound_drill = is_current_release_bound_drill(transaction)
        deployment = inspect_immutable_deployment(
            runtime,
            scope=scope,
            repo=_trusted_root(),
            current_link=default_deployment_current_link(),
            health_url=default_deployment_health_url(),
            expected_commit=expected_commit,
            # A current-release-bound drill reuses the official live receipt
            # rather than inventing a promotion request for this transaction.
            transaction_id="" if bound_drill else str(transaction.get("transaction_id") or ""),
        )
    except Exception as exc:
        return {"ok": False, "reason": f"observation_authority_unavailable:{type(exc).__name__}"}
    if release is None:
        return {"ok": False, "reason": "observation_release_identity_unavailable"}
    release_payload = release_identity_payload(release)
    semantic_correct, report_measure = _l5_observation_semantics(report, transaction)
    live_advertisement_digest = str(provider.get("advertisement_digest") or "")
    expected_advertisement_digest = str(transaction.get("advertisement_digest") or "")
    provider_error = _live_provider_authority_error(runtime, transaction, provider)
    provider_ok = not provider_error
    receipt_digest = str(deployment.get("deployment_receipt_digest") or "")
    if bound_drill:
        official_receipt = official_current_release_deployment_digest(
            runtime, scope, expected_commit=expected_commit
        )
        receipt_digest = str(official_receipt.get("digest") or "") if official_receipt.get("ok") is True else ""
    health_ok = (
        release.commit == expected_commit
        and semantic_correct
        and provider_ok
        and deployment.get("ok") is True
        and (not bound_drill or (len(receipt_digest) == 64 and all(char in "0123456789abcdef" for char in receipt_digest)))
    )
    try:
        from eimemory.governance.evolution.code_evolution_observation import native_observation_clock
        clock = native_observation_clock()
    except (ImportError, OSError, RuntimeError, ValueError) as exc:
        return {"ok": False, "reason": "observation_clock_unavailable:" + type(exc).__name__, "hard_failure": True}
    checked_at = clock["wall_utc"]
    phase = max(0, observation_phase(parse_observation_time(phase_start), parse_observation_time(checked_at)))
    sample_key = f"phase-{phase}:{checked_at}"
    return {
        "sample_key": sample_key,
        "observed_at": checked_at,
        "claimed_observed_at": str(observed_at or ""),
        "clock": clock,
        "commit": release.commit,
        "release_identity": digest_json(release_payload),
        "service_health": {"release_commit_matches": release.commit == expected_commit, "l5_semantics_correct": semantic_correct, "provider_live": provider_ok, "deployment_live": deployment.get("ok") is True},
        # Preserve the immutable proposal coordinate; record refreshed liveness
        # separately so the observation writer does not confuse TTL with drift.
        "provider_advertisement_digest": expected_advertisement_digest,
        "live_provider_advertisement_digest": live_advertisement_digest,
        "provider_authority_error": provider_error,
        "deployment_receipt_digest": receipt_digest,
        "incident_measure": report_measure,
        "health_ok": health_ok,
        "incident_regressed": not semantic_correct,
        "hard_failure": release.commit != expected_commit or not provider_ok or deployment.get("ok") is not True,
    }


def _observation_provenance(value: Mapping[str, Any]) -> dict[str, Any] | None:
    """Normalize explicit ledger source facts without inventing negatives."""

    from eimemory.contracts.code_incident_provenance import qualification_provenance
    value = qualification_provenance(value)
    origin = value.get("origin")
    if not isinstance(origin, str) or origin not in {
        "system_detector", "user_reported", "manual_bootstrap", "controlled_drill",
    }:
        return None
    result: dict[str, Any] = {"origin": origin}
    # Retain detector so qualifying_origin() can recognize controlled drills.
    # Dropping it made every drill look non-qualifying and forced a false
    # incident_not_system_originated expectation during observation.
    detector = value.get("detector")
    if isinstance(detector, str) and detector.strip():
        result["detector"] = detector.strip()
    for field in ("known_before_detection", "prior_user_reported", "manual_bootstrap"):
        raw = value.get(field)
        if field not in value:
            return None
        if raw is None:
            result[field] = None
            continue
        if type(raw) not in {bool, int} or raw not in (0, 1):
            return None
        result[field] = bool(raw)
    return result



def _controlled_drill_maturity_pending(
    report: Mapping[str, Any],
    transaction: Mapping[str, Any],
) -> bool:
    """True when control-plane degradation is only new-binding maturity lag.

    Changing a hashed code.implementation source mints a new binding. Catalog
    incubation can revalidate that binding while projected maturity is still
    ``evaluated`` (below the profile ``reliable`` gate). Product L5 correctly
    stays incomplete, but a current-release controlled drill must still be
    allowed to observe provider/catalog/lineage health; otherwise binding
    churn deadlocks observation on ``raw_control_plane_not_ready``.
    """

    if str(transaction.get("origin") or "") != "controlled_drill":
        return False
    if str(transaction.get("capability_id") or "") != "code.implementation":
        return False
    assessment = report.get("assessment") if isinstance(report.get("assessment"), Mapping) else {}
    gaps = assessment.get("gaps")
    if not isinstance(gaps, list) or not gaps:
        return False
    binding = str(transaction.get("binding_id") or "")
    for item in gaps:
        if not isinstance(item, Mapping):
            return False
        if item.get("reason") != "projected_maturity_below_profile_requirement":
            return False
        if item.get("capability_id") != "code.implementation":
            return False
        if item.get("capability_revision_id") not in (None, "", "code.implementation:v2"):
            if item.get("capability_revision_id") != transaction.get("revision_id"):
                return False
        provider_binding = str(item.get("provider_binding_id") or "")
        if binding and provider_binding and provider_binding != binding:
            return False
        if item.get("required_maturity") != "reliable":
            return False
        if str(item.get("actual_maturity") or "") not in {"evaluated", "discovered", "proposed"}:
            return False
    return True


def _l5_observation_semantics(
    report: Mapping[str, Any],
    transaction: Mapping[str, Any],
) -> tuple[bool, dict[str, Any]]:
    """Verify operational observation, separately from autonomous L5 credit.

    A known/user-reported repair can be healthy while remaining nonqualifying
    for product L5. Accept only its exact ledger-bound source gaps; never hide
    them, infer unknown provenance, or soften any health/evidence requirement.
    """

    code = report.get("code_evolution") if isinstance(report.get("code_evolution"), Mapping) else {}
    axes = report.get("axes") if isinstance(report.get("axes"), Mapping) else {}
    evidence = report.get("transaction_evidence") if isinstance(report.get("transaction_evidence"), Mapping) else {}
    assessment = report.get("assessment") if isinstance(report.get("assessment"), Mapping) else {}
    deployment = assessment.get("deployment_assurance") if isinstance(assessment.get("deployment_assurance"), Mapping) else {}
    # Portable capability evidence may explicitly leave the deployment axis
    # neutral. The sampler independently requires the exact transaction's
    # strict receipt and live immutable deployment; neutral is not that proof.
    deployment_axis_acceptable = axes.get("deployment_assurance") == "ready" or (
        axes.get("deployment_assurance") == "neutral"
        and deployment.get("required") is False
        and deployment.get("blocking") is False
        and "ok" in deployment
        and deployment["ok"] is None
    )
    transaction_id = str(transaction.get("transaction_id") or "").strip()
    profile_key = str(transaction.get("profile_key") or "").strip()
    raw_gaps = report.get("gaps")
    gaps = [str(item) for item in raw_gaps] if isinstance(raw_gaps, list) else []
    allowed_gaps = {
        "terminal_receipt_unbound",
        "transaction_evidence_unverified",
        "no_qualifying_terminal_receipt",
        "nonterminal_transaction_exists",
        "observation_not_valid",
    }
    maturity_pending = _controlled_drill_maturity_pending(report, transaction)
    if maturity_pending:
        # Observation credit only; product completion still requires reliable
        # maturity and a sedimented terminal.
        allowed_gaps = set(allowed_gaps)
        allowed_gaps.add("raw_control_plane_not_ready")
    provenance = _observation_provenance(transaction)
    reported_provenance = _observation_provenance(evidence)
    effective_provenance = provenance
    managed_required = ("managed_incident_proof" in transaction or "managed_incident_proof" in evidence
        or transaction.get("schema_version", transaction.get("transaction_schema_version")) == "code_evolution_transaction.v4"
        or report.get("schema") == "l5.reader.v5"
        or any(field in report for field in ("qualification_domain", "qualification_key_semantics",
            "global_provenance", "managed_provenance")))
    managed_verified = not managed_required
    if managed_required:
        try:
            from eimemory.contracts.managed_code_incident_proof import DOMAIN, KEY_SEMANTICS, FIELDS, SCOPE_FIELDS
            from eimemory.governance.evolution.managed_code_incident_proof import qualification_evidence
            qualified = qualification_evidence(transaction)
            effective_provenance = _observation_provenance({
                "origin": transaction.get("origin"), **qualified["facts"]})
            managed_verified = (
                qualified["qualification_domain"] == DOMAIN
                and report.get("qualification_domain") == DOMAIN
                and report.get("qualification_key_semantics") == KEY_SEMANTICS
                and report.get("global_provenance") == qualified["global_facts"]
                and report.get("managed_provenance") == qualified["facts"]
                and qualified["snapshot"] == transaction.get("managed_incident_proof")
                and evidence.get("managed_incident_proof") == qualified["snapshot"]
                and evidence.get("transaction_schema_version") == "code_evolution_transaction.v4"
                and all(field in evidence and field in transaction
                    and evidence[field] == transaction[field] for field in FIELDS)
                and all(field in transaction and evidence.get(field) == transaction[field]
                    for field in (*SCOPE_FIELDS, "incident_id", "incident_digest", "detector"))
                and provenance is not None
                and {field: provenance[field] for field in FIELDS} == qualified["global_facts"]
            )
        except (ImportError, KeyError, TypeError, ValueError, RuntimeError, OSError):
            managed_verified = False
    provenance_gap_names = {
        "manual_bootstrap_nonqualifying", "incident_known_before_system_detection",
        "incident_not_system_originated", "incident_prior_knowledge_unproven",
        "incident_not_user_reported_unproven",
        'incident_not_manual_bootstrap_unproven',
    }
    expected_provenance_gaps: set[str] = set()
    if effective_provenance is not None:
        if effective_provenance["manual_bootstrap"] is None:
            expected_provenance_gaps.add('incident_not_manual_bootstrap_unproven')
        elif effective_provenance["manual_bootstrap"]:
            expected_provenance_gaps.add("manual_bootstrap_nonqualifying")
        if effective_provenance["known_before_detection"]:
            expected_provenance_gaps.update({
                "incident_known_before_system_detection", "incident_prior_knowledge_unproven",
            })
        elif effective_provenance['known_before_detection'] is None:
            expected_provenance_gaps.add('incident_prior_knowledge_unproven')
        from eimemory.contracts.code_incident_provenance import qualifying_origin
        if effective_provenance["prior_user_reported"] or not qualifying_origin(effective_provenance):
            expected_provenance_gaps.add("incident_not_system_originated")
        if effective_provenance["prior_user_reported"]:
            expected_provenance_gaps.add("incident_not_user_reported_unproven")
        elif effective_provenance['prior_user_reported'] is None:
            expected_provenance_gaps.add('incident_not_user_reported_unproven')
    allowed_gaps |= expected_provenance_gaps
    checks = {
        "schema": (report.get("schema"), report.get("schema_version")) == (
            ("l5.reader.v5", "l5_readiness.v5") if managed_required else ("l5.reader.v4", "l5_readiness.v4"))
        and report.get("report_type") == "l5_readiness_report"
        and report.get("reader_mode") == "v3",
        "profile": bool(profile_key) and str(report.get("profile_key") or "") == profile_key,
        "expected_incomplete": report.get("ok") is False
        and report.get("product_l5_complete") is False
        and report.get("completion_status") == "incomplete"
        and report.get("status") == "incomplete",
        "control_plane": (
            report.get("control_plane_ok") is True
            and report.get("control_plane_status") == "ready"
            and axes.get("capability_ready") is True
            and axes.get("adapter_ready") is True
            and deployment_axis_acceptable
        ) or (
            # Binding-churn drills: provider/catalog/lineage already prove the
            # live path; maturity lag alone must not deadlock observation.
            maturity_pending
            and axes.get("adapter_ready") is True
            and deployment_axis_acceptable
            and code.get("provider_ready") is True
            and code.get("catalog_ready") is True
            and code.get("advertisement_fresh") is True
        ),
        "provider_catalog": code.get("provider_ready") is True
        and code.get("catalog_ready") is True
        and code.get("advertisement_fresh") is True,
        "lineage": code.get("current_lineage_compatible") is True,
        "transaction_provenance": provenance is not None and reported_provenance == provenance,
        "managed_provenance": managed_verified,
        "transaction_identity": isinstance(transaction.get("current_state"), str)
        and transaction.get("current_state") in {
            "DEPLOY_INTENT", "DEPLOYED_VERIFIED", "HEALTHY", "OBSERVING",
        } and all(
            field in transaction and field in evidence and transaction[field] == evidence[field]
            for field in ("profile_key", "current_state", "base_commit", "candidate_commit", "deployed_commit")
        ),
        "current_transaction_pending_only": bool(transaction_id)
        and str(evidence.get("transaction_id") or "") == transaction_id
        and evidence.get("nonterminal") is True
        and evidence.get("quarantined") is not True
        and code.get("transaction_verified") is False
        and "nonterminal_transaction_exists" in gaps,
        "gaps_incident_specific": bool(gaps)
        and not (set(gaps) - allowed_gaps)
        and (set(gaps) & provenance_gap_names) == expected_provenance_gaps
        and list(code.get("gaps") or ()) == gaps,
    }
    correct = all(checks.values())
    return correct, {
        "schema": str(report.get("schema") or ""),
        "schema_version": str(report.get("schema_version") or ""),
        "status": str(report.get("status") or ""),
        "gaps": gaps,
        "checks": checks,
        "incident_specific_semantics": correct,
        "digest": digest_json(report),
    }


def read_code_evolution_external_state(
    runtime: Any,
    *,
    transaction: Mapping[str, Any],
) -> dict[str, Any]:
    """Read typed Git/deployment state for intent reconciliation only."""

    state = str(transaction.get("current_state") or "")
    root = Path(str(transaction.get("repository_root") or ""))
    if root.resolve() != _trusted_root().resolve():
        return {}
    base = str(transaction.get("base_commit") or "")
    candidate_commit = str(transaction.get("candidate_commit") or "")
    if state == "COMMIT_INTENT":
        transaction_id = str(transaction.get("transaction_id") or "")
        if _SAFE_TRANSACTION.fullmatch(transaction_id) is None:
            return {}
        worktree = _trusted_root() / ".worktrees" / f"code-evolution-{transaction_id}"
        if not worktree.exists():
            return {
                "candidate_commit": "",
                "base_commit": base,
                "parent": "",
                "tree_matches": False,
                "transaction_trailer_matches": False,
                "detached_worktree_exact": False,
            }
        try:
            head = _git(worktree, "rev-parse", "HEAD")
            proposal = _proposal(transaction)
            test_plan = proposal.get("test_plan") if isinstance(proposal.get("test_plan"), Mapping) else {}
            plan = protected_test_plan(str(test_plan.get("id") or ""))
            paths = plan.allowed_files if plan is not None else ()
            tree_matches = bool(paths) and _complete_worktree_digest(worktree) == str(transaction.get("candidate_tree_digest") or "")
            if head == base:
                return {
                    "candidate_commit": "",
                    "base_commit": base,
                    "parent": "",
                    "tree_matches": tree_matches,
                    "transaction_trailer_matches": False,
                    "detached_worktree_exact": tree_matches,
                }
            message = _git(worktree, "show", "-s", "--format=%B", head)
            return {
                "candidate_commit": head,
                "base_commit": base,
                "parent": _git(worktree, "rev-parse", f"{head}^"),
                "tree_matches": tree_matches,
                "transaction_trailer_matches": f"Code-Evolution-Transaction: {transaction_id}" in message,
                "detached_worktree_exact": True,
            }
        except (OSError, subprocess.CalledProcessError, UnicodeError, ValueError):
            return {}
    if state == "PUSH_INTENT":
        try:
            remote_line = _git(_trusted_root(), "ls-remote", "--heads", _trusted_remote(), f"refs/heads/{_trusted_branch()}")
        except (OSError, subprocess.CalledProcessError, UnicodeError):
            return {}
        return {
            "remote_sha": remote_line.split()[0] if remote_line else "",
            "candidate_commit": candidate_commit,
            "base_commit": base,
        }
    if state in {"DEPLOY_INTENT", "ROLLBACK_INTENT"}:
        from eimemory.governance.release.deployment_receipt import inspect_immutable_deployment
        from eimemory.governance.evolution.code_deployment_job import _bound_request, job_state

        operation = "deploy" if state == "DEPLOY_INTENT" else "rollback"
        binding = _bound_request(transaction, operation)
        managed = job_state(*binding) if binding else None
        def observed(value):
            if binding:
                value["_managed_job_read"] = {"job_key": binding[0], "state": state,
                    "state_version": transaction.get("state_version")}
            return value

        prior = str(transaction.get("prior_commit") or base)
        expected = candidate_commit if state == "DEPLOY_INTENT" else prior
        deployment = inspect_immutable_deployment(
            runtime,
            scope=_transaction_scope(transaction),
            repo=_trusted_root(),
            current_link=default_deployment_current_link(),
            health_url=default_deployment_health_url(),
            expected_commit=expected,
            transaction_id=str(transaction.get("transaction_id") or "") if state == "DEPLOY_INTENT" else "",
        )
        current_commit = str(deployment.get("current_commit") or "")
        storage_state = _storage_release_state(runtime)
        if (managed and managed.get("pending") is True
            and managed["native_state"].get("ActiveState") not in {"active", "activating", "deactivating"}
            and not (current_commit == expected and deployment.get("ok") is True)):
            # A stopped/lost job without a native result is a visible unknown
            # effect, not a retryable clean-prior deployment or infinite wait.
            return observed({"managed_job_unknown": managed, "current_commit": current_commit})
        if state == "DEPLOY_INTENT":
            return observed({
                "current_commit": current_commit,
                "candidate_commit": candidate_commit,
                "prior_commit": prior,
                "deployment_receipt_valid": deployment.get("receipt_valid") is True,
                "deployment_receipt_digest": str(deployment.get("deployment_receipt_digest") or ""),
                "deployment_version": str(deployment.get("deployment_version") or ""),
                "storage_release_marker": (
                    "committed"
                    if storage_state == "clean" and current_commit == candidate_commit
                    else "clean_prior"
                    if storage_state == "clean" and current_commit == prior
                    else "unknown"
                ),
                "health_ok": deployment.get("health_ok") is True and deployment.get("tree_valid") is True,
            })
        return observed({
            "current_commit": current_commit,
            "prior_commit": prior,
            "receipt_valid": current_commit == prior and deployment.get("tree_valid") is True
                and _exact_owner_receipt_present(runtime, transaction, prior),
            "health_ok": deployment.get("health_ok") is True,
            "storage_clean": storage_state == "clean",
        })
    return {}


def _exact_owner_receipt_present(runtime, transaction, commit):
    from eimemory.governance.release.evidence_contract import verified_deployment_receipt_identity, same_scope
    scope = ScopeRef.from_dict(_transaction_scope(transaction))
    records = runtime.store.list_records(kinds=["promotion_request"], scope=scope, status="deployed", limit=50)
    return any(same_scope(getattr(record, "scope", None), scope)
               and (identity := verified_deployment_receipt_identity(record)) is not None
               and identity.commit == commit for record in records)


def _storage_release_state(runtime: Any) -> str:
    """Return clean only when every durable storage-transaction marker is absent."""

    root = getattr(getattr(runtime, "store", runtime), "root", None)
    if root is None:
        return "unknown"
    marker = Path(root) / "state" / "storage-release-transaction.json"
    candidates = (
        marker,
        marker.with_name(f".{marker.name}.clearing"),
        marker.with_name(f".{marker.name}.recovery"),
    )
    try:
        for path in candidates:
            try:
                metadata = path.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(metadata.st_mode):
                return "unknown"
            return "in_progress"
    except OSError:
        return "unknown"
    return "clean"


def _strict_receipt_exists(runtime: Any, transaction: Mapping[str, Any]) -> bool:
    from eimemory.governance.release.deployment_receipt import strict_code_evolution_receipt_error

    record_store = getattr(runtime, "store", runtime)
    records = record_store.list_records_by_meta_value(
        kinds=["promotion_request"],
        scope=_transaction_scope(transaction),
        meta_key="transaction_id",
        meta_value=str(transaction.get("transaction_id") or ""),
        status="deployed",
        limit=10,
    ) or []
    runtime_authority = runtime if hasattr(runtime, "store") else type("RuntimeAuthority", (), {"store": record_store})()
    return any(
        strict_code_evolution_receipt_error(
            runtime_authority,
            scope=ScopeRef.from_dict(_transaction_scope(transaction)),
            record=record,
            deployed_commit=str(transaction.get("candidate_commit") or ""),
        )
        == ""
        for record in records
    )


def _proposal(transaction: Mapping[str, Any]) -> Mapping[str, Any]:
    payload = transaction.get("payload") if isinstance(transaction.get("payload"), Mapping) else {}
    return payload.get("payload") if isinstance(payload.get("payload"), Mapping) else payload


def _deployment_pending(transaction_id, evidence, transaction):
    return {"ok": True, "applied": False, "pending": True,
            "blocked_reason": "managed_deployment_job_awaiting_reconciliation",
            "transaction_id": transaction_id, "transaction": transaction or {}, "deployment_job": dict(evidence)}


def _blocked(transaction_id: str, reason: str, transaction: Mapping[str, Any] | None = None) -> dict[str, Any]:
    return {"ok": False, "applied": False, "blocked_reason": str(reason), "transaction_id": transaction_id, "transaction": dict(transaction or {})}


def _candidate_release_landed(transaction: Mapping[str, Any], deployment_evidence: Mapping[str, Any]) -> bool:
    """True only when the candidate became the live release, not merely pushed."""

    candidate = str(transaction.get("candidate_commit") or "")
    if _HEX40.fullmatch(candidate) is None:
        return False
    if str(transaction.get("deployed_commit") or "") == candidate:
        return True
    payload = transaction.get("payload") if isinstance(transaction.get("payload"), Mapping) else {}
    if payload.get("candidate_pushed_and_deployed") is True:
        return True
    evidence = deployment_evidence if isinstance(deployment_evidence, Mapping) else {}
    if evidence.get("ok") is True:
        return True
    for key in ("commit", "deployed_commit"):
        if str(evidence.get(key) or "") == candidate:
            return True
    return False


def _cleanup_recovered_worktree(transaction: Mapping[str, Any]) -> None:
    transaction_id = str(transaction.get("transaction_id") or "")
    if _SAFE_TRANSACTION.fullmatch(transaction_id) is None:
        return
    worktree = _trusted_root() / ".worktrees" / f"code-evolution-{transaction_id}"
    if worktree.exists() and not worktree.is_symlink():
        _run_git(_trusted_root(), "worktree", "remove", "--force", str(worktree))


def _live_proposal_authority_error(runtime: Any, transaction: Mapping[str, Any]) -> str:
    from eimemory.governance.evolution.code_evolution_provider_authority import (
        resolve_provider_authority, transaction_provider_authority,
    )

    proposal = _proposal(transaction)
    response = proposal.get("response") if isinstance(proposal.get("response"), Mapping) else None
    if response is None or digest_json(response) != str(transaction.get("proposal_digest") or ""):
        return "code_evolution_proposal_digest_stale"
    try:
        live = resolve_provider_authority(
            runtime,
            owner_scope=_transaction_scope(transaction),
            checked_at=utc_now(),
            probe=True,
            snapshot=transaction_provider_authority(transaction),
        )
    except Exception as exc:
        return f"code_evolution_provider_authority_unavailable:{type(exc).__name__}"
    return _live_provider_authority_error(runtime, transaction, live)


def _dynamic_patch_authority_error(runtime: Any, transaction: Mapping[str, Any],
    *, policy: Mapping[str, Any] | None = None) -> str:
    """Always recheck known-gap evidence, including non-production test owners."""
    from eimemory.governance.evolution.code_evolution_dynamic_context import (
        INCIDENT_CLASS, dynamic_patch_proposal_authority_error,
    )
    from eimemory.models.records import ScopeRef

    # Check the durable ledger's class as well: deleting the proposal incident
    # cannot turn a gap transaction into an unchecked legacy transaction.
    proposal = _proposal(transaction)
    incident = proposal.get("incident") if isinstance(proposal.get("incident"), Mapping) else {}
    if transaction.get("incident_class") != INCIDENT_CLASS and incident.get("incident_class") != INCIDENT_CLASS:
        return ""
    if incident.get("incident_class") != INCIDENT_CLASS:
        return "dynamic_patch_durable_incident_mismatch"
    if policy is not None:
        context = proposal.get("dynamic_capability_context")
        if isinstance(context, Mapping) and context.get("policy_digest") != policy.get("policy_digest"):
            return "dynamic_patch_durable_policy_mismatch"
    try:
        return dynamic_patch_proposal_authority_error(runtime, proposal,
            scope=ScopeRef.from_dict(_transaction_scope(transaction)))
    except Exception:
        return "dynamic_patch_durable_context_unavailable"


def _live_provider_authority_error(
    runtime: Any, transaction: Mapping[str, Any], live: Mapping[str, Any],
) -> str:
    """Require original authority and current liveness, not identical TTL ads."""

    from eimemory.governance.l5.l5_reader import _historical_advertisement_evidence_error
    from eimemory.governance.evolution.code_evolution_provider_authority import (
        transaction_provider_authority, verify_provider_authority,
    )

    provider_scope = _transaction_scope(transaction)
    try:
        authority = transaction_provider_authority(transaction)
        if authority is not None:
            authority = verify_provider_authority(runtime, authority, owner_scope=provider_scope)
            if live.get('capability_authority') != authority:
                return 'code_evolution_provider_authority_mismatch'
            provider_scope = authority['provider_scope']
    except (TypeError, ValueError, RuntimeError):
        return 'code_evolution_provider_authority_unverified'

    expected = {
        "implementation_digest": str(transaction.get("implementation_digest") or ""),
        "catalog_case_id": str(transaction.get("catalog_case_id") or ""),
        "catalog_snapshot_digest": str(transaction.get("catalog_snapshot_digest") or ""),
    }
    if (
        live.get("ok") is not True
        or live.get("advertisement_fresh") is not True
        or _HEX64.fullmatch(str(live.get("advertisement_digest") or "")) is None
        or any(not value or str(live.get(field) or "") != value for field, value in expected.items())
    ):
        return "code_evolution_live_proposal_authority_mismatch"
    return _historical_advertisement_evidence_error(
        getattr(runtime, "capabilities", None), transaction_row=transaction,
        runtime_scope=provider_scope, capability_scope="global",
        runtime=runtime,
    )


def _trusted_python() -> Path:
    preferred = _trusted_root() / ".venv" / "bin" / "python"
    candidate = preferred if preferred.is_file() else Path(sys.executable).resolve()
    if not candidate.is_absolute() or not candidate.name.startswith("python") or not os.access(candidate, os.X_OK):
        raise ValueError("trusted_python_unavailable")
    return candidate


def _verification_runtime_mounts(argv: Sequence[str]) -> list[tuple[Path, Path]]:
    """Expose only the trusted Python installation hidden by private mounts.

    A repository venv may point at a uv/pyenv installation under the user's
    home. Masking that home must not make the signed verifier argv disappear.
    Resolve the base installation using isolated, site-free interpreter code;
    bind only that installation, never the surrounding home or credentials.
    """
    if not argv or not Path(argv[0]).is_absolute():
        return []  # Production argv is independently checked by its test plan.
    executable = Path(argv[0])
    if executable != _trusted_python():
        raise ValueError("verification_python_identity_mismatch")
    probe = subprocess.run(
        [str(executable), "-I", "-S", "-B", "-c",
         "import json,sys;print(json.dumps({'base_prefix':sys.base_prefix,"
         "'base_executable':getattr(sys,'_base_executable',sys.executable)}))"],
        env=_verification_environment(), capture_output=True, check=True, timeout=10,
    )
    if len(probe.stdout) > 65536:
        raise ValueError("verification_python_metadata_invalid")
    metadata = json.loads(probe.stdout)
    prefix = Path(metadata["base_prefix"]).resolve(strict=True)
    binary = executable.resolve(strict=True)
    if not prefix.is_dir() or not binary.is_relative_to(prefix) or prefix == Path(prefix.anchor):
        raise ValueError("verification_python_prefix_invalid")
    hidden = (Path.home().resolve(), Path("/etc/eimemory"), Path("/var/lib/eimemory"), Path("/tmp"))
    if any(prefix == root or root.is_relative_to(prefix) for root in hidden):
        raise ValueError("verification_python_prefix_not_isolated")
    aliases = {prefix, Path(metadata["base_executable"]).parent.parent}
    if executable.is_symlink():
        target = executable.readlink()
        if not target.is_absolute():
            target = executable.parent / target
        aliases.add(target.parent.parent)
    mounts = []
    for alias in sorted(aliases, key=str):
        if not any(alias.is_relative_to(root) for root in hidden):
            continue
        if not alias.is_absolute() or alias.resolve(strict=True) != prefix:
            raise ValueError("verification_python_alias_invalid")
        if any(alias.is_relative_to(root) for root in hidden):
            if alias in hidden:
                raise ValueError("verification_python_prefix_not_isolated")
            mounts.append((prefix, alias))
    return mounts


_PYTEST_SUMMARY_RE = re.compile(
    r"\b(?P<count>\d+)\s+(?P<kind>passed|failed|errors?|skipped)\b"
)


def _verification_workers() -> int:
    raw = str(os.environ.get("EIMEMORY_VERIFICATION_WORKERS") or "").strip()
    if raw:
        try:
            parsed = int(raw)
        except ValueError:
            parsed = 0
        if parsed > 0:
            return max(1, min(parsed, 16))
    return max(1, min(os.cpu_count() or 1, 8))


def _discover_verification_shards(
    candidate_root: Path,
    argv: Sequence[str],
    *,
    workers: int,
) -> list[list[str]]:
    if workers <= 1 or len(argv) < 5:
        return []
    tokens = [str(item) for item in argv]
    if "-m" not in tokens or "pytest" not in tokens:
        return []
    target = tokens[-1]
    if not target or target.startswith("-"):
        return []
    root_resolved = candidate_root.resolve()
    target_path = (candidate_root / target).resolve(strict=False)
    if not target_path.is_dir() or not target_path.is_relative_to(root_resolved):
        return []
    discovered: list[tuple[int, str]] = []
    for path in target_path.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        if not (path.name.startswith("test_") or path.name.endswith("_test.py")):
            continue
        resolved = path.resolve(strict=False)
        if not resolved.is_file() or not resolved.is_relative_to(target_path):
            continue
        rel = resolved.relative_to(root_resolved).as_posix()
        try:
            size = resolved.stat().st_size
        except OSError:
            size = 0
        discovered.append((size, rel))
    if len(discovered) < 2:
        return []
    discovered.sort(key=lambda item: (-item[0], item[1]))
    shard_count = min(workers, len(discovered))
    weights = [0] * shard_count
    buckets: list[list[str]] = [[] for _ in range(shard_count)]
    for size, rel in discovered:
        slot = min(range(shard_count), key=lambda idx: (weights[idx], idx))
        buckets[slot].append(rel)
        weights[slot] += max(1, size)
    prefix = tokens[:-1]
    return [prefix + sorted(bucket) for bucket in buckets if bucket]


def _parse_pytest_counts(output: bytes) -> tuple[int, int, int] | None:
    tail = output[-4096:].decode("utf-8", errors="replace")
    lines = [line.strip() for line in tail.splitlines() if line.strip()]
    for line in reversed(lines[-5:]):
        matches = list(_PYTEST_SUMMARY_RE.finditer(line))
        if not matches:
            continue
        passed = failed = skipped = 0
        for match in matches:
            count = int(match.group("count"))
            kind = match.group("kind")
            if kind == "passed":
                passed += count
            elif kind in {"failed", "error", "errors"}:
                failed += count
            elif kind == "skipped":
                skipped += count
        return passed, failed, skipped
    return None


def _build_sandbox_argv(
    *,
    sandbox: Path,
    scratch: Path,
    candidate_root: Path,
    runtime_mounts: Sequence[tuple[Path, Path]],
    argv: Sequence[str],
) -> list[str]:
    return [
        str(sandbox),
        "--die-with-parent",
        "--unshare-net",
        "--unshare-pid",
        "--new-session",
        "--ro-bind",
        "/",
        "/",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--bind",
        str(scratch),
        "/tmp",
        "--tmpfs",
        str(Path.home()),
        "--tmpfs",
        "/etc/eimemory",
        "--tmpfs",
        "/var/lib/eimemory",
        # Unix sockets remain usable through read-only mounts. Hide host brokers.
        "--tmpfs",
        "/run",
        *[item for source, target in runtime_mounts
          for item in ("--ro-bind", str(source), str(target))],
        "--chdir",
        str(candidate_root),
        "--",
        *[str(item) for item in argv],
    ]


def _verification_environment() -> dict[str, str]:
    return {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": "/tmp/home",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPYCACHEPREFIX": "/tmp/pycache",
        "TMPDIR": "/tmp/temp",
        "TMP": "/tmp/temp",
        "TEMP": "/tmp/temp",
        "XDG_CACHE_HOME": "/tmp/cache",
    }


def _git_environment() -> dict[str, str]:
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "GIT_TERMINAL_PROMPT": "0"}
    if os.environ.get("HOME"):
        env["HOME"] = str(os.environ["HOME"])
    author_name = (
        os.environ.get("EIMEMORY_GIT_AUTHOR_NAME")
        or os.environ.get("GIT_AUTHOR_NAME")
        or "eimemory-automation"
    ).strip() or "eimemory-automation"
    author_email = (
        os.environ.get("EIMEMORY_GIT_AUTHOR_EMAIL")
        or os.environ.get("GIT_AUTHOR_EMAIL")
        or "eimemory-automation@localhost"
    ).strip() or "eimemory-automation@localhost"
    committer_name = (
        os.environ.get("EIMEMORY_GIT_COMMITTER_NAME")
        or os.environ.get("GIT_COMMITTER_NAME")
        or author_name
    ).strip() or author_name
    committer_email = (
        os.environ.get("EIMEMORY_GIT_COMMITTER_EMAIL")
        or os.environ.get("GIT_COMMITTER_EMAIL")
        or author_email
    ).strip() or author_email
    env["GIT_AUTHOR_NAME"] = author_name
    env["GIT_AUTHOR_EMAIL"] = author_email
    env["GIT_COMMITTER_NAME"] = committer_name
    env["GIT_COMMITTER_EMAIL"] = committer_email
    return env


def _base_effect_environment(runtime: Any) -> dict[str, str]:
    env = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}
    from eimemory.contracts.user_control_plane import user_mode
    if user_mode():
        env['EIMEMORY_CONTROL_PLANE']='user'
    for key in ("DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR"):
        if os.environ.get(key):
            env[key] = str(os.environ[key])
    runtime_store = getattr(runtime, "store", runtime)
    root = getattr(runtime_store, "root", None)
    if root:
        env["EIMEMORY_ROOT"] = str(root)
    return env


def _owner_effect_environment(runtime, transaction):
    env = _base_effect_environment(runtime)
    scope = _transaction_scope(transaction)
    if any(not v.strip() for v in scope.values()):
        raise ValueError("deployment_owner_scope_required")
    env.update({"EIMEMORY_DEPLOY_SCOPE_" + name: scope[key] for key, name in
                (("tenant_id", "TENANT"), ("agent_id", "AGENT"), ("workspace_id", "WORKSPACE"), ("user_id", "USER"))})
    return env


def _deployment_environment(runtime: Any, *, transaction: Mapping[str, Any], verification_receipt_digests: Sequence[str], observation_deadline: str, lineage: Mapping[str, Any]) -> dict[str, str]:
    env = _owner_effect_environment(runtime, transaction)
    env.update(
        {
            "EIMEMORY_CODE_EVOLUTION_TRANSACTION_MODE": "1",
            "EIMEMORY_CODE_EVOLUTION_TRANSACTION_ID": str(transaction.get("transaction_id") or ""),
            "EIMEMORY_CODE_EVOLUTION_AUTHORIZATION_DIGEST": str(transaction.get("authorization_digest") or ""),
            "EIMEMORY_CODE_EVOLUTION_POLICY_DIGEST": str(transaction.get("policy_digest") or ""),
            "EIMEMORY_CODE_EVOLUTION_PATCH_DIGEST": str(transaction.get("patch_digest") or ""),
            "EIMEMORY_CODE_EVOLUTION_CANDIDATE_TREE_DIGEST": str(transaction.get("candidate_tree_digest") or ""),
            "EIMEMORY_CODE_EVOLUTION_VERIFICATION_RECEIPTS": ",".join(verification_receipt_digests),
            "EIMEMORY_CODE_EVOLUTION_OBSERVATION_DEADLINE": observation_deadline,
            "EIMEMORY_CODE_EVOLUTION_PROVIDER_DIGEST": str(transaction.get("implementation_digest") or ""),
            "EIMEMORY_CODE_EVOLUTION_LINEAGE_JSON": json.dumps(lineage, sort_keys=True, separators=(",", ":")),
        }
    )
    return env


def _code_evolution_lineage(transaction: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "ok": True,
        "compatible": True,
        "transaction_id": str(transaction.get("transaction_id") or ""),
        "authorization_digest": str(transaction.get("authorization_digest") or ""),
        "policy_digest": str(transaction.get("policy_digest") or ""),
        "patch_digest": str(transaction.get("patch_digest") or ""),
        "candidate_tree_digest": str(transaction.get("candidate_tree_digest") or ""),
        "provider_implementation_digest": str(transaction.get("implementation_digest") or ""),
        "deployed_commit": str(transaction.get("candidate_commit") or ""),
    }


def _transaction_scope(transaction: Mapping[str, Any]) -> dict[str, str]:
    return {field: str(transaction.get(field) or ("default" if field == "tenant_id" else "")) for field in ("tenant_id", "agent_id", "workspace_id", "user_id")}


def _registered_worktrees() -> frozenset[str]:
    output = _git(_trusted_root(), "worktree", "list", "--porcelain")
    return frozenset(
        str(Path(line.removeprefix("worktree ")).resolve())
        for line in output.splitlines()
        if line.startswith("worktree ")
    )


def _validate_regular_path_chain(root: Path, target: Path) -> None:
    relative = target.relative_to(root)
    current = root
    for part in relative.parts[:-1]:
        current /= part
        metadata = current.lstat()
        if not stat.S_ISDIR(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
            raise ValueError("candidate_parent_path_untrusted")


def _complete_worktree_digest(root: Path) -> str:
    raw_paths = _git_bytes(root, "ls-files", "-z")
    paths = [item.decode("utf-8", errors="strict") for item in raw_paths.split(b"\0") if item]
    entries: list[dict[str, str]] = []
    for relative in sorted(paths):
        target = root / relative
        _validate_regular_path_chain(root, target)
        metadata = target.lstat()
        if not stat.S_ISREG(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
            raise ValueError("candidate_repository_tree_untrusted")
        entries.append(
            {
                "path": relative,
                "sha256": sha256(target.read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
            }
        )
    return sha256(json.dumps(entries, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _run_bounded_process(
    argv: Sequence[str | Path],
    *,
    cwd: Path,
    env: Mapping[str, str],
    heartbeat: Callable[[], Any],
    output_limit: int = 1024 * 1024,
    heartbeat_seconds: float = 30.0,
    max_seconds: float = 7200.0,
) -> tuple[int, bytes]:
    """Bound output and cancel the owned process group before returning."""

    from eimemory.governance.learning.effect_process import run_owned_process

    result = run_owned_process(
        argv,
        cwd=cwd,
        env=env,
        heartbeat=heartbeat,
        output_limit=output_limit,
        heartbeat_seconds=heartbeat_seconds,
        max_seconds=max_seconds,
    )
    return result.returncode, result.stdout


def _run_native_json_report(argv, *, cwd, env, heartbeat, max_seconds=7200):
    """Keep stderr separate so a diagnostic cannot corrupt or impersonate JSON."""
    from eimemory.governance.learning.effect_process import run_owned_process
    result = run_owned_process(argv, cwd=cwd, env=env, heartbeat=heartbeat,
        merge_stderr=False, output_limit=4 * 1024 * 1024, max_seconds=max_seconds)
    transport = {"exit_status": result.returncode, "timed_out": result.timed_out,
        "stdout_digest": sha256(result.stdout).hexdigest(), "stderr_digest": sha256(result.stderr).hexdigest()}
    try:
        report = json.loads(result.stdout)
        if not isinstance(report, dict):
            raise ValueError()
    except (ValueError, UnicodeError):
        report = {"ok": False, "blocked_reason": "native_report_json_unavailable"}
    return report, transport, result.stdout, result.stderr


def _git(root: Path, *argv: str) -> str:
    return _run_git(root, *argv).stdout.decode("utf-8", errors="strict").strip()


def _porcelain_changed_paths(output: bytes) -> set[str]:
    """Parse porcelain paths without stripping the first status column."""

    lines = output.decode("utf-8", errors="strict").splitlines()
    return {
        line[3:]
        for line in lines
        if len(line) > 3 and " -> " not in line
    }


def _git_bytes(root: Path, *argv: str) -> bytes:
    return _run_git(root, *argv).stdout


def _run_git(root: Path, *argv: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["git", *argv], cwd=root, env=_git_environment(), shell=False, check=True, capture_output=True, timeout=120)


__all__ = [
    "CandidateMaterialization",
    "CodeEvolutionEffectOwner",
    "DeploymentResult",
    "ProductionEffectAdapter",
    "VerificationResult",
    "execute_code_evolution_effects",
    "execute_code_evolution_rollback",
    "read_code_evolution_external_state",
    "sample_code_evolution_observation",
    "validated_file_updates",
]
