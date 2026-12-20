"""Durable code-evolution state machine, proposal routing, and recovery.

This module validates provider proposals and records the ledger boundaries
that authorize a separate protected effect owner.  Git, verification, and
deployment commands remain exclusively implemented by that effect owner.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import time
from typing import Any, Callable

from eimemory.adapters.hermes.code_implementation import (
    BINDING_ID,
    CAPABILITY_ID,
    OPERATION,
    PROVIDER_INSTANCE_ID,
    PROVIDER_KIND,
    REVISION_ID,
)
from eimemory.governance.l5.l5_product_completion import QUALIFYING_OUTCOMES
from eimemory.storage.code_evolution_store import (
    CodeEvolutionConflict,
    CodeEvolutionStore,
    CodeEvolutionStoreError,
    digest_json,
    utc_now,
)


CODE_EVOLUTION_TRANSACTION_SCHEMA = "code_evolution_transaction.v2"
LEASE_OWNER_PREFIX = "eimemory-code-evolution"
LEASE_RENEWAL_LOCK_RETRY_SECONDS = 240.0
LEASE_RENEWAL_LOCK_RETRY_INTERVAL_SECONDS = 1.0


def is_transient_sqlite_lock_error(exc: sqlite3.OperationalError) -> bool:
    message = str(exc).lower()
    return "locked" in message or "busy" in message
FORWARD_EFFECT_STATES = frozenset(
    {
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
    }
)
_V2_PROPOSAL_SCHEMA = "code_implementation_proposal.v2"
_V2_PROVIDER = {
    "capability_id": CAPABILITY_ID,
    "revision_id": REVISION_ID,
    "binding_id": BINDING_ID,
    "provider_kind": PROVIDER_KIND,
    "provider_instance_id": PROVIDER_INSTANCE_ID,
    "operation": OPERATION,
}
_FORBIDDEN_PROPOSAL_KEYS = {
    "argv",
    "command",
    "commands",
    "cwd",
    "env",
    "environment",
    "git",
    "shell",
    "secret",
    "secrets",
    "token",
    "tokens",
}

STATES = (
    "DETECTED",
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
    "SUCCEEDED_SEDIMENTED",
    "ABORTED_NO_EXTERNAL_EFFECT",
    "ABORTED_CANDIDATE_RESTORED",
    "ROLLBACK_INTENT",
    "ROLLED_BACK_HEALTHY",
    "RECOVERY_QUARANTINED",
)
TERMINAL_STATES = frozenset(
    {
        "SUCCEEDED_SEDIMENTED",
        "ABORTED_NO_EXTERNAL_EFFECT",
        "ABORTED_CANDIDATE_RESTORED",
        "ROLLED_BACK_HEALTHY",
        "RECOVERY_QUARANTINED",
    }
)
TERMINAL_OUTCOMES = frozenset(
    {
        "succeeded_sedimented",
        "rolled_back_healthy",
        "aborted_no_external_effect",
        "aborted_candidate_restored",
        "recovery_quarantined",
    }
)

TRANSITIONS: dict[str, frozenset[str]] = {
    "DETECTED": frozenset({"DIAGNOSED", "ABORTED_NO_EXTERNAL_EFFECT", "RECOVERY_QUARANTINED"}),
    "DIAGNOSED": frozenset({"PROVIDER_RESOLVED", "ABORTED_NO_EXTERNAL_EFFECT", "RECOVERY_QUARANTINED"}),
    "PROVIDER_RESOLVED": frozenset({"PATCH_PROPOSED", "ABORTED_NO_EXTERNAL_EFFECT", "RECOVERY_QUARANTINED"}),
    "PATCH_PROPOSED": frozenset({"PATCH_VALIDATED", "ABORTED_NO_EXTERNAL_EFFECT", "RECOVERY_QUARANTINED"}),
    "PATCH_VALIDATED": frozenset({"CANDIDATE_MATERIALIZED", "ABORTED_NO_EXTERNAL_EFFECT", "RECOVERY_QUARANTINED"}),
    "CANDIDATE_MATERIALIZED": frozenset({"FOCUSED_VERIFIED", "ABORTED_CANDIDATE_RESTORED", "ABORTED_NO_EXTERNAL_EFFECT", "RECOVERY_QUARANTINED"}),
    "FOCUSED_VERIFIED": frozenset({"REGRESSION_VERIFIED", "ABORTED_CANDIDATE_RESTORED", "RECOVERY_QUARANTINED"}),
    "REGRESSION_VERIFIED": frozenset({"FULL_SUITE_VERIFIED", "ABORTED_CANDIDATE_RESTORED", "RECOVERY_QUARANTINED"}),
    "FULL_SUITE_VERIFIED": frozenset({"POLICY_AUTHORIZED", "ABORTED_CANDIDATE_RESTORED", "RECOVERY_QUARANTINED"}),
    "POLICY_AUTHORIZED": frozenset({"COMMIT_INTENT", "ABORTED_CANDIDATE_RESTORED", "ABORTED_NO_EXTERNAL_EFFECT", "RECOVERY_QUARANTINED"}),
    "COMMIT_INTENT": frozenset({"COMMITTED", "ABORTED_CANDIDATE_RESTORED", "RECOVERY_QUARANTINED"}),
    "COMMITTED": frozenset({"PUSH_INTENT", "RECOVERY_QUARANTINED"}),
    "PUSH_INTENT": frozenset({"PUSHED", "RECOVERY_QUARANTINED"}),
    "PUSHED": frozenset({"DEPLOY_INTENT", "RECOVERY_QUARANTINED"}),
    "DEPLOY_INTENT": frozenset({"DEPLOYED_VERIFIED", "ROLLBACK_INTENT", "ABORTED_CANDIDATE_RESTORED", "RECOVERY_QUARANTINED"}),
    "DEPLOYED_VERIFIED": frozenset({"HEALTHY", "ROLLBACK_INTENT", "ABORTED_CANDIDATE_RESTORED", "RECOVERY_QUARANTINED"}),
    "HEALTHY": frozenset({"OBSERVING", "ROLLBACK_INTENT", "ABORTED_CANDIDATE_RESTORED", "RECOVERY_QUARANTINED"}),
    "OBSERVING": frozenset({"SUCCEEDED_SEDIMENTED", "ROLLBACK_INTENT", "ABORTED_CANDIDATE_RESTORED", "RECOVERY_QUARANTINED"}),
    "ROLLBACK_INTENT": frozenset({"ROLLED_BACK_HEALTHY", "ABORTED_CANDIDATE_RESTORED", "RECOVERY_QUARANTINED"}),
}


class CodeEvolutionTransactionError(RuntimeError):
    """A state-machine or recovery operation failed closed."""


class InvalidCodeEvolutionTransition(CodeEvolutionTransactionError):
    """The requested edge is not in the protected state machine."""


class CodeEvolutionRecoveryRequired(CodeEvolutionTransactionError):
    """External state is unknown and the repository must be quarantined."""


@dataclass(frozen=True, slots=True)
class ReconciliationDecision:
    status: str
    reason: str
    retry_allowed: bool = False
    rollback_required: bool = False
    quarantine_required: bool = False
    evidence_digest: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reason": self.reason,
            "retry_allowed": self.retry_allowed,
            "rollback_required": self.rollback_required,
            "quarantine_required": self.quarantine_required,
            "evidence_digest": self.evidence_digest,
        }


def _decision(status: str, reason: str, *, retry: bool = False, rollback: bool = False, quarantine: bool = False, evidence: Any = None) -> ReconciliationDecision:
    return ReconciliationDecision(
        status=status,
        reason=reason,
        retry_allowed=retry,
        rollback_required=rollback,
        quarantine_required=quarantine,
        evidence_digest=digest_json(evidence if evidence is not None else {"status": status, "reason": reason}),
    )


def effect_execution_authorized(transaction: Mapping[str, Any]) -> bool:
    """Verify the durable submit-time gate before any external effect."""

    payload = transaction.get("payload") if isinstance(transaction.get("payload"), Mapping) else {}
    proposal = payload.get("payload") if isinstance(payload.get("payload"), Mapping) else payload
    material = {
        "transaction_id": str(transaction.get("transaction_id") or ""),
        "proposal_digest": str(transaction.get("proposal_digest") or ""),
        "patch_digest": str(transaction.get("patch_digest") or ""),
        "production_eligible": proposal.get("qualifying") is True and proposal.get("test_only_provider") is not True,
        "apply": True,
        "effects_enabled": True,
    }
    return (
        payload.get("effect_execution_authorized") is True
        and payload.get("candidate_materialization_intent") is True
        and material["production_eligible"] is True
        and str(payload.get("effect_execution_authorization_digest") or "") == digest_json(material)
    )


def reconcile_commit(external: Mapping[str, Any]) -> ReconciliationDecision:
    """Reconcile a commit intent without accepting an unrelated commit."""

    value = external if isinstance(external, Mapping) else {}
    candidate = str(value.get("candidate_commit") or "")
    parent = str(value.get("parent") or "")
    base = str(value.get("base_commit") or "")
    tree_matches = value.get("tree_matches") is True
    trailer_matches = value.get("transaction_trailer_matches") is True
    worktree_exact = value.get("detached_worktree_exact") is True
    if candidate and parent == base and tree_matches and trailer_matches:
        return _decision("committed", "recorded_candidate_commit_matches", evidence=value)
    if not candidate and worktree_exact:
        return _decision("retry", "exact_detached_candidate_available", retry=True, evidence=value)
    return _decision("quarantine", "commit_external_state_unknown", quarantine=True, evidence=value)


def reconcile_push(external: Mapping[str, Any]) -> ReconciliationDecision:
    """Reconcile remote CAS push using only base/candidate/other SHA."""

    value = external if isinstance(external, Mapping) else {}
    remote = str(value.get("remote_sha") or "")
    candidate = str(value.get("candidate_commit") or "")
    base = str(value.get("base_commit") or "")
    if remote and remote == candidate:
        return _decision("pushed", "remote_already_at_candidate", evidence=value)
    if remote and remote == base:
        return _decision("retry", "remote_still_at_recorded_base", retry=True, evidence=value)
    return _decision("quarantine", "remote_ref_changed_unexpectedly", quarantine=True, evidence=value)


def reconcile_deployment(external: Mapping[str, Any]) -> ReconciliationDecision:
    """Reconcile immutable deployment state; never blindly replay an installer."""

    value = external if isinstance(external, Mapping) else {}
    current_commit = str(value.get("current_commit") or "")
    candidate = str(value.get("candidate_commit") or "")
    prior = str(value.get("prior_commit") or "")
    receipt_valid = value.get("deployment_receipt_valid") is True
    storage_marker = str(value.get("storage_release_marker") or "")
    healthy = value.get("health_ok") is True
    if current_commit == candidate and receipt_valid and storage_marker == "committed" and healthy:
        return _decision("deployed_verified", "candidate_release_receipt_and_health_valid", evidence=value)
    if current_commit == candidate and not receipt_valid:
        return _decision("repair_or_rollback", "candidate_current_without_valid_receipt", rollback=True, evidence=value)
    if current_commit == prior and storage_marker == "clean_prior":
        return _decision("retry", "prior_release_clean_after_interrupted_deploy", retry=True, evidence=value)
    return _decision("quarantine", "deployment_external_state_unknown", quarantine=True, evidence=value)


def reconcile_rollback(external: Mapping[str, Any]) -> ReconciliationDecision:
    value = external if isinstance(external, Mapping) else {}
    if (
        str(value.get("current_commit") or "") == str(value.get("prior_commit") or "")
        and value.get("receipt_valid") is True
        and value.get("health_ok") is True
        and value.get("storage_clean") is True
    ):
        return _decision("rolled_back_healthy", "prior_receipt_backed_release_healthy", evidence=value)
    return _decision("quarantine", "rollback_state_unknown", quarantine=True, evidence=value)


def reconcile_sedimentation(external: Mapping[str, Any]) -> ReconciliationDecision:
    value = external if isinstance(external, Mapping) else {}
    if value.get("matching_outcome_exists") is True:
        return _decision("succeeded", "matching_terminal_outcome_already_exists", evidence=value)
    if value.get("conflicting_outcome_exists") is True:
        return _decision("quarantine", "terminal_outcome_identity_conflict", quarantine=True, evidence=value)
    if value.get("append_once_available") is True:
        return _decision("retry", "terminal_outcome_not_yet_sedimented", retry=True, evidence=value)
    return _decision("quarantine", "sedimentation_state_unknown", quarantine=True, evidence=value)


def _bounded_verification_health_edge_allowed(
    transaction: Mapping[str, Any],
    updates: Mapping[str, Any] | None,
) -> bool:
    """Allow POLICY_AUTHORIZED->HEALTHY only for a current-release-bound drill.

    This edge never authorizes an organic incident to skip commit, push, or
    deploy. The candidate must already be the live deployed commit.
    """

    from eimemory.contracts.code_incident_provenance import is_controlled_drill

    payload = transaction.get("payload") if isinstance(transaction.get("payload"), Mapping) else {}
    merged = {**dict(transaction), **dict(updates or {})}
    if isinstance(payload, Mapping):
        for key in ("bounded_verification", "qualification_basis", "current_release_bound"):
            if key not in merged and key in payload:
                merged[key] = payload[key]
            nested = payload.get("payload")
            if isinstance(nested, Mapping) and key not in merged and key in nested:
                merged[key] = nested[key]
    if updates:
        for key in ("bounded_verification", "qualification_basis", "current_release_bound"):
            if key in updates:
                merged[key] = updates[key]
    base = str(merged.get("base_commit") or transaction.get("base_commit") or "")
    candidate = str(merged.get("candidate_commit") or transaction.get("candidate_commit") or "")
    deployed = str(merged.get("deployed_commit") or transaction.get("deployed_commit") or "")
    return (
        is_controlled_drill(transaction)
        and merged.get("bounded_verification") is True
        and merged.get("current_release_bound") is True
        and merged.get("qualification_basis") == "controlled_drill"
        and len(base) == 40
        and all(char in "0123456789abcdef" for char in base)
        and base == candidate == deployed
    )


def qualification_report(
    transaction: Mapping[str, Any] | None,
    *,
    terminal_receipt: Mapping[str, Any] | None = None,
    current_lineage: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return explicit qualification evidence and the first blocking reason."""

    from eimemory.contracts.code_incident_provenance import qualification_provenance
    tx = qualification_provenance(transaction) if isinstance(transaction, Mapping) else {}
    from eimemory.governance.evolution.managed_code_incident_proof import qualification_evidence
    managed_error=False
    try:provenance=qualification_evidence(tx)
    except (TypeError,ValueError,RuntimeError,OSError):
        managed_error=True;provenance={'qualification_domain':'registered_code_defect_knowledge.v1',
            'facts':{key:None for key in ('known_before_detection','prior_user_reported','manual_bootstrap')}}
    facts=provenance['facts']
    receipt = terminal_receipt if isinstance(terminal_receipt, Mapping) else {}
    lineage = current_lineage if isinstance(current_lineage, Mapping) else {}
    outcome = str(receipt.get("outcome") or tx.get("qualifying_terminal_outcome") or tx.get("outcome") or "")
    from eimemory.contracts.code_incident_provenance import (
        qualification_basis as provenance_qualification_basis,
        qualifying_origin,
    )
    checks = {
        "system_origin": qualifying_origin(tx),
        "unknown_before_detection": facts.get("known_before_detection") is False,
        "not_prior_user_reported": facts.get("prior_user_reported") is False,
        "not_manual_bootstrap": facts.get("manual_bootstrap") is False,
        "qualifying_outcome": outcome in QUALIFYING_OUTCOMES,
        "not_quarantined": tx.get("quarantined") is not True and outcome != "recovery_quarantined",
        "observation_valid": tx.get("observation_valid") is True,
        "current_lineage": lineage.get("ok") is True and lineage.get("compatible") is True,
    }
    if outcome == "rolled_back_healthy":
        checks["rollback_executed"] = tx.get("rollback_executed") is True or receipt.get("rollback_executed") is True
        checks["candidate_pushed_and_deployed"] = tx.get("candidate_pushed_and_deployed") is True or receipt.get("candidate_pushed_and_deployed") is True
    if 'managed_incident_proof' in tx:
        checks['managed_incident_proof_verified']=not managed_error
    reasons = [name for name, passed in checks.items() if not passed]
    return {
        "qualifies_for_product_completion": not reasons,
        "qualifying_terminal_outcome": outcome or None,
        "checks": checks,
        "reason": reasons[0] if reasons else "qualifying_production_transaction",
        "reasons": reasons,
        "qualification_basis": provenance_qualification_basis(tx),
        **({'qualification_domain':provenance['qualification_domain']} if 'managed_incident_proof' in tx else {}),
    }


def qualifies_for_product_completion(transaction: Mapping[str, Any] | None, *, terminal_receipt: Mapping[str, Any] | None = None, current_lineage: Mapping[str, Any] | None = None) -> bool:
    return bool(qualification_report(transaction, terminal_receipt=terminal_receipt, current_lineage=current_lineage)["qualifies_for_product_completion"])


def _proposal_contains_forbidden_key(value: Any) -> bool:
    if isinstance(value, Mapping):
        for key, child in value.items():
            if str(key).strip().lower() in _FORBIDDEN_PROPOSAL_KEYS:
                return True
            if _proposal_contains_forbidden_key(child):
                return True
    elif isinstance(value, (list, tuple)):
        return any(_proposal_contains_forbidden_key(child) for child in value)
    return False


class CodeEvolutionTransactionManager:
    """CAS/lease coordinator used by the existing promotion effect owner."""

    def __init__(self, runtime: Any, *, owner_id: str = "", now: Callable[[], str] | None = None) -> None:
        runtime_store = getattr(runtime, "store", runtime)
        self.runtime = runtime
        self.store = CodeEvolutionStore(runtime_store)
        self.owner_id = owner_id or f"{LEASE_OWNER_PREFIX}:process"
        self._now = now or utc_now

    def create_detected(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        normalized = dict(payload)
        normalized.setdefault("schema_version", CODE_EVOLUTION_TRANSACTION_SCHEMA)
        normalized.setdefault("current_state", "DETECTED")
        normalized.setdefault("manual_bootstrap", None)
        return self.store.create_transaction(normalized)

    def submit_proposal(
        self,
        proposal: Mapping[str, Any],
        *,
        scope: Mapping[str, Any],
        effects_enabled: bool = False,
        apply: bool = True,
    ) -> dict[str, Any]:
        """Validate and durably route a strict v2 proposal to its effect owner.

        Disabled, dry-run, and non-production proposals terminalize before an
        execution marker exists. Eligible proposals receive a digest-bound
        marker before the protected owner may materialize a candidate.
        """

        if not isinstance(proposal, Mapping):
            raise CodeEvolutionTransactionError("code evolution proposal must be an object")
        if str(proposal.get("schema_version") or "") != _V2_PROPOSAL_SCHEMA:
            raise CodeEvolutionTransactionError("code evolution proposal schema mismatch")
        if proposal.get("proposal_only") is not True:
            raise CodeEvolutionTransactionError("code evolution proposal must be proposal-only")
        if _proposal_contains_forbidden_key(proposal):
            raise CodeEvolutionTransactionError("code evolution proposal contains execution authority")
        transaction_id = str(proposal.get("transaction_id") or "").strip()
        if not transaction_id:
            raise CodeEvolutionTransactionError("code evolution transaction_id is required")
        provenance_fields = ("origin", "known_before_detection", "prior_user_reported", "manual_bootstrap")
        if any(field not in proposal for field in provenance_fields):
            raise CodeEvolutionTransactionError("code evolution provenance is incomplete")
        if any(proposal.get(field) is not None and type(proposal.get(field)) is not bool for field in provenance_fields[1:]):
            raise CodeEvolutionTransactionError("code evolution provenance booleans invalid")
        origin = str(proposal.get("origin") or "").strip()
        if origin not in {"system_detector", "manual_bootstrap", "user_reported", "controlled_drill"}:
            raise CodeEvolutionTransactionError("code evolution origin invalid")
        incident = proposal.get("incident") if isinstance(proposal.get("incident"), Mapping) else {}
        repository = proposal.get("repository") if isinstance(proposal.get("repository"), Mapping) else {}
        provider = proposal.get("provider") if isinstance(proposal.get("provider"), Mapping) else {}
        for field, value in (
            ("incident_id", incident.get("incident_id")),
            ("incident_class", incident.get("incident_class")),
            ("repository_root", repository.get("repository_root") or repository.get("root")),
            ("repository_ref", repository.get("repository_ref") or repository.get("ref")),
            ("capability_id", provider.get("capability_id")),
            ("revision_id", provider.get("revision_id")),
            ("binding_id", provider.get("binding_id")),
            ("implementation_digest", provider.get("implementation_digest")),
        ):
            if not str(value or "").strip():
                raise CodeEvolutionTransactionError(f"code evolution proposal missing {field}")
        if set(provider) != set(_V2_PROVIDER) | {"implementation_digest"}:
            raise CodeEvolutionTransactionError("code evolution provider coordinates invalid")
        if any(str(provider.get(key) or "") != expected for key, expected in _V2_PROVIDER.items()):
            raise CodeEvolutionTransactionError("code evolution provider coordinates mismatch")
        implementation_digest = str(provider.get("implementation_digest") or "").strip().lower()
        if len(implementation_digest) != 64 or any(char not in "0123456789abcdef" for char in implementation_digest):
            raise CodeEvolutionTransactionError("code evolution implementation digest invalid")
        if not isinstance(proposal.get("file_updates"), list):
            raise CodeEvolutionTransactionError("code evolution proposal file_updates missing")
        advertisement = proposal.get("advertisement") if isinstance(proposal.get("advertisement"), Mapping) else {}
        catalog = proposal.get("catalog") if isinstance(proposal.get("catalog"), Mapping) else {}
        production_eligible = proposal.get("qualifying") is True and proposal.get("test_only_provider") is not True
        if production_eligible:
            if set(advertisement) != {"advertisement_id", "advertisement_digest"}:
                raise CodeEvolutionTransactionError("code evolution advertisement coordinates invalid")
            if set(catalog) != {"catalog_case_id", "catalog_snapshot_digest"}:
                raise CodeEvolutionTransactionError("code evolution catalog coordinates invalid")
            for field, value in (
                ("advertisement_id", advertisement.get("advertisement_id")),
                ("catalog_case_id", catalog.get("catalog_case_id")),
            ):
                if not str(value or "").strip():
                    raise CodeEvolutionTransactionError(f"code evolution {field} missing")
            for field, value in (
                ("advertisement_digest", advertisement.get("advertisement_digest")),
                ("catalog_snapshot_digest", catalog.get("catalog_snapshot_digest")),
            ):
                digest = str(value or "").strip().lower()
                if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
                    raise CodeEvolutionTransactionError(f"code evolution {field} invalid")
        legacy_repository_fields = {"repository_root", "repository_ref", "base_commit", "base_tree_digest"}
        production_repository_fields = legacy_repository_fields | {"repository_remote", "remote_url_digest"}
        repository_keys = frozenset(repository)
        if repository_keys not in {frozenset(legacy_repository_fields), frozenset(production_repository_fields)}:
            raise CodeEvolutionTransactionError("code evolution repository coordinates invalid")
        if production_eligible and repository_keys != frozenset(production_repository_fields):
            raise CodeEvolutionTransactionError("code evolution production repository authority incomplete")
        if repository_keys == frozenset(production_repository_fields):
            if str(repository.get("repository_remote") or "") != "origin":
                raise CodeEvolutionTransactionError("code evolution repository remote invalid")
            remote_url_digest = str(repository.get("remote_url_digest") or "").strip().lower()
            if len(remote_url_digest) != 64 or any(char not in "0123456789abcdef" for char in remote_url_digest):
                raise CodeEvolutionTransactionError("code evolution remote URL digest invalid")
        base_commit = str(repository.get("base_commit") or "").strip().lower()
        if len(base_commit) != 40 or any(char not in "0123456789abcdef" for char in base_commit):
            raise CodeEvolutionTransactionError("code evolution base commit invalid")
        base_tree_digest = str(repository.get("base_tree_digest") or "").strip().lower()
        if len(base_tree_digest) != 64 or any(char not in "0123456789abcdef" for char in base_tree_digest):
            raise CodeEvolutionTransactionError("code evolution base tree digest invalid")
        authority = None
        if 'capability_authority' in proposal:
            from eimemory.governance.evolution.code_evolution_provider_authority import verify_provider_authority
            try:
                authority = verify_provider_authority(self.runtime, proposal['capability_authority'],
                    owner_scope=scope, profile_key=str(proposal.get('profile_key') or ''))
            except (TypeError, ValueError, RuntimeError) as exc:
                raise CodeEvolutionTransactionError('code provider authority invalid') from exc
        payload = {
            "schema_version": CODE_EVOLUTION_TRANSACTION_SCHEMA,
            "transaction_id": transaction_id,
            "idempotency_key": str(proposal.get("idempotency_key") or f"code-evolution:{transaction_id}"),
            "scope": dict(scope),
            "incident": dict(incident),
            "origin": origin,
            "detector": str(proposal.get("detector") or ""),
            "known_before_detection": proposal.get("known_before_detection"),
            "prior_user_reported": proposal.get("prior_user_reported"),
            "manual_bootstrap": proposal.get("manual_bootstrap"),
            "repository": {
                **dict(repository),
                "repository_remote": str(repository.get("repository_remote") or "origin"),
            },
            "profile_key": str(proposal.get("profile_key") or ""),
            "provider": {**dict(provider), "implementation_digest": implementation_digest},
            "advertisement_id": str(advertisement.get("advertisement_id") or ""),
            "advertisement_digest": str(advertisement.get("advertisement_digest") or ""),
            "catalog_case_id": str(catalog.get("catalog_case_id") or ""),
            "catalog_snapshot_digest": str(catalog.get("catalog_snapshot_digest") or ""),
            "proposal_digest": str(proposal.get("proposal_digest") or ""),
            "patch_digest": str(proposal.get("patch_digest") or proposal.get("proposal_digest") or ""),
            # Candidate identity and machine authorization are produced only
            # by their trusted later stages. Provider/proposal data cannot
            # pre-populate either authority.
            "candidate_tree_digest": "",
            "policy_digest": "",
            "authorization_digest": "",
            "payload": dict(proposal),
        }
        if authority is not None:
            payload['capability_authority'] = authority
            payload['source_evidence'] = {'capability_authority': authority}
        if 'managed_incident_proof' in proposal:
            from eimemory.governance.evolution.managed_code_incident_proof import verified_managed_snapshot
            try:
                managed = verified_managed_snapshot(proposal['managed_incident_proof'],scope=scope,
                    incident_id=incident['incident_id'],incident_digest=incident['incident_digest'])
            except (TypeError,ValueError,RuntimeError,OSError) as exc:
                raise CodeEvolutionTransactionError('managed incident proof invalid') from exc
            payload['managed_incident_proof'] = managed
            payload.setdefault('source_evidence',{})['managed_incident_proof'] = managed
        existing = self.store.get_transaction(transaction_id)
        if existing is not None:
            original = (existing.get("payload") or {}).get("payload")
            if not isinstance(original, Mapping) or digest_json(original) != digest_json(dict(proposal)):
                raise CodeEvolutionConflict("transaction proposal identity conflict")
            # Materialization is an effect-owner output, not proposal input.
            # Preserve its recorded value for the store's identity replay only
            # after matching the complete original proposal. All other scope
            # and immutable coordinates still pass the existing store checks.
            payload["candidate_tree_digest"] = str(existing.get("candidate_tree_digest") or "")
        current = self.create_detected(payload)
        if str(current.get("current_state") or "") in {"OBSERVING", "SUCCEEDED_SEDIMENTED"}:
            return self._read_applied_submission(
                current, apply=apply, effects_enabled=effects_enabled,
            )
        if str(current.get("current_state") or "") in TERMINAL_STATES:
            # An exact retry is a read of the immutable terminal outcome. In
            # particular, apply=True must not re-authorize a proposal whose
            # original submission was cancelled/disabled.
            return {
                "ok": False,
                "applied": False,
                "blocked_reason": "code_evolution_transaction_terminal",
                "transaction_id": transaction_id,
                "transaction": current,
                "terminal_receipt": self.store.get_terminal_receipt(transaction_id),
                "idempotent": True,
            }
        milestones = (
            ("DIAGNOSED", "diagnosis"),
            ("PROVIDER_RESOLVED", "provider_resolution"),
            ("PATCH_PROPOSED", "proposal"),
            ("PATCH_VALIDATED", "patch_validation"),
        )
        proposal_states = ("DETECTED", *(state for state, _step in milestones))
        current_state = str(current.get("current_state") or "")
        if current_state not in proposal_states:
            # External effects may already exist even when their reply was
            # lost. The recovery owner must read those effects before any
            # continuation; resubmitting a proposal is not that authority.
            return {
                "ok": False,
                "applied": False,
                "blocked_reason": "code_evolution_transaction_recovery_required",
                "reconciliation_required": True,
                "transaction_id": transaction_id,
                "transaction": current,
                "idempotent": True,
            }
        # A submission can resume after any durable proposal boundary. Later
        # effect/recovery states are owned by their existing executor, never
        # rewound to diagnosis by the original proposal's retry.
        completed = proposal_states.index(current_state)
        for state, step in milestones[completed:]:
            updates = {}
            if state == "PATCH_PROPOSED":
                updates["proposal_digest"] = payload["proposal_digest"]
                updates["patch_digest"] = payload["patch_digest"]
            current = self.record_result(
                transaction_id,
                step=step,
                result_state=state,
                output_data={"proposal_digest": payload["proposal_digest"]},
                updates=updates,
            )
        if not apply or not effects_enabled or not production_eligible:
            current = self.effect_disabled(transaction_id, step="effect_owner")
            return {
                "ok": False,
                "applied": False,
                "blocked_reason": (
                    "code_evolution_effects_disabled"
                    if not apply or not effects_enabled
                    else "code_evolution_proposal_nonqualifying"
                ),
                "transaction_id": transaction_id,
                "transaction": current,
            }
        execution_material = {
            "transaction_id": transaction_id,
            "proposal_digest": payload["proposal_digest"],
            "patch_digest": payload["patch_digest"],
            "production_eligible": True,
            "apply": True,
            "effects_enabled": True,
        }
        current = self.update_metadata(
            transaction_id,
            payload_updates={
                "effect_execution_authorized": True,
                "candidate_materialization_intent": True,
                "effect_execution_authorization_digest": digest_json(execution_material),
            },
        )
        from eimemory.governance.evolution.code_evolution_effects import execute_code_evolution_effects

        return execute_code_evolution_effects(
            self.runtime,
            transaction_id=transaction_id,
            owner_id=self.owner_id,
        )

    def _read_applied_submission(
        self, current: Mapping[str, Any], *, apply: bool, effects_enabled: bool,
    ) -> dict[str, Any]:
        """Consume an already executed proposal without restarting its effects.

        Ledger state alone is not deployment proof. Reuse the native strict
        receipt/current-release verifier and the original authority checks;
        a changed release, revoked grant, or incomplete managed job stays
        blocked. This is a result read, never new execution or L5 credit.
        """
        transaction_id = str(current["transaction_id"])
        result = {
            "ok": False, "applied": False, "idempotent": True,
            "execution_attempted": False, "transaction_id": transaction_id,
            "transaction": dict(current),
        }
        if not apply or not effects_enabled:
            return {**result, "blocked_reason": "code_evolution_effects_disabled"}
        try:
            from eimemory.governance.release.release_closure import read_strict_deployment_receipt
            from eimemory.governance.evolution.code_automation_policy_owner import verify_native_standing_authority
            from eimemory.governance.evolution.code_deployment_job import (
                observation_completion_error, post_resume_business_error,
            )

            payload = current.get("payload") or {}
            policy = payload.get("authorized_policy") or {}
            deployment = policy.get("deployment") or {}
            candidate = str(current.get("candidate_commit") or "")
            if (not effect_execution_authorized(current)
                or policy.get("ok") is not True
                or not current.get("policy_digest") or policy.get("policy_digest") != current["policy_digest"]
                or len(candidate) != 40 or any(char not in "0123456789abcdef" for char in candidate)
                or current.get("deployed_commit") != candidate
                or payload.get("candidate_pushed_and_deployed") is not True
                or not payload.get("deployment_receipt_digest")):
                raise ValueError("code_evolution_submission_identity_unverified")
            switch = str(policy.get("kill_switch_path") or "")
            if switch and Path(switch).exists():
                raise ValueError("code_evolution_submission_authority_revoked")
            if verify_native_standing_authority(self.runtime, transaction=current).get("ok") is not True:
                raise ValueError("code_evolution_submission_authority_revoked")
            scope = {key: str(current.get(key) or "") for key in
                     ("tenant_id", "agent_id", "workspace_id", "user_id")}
            receipt = read_strict_deployment_receipt(
                self.runtime, scope=scope, repo_root=str(current["repository_root"]),
                current_link=str(deployment["current_link"]), health_url=str(deployment["health_url"]),
                transaction_id=transaction_id, deployed_commit=candidate,
            )
            if (receipt.get("ok") is not True or receipt.get("strict_transaction") is not True
                or receipt.get("transaction_id") != transaction_id or receipt.get("commit") != candidate
                or receipt.get("scope") != scope or not receipt.get("promotion_request_id")
                or digest_json(receipt) != payload["deployment_receipt_digest"]):
                raise ValueError("code_evolution_submission_receipt_unverified")
            if (payload.get("managed_deployment_jobs") or {}).get("deploy"):
                if observation_completion_error(current) or post_resume_business_error(self.runtime, current):
                    raise ValueError("code_evolution_submission_completion_unverified")
            terminal = None
            if current.get("current_state") == "SUCCEEDED_SEDIMENTED":
                terminal = self.store.get_terminal_receipt(transaction_id)
                if (terminal is None or terminal.get("outcome") != "succeeded_sedimented"
                    or terminal.get("receipt_digest") != current.get("terminal_receipt_digest")
                    or terminal.get("candidate_commit") != candidate or terminal.get("deployed_commit") != candidate
                    or (terminal.get("payload") or {}).get("deployment_receipt_digest") != payload["deployment_receipt_digest"]):
                    raise ValueError("code_evolution_submission_terminal_unverified")
            fresh = self.store.get_transaction(transaction_id)
            # The initial create/replay response carries a transient marker.
            expected = {key: value for key, value in current.items() if key != "idempotent"}
            if fresh != expected:
                raise ValueError("code_evolution_submission_changed_during_readback")
        except (OSError, RuntimeError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
            return {**result, "blocked_reason": "code_evolution_submission_readback_unverified",
                    "error_type": type(exc).__name__}
        return {
            **result, "ok": True, "applied": True, "blocked_reason": "",
            "status": "already_applied", "deployment_receipt": receipt,
            "deployment_receipt_digest": payload["deployment_receipt_digest"],
            **({"terminal_receipt": terminal} if terminal is not None else {}),
        }

    def acquire_lease(self, transaction_id: str) -> dict[str, Any]:
        return self.store.acquire_lease(transaction_id, owner=self.owner_id, now=self._now())

    def renew_lease(self, transaction_id: str) -> dict[str, Any]:
        deadline = time.monotonic() + LEASE_RENEWAL_LOCK_RETRY_SECONDS
        attempt = 0
        while True:
            try:
                return self.store.renew_lease(
                    transaction_id,
                    owner=self.owner_id,
                    now=self._now(),
                )
            except sqlite3.OperationalError as exc:
                # Long-running protected gates can briefly hold SQLite's only
                # writer slot. Preserve the same lease owner and retry only
                # transient lock/busy conditions with bounded backoff;
                # corruption and all other database failures remain fail-closed.
                now = time.monotonic()
                if not is_transient_sqlite_lock_error(exc) or now >= deadline:
                    raise
                backoff = min(
                    5.0,
                    LEASE_RENEWAL_LOCK_RETRY_INTERVAL_SECONDS * (2 ** min(attempt, 4)),
                )
                attempt += 1
                time.sleep(min(backoff, max(0.0, deadline - now)))

    def release_lease(self, transaction_id: str) -> dict[str, Any]:
        return self.store.release_lease(transaction_id, owner=self.owner_id, now=self._now())

    def update_metadata(
        self,
        transaction_id: str,
        *,
        payload_updates: Mapping[str, Any] | None = None,
        updates: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """CAS-update non-state transaction metadata without a new effect edge."""

        current = self.store.get_transaction(transaction_id)
        if current is None:
            raise CodeEvolutionTransactionError("transaction not found")
        payload = dict(current.get("payload") or {})
        payload.update(dict(payload_updates or {}))
        values = dict(updates or {})
        values["payload_json"] = payload
        return self.store.cas_transition(
            transaction_id,
            expected_state=str(current["current_state"]),
            expected_state_version=int(current["state_version"]),
            target_state=str(current["current_state"]),
            updates=values,
            terminal=bool(current.get("terminal")),
            now=self._now(),
        )

    def transition(
        self,
        transaction_id: str,
        target_state: str,
        *,
        updates: Mapping[str, Any] | None = None,
        expected_state: str | None = None,
        expected_state_version: int | None = None,
        terminal: bool | None = None,
    ) -> dict[str, Any]:
        target_state = str(target_state)
        if target_state not in STATES:
            raise InvalidCodeEvolutionTransition(f"unknown state {target_state}")
        if target_state in TERMINAL_STATES:
            raise InvalidCodeEvolutionTransition(
                f"{target_state} requires an append-only terminal receipt"
            )
        current = self.store.get_transaction(transaction_id)
        if current is None:
            raise CodeEvolutionTransactionError("transaction not found")
        source = expected_state or str(current["current_state"])
        version = int(current["state_version"] if expected_state_version is None else expected_state_version)
        if source == "POLICY_AUTHORIZED" and target_state == "HEALTHY":
            if not _bounded_verification_health_edge_allowed(current, updates):
                raise InvalidCodeEvolutionTransition(
                    "POLICY_AUTHORIZED->HEALTHY requires controlled_drill bounded verification"
                )
        elif target_state not in TRANSITIONS.get(source, frozenset()):
            raise InvalidCodeEvolutionTransition(f"{source}->{target_state} is not allowed")
        return self.store.cas_transition(
            transaction_id,
            expected_state=source,
            expected_state_version=version,
            target_state=target_state,
            updates=updates,
            terminal=terminal if terminal is not None else target_state in TERMINAL_STATES,
            now=self._now(),
        )

    def begin_intent(self, transaction_id: str, *, step: str, intent_state: str, input_data: Mapping[str, Any] | None = None) -> dict[str, Any]:
        current = self.store.get_transaction(transaction_id)
        if current is None:
            raise CodeEvolutionTransactionError("transaction not found")
        source = str(current["current_state"])
        if source == intent_state:
            return current
        attempt = self._next_attempt(transaction_id, step=step, phase="intent")
        self.store.append_step_event(
            transaction_id,
            {
                "step": step,
                "phase": "intent",
                "attempt": attempt,
                "from_state": source,
                "to_state": intent_state,
                "input_digest": digest_json(dict(input_data or {})),
                "summary": f"intent:{step}",
                "created_at": self._now(),
            },
        )
        return self.transition(transaction_id, intent_state, expected_state=source, expected_state_version=int(current["state_version"]))

    def record_result(self, transaction_id: str, *, step: str, result_state: str, output_data: Mapping[str, Any] | None = None, updates: Mapping[str, Any] | None = None) -> dict[str, Any]:
        current = self.store.get_transaction(transaction_id)
        if current is None:
            raise CodeEvolutionTransactionError("transaction not found")
        source = str(current["current_state"])
        if source == result_state:
            return current
        attempt = self._next_attempt(transaction_id, step=step, phase="result")
        self.store.append_step_event(
            transaction_id,
            {
                "step": step,
                "phase": "result",
                "attempt": attempt,
                "from_state": source,
                "to_state": result_state,
                "output_digest": digest_json(dict(output_data or {})),
                "summary": f"result:{step}",
                "created_at": self._now(),
            },
        )
        return self.transition(transaction_id, result_state, updates=updates, expected_state=source, expected_state_version=int(current["state_version"]))

    def reconcile(
        self,
        transaction_id: str,
        *,
        step: str,
        decision: ReconciliationDecision,
        success_state: str | None = None,
        updates: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        current = self.store.get_transaction(transaction_id)
        if current is None:
            raise CodeEvolutionTransactionError("transaction not found")
        source = str(current["current_state"])
        target = (
            "RECOVERY_QUARANTINED"
            if decision.quarantine_required
            else "ROLLBACK_INTENT"
            if decision.rollback_required
            else (success_state or source)
        )
        attempt = self._next_attempt(transaction_id, step=step, phase="reconcile")
        self.store.append_step_event(
            transaction_id,
            {
                "step": step,
                "phase": "reconcile",
                "attempt": attempt,
                "from_state": source,
                "to_state": target,
                "evidence_digest": decision.evidence_digest,
                "summary": f"reconcile:{step}:{decision.status}",
                "created_at": self._now(),
            },
        )
        if target == source:
            return self.store.get_transaction(transaction_id) or {}
        if target in TERMINAL_STATES:
            outcome = {
                "SUCCEEDED_SEDIMENTED": "succeeded_sedimented",
                "ROLLED_BACK_HEALTHY": "rolled_back_healthy",
                "RECOVERY_QUARANTINED": "recovery_quarantined",
            }[target]
            payload_value = current.get("payload")
            payload: dict[str, Any] = dict(payload_value) if isinstance(payload_value, Mapping) else {}
            self.terminalize(
                transaction_id,
                {
                    "outcome": outcome,
                    "incident_digest": str(current.get("incident_digest") or ""),
                    "provider_digest": str(current.get("implementation_digest") or ""),
                    "policy_digest": str(current.get("policy_digest") or ""),
                    "authorization_digest": str(current.get("authorization_digest") or ""),
                    "base_commit": str(current.get("base_commit") or ""),
                    "candidate_commit": str(current.get("candidate_commit") or ""),
                    "deployed_commit": str(current.get("deployed_commit") or ""),
                    "deployment_receipt_digest": str(payload.get("deployment_receipt_digest") or ""),
                    "observation_digest": str(payload.get("observation_digest") or ""),
                    "sedimentation_record_id": str(payload.get("sedimentation_record_id") or ""),
                    "sedimentation_digest": str(payload.get("sedimentation_digest") or ""),
                    "rollback_digest": decision.evidence_digest if target == "ROLLED_BACK_HEALTHY" else "",
                    "evidence_digest": decision.evidence_digest,
                    "observation_valid": payload.get("observation_valid") is True,
                    "candidate_pushed_and_deployed": payload.get("candidate_pushed_and_deployed") is True,
                    "rollback_executed": target == "ROLLED_BACK_HEALTHY",
                    "created_at": self._now(),
                },
                terminal_state=target,
            )
            return self.store.get_transaction(transaction_id) or {}
        return self.transition(
            transaction_id,
            target,
            updates=updates,
            expected_state=source,
            expected_state_version=int(current["state_version"]),
        )

    def terminalize(self, transaction_id: str, receipt: Mapping[str, Any], *, terminal_state: str) -> dict[str, Any]:
        if terminal_state not in TERMINAL_STATES:
            raise CodeEvolutionTransactionError("terminal state is not allowed")
        outcome = str(receipt.get("outcome") or "")
        if outcome not in TERMINAL_OUTCOMES:
            raise CodeEvolutionTransactionError("terminal outcome is not allowed")
        current = self.store.get_transaction(transaction_id)
        if current is None:
            raise CodeEvolutionTransactionError("transaction not found")
        if terminal_state not in TRANSITIONS.get(str(current["current_state"]), frozenset()):
            raise InvalidCodeEvolutionTransition(
                f"{current['current_state']}->{terminal_state} is not allowed"
            )
        expected_outcome = {
            "SUCCEEDED_SEDIMENTED": "succeeded_sedimented",
            "ROLLED_BACK_HEALTHY": "rolled_back_healthy",
            "ABORTED_NO_EXTERNAL_EFFECT": "aborted_no_external_effect",
            "ABORTED_CANDIDATE_RESTORED": "aborted_candidate_restored",
            "RECOVERY_QUARANTINED": "recovery_quarantined",
        }[terminal_state]
        if outcome != expected_outcome:
            raise CodeEvolutionTransactionError("terminal state and outcome do not match")
        proposal = current.get("payload", {}).get("payload", {})
        if isinstance(proposal, Mapping) and proposal.get("dynamic_capability_context"):
            # Receipt-bound, precise event time prevents same-second feedback
            # ambiguity and keeps later backfills from replaying old failures.
            receipt = {**dict(receipt), "hypothesis_feedback_at": datetime.now(timezone.utc).isoformat(timespec="microseconds")}
        result = self.store.add_terminal_receipt(
            transaction_id,
            receipt,
            terminal_state=terminal_state,
            expected_state=str(current["current_state"]),
            expected_state_version=int(current["state_version"]),
        )
        if isinstance(proposal, Mapping) and proposal.get("dynamic_capability_context"):
            from eimemory.governance.evolution.code_evolution_hypothesis_feedback import record_transaction_hypothesis_feedback

            result["hypothesis_feedback"] = record_transaction_hypothesis_feedback(self.runtime, transaction_id=transaction_id)
        return result

    def effect_disabled(self, transaction_id: str, *, step: str) -> dict[str, Any]:
        """Record a fail-closed diagnostic; no effect is attempted."""

        current = self.store.get_transaction(transaction_id)
        if current is None:
            raise CodeEvolutionTransactionError("transaction not found")
        source = str(current["current_state"])
        if source == "ABORTED_NO_EXTERNAL_EFFECT":
            return current
        if "ABORTED_NO_EXTERNAL_EFFECT" not in TRANSITIONS.get(source, frozenset()):
            raise InvalidCodeEvolutionTransition(f"{source}->ABORTED_NO_EXTERNAL_EFFECT is not allowed")
        attempt = self._next_attempt(transaction_id, step=step, phase="result")
        self.store.append_step_event(
            transaction_id,
            {
                "step": step,
                "phase": "result",
                "attempt": attempt,
                "from_state": source,
                "to_state": "ABORTED_NO_EXTERNAL_EFFECT",
                "summary": f"effect_disabled:{step}",
                "created_at": self._now(),
            },
        )
        self.store.add_terminal_receipt(
            transaction_id,
            {
                "outcome": "aborted_no_external_effect",
                "incident_digest": str(current.get("incident_digest") or ""),
                "provider_digest": str(current.get("implementation_digest") or ""),
                "policy_digest": str(current.get("policy_digest") or ""),
                "authorization_digest": str(current.get("authorization_digest") or ""),
                "base_commit": str(current.get("base_commit") or ""),
                "candidate_commit": str(current.get("candidate_commit") or ""),
                "deployed_commit": str(current.get("deployed_commit") or ""),
                "evidence_digest": digest_json(
                    {"transaction_id": transaction_id, "step": step, "effect_attempted": False}
                ),
                "effect_attempted": False,
                "created_at": self._now(),
            },
            terminal_state="ABORTED_NO_EXTERNAL_EFFECT",
            expected_state=source,
            expected_state_version=int(current["state_version"]),
        )
        return self.store.get_transaction(transaction_id) or {}

    def _next_attempt(self, transaction_id: str, *, step: str, phase: str) -> int:
        events = self.store.list_step_events(transaction_id, limit=2_000)
        return 1 + max(
            (
                int(event.get("attempt") or 0)
                for event in events
                if str(event.get("step") or "") == step
                and str(event.get("phase") or "") == phase
            ),
            default=0,
        )


def recover_transaction(manager: CodeEvolutionTransactionManager, transaction_id: str, *, external_state: Mapping[str, Any]) -> dict[str, Any]:
    """Apply only the typed reconciliation rule for the pending intent."""

    manager.acquire_lease(transaction_id)
    try:
        return _recover_transaction_with_lease(
            manager,
            transaction_id,
            external_state=external_state,
        )
    finally:
        try:
            manager.release_lease(transaction_id)
        except CodeEvolutionConflict:
            # Terminalization makes the transaction immutable and therefore
            # also makes an explicit lease-clear update unnecessary.
            pass


def _recover_transaction_with_lease(
    manager: CodeEvolutionTransactionManager,
    transaction_id: str,
    *,
    external_state: Mapping[str, Any],
) -> dict[str, Any]:
    """Reconcile after the caller has won the five-minute CAS lease."""

    transaction = manager.store.get_transaction(transaction_id)
    if transaction is None:
        raise CodeEvolutionTransactionError("transaction not found")
    state = str(transaction["current_state"])
    read = external_state.get("_managed_job_read")
    actual_jobs = (transaction.get("payload") or {}).get("managed_deployment_jobs") or {}
    if (isinstance(read, Mapping) and read.get("job_key") in actual_jobs.values()
        and (read.get("state") != state or read.get("state_version") != transaction["state_version"])):
        return {**transaction, "managed_job_external_read_stale": True}
    if state in {"DEPLOY_INTENT", "ROLLBACK_INTENT"}:
        from eimemory.governance.evolution.code_deployment_job import pending
        actual_job = pending(manager.runtime, transaction)
        if actual_job is not None:
            return {**transaction, "managed_job_pending": actual_job}
    if state == "COMMIT_INTENT":
        decision = reconcile_commit(external_state)
        candidate_commit = str(external_state.get("candidate_commit") or "")
        updates = {"candidate_commit": candidate_commit, "prior_commit": str(transaction.get("base_commit") or "")} if decision.status == "committed" else None
        return manager.reconcile(transaction_id, step="commit", decision=decision, success_state="COMMITTED" if decision.status == "committed" else None, updates=updates)
    if state == "PUSH_INTENT":
        decision = reconcile_push(external_state)
        return manager.reconcile(transaction_id, step="push", decision=decision, success_state="PUSHED" if decision.status == "pushed" else None)
    if state == "DEPLOY_INTENT":
        decision = reconcile_deployment(external_state)
        updates = None
        if decision.status == "deployed_verified":
            payload = dict(transaction.get("payload") or {})
            payload.update(
                {
                    "deployment_receipt_digest": str(external_state.get("deployment_receipt_digest") or ""),
                    "candidate_pushed_and_deployed": True,
                    "deployment_version": str(external_state.get("deployment_version") or ""),
                }
            )
            updates = {"deployed_commit": str(external_state.get("candidate_commit") or ""), "payload_json": payload}
        return manager.reconcile(transaction_id, step="deploy", decision=decision, success_state="DEPLOYED_VERIFIED" if decision.status == "deployed_verified" else None, updates=updates)
    if state == "ROLLBACK_INTENT":
        decision = reconcile_rollback(external_state)
        return manager.reconcile(transaction_id, step="rollback", decision=decision, success_state="ROLLED_BACK_HEALTHY" if decision.status == "rolled_back_healthy" else None)
    if state == "OBSERVING":
        decision = reconcile_sedimentation(external_state)
        return manager.reconcile(transaction_id, step="sedimentation", decision=decision, success_state="SUCCEEDED_SEDIMENTED" if decision.status == "succeeded" else None)
    raise CodeEvolutionTransactionError(f"no external intent requires reconciliation from {state}")


__all__ = [
    "CODE_EVOLUTION_TRANSACTION_SCHEMA",
    "CodeEvolutionRecoveryRequired",
    "CodeEvolutionTransactionError",
    "CodeEvolutionTransactionManager",
    "effect_execution_authorized",
    "FORWARD_EFFECT_STATES",
    "InvalidCodeEvolutionTransition",
    "ReconciliationDecision",
    "STATES",
    "TERMINAL_OUTCOMES",
    "TERMINAL_STATES",
    "qualification_report",
    "qualifies_for_product_completion",
    "reconcile_commit",
    "reconcile_deployment",
    "reconcile_push",
    "reconcile_rollback",
    "reconcile_sedimentation",
    "recover_transaction",
]
