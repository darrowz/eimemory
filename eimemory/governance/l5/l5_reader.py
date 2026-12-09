"""Reversible reader selection for legacy L5 and dynamic L5 v3.

The selection is deliberately a deployment policy rather than a version,
machine, or health check.  ``legacy`` remains available only for the declared
rollback window, ``shadow`` preserves the legacy response while attaching a
comparison, and ``v3`` makes the profile-backed four-axis assessment the
primary L5 result.  No mode synthesizes a capability taxonomy.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
import sqlite3
from typing import Any

from eimemory.capabilities.profile_bootstrap import DEFAULT_L5_PROFILE_KEY
from eimemory.core.clock import now_iso
from eimemory.models.records import ScopeRef


L5_READER_SCHEMA = "l5.reader.v4"
L5_V3_READER_SCHEMA = "l5.reader.v3"
_READER_MODES = frozenset({"legacy", "shadow", "v3"})


class L5ReaderError(ValueError):
    """A requested L5 reader mode is malformed or lacks its profile."""



def _terminal_receipt_qualification_facts(terminal_receipt: Mapping[str, Any] | None) -> dict[str, Any]:
    """Read qualification facts from organic or nested controlled-drill receipts.

    ``get_terminal_receipt`` returns the full receipt body under ``payload``.
    Organic sedimentation stores ``observation_valid`` / deployment digests at
    that top level. Controlled-drill writers historically nested the same facts
    one level deeper under ``payload.payload``. Prefer nested values when
    present so already-written drill receipts remain readable without rewrite.
    """

    outer = (
        terminal_receipt.get("payload")
        if isinstance(terminal_receipt, Mapping) and isinstance(terminal_receipt.get("payload"), Mapping)
        else {}
    )
    nested = outer.get("payload") if isinstance(outer.get("payload"), Mapping) else {}
    facts = dict(outer)
    for key, value in nested.items():
        # Nested controlled-drill tags are authoritative for shared keys.
        facts[key] = value
    return facts


def _resolve_repo_root(repo_root: str | Path | None) -> str:
    if repo_root is not None and str(repo_root).strip():
        return str(repo_root)
    from eimemory.config.trusted import trusted_repository_root
    return str(trusted_repository_root())


def resolve_l5_reader_mode(mode: str = "") -> str:
    """Resolve a bounded, explicit deployment reader mode.

    V3 is the production default.  ``legacy`` is an explicit rollback-window
    selection only; when the mandatory profile is not configured, v3 blocks
    visibly instead of silently reviving a compiled capability taxonomy.
    """

    candidate = str(mode or os.environ.get("EIMEMORY_L5_READER_MODE") or "v3").strip().lower()
    if candidate not in _READER_MODES:
        raise L5ReaderError("l5 reader mode must be legacy, shadow, or v3")
    return candidate


def build_l5_effective_report(
    runtime: Any,
    *,
    scope: Mapping[str, Any] | ScopeRef | None = None,
    persist: bool = False,
    limit: int = 500,
    loop_id: str = "l5_readiness",
    repo_root: str | None = None,
    reader_mode: str = "",
    profile_key: str = "",
    capability_scope: str = "global",
    runtime_scope: Mapping[str, Any] | ScopeRef | None = None,
    at_time: str = "",
    catalog: Any | None = None,
) -> dict[str, Any]:
    """Read L5 through a policy-selected primary reader.

    This function is the sole runtime cutover seam.  It never writes a reader
    selection, never converts legacy scores into v3 observations, and never
    lets a missing profile silently fall back when v3 was selected.
    """

    mode = resolve_l5_reader_mode(reader_mode)
    profile = str(
        profile_key
        or os.environ.get("EIMEMORY_L5_V3_PROFILE")
        or DEFAULT_L5_PROFILE_KEY
    ).strip()
    scope_ref = scope if isinstance(scope, ScopeRef) else ScopeRef.from_dict(scope)
    # ``scope`` remains the evidence/report scope.  Dynamic Profile resolution
    # can intentionally use a different exact runtime scope, but it must be
    # supplied by the caller rather than inferred from a machine or release.
    selector_scope = runtime_scope if runtime_scope is not None else scope_ref
    if mode == "legacy":
        return _legacy_report(
            runtime,
            scope=scope_ref,
            persist=persist,
            limit=limit,
            loop_id=loop_id,
            repo_root=repo_root,
            mode=mode,
            profile_key=profile,
            capability_scope=capability_scope,
            runtime_scope=runtime_scope,
            at_time=at_time,
            catalog=catalog,
        )
    if not profile:
        return {
            "schema": L5_READER_SCHEMA,
            "schema_version": "l5_readiness.v3",
            "report_type": "l5_readiness_report",
            "reader_mode": mode,
            "ok": False,
            "status": "blocked",
            "reason": "l5_v3_profile_not_configured",
            "capability_scope": capability_scope,
            "scope": {
                "tenant_id": scope_ref.tenant_id,
                "agent_id": scope_ref.agent_id,
                "workspace_id": scope_ref.workspace_id,
                "user_id": scope_ref.user_id,
            },
        }
    if mode == "v3":
        from eimemory.governance.l5.l5_assessment_v3 import build_l5_assessment_v3

        assessment = build_l5_assessment_v3(
            runtime,
            profile_key=profile,
            scope=selector_scope,
            capability_scope=capability_scope,
            persist=persist,
            at_time=at_time,
            max_candidates=min(499, max(1, int(limit))),
            observation_limit=min(500, max(1, int(limit))),
        )
        return _v3_readiness_envelope(
            assessment,
            scope=scope_ref,
            profile_key=profile,
            capability_scope=capability_scope,
            runtime=runtime,
            runtime_scope=selector_scope,
            at_time=at_time,
            catalog=catalog,
            repo_root=repo_root,
        )
    from eimemory.governance.l5.l5_shadow import build_l5_v3_shadow

    shadow = build_l5_v3_shadow(
        runtime,
        profile_key=profile,
        scope=scope_ref,
        runtime_scope=runtime_scope,
        capability_scope=capability_scope,
        persist=persist,
        at_time=at_time,
        max_candidates=min(499, max(1, int(limit))),
        observation_limit=min(500, max(1, int(limit))),
        repo_root=repo_root,
        catalog=catalog,
    )
    legacy = dict(shadow.get("v2") or {})
    legacy["reader_mode"] = "shadow"
    legacy["reader_schema"] = L5_READER_SCHEMA
    legacy["l5_v3_shadow"] = shadow
    legacy["l5_v3_profile_key"] = profile
    legacy["l5_v3_capability_scope"] = capability_scope
    return legacy


def _legacy_report(
    runtime: Any,
    *,
    scope: ScopeRef,
    persist: bool,
    limit: int,
    loop_id: str,
    repo_root: str,
    mode: str,
    profile_key: str,
    capability_scope: str,
    runtime_scope: Mapping[str, Any] | ScopeRef | None,
    at_time: str,
    catalog: Any | None,
) -> dict[str, Any]:
    from eimemory.governance.l5.l5_readiness import build_l5_readiness_report

    report = build_l5_readiness_report(
        runtime,
        scope=scope,
        persist=persist,
        limit=limit,
        loop_id=loop_id,
        repo_root=repo_root,
        profile_key=profile_key,
        capability_scope=capability_scope,
        runtime_scope=runtime_scope,
        at_time=at_time,
        catalog=catalog,
        # The reader's rollback path is the one explicit consumer allowed to
        # reproduce the frozen v2 taxonomy.  The readiness implementation now
        # defaults to dynamic profile selection, so this intent must be
        # carried explicitly rather than inferred from a reader mode string.
        legacy_compatibility=True,
    )
    result = dict(report)
    result["reader_mode"] = mode
    result["reader_schema"] = L5_READER_SCHEMA
    return result


def _v3_readiness_envelope(
    assessment: Mapping[str, Any],
    *,
    scope: ScopeRef,
    profile_key: str,
    capability_scope: str,
    runtime: Any | None = None,
    runtime_scope: Mapping[str, Any] | ScopeRef | None = None,
    at_time: str = "",
    catalog: Any | None = None,
    repo_root: str | None = None,
) -> dict[str, Any]:
    """Expose a bounded familiar envelope without flattening v3 axes."""

    loop_maturity = str(assessment.get("loop_maturity") or "observing")
    capability_ready = bool(assessment.get("ok") is True)
    deployment = assessment.get("deployment_assurance") if isinstance(assessment.get("deployment_assurance"), Mapping) else {}
    adapters = assessment.get("adapter_readiness") if isinstance(assessment.get("adapter_readiness"), Mapping) else {}
    adapter_ready = bool(adapters) and all(str(value) == "ready" for value in adapters.values())
    # Deployment remains an independent assurance axis.  No explicit
    # deployment-dependent evidence is a neutral, visible state (``None``),
    # not a fabricated green deployment result and not a reason to reset the
    # profile-backed cognitive result.  A declared requirement must, however,
    # pass its immutable commit/receipt/session verification.
    deployment_present = bool(deployment)
    deployment_required = deployment.get("required") is True
    deployment_blocking = deployment.get("blocking") is True or not deployment_present
    deployment_ready = (
        deployment.get("ok") is True
        if deployment_required
        else (None if deployment_present else False)
    )
    deployment_gate_ok = bool(
        not deployment_blocking
        and (not deployment_required or deployment_ready is True)
    )
    # Do not retain an upstream ``ready`` label after this reader has applied
    # the independent adapter/deployment gates.  In particular, a declared
    # deployment requirement that fails must be visible as a blocked reader
    # result even though it deliberately does not rewrite the cognitive axis.
    upstream_status = str(assessment.get("status") or "")
    if upstream_status == "blocked":
        status = "blocked"
    elif capability_ready and adapter_ready and deployment_gate_ok:
        status = "ready"
    elif deployment_blocking:
        status = "blocked"
    elif not adapter_ready:
        status = "degraded"
    else:
        status = upstream_status if upstream_status and upstream_status != "ready" else "degraded"
    envelope = {
        "schema": L5_V3_READER_SCHEMA if runtime is None else L5_READER_SCHEMA,
        "schema_version": "l5_readiness.v3" if runtime is None else "l5_readiness.v4",
        "report_type": "l5_readiness_report",
        "reader_mode": "v3",
        "ok": capability_ready and adapter_ready and deployment_gate_ok,
        "status": status,
        "profile_key": profile_key,
        "capability_scope": capability_scope,
        "scope": {
            "tenant_id": scope.tenant_id,
            "agent_id": scope.agent_id,
            "workspace_id": scope.workspace_id,
            "user_id": scope.user_id,
        },
        "loop_maturity": loop_maturity,
        "capability_ready": capability_ready,
        "adapter_ready": adapter_ready,
        "deployment_ready": deployment_ready,
        "deployment_required": deployment_required,
        "deployment_blocking": deployment_blocking,
        "assessment": dict(assessment),
        "gaps": list(assessment.get("gaps") or ()),
    }
    if runtime is None:
        # This private compatibility seam is still used by v3 contract tests
        # and by callers that explicitly ask for the raw axis envelope.  The
        # runtime-facing reader below is the only path allowed to claim full
        # product completion.
        return envelope

    checked_at = str(at_time or now_iso())
    provider, transaction, lineage = _code_evolution_evidence(
        runtime,
        runtime_scope=runtime_scope or scope,
        evidence_scope=scope,
        capability_scope=capability_scope,
        checked_at=checked_at,
        repo_root=repo_root,
        catalog=catalog,
    )
    from eimemory.governance.l5.l5_product_completion import build_product_completion

    control_assessment = dict(assessment)
    control_assessment["ok"] = envelope["ok"]
    control_assessment["status"] = envelope["status"]
    completion = build_product_completion(
        control_assessment,
        provider=provider,
        transaction=transaction,
        current_lineage=lineage,
    )
    envelope.update(completion)
    if completion.get('schema_version')=='l5_readiness.v5':
        envelope['schema']='l5.reader.v5'
    from eimemory.governance.l5.l5_scope_authority import evidence_partition

    envelope["evidence_partition"] = evidence_partition()
    envelope["assessment"] = dict(assessment)
    envelope["provider_evidence"] = {
        key: value
        for key, value in provider.items()
        if key not in {"provider", "resolution"}
    }
    envelope["transaction_evidence"] = dict(transaction)
    envelope["current_lineage"] = dict(lineage)
    from eimemory.governance.evolution.code_evolution_incident_coverage import read_native_ingress_coverage
    envelope['incident_coverage'] = read_native_ingress_coverage(
        runtime, scope=scope, record_id=str(transaction.get('incident_id') or ''))
    envelope["completion_evidence_refs"] = _completion_evidence_refs(
        provider=provider,
        transaction=transaction,
        lineage=lineage,
    )
    return envelope


def _completion_evidence_refs(
    *,
    provider: Mapping[str, Any],
    transaction: Mapping[str, Any],
    lineage: Mapping[str, Any],
) -> dict[str, list[str]]:
    """Expose only references backed by the corresponding current evidence."""

    refs = {"provider": [], "catalog": [], "transaction": [], "lineage": []}
    if provider.get("provider_ready") is True:
        refs["provider"] = [
            str(value)
            for value in (
                provider.get("binding_id"),
                provider.get("advertisement", {}).get("entity_id")
                if isinstance(provider.get("advertisement"), Mapping)
                else "",
                provider.get("advertisement_digest"),
                provider.get("implementation_digest"),
            )
            if str(value or "")
        ]
    if provider.get("catalog_ready") is True and str(provider.get("catalog_snapshot_digest") or ""):
        refs["catalog"] = [str(provider["catalog_snapshot_digest"])]
    if transaction.get("transaction_id") and transaction.get("terminal_receipt_digest"):
        refs["transaction"] = [
            str(transaction["transaction_id"]),
            str(transaction["terminal_receipt_digest"]),
        ]
    if isinstance(transaction.get('managed_incident_proof'),Mapping):
        reference=transaction['managed_incident_proof'].get('reference')
        if isinstance(reference,Mapping):
            refs['managed_incident_proof']=[str(reference.get('receipt_id') or ''),str(reference.get('digest') or '')]
    if lineage.get("ok") is True and lineage.get("compatible") is True:
        refs["lineage"] = [
            str(value)
            for value in (lineage.get("record_id"), lineage.get("lineage_digest"))
            if str(value or "")
        ]
    return refs


def _eligible_incubation(events: Any) -> tuple[int, str]:
    """Return ``(passes, state_digest)`` for a sealed two-pass incubation."""

    from eimemory.adapters.hermes.code_implementation import BINDING_ID
    from eimemory.evaluation.hongtu_code_implementation import (
        CATALOG_CASE_ID,
        validate_code_implementation_catalog_receipt,
    )

    if not isinstance(events, list):
        return 0, ""
    eligible: list[tuple[int, int, Mapping[str, Any]]] = []
    for event in events:
        if not isinstance(event, Mapping) or str(event.get("status") or "") != "active":
            continue
        provenance = event.get("provenance") if isinstance(event.get("provenance"), Mapping) else {}
        raw_passes = provenance.get("preflight_passes")
        if isinstance(raw_passes, bool):
            continue
        try:
            passes = int(raw_passes)
        except (TypeError, ValueError):
            continue
        case_ids = {str(value) for value in provenance.get("case_ids") or ()}
        binding_ids = {str(value) for value in provenance.get("binding_ids") or ()}
        execution_digests = [str(value or "") for value in provenance.get("preflight_execution_digests") or ()]
        receipt_digests = [str(value or "") for value in provenance.get("provider_evaluation_receipt_digests") or ()]
        provider_receipts = provenance.get("provider_evaluation_receipts")
        receipts_valid = bool(
            isinstance(provider_receipts, list)
            and len(provider_receipts) == passes
            and len(receipt_digests) == passes
            and len(execution_digests) == passes
            and len(set(receipt_digests)) == passes
            and len(set(execution_digests)) == passes
        )
        if receipts_valid:
            try:
                for receipt, receipt_digest in zip(provider_receipts, receipt_digests, strict=True):
                    validate_code_implementation_catalog_receipt(receipt, receipt_digest=receipt_digest)
                if any(len(value) != 64 or any(char not in "0123456789abcdef" for char in value) for value in execution_digests):
                    receipts_valid = False
            except (TypeError, ValueError):
                receipts_valid = False
        if (
            provenance.get("source") == "eimemory.capability_incubation"
            and provenance.get("schema") == "capability.incubation.v1"
            and passes >= 2
            and CATALOG_CASE_ID in case_ids
            and BINDING_ID in binding_ids
            and receipts_valid
        ):
            eligible.append((passes, int(event.get("state_version") or 0), event))
    if not eligible:
        return 0, ""
    passes, _state_version, event = max(eligible, key=lambda item: item[:2])
    return passes, str(event.get("state_digest") or "")


def _initial_lineage_observation(value):
    # An authority read that positively found no current record is missing
    # evidence, not an execution exception. No compatibility is granted.
    if (type(value) is dict and set(value)=={'ok','error'} and value['ok'] is False
            and value['error']=='current_release_lineage_not_found'):
        return {'ok':False,'compatible':False,'reason':'current_release_lineage_not_found',
                'awaiting_initial_lineage':True}
    return value


def _code_evolution_evidence(
    runtime: Any,
    *,
    runtime_scope: Mapping[str, Any] | ScopeRef,
    capability_scope: str,
    checked_at: str,
    repo_root: str,
    catalog: Any | None,
    evidence_scope: Mapping[str, Any] | ScopeRef | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Read v2 provider, sealed catalog, ledger, and lineage evidence only."""

    from eimemory.adapters.hermes.code_implementation import (
        BINDING_ID,
        CAPABILITY_ID,
        OPERATION,
        PROVIDER_INSTANCE_ID,
        PROVIDER_KIND,
        REVISION_ID,
        resolve_code_implementation_provider,
    )

    provider_scope = (
        runtime_scope
        if isinstance(runtime_scope, Mapping)
        else {
            "tenant_id": runtime_scope.tenant_id,
            "agent_id": runtime_scope.agent_id,
            "workspace_id": runtime_scope.workspace_id,
            "user_id": runtime_scope.user_id,
        }
    )
    provider = resolve_code_implementation_provider(
        runtime,
        runtime_scope=provider_scope,
        capability_scope=capability_scope,
        checked_at=checked_at,
        # Full-product readiness is a current operational claim, so registry
        # coordinates and a fresh advertisement are necessary but not
        # sufficient; the fixed socket must attest live at assessment time.
        probe=True,
    )
    if provider.get("provider_ready") is False:
        from eimemory.governance.l5.l5_scope_authority import authorized_capability_scopes

        requested = ScopeRef.from_dict(dict(provider_scope))
        for candidate in authorized_capability_scopes(requested)[1:]:
            shared = resolve_code_implementation_provider(
                runtime,
                runtime_scope={
                    "tenant_id": candidate.tenant_id,
                    "agent_id": candidate.agent_id,
                    "workspace_id": candidate.workspace_id,
                    "user_id": candidate.user_id,
                },
                capability_scope=capability_scope,
                checked_at=checked_at,
                probe=True,
            )
            if shared.get("provider_ready") is True:
                provider = {
                    **shared,
                    "shared_from_product_scope": True,
                    "authority_scope": {
                        "tenant_id": candidate.tenant_id,
                        "agent_id": candidate.agent_id,
                        "workspace_id": candidate.workspace_id,
                        "user_id": candidate.user_id,
                    },
                }
                provider_scope = provider["authority_scope"]
                break
    provider = {
        **provider,
        "capability_id": CAPABILITY_ID,
        "revision_id": REVISION_ID,
        "binding_id": BINDING_ID,
        "provider_kind": PROVIDER_KIND,
        "provider_instance_id": PROVIDER_INSTANCE_ID,
        "operation": OPERATION,
    }
    active_catalog = catalog if catalog is not None else getattr(runtime, "capability_catalog", None)
    catalog_structural = False
    catalog_digest = ""
    catalog_incubation_digest = ""
    catalog_passes = 0
    list_lifecycle_events = None
    if active_catalog is not None:
        try:
            from eimemory.evaluation.hongtu_code_implementation import (
                CATALOG_CASE_ID,
                CATALOG_EXECUTOR_ID,
            )

            case = active_catalog.get_case(CATALOG_CASE_ID)
            executor = active_catalog.describe_executor(CATALOG_EXECUTOR_ID)
            catalog_structural = bool(active_catalog.sealed and case is not None and executor is not None)
            catalog_digest = sha256(
                json.dumps(
                    {
                        "case": case.to_artifact() if case is not None else {},
                        "executor": executor or {},
                        "sealed": bool(getattr(active_catalog, "sealed", False)),
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()

            # The two-pass requirement is durable lifecycle provenance from
            # the existing capability authority.  A process-local attribute
            # can be stale, forged by a caller, or disappear on restart, so it
            # is never accepted as product evidence.
            capabilities = getattr(runtime, "capabilities", None)
            list_lifecycle_events = getattr(capabilities, "list_lifecycle_events", None)
            if catalog_structural and callable(list_lifecycle_events):
                lifecycle_scope = dict(provider_scope)
                lifecycle_events = list_lifecycle_events(
                    entity_type="definition",
                    entity_id=CAPABILITY_ID,
                    runtime_scope=lifecycle_scope,
                    capability_scope=capability_scope,
                    limit=32,
                )
                catalog_passes, catalog_incubation_digest = _eligible_incubation(lifecycle_events)
        except Exception:
            catalog_structural = False
    if catalog_structural and catalog_passes < 2 and callable(list_lifecycle_events):
        from eimemory.governance.l5.l5_scope_authority import authorized_capability_scopes

        requested_catalog_scope = ScopeRef.from_dict(dict(provider_scope))
        for candidate in authorized_capability_scopes(requested_catalog_scope)[1:]:
            try:
                shared_events = list_lifecycle_events(
                    entity_type="definition",
                    entity_id=CAPABILITY_ID,
                    runtime_scope={
                        "tenant_id": candidate.tenant_id,
                        "agent_id": candidate.agent_id,
                        "workspace_id": candidate.workspace_id,
                        "user_id": candidate.user_id,
                    },
                    capability_scope=capability_scope,
                    limit=32,
                )
            except (RuntimeError, TypeError, ValueError):
                continue
            shared_passes, shared_digest = _eligible_incubation(shared_events)
            if shared_passes >= 2 and shared_digest:
                catalog_passes = shared_passes
                catalog_incubation_digest = shared_digest
                provider["shared_from_product_scope"] = True
                provider["catalog_authority_scope"] = {
                    "tenant_id": candidate.tenant_id,
                    "agent_id": candidate.agent_id,
                    "workspace_id": candidate.workspace_id,
                    "user_id": candidate.user_id,
                }
                break
    provider["catalog_ready"] = catalog_structural and catalog_passes >= 2
    provider["catalog_structural_digest"] = catalog_digest
    provider["catalog_snapshot_digest"] = (
        sha256(
            json.dumps(
                {
                    "catalog_structural_digest": catalog_digest,
                    "incubation_state_digest": catalog_incubation_digest,
                    "catalog_passes": catalog_passes,
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        if catalog_structural and catalog_incubation_digest
        else catalog_digest
    )
    provider["catalog_incubation_state_digest"] = catalog_incubation_digest
    provider["catalog_passes"] = catalog_passes

    transaction: dict[str, Any] = {
        "qualifying_terminal_outcome": None,
        "manual_bootstrap": None,
        "origin": "",
        "known_before_detection": None,
        "prior_user_reported": None,
        "observation_valid": None,
        "quarantined": False,
        "evidence_verified": False,
    }
    ledger_complete = False
    try:
        from eimemory.storage.code_evolution_store import CodeEvolutionStore

        ledger = CodeEvolutionStore(runtime.store)
        scoped = ledger.list_transactions_exact_scope(
            scope=evidence_scope if evidence_scope is not None else runtime_scope,
            repository_root=str(_resolve_repo_root(repo_root)), limit=501)
        if not isinstance(scoped, list) or len(scoped) > 500:
            raise RuntimeError("code_evolution_source_page_incomplete")
        ledger_complete = True
        transaction["ledger_page_complete"] = True
        historical_transactions: list[dict[str, Any]] = []
        active, latest = _select_code_evolution_rows(
            ledger, scoped,
            current_deployment=_historical_abort_authority(
                runtime, evidence_scope if evidence_scope is not None else runtime_scope,
                checked_at=checked_at,
            ),
            historical_transactions=historical_transactions,
        )
        if historical_transactions:
            transaction["historical_transactions"] = historical_transactions
        if active is not None:
            transaction.update({
                "transaction_id": str(active.get("transaction_id") or ""),
                "incident_id": str(active.get("incident_id") or ""),
                "current_state": str(active.get("current_state") or ""),
                "origin": str(active.get("origin") or ""),
                "detector": str(active.get("detector") or ""),
                "profile_key": str(active.get("profile_key") or ""),
                # SQLite stores booleans as 0/1. Preserve the actual source
                # facts in the active projection; absent facts are unknown,
                # never evidence that the incident was previously unknown.
                **{
                    field: bool(active[field])
                    if type(active.get(field)) in {bool, int} and active[field] in (0, 1)
                    else None
                    for field in ("known_before_detection", "prior_user_reported", "manual_bootstrap")
                },
                "base_commit": str(active.get("base_commit") or ""),
                "candidate_commit": str(active.get("candidate_commit") or ""),
                "deployed_commit": str(active.get("deployed_commit") or ""),
                "quarantined": any(
                    str(row.get("current_state") or "") == "RECOVERY_QUARANTINED"
                    for row in scoped
                    if not bool(row.get("terminal"))
                ),
                "nonterminal": True,
            })
            if 'managed_incident_proof' in active:
                transaction.update(managed_incident_proof=active['managed_incident_proof'],
                    transaction_schema_version=active['schema_version'],incident_digest=active['incident_digest'],
                    **{key:active[key] for key in ('tenant_id','agent_id','workspace_id','user_id')})
        if latest is not None:
            receipt = ledger.get_terminal_receipt(str(latest.get("transaction_id") or "")) or {}
            receipt_payload = _terminal_receipt_qualification_facts(receipt)
            evidence_error = _qualifying_ledger_evidence_error(
                ledger,
                transaction_row=latest,
                terminal_receipt=receipt,
                current_provider=provider,
                capabilities=getattr(runtime, "capabilities", None),
                runtime_scope=runtime_scope,
                capability_scope=capability_scope,
                runtime=runtime,
            )
            transaction.update({
                "transaction_id": latest.get("transaction_id"),
                "incident_id": str(latest.get("incident_id") or ""),
                "origin": latest.get("origin"),
                "detector": latest.get("detector"),
                **{field: bool(latest[field])
                   if type(latest.get(field)) in {bool, int} and latest[field] in (0, 1) else None
                   for field in ("known_before_detection", "prior_user_reported", "manual_bootstrap")},
                "qualifying_terminal_outcome": receipt.get("outcome") or latest.get("current_state", "").lower(),
                # Qualification facts come only from the append-only terminal
                # receipt, never from the formerly mutable transaction payload.
                "observation_valid": receipt_payload.get("observation_valid") is True,
                "candidate_pushed_and_deployed": receipt_payload.get("candidate_pushed_and_deployed") is True,
                "rollback_executed": receipt_payload.get("rollback_executed") is True,
                "terminal_receipt_digest": str(receipt.get("receipt_digest") or ""),
                "base_commit": str(latest.get("base_commit") or ""),
                "candidate_commit": str(latest.get("candidate_commit") or ""),
                "prior_commit": str(latest.get("prior_commit") or ""),
                "deployed_commit": str(latest.get("deployed_commit") or ""),
                "quarantined": receipt.get("outcome") == "recovery_quarantined",
                "evidence_verified": not evidence_error,
                "evidence_error": evidence_error,
            })
            if 'managed_incident_proof' in latest:
                transaction.update(managed_incident_proof=latest['managed_incident_proof'],
                    transaction_schema_version=latest['schema_version'],incident_digest=latest['incident_digest'],
                    **{key:latest[key] for key in ('tenant_id','agent_id','workspace_id','user_id')})
    except Exception as exc:
        ledger_complete = False
        transaction["ledger_error"] = type(exc).__name__
        transaction["ledger_page_complete"] = False
        transaction["evidence_verified"] = False
        transaction["evidence_error"] = ("code_evolution_source_page_incomplete"
            if str(exc) == "code_evolution_source_page_incomplete" else "code_evolution_source_page_unavailable")

    if ledger_complete and not transaction.get("transaction_id"):
        quality_tx = _quality_repair_transaction(
            runtime,
            runtime_scope=evidence_scope if evidence_scope is not None else runtime_scope,
        )
        if quality_tx:
            transaction.update(quality_tx)
    lineage = getattr(runtime, "code_evolution_current_lineage", None)
    if not isinstance(lineage, Mapping):
        # The release-lineage ledger is the existing authority for current
        # release identity.  Do not let a missing convenience attribute turn
        # into a green completion claim, but do resolve a validated lineage
        # record when the runtime has the ordinary receipt and catalog
        # authorities available.
        try:
            from eimemory.governance.release.evidence_contract import current_release_identity
            from eimemory.governance.release.release_lineage import current_release_lineage

            # Release receipts and lineage belong to the report's evidence
            # scope; provider/catalog/transaction authorities keep their
            # independently selected exact runtime scope above.
            release_scope = evidence_scope if evidence_scope is not None else runtime_scope
            scope_ref = release_scope if isinstance(release_scope, ScopeRef) else ScopeRef.from_dict(dict(release_scope))
            from eimemory.governance.release.evidence_contract import (
                deployment_receipt_for_scope,
                release_owner_scope,
                same_release_authority,
                verified_deployment_receipt_identity,
            )

            current_release = current_release_identity(runtime, scope_ref)
            if current_release is None:
                lineage = {
                    "ok": False,
                    "compatible": False,
                    "reason": "current_release_identity_unavailable",
                }
            else:
                identity_scope = release_owner_scope(runtime, scope_ref, current_release)
                if callable(getattr(getattr(runtime, "store", None), "get_by_id", None)):
                    # The current service receipt may belong to its deployment
                    # operator rather than to a capability alias of the report
                    # owner. Resolve that original receipt through the service
                    # integrity contract before selecting its lineage scope.
                    # This grants no access to the owner's business memories.
                    receipt = deployment_receipt_for_scope(runtime, current_release.receipt_id, scope_ref)
                    actual = verified_deployment_receipt_identity(receipt)
                    if actual is not None and same_release_authority(actual, current_release):
                        identity_scope = receipt.scope
                lineage = current_release_lineage(
                    runtime,
                    scope=identity_scope,
                    current_release=current_release,
                    repo_root=repo_root,
                    catalog=catalog,
                    legacy_compatibility=False,
                )
                if not (
                    isinstance(lineage, Mapping)
                    and lineage.get("ok") is True
                    and lineage.get("validated") is True
                    and lineage.get("compatible") is True
                ):
                    # Release closure records the lineage attestation under
                    # the legacy-compatibility contract.  Re-verifying it only
                    # under the dynamic catalog recomputes different replay
                    # rules, rejects the compatible attestation and falls back
                    # to an older evidence-free record (current_lineage_
                    # incompatible), the same mismatch the v2 gate had in
                    # 1.14.48.  Re-verify under the contract it was recorded
                    # with; this is still a full fail-closed recomputation.
                    legacy_lineage = current_release_lineage(
                        runtime,
                        scope=identity_scope,
                        current_release=current_release,
                        repo_root=repo_root,
                        legacy_compatibility=True,
                    )
                    if (
                        isinstance(legacy_lineage, Mapping)
                        and legacy_lineage.get("ok") is True
                        and legacy_lineage.get("validated") is True
                        and legacy_lineage.get("compatible") is True
                    ):
                        lineage = {**dict(legacy_lineage), "lineage_contract": "legacy_compatibility"}
                lineage = _initial_lineage_observation(lineage)
                if isinstance(lineage, Mapping):
                    lineage = dict(lineage)
                    lineage["report_scope"] = {
                        "tenant_id": scope_ref.tenant_id,
                        "agent_id": scope_ref.agent_id,
                        "workspace_id": scope_ref.workspace_id,
                        "user_id": scope_ref.user_id,
                    }
                    if identity_scope != scope_ref:
                        lineage["shared_from_product_scope"] = True
        except Exception as exc:
            lineage = {
                "ok": False,
                "compatible": False,
                "reason": f"current_code_evolution_lineage_unavailable:{type(exc).__name__}",
            }
    lineage_result = dict(lineage)
    if transaction.get("evidence_verified") is True:
        current_release = lineage_result.get("current_release") if isinstance(lineage_result.get("current_release"), Mapping) else {}
        lineage_commit = str(current_release.get("commit") or "")
        outcome = str(transaction.get("qualifying_terminal_outcome") or "")
        if outcome == "quality_repaired":
            # A repaired quality gap counts for this release only when the
            # resolution itself names the release. Copying the current commit
            # onto an older repair is not a closed loop.
            expected_commit = str(transaction.get("release_commit") or "")
        else:
            expected_commit = str(
                transaction.get("prior_commit")
                if outcome == "rolled_back_healthy"
                else transaction.get("deployed_commit")
                or transaction.get("candidate_commit")
                or ""
            )
        if (
            lineage_result.get("ok") is not True
            or lineage_result.get("compatible") is not True
            or not lineage_commit
            or lineage_commit != expected_commit
        ):
            transaction["evidence_verified"] = False
            transaction["evidence_error"] = "terminal_transaction_lineage_mismatch"
    from eimemory.contracts.code_incident_provenance import qualification_provenance
    return provider, qualification_provenance(transaction), lineage_result


def _quality_repair_transaction(
    runtime: Any,
    *,
    runtime_scope: Mapping[str, Any] | ScopeRef,
) -> dict[str, Any] | None:
    """Map a machine quality-gate fail→pass cycle onto the L5 product envelope."""

    from eimemory.governance.learning.quality_gap_intake import QUALITY_GAP_SOURCE

    store = getattr(runtime, "store", None)
    list_records = getattr(store, "list_records_by_sources_exact_scope", None)
    if not callable(list_records):
        return {"evidence_verified": False, "quality_page_complete": False,
                "evidence_error": "quality_repair_source_page_unavailable"}
    scope = runtime_scope if isinstance(runtime_scope, ScopeRef) else ScopeRef.from_dict(dict(runtime_scope))
    try:
        # Filter the exact report owner and producer in SQL before applying
        # the sentinel. Registry aliases and unrelated reflections cannot
        # provide, hide or consume the page for a quality-resolution chain.
        records = list_records(kinds=["reflection"], sources=[QUALITY_GAP_SOURCE], scope=scope, limit=501)
    except (TypeError, ValueError, RuntimeError, OSError, sqlite3.Error):
        return {"evidence_verified": False, "quality_page_complete": False,
                "evidence_error": "quality_repair_source_page_unavailable"}
    if not isinstance(records, list) or len(records) > 500:
        return {"evidence_verified": False, "quality_page_complete": False,
                "evidence_error": "quality_repair_source_page_incomplete"}
    if any(getattr(record, "scope", None) != scope or getattr(record, "source", None) != QUALITY_GAP_SOURCE
           or getattr(record, "kind", None) != "reflection" for record in records):
        return {"evidence_verified": False, "quality_page_complete": False,
                "evidence_error": "quality_repair_source_page_mismatched"}
    latest = _current_quality_resolution(records, scope=scope, source=QUALITY_GAP_SOURCE)
    if latest is None:
        return None
    meta = latest.meta if isinstance(latest.meta, Mapping) else {}
    gap_id = str(meta.get("resolves_gap_id") or "")
    report_digest = str(meta.get("report_digest") or "")
    material = f"{latest.record_id}:{gap_id}:{report_digest}".encode("utf-8")
    quality_chain_digest = sha256(material).hexdigest()
    release_commit = str(meta.get("release_commit") or "").strip().lower()
    deployment_receipt_id = str(meta.get("deployment_receipt_id") or "").strip()
    release_bound = len(release_commit) == 40 and all(char in "0123456789abcdef" for char in release_commit) and bool(deployment_receipt_id)
    return {
        "transaction_id": f"quality-repair:{gap_id}",
        "qualifying_terminal_outcome": "quality_repaired",
        "origin": "system_detector",
        "detector": QUALITY_GAP_SOURCE,
        # The producer records a gate transition, not these incident facts or
        # the product observation contract. A valid current chain is useful
        # diagnostic evidence; never fill missing provenance with negatives.
        "known_before_detection": None,
        "prior_user_reported": None,
        "manual_bootstrap": None,
        "observation_valid": None,
        "quarantined": False,
        "nonterminal": False,
        "evidence_verified": False,
        "evidence_error": "quality_repair_provenance_unproven" if release_bound else "quality_repair_release_unbound",
        "evidence_gaps": [
            "quality_repair_provenance_unproven",
            *([] if release_bound else ["quality_repair_release_unbound"]),
        ],
        "release_commit": release_commit,
        "deployment_receipt_id": deployment_receipt_id,
        # This identifies the observed fail-to-pass chain, not an immutable
        # terminal receipt or a completed product observation window.
        "quality_chain_digest": quality_chain_digest,
        "terminal_receipt_digest": "",
        "quality_gap_id": gap_id,
        "quality_resolution_id": latest.record_id,
        "quality_page_complete": True,
    }


def _quality_observation_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc) if parsed.utcoffset() is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def _current_quality_resolution(records: list[Any], *, scope: ScopeRef, source: str) -> Any | None:
    return _current_quality_tip(records, scope=scope, source=source, resolution_only=True)


def _current_quality_tip(
    records: list[Any], *, scope: ScopeRef, source: str, resolution_only: bool = False,
) -> Any | None:
    """Qualify current machine-produced chains, not shared-read visibility.

    Supersedes/resolves edges establish versions; list order and record IDs do
    not establish closure. An incomplete or ambiguous chain supplies no repair
    credit. Different semantic keys remain independent evidence opportunities.
    """

    groups: dict[str, list[Any]] = {}
    identities: dict[str, int] = {}
    for record in records:
        if (getattr(record, "scope", None) != scope
                or getattr(record, "source", None) != source
                or getattr(record, "kind", None) != "reflection"):
            continue
        meta = getattr(record, "meta", None)
        content = getattr(record, "content", None)
        if not isinstance(meta, Mapping) or not isinstance(content, Mapping):
            return None
        if meta.get("report_type") not in {"quality_gap", "quality_gap_resolution"}:
            continue
        key = meta.get("semantic_key")
        record_id = getattr(record, "record_id", None)
        if not isinstance(key, str) or not key or not isinstance(record_id, str) or not record_id:
            return None
        groups.setdefault(key, []).append(record)
        identities[record_id] = identities.get(record_id, 0) + 1

    candidates: list[tuple[datetime, str, Any]] = []
    for key, members in groups.items():
        rows: dict[str, tuple[Any, str, datetime | None]] = {}
        valid = True
        for record in members:
            meta, content = record.meta, record.content
            record_id = record.record_id
            capability = meta.get("target_capability")
            if (identities[record_id] != 1
                    or meta.get("schema") != "eimemory.quality_gap.v1"
                    or content.get("schema") != "eimemory.quality_gap.v1"
                    or content.get("semantic_key") != key
                    or not isinstance(capability, str) or not capability
                    or content.get("target_capability") != capability):
                valid = False
                break
            if meta.get("report_type") == "quality_gap_resolution":
                resolution = content.get("resolution")
                parent = meta.get("resolves_gap_id")
                observed = _quality_observation_time(meta.get("resolved_at"))
                digest = str(meta.get("report_digest") or "")
                valid = bool(
                    record.status == "resolved"
                    and isinstance(parent, str) and parent
                    and content.get("resolves_gap_id") == parent
                    and isinstance(resolution, Mapping)
                    and resolution.get("status") == "passed"
                    and resolution.get("report_digest") == digest
                    and len(digest) == 64 and all(char in "0123456789abcdef" for char in digest)
                    and observed is not None
                    and _quality_observation_time(resolution.get("observed_at")) == observed
                )
            else:
                parent = content.get("supersedes_gap_id", "")
                observed = _quality_observation_time(getattr(getattr(record, "time", None), "occurred_at", None))
                valid = bool(
                    record.status == "active"
                    and isinstance(parent, str)
                    and meta.get("supersedes_gap_id", "") == parent
                    and observed is not None
                )
            if not valid:
                break
            rows[record_id] = (record, parent, observed)
        if not valid:
            continue
        referenced: set[str] = set()
        for record_id, (record, parent, observed) in rows.items():
            if parent:
                predecessor = rows.get(parent)
                if (predecessor is None
                        or predecessor[0].meta.get("target_capability") != record.meta.get("target_capability")
                        or observed < predecessor[2]
                        or (record.meta.get("report_type") == "quality_gap_resolution"
                            and predecessor[0].meta.get("report_type") != "quality_gap")):
                    valid = False
                    break
                referenced.add(parent)
            visited: set[str] = set()
            cursor = record_id
            while cursor:
                if cursor in visited or cursor not in rows:
                    valid = False
                    break
                visited.add(cursor)
                cursor = rows[cursor][1]
            if not valid:
                break
        tips = set(rows) - referenced
        if not valid or len(tips) != 1:
            continue
        tip = rows[next(iter(tips))]
        if not resolution_only or tip[0].meta.get("report_type") == "quality_gap_resolution":
            candidates.append((tip[2], tip[0].record_id, tip[0]))
    return max(candidates, key=lambda item: item[:2])[2] if candidates else None


def _historical_abort_authority(
    runtime: Any, scope: Mapping[str, Any] | ScopeRef,
    *, checked_at: str = "",
) -> dict[str, Any] | None:
    """Resolve current receipt authority; absence never dismisses a ledger row."""

    from eimemory.governance.release.evidence_contract import (
        current_release_identity, deployment_receipt_for_scope,
        same_release_authority, verified_deployment_receipt_identity,
    )

    owner = scope if isinstance(scope, ScopeRef) else ScopeRef.from_dict(dict(scope))
    try:
        trusted_now = _quality_observation_time(now_iso())
        checked = _quality_observation_time(checked_at) if checked_at else trusted_now
        if checked is None or trusted_now is None:
            return None
        cutoff = min(checked, trusted_now)
        current = current_release_identity(runtime, owner)
        if current is None or not current.complete:
            return None
        receipt = deployment_receipt_for_scope(runtime, current.receipt_id, owner)
        actual = verified_deployment_receipt_identity(receipt)
        created_at = getattr(getattr(receipt, "time", None), "created_at", None)
        if (actual is None or not same_release_authority(actual, current)
                or getattr(receipt, "record_id", None) != current.receipt_id
                or getattr(getattr(receipt, "scope", None), "tenant_id", None) != owner.tenant_id
                or _quality_observation_time(created_at) is None
                or _quality_observation_time(created_at) > cutoff
                or not same_release_authority(current, current_release_identity(runtime, owner))):
            return None
        snapshot = json.dumps(receipt.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return {
            "commit": current.commit, "receipt_id": current.receipt_id,
            "created_at": created_at, "receipt_snapshot_digest": sha256(snapshot.encode()).hexdigest(),
            "checked_at": cutoff.isoformat(),
            "scope": {key: getattr(owner, key) for key in ("tenant_id", "agent_id", "workspace_id", "user_id")},
        }
    except (AttributeError, TypeError, ValueError, RuntimeError, OSError, sqlite3.Error):
        return None


def _historical_predeployment_abort(
    ledger: Any, row: Mapping[str, Any], authority: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Archive only a verified abort superseded by a later deployed release.

    This proves historical relevance, never autonomous incident provenance or
    product completion. Qualifying outcomes and uncertain evidence stay current.
    """

    outcomes = {
        "ABORTED_CANDIDATE_RESTORED": "aborted_candidate_restored",
        "ABORTED_NO_EXTERNAL_EFFECT": "aborted_no_external_effect",
    }
    outcome = outcomes.get(str(row.get("current_state") or ""))
    if authority is None or outcome is None:
        return None
    expected_scope = authority.get("scope")
    if (not isinstance(expected_scope, Mapping)
            or any(row.get(key) != expected_scope.get(key)
                   for key in ("tenant_id", "agent_id", "workspace_id", "user_id"))):
        return None
    base = row.get("base_commit")
    current = authority.get("commit")
    if (not isinstance(base, str) or len(base) != 40 or any(c not in "0123456789abcdef" for c in base)
            or not isinstance(current, str) or len(current) != 40
            or any(c not in "0123456789abcdef" for c in current) or base == current
            or row.get("candidate_commit") != "" or row.get("deployed_commit") != ""):
        return None
    # The native read verifies the immutable payload digest and its normalized
    # identity. Exceptions propagate to the existing fail-closed ledger path.
    receipt = ledger.get_terminal_receipt(str(row.get("transaction_id") or ""))
    if not isinstance(receipt, Mapping):
        return None
    payload = receipt.get("payload")
    receipt_digest = receipt.get("receipt_digest")
    if (not isinstance(payload, Mapping) or not isinstance(receipt_digest, str)
            or len(receipt_digest) != 64
            or any(c not in "0123456789abcdef" for c in receipt_digest)
            or receipt.get("transaction_id") != row.get("transaction_id")
            or receipt_digest != row.get("terminal_receipt_digest")
            or receipt.get("outcome") != outcome or receipt.get("base_commit") != base
            or receipt.get("candidate_commit") != "" or receipt.get("deployed_commit") != ""):
        return None
    encoded_receipt = json.dumps(dict(payload), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    if sha256(encoded_receipt.encode()).hexdigest() != receipt_digest:
        return None
    for key in ("transaction_id", "outcome", "base_commit", "candidate_commit", "deployed_commit", "created_at"):
        if payload.get(key) != receipt.get(key):
            return None
    terminal_at = _quality_observation_time(receipt.get("created_at"))
    deployed_at = _quality_observation_time(authority.get("created_at"))
    checked_at = _quality_observation_time(authority.get("checked_at"))
    if (terminal_at is None or deployed_at is None or checked_at is None
            or not terminal_at < deployed_at <= checked_at):
        return None
    # Preserve the complete original snapshots as canonical JSON, plus explicit
    # adverse facts. Historical error keys must not masquerade as an exception
    # in the current reader; the native archive still hashes every byte.
    encoded_transaction = json.dumps(dict(row), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    from eimemory.contracts.code_incident_provenance import qualification_provenance
    facts = qualification_provenance(row)
    return {
        "classification": "historical_predeployment_abort",
        "transaction_id": row["transaction_id"], "outcome": outcome,
        "terminal_receipt_digest": receipt_digest, "base_commit": base,
        "known_before_detection": facts.get("known_before_detection"),
        "prior_user_reported": facts.get("prior_user_reported"),
        "manual_bootstrap": facts.get("manual_bootstrap"), "origin": facts.get("origin"),
        "terminal_created_at": receipt["created_at"], "current_deployment": dict(authority),
        "ledger_transaction_json": encoded_transaction,
        "ledger_transaction_digest": sha256(encoded_transaction.encode()).hexdigest(),
        "terminal_receipt_json": encoded_receipt,
        "qualifies_for_product_completion": False,
    }


def _select_code_evolution_rows(
    ledger: Any,
    scoped_rows: list[dict[str, Any]],
    *,
    current_deployment: Mapping[str, Any] | None = None,
    historical_transactions: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Select the current transaction or the latest unresolved terminal."""

    nonterminal = [row for row in scoped_rows if not bool(row.get("terminal"))]
    if nonterminal:
        # ``list_transactions`` is ordered by updated_at descending.
        return nonterminal[0], None
    # An unresolved quarantine is a repository barrier even if a newer terminal
    # happens to precede it. Never choose a favourable row around that barrier.
    for row in scoped_rows:
        if (bool(row.get("terminal")) and row.get("current_state") == "RECOVERY_QUARANTINED"
                and ledger.get_quarantine_resolution(str(row.get("transaction_id") or "")) is None):
            return None, row
    for row in scoped_rows:
        if not bool(row.get("terminal")):
            continue
        if str(row.get("current_state") or "") == "RECOVERY_QUARANTINED":
            continue
        historical = _historical_predeployment_abort(ledger, row, current_deployment)
        if historical is not None:
            if historical_transactions is not None:
                historical_transactions.append(historical)
            continue
        return None, row
    return None, None


def _controlled_drill_bounded_verification(
    transaction_row: Mapping[str, Any],
    terminal_receipt: Mapping[str, Any],
) -> bool:
    """True when a verified drill is bound to the already-deployed current release."""

    from eimemory.contracts.code_incident_provenance import is_controlled_drill

    payload = _terminal_receipt_qualification_facts(terminal_receipt)
    base = str(transaction_row.get("base_commit") or "").strip().lower()
    candidate = str(transaction_row.get("candidate_commit") or "").strip().lower()
    deployed = str(transaction_row.get("deployed_commit") or "").strip().lower()
    return (
        is_controlled_drill(transaction_row)
        and payload.get("qualification_basis") == "controlled_drill"
        and payload.get("bounded_verification") is True
        and payload.get("current_release_bound") is True
        and len(base) == 40
        and all(char in "0123456789abcdef" for char in base)
        and base == candidate == deployed
        and str(terminal_receipt.get("base_commit") or "").strip().lower() == base
        and str(terminal_receipt.get("candidate_commit") or "").strip().lower() == candidate
    )


def _qualifying_ledger_evidence_error(
    ledger: Any,
    *,
    transaction_row: Mapping[str, Any],
    terminal_receipt: Mapping[str, Any],
    current_provider: Mapping[str, Any],
    capabilities: Any,
    runtime_scope: Mapping[str, Any] | ScopeRef,
    capability_scope: str,
    runtime: Any = None,
) -> str:
    """Revalidate one terminal candidate from append-only authorities only."""

    transaction_id = str(transaction_row.get("transaction_id") or "")
    outcome = str(terminal_receipt.get("outcome") or "")
    if (
        terminal_receipt.get("transaction_id") != transaction_id
        or transaction_row.get("terminal_receipt_digest") != terminal_receipt.get("receipt_digest")
        or not str(terminal_receipt.get("receipt_digest") or "")
    ):
        return "terminal_receipt_identity_mismatch"
    nonqualifying_states = {
        "aborted_candidate_restored": "ABORTED_CANDIDATE_RESTORED",
        "aborted_no_external_effect": "ABORTED_NO_EXTERNAL_EFFECT",
    }
    if outcome in nonqualifying_states and transaction_row.get("current_state") != nonqualifying_states[outcome]:
        return "terminal_nonqualifying_state_outcome_mismatch"
    expected_state = {
        "succeeded_sedimented": "SUCCEEDED_SEDIMENTED",
        "rolled_back_healthy": "ROLLED_BACK_HEALTHY",
    }.get(outcome)
    if expected_state is None or transaction_row.get("current_state") != expected_state:
        return "terminal_state_outcome_mismatch"
    if 'managed_incident_proof' in transaction_row:
        from eimemory.governance.evolution.managed_code_incident_proof import qualification_evidence
        try:
            qualified=qualification_evidence(transaction_row)
            if terminal_receipt.get('payload',{}).get('managed_incident_proof')!=qualified['snapshot']:
                return 'terminal_managed_incident_proof_mismatch'
        except (TypeError,ValueError,KeyError,RuntimeError,OSError):
            return 'terminal_managed_incident_proof_unverified'
    from eimemory.adapters.hermes.code_implementation import (
        BINDING_ID,
        CAPABILITY_ID,
        PROVIDER_INSTANCE_ID,
        PROVIDER_KIND,
        REVISION_ID,
    )

    exact_provider = {
        "capability_id": CAPABILITY_ID,
        "revision_id": REVISION_ID,
        "binding_id": BINDING_ID,
        "provider_kind": PROVIDER_KIND,
        "provider_instance_id": PROVIDER_INSTANCE_ID,
    }
    for field, expected in exact_provider.items():
        if str(transaction_row.get(field) or "") != expected:
            return f"terminal_{field}_mismatch"
    if str(transaction_row.get("implementation_digest") or "") != str(current_provider.get("implementation_digest") or ""):
        return "terminal_provider_digest_mismatch"
    from eimemory.governance.evolution.code_evolution_provider_authority import (
        transaction_provider_authority, verify_provider_authority,
    )
    try:
        authority = transaction_provider_authority(transaction_row)
        if authority is not None:
            if runtime is None:
                return 'terminal_provider_authority_unavailable'
            owner = {key: transaction_row[key] for key in ('tenant_id','agent_id','workspace_id','user_id')}
            verify_provider_authority(runtime, authority, owner_scope=owner,
                profile_key=str(transaction_row.get('profile_key') or ''))
            if (dict(runtime_scope) if isinstance(runtime_scope, Mapping) else
                    {key:getattr(runtime_scope,key) for key in owner}) != authority['provider_scope']:
                return 'terminal_provider_authority_scope_mismatch'
            if _terminal_receipt_qualification_facts(terminal_receipt).get('capability_authority') != authority:
                return 'terminal_provider_authority_receipt_mismatch'
    except (TypeError, ValueError, KeyError, RuntimeError):
        return 'terminal_provider_authority_unverified'
    advertisement_error = _historical_advertisement_evidence_error(
        capabilities,
        transaction_row=transaction_row,
        runtime_scope=runtime_scope,
        capability_scope=capability_scope,
        runtime=runtime,
    )
    if advertisement_error:
        return advertisement_error
    if str(transaction_row.get("catalog_case_id") or "") != "hongtu_code_implementation_v2":
        return "terminal_catalog_case_mismatch"
    for field in (
        "incident_digest",
        "implementation_digest",
        "advertisement_digest",
        "catalog_snapshot_digest",
        "proposal_digest",
        "patch_digest",
        "candidate_tree_digest",
        "policy_digest",
        "authorization_digest",
    ):
        value = str(transaction_row.get(field) or "").strip().lower()
        if len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
            return f"terminal_{field}_invalid"
    for field in ("base_commit", "candidate_commit"):
        value = str(transaction_row.get(field) or "").strip().lower()
        if len(value) != 40 or any(char not in "0123456789abcdef" for char in value):
            return f"terminal_{field}_invalid"
    receipt_payload = _terminal_receipt_qualification_facts(terminal_receipt)
    if (
        terminal_receipt.get("incident_digest") != transaction_row.get("incident_digest")
        or terminal_receipt.get("provider_digest") != transaction_row.get("implementation_digest")
        or terminal_receipt.get("policy_digest") != transaction_row.get("policy_digest")
        or terminal_receipt.get("authorization_digest") != transaction_row.get("authorization_digest")
        or terminal_receipt.get("base_commit") != transaction_row.get("base_commit")
        or terminal_receipt.get("candidate_commit") != transaction_row.get("candidate_commit")
    ):
        return "terminal_receipt_coordinates_mismatch"
    deployment_digest = str(receipt_payload.get("deployment_receipt_digest") or "").strip().lower()
    observation_digest = str(terminal_receipt.get("observation_digest") or "").strip().lower()
    if any(
        len(value) != 64 or any(char not in "0123456789abcdef" for char in value)
        for value in (deployment_digest, observation_digest)
    ):
        return "terminal_deployment_or_observation_digest_invalid"
    consumption = ledger.get_policy_consumption(str(transaction_row.get("policy_digest") or ""))
    if (
        not isinstance(consumption, Mapping)
        or consumption.get("transaction_id") != transaction_id
        or consumption.get("authorization_receipt_digest") != transaction_row.get("authorization_digest")
    ):
        return "terminal_policy_consumption_invalid"
    receipts = ledger.list_verification_receipts(transaction_id)
    if {str(row.get("verification_kind") or "") for row in receipts} != {"focused", "regression", "full_suite"}:
        return "terminal_verification_receipts_incomplete"
    for receipt in receipts:
        if (
            receipt.get("result") != "pass"
            or int(receipt.get("exit_status", 1)) != 0
            or receipt.get("base_commit") != transaction_row.get("base_commit")
            or receipt.get("patch_digest") != transaction_row.get("patch_digest")
            or receipt.get("candidate_tree_digest") != transaction_row.get("candidate_tree_digest")
        ):
            return "terminal_verification_receipt_mismatch"
    events = ledger.list_step_events(transaction_id, limit=2_000)
    reached = {str(event.get("to_state") or "") for event in events}
    required_states = {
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
    }
    bounded_drill = _controlled_drill_bounded_verification(transaction_row, terminal_receipt)
    if bounded_drill:
        # A current-release-bound drill verifies the already-deployed commit.
        # It must still run official verification, policy consumption, and
        # observation, but it must not invent commit/push/deploy events.
        required_states = required_states - {
            "COMMIT_INTENT",
            "COMMITTED",
            "PUSH_INTENT",
            "PUSHED",
            "DEPLOY_INTENT",
            "DEPLOYED_VERIFIED",
        }
    if not required_states.issubset(reached):
        return "terminal_state_event_chain_incomplete"
    if outcome == "rolled_back_healthy" and not {"ROLLBACK_INTENT", "ROLLED_BACK_HEALTHY"}.issubset(reached):
        return "terminal_rollback_event_chain_incomplete"
    if bounded_drill:
        if receipt_payload.get("candidate_pushed_and_deployed") is True:
            return "terminal_drill_must_not_claim_new_deployment"
    elif receipt_payload.get("candidate_pushed_and_deployed") is not True:
        return "terminal_candidate_deployment_unproven"
    if receipt_payload.get("observation_valid") is not True:
        return "terminal_observation_unproven"
    if outcome == "rolled_back_healthy" and receipt_payload.get("rollback_executed") is not True:
        return "terminal_rollback_execution_unproven"
    return ""


def _historical_advertisement_evidence_error(
    capabilities: Any,
    *,
    transaction_row: Mapping[str, Any],
    runtime_scope: Mapping[str, Any] | ScopeRef,
    capability_scope: str,
    runtime: Any = None,
) -> str:
    """Revalidate the transaction-time ad while current liveness refreshes.

    Refresh advertisements are immutable and overlap by design.  Requiring a
    terminal transaction's original digest to equal the latest live digest
    would make a valid 8-hour observation impossible after the first timer
    tick.  The transaction keeps its exact historical coordinate; this helper
    resolves that coordinate from the durable capability authority and checks
    every provider/binding/implementation field.  The provider resolver still
    independently requires a current fresh advertisement and live health.
    """

    advertisement_id = str(transaction_row.get("advertisement_id") or "")
    advertisement_digest = str(transaction_row.get("advertisement_digest") or "").strip().lower()
    if not advertisement_id:
        return "terminal_advertisement_id_missing"
    context = getattr(capabilities, "advertisement_context", None)
    if not callable(context):
        return "terminal_advertisement_authority_unavailable"
    from eimemory.governance.evolution.code_evolution_provider_authority import (
        transaction_provider_authority, verify_provider_authority,
    )
    try:
        authority = transaction_provider_authority(transaction_row)
        owner = {key: transaction_row[key] for key in ('tenant_id','agent_id','workspace_id','user_id')
                 if key in transaction_row}
        if authority is not None:
            if runtime is None:
                return 'terminal_provider_authority_unavailable'
            verify_provider_authority(runtime, authority, owner_scope=owner)
            scope = authority['provider_scope']
        elif len(owner) == 4:
            # Older transactions retain their original exact registry authority.
            scope = owner
        elif isinstance(runtime_scope, Mapping):
            scope = dict(runtime_scope)
        else:
            scope = {key:getattr(runtime_scope,key) for key in ('tenant_id','agent_id','workspace_id','user_id')}
    except (TypeError, ValueError, KeyError, RuntimeError):
        return 'terminal_provider_authority_unverified'
    try:
        advertisement = context(
            advertisement_id,
            runtime_scope=scope,
            capability_scope=capability_scope,
        )
    except (RuntimeError, TypeError, ValueError):
        return "terminal_advertisement_authority_unavailable"
    if not isinstance(advertisement, Mapping):
        return "terminal_advertisement_unavailable"
    if (
        advertisement.get("entity_id") != advertisement_id
        or str(advertisement.get("entity_digest") or "").strip().lower()
        != advertisement_digest
        or advertisement.get("status") != "active"
    ):
        return "terminal_advertisement_identity_mismatch"
    descriptor = advertisement.get("descriptor")
    if not isinstance(descriptor, Mapping):
        return "terminal_advertisement_descriptor_invalid"
    environment = descriptor.get("environment_fingerprint")
    if not isinstance(environment, Mapping):
        return "terminal_advertisement_descriptor_invalid"
    from eimemory.adapters.hermes.code_implementation import (
        PROVIDER_INSTANCE_ID,
        PROVIDER_KIND,
        REVISION_ID,
        SIDE_EFFECT_CLASS,
        binding_id_for_implementation,
    )

    implementation_digest = str(transaction_row.get("implementation_digest") or "")
    expected_revision = str(transaction_row.get("revision_id") or REVISION_ID)
    expected_binding = str(transaction_row.get("binding_id") or "") or binding_id_for_implementation(
        implementation_digest
    )
    exact = {
        "binding_id": expected_binding,
        "capability_revision_id": expected_revision,
        "provider_kind": PROVIDER_KIND,
        "provider_instance_id": PROVIDER_INSTANCE_ID,
        "side_effect_class": SIDE_EFFECT_CLASS,
    }
    if any(str(descriptor.get(field) or "") != expected for field, expected in exact.items()):
        return "terminal_advertisement_provider_mismatch"
    if (
        str(environment.get("implementation_digest") or "") != implementation_digest
        or "propose_patch_v2" not in tuple(descriptor.get("operations") or ())
    ):
        return "terminal_advertisement_provider_mismatch"
    return ""


__all__ = [
    "L5_READER_SCHEMA",
    "L5_V3_READER_SCHEMA",
    "L5ReaderError",
    "build_l5_effective_report",
    "resolve_l5_reader_mode",
]
