from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from typing import Any, Callable, cast
from uuid import uuid4

from eimemory.governance.runtime_protocol import GovernanceRuntime

from eimemory.events import normalize_scope
from eimemory.governance.promotion.policy_rollout import next_rollout_id, now_utc, policy_version
from eimemory.governance.promotion.rollout_lifecycle import record_lifecycle_event
from eimemory.governance.outcome_evidence import outcome_evidence
from eimemory.governance.evolution.code_evolution_observation import (
    OBSERVATION_HOURS as CODE_EVOLUTION_OBSERVATION_HOURS,
    OBSERVATION_OFFSETS as CODE_EVOLUTION_OBSERVATION_OFFSETS,
    observation_phase as _shared_observation_phase,
    parse_observation_time as _shared_parse_observation_time,
    compact_observation_samples,
    native_observation_clock, verified_observation_clock, observation_clock_discontinuity,
    observation_monotonic_complete, MAX_WINDOW_RESTARTS,
)
from eimemory.models.records import RecordEnvelope, ScopeRef
from eimemory.models.source_partitions import normalize_source_id


REQUIRED_OBSERVATIONS = 3
WATCH_STATUS = "shadow_observe"


class _WatchInitializationIdentityConflict(RuntimeError):
    """The selected initialization namespace changed before its write."""


def initialize_promotion_watch(
    runtime: GovernanceRuntime,
    *,
    candidate: RecordEnvelope,
    scope: dict[str, Any] | ScopeRef | None,
    promotion_request_id: str,
    applied_pattern_ids: list[str],
) -> dict[str, Any]:
    initialized: list[dict[str, Any]] = []
    missing: list[str] = []
    identity_errors: dict[str, str] = {}
    resolved_scope = scope or candidate.scope
    for pattern_id in applied_pattern_ids:
        artifact, identity_error = _resolve_watch_artifact(runtime, artifact_id=str(pattern_id), scope=resolved_scope)
        if identity_error:
            identity_errors[str(pattern_id)] = identity_error
        if not artifact or artifact.get("status") in {"rolled_back", "quarantined"}:
            missing.append(str(pattern_id))
            continue
        artifact = dict(artifact)
        artifact.setdefault("_watch_artifact_kind", "intent_pattern")
        watch = _initial_watch(
            candidate_id=candidate.record_id,
            promotion_request_id=promotion_request_id,
            pattern_id=str(pattern_id),
        )
        existing_watch = {}
        if artifact.get("_watch_artifact_kind") == "memory_rule":
            if candidate.scope != _scope(resolved_scope) or artifact.get("status") not in {"shadow", "active"}:
                missing.append(str(pattern_id))
                continue
            existing_watch = artifact.get("post_promotion_watch") or {}
            if existing_watch:
                # A repeat initialization must not reset accumulated evidence or
                # rebind a watch to a different promotion.
                if (existing_watch.get("candidate_id") != candidate.record_id
                        or existing_watch.get("promotion_request_id", "") != promotion_request_id
                        or existing_watch.get("candidate_source_id", candidate.source_id) != candidate.source_id):
                    missing.append(str(pattern_id))
                    continue
                watch = dict(existing_watch)
            watch["artifact_source_id"] = artifact["_watch_record"].source_id
            watch["candidate_source_id"] = candidate.source_id
            request = _exact_watch_record(runtime, promotion_request_id, scope=resolved_scope)
            if request is not None:
                bound_source = watch.get("promotion_request_source_id")
                if bound_source and bound_source != request.source_id:
                    missing.append(str(pattern_id))
                    continue
                watch["promotion_request_source_id"] = request.source_id
        if not (artifact.get("_watch_artifact_kind") == "memory_rule" and existing_watch):
            artifact["status"] = "shadow"
        artifact["post_promotion_watch"] = watch
        try:
            _write_watch_artifact(runtime, artifact, scope=resolved_scope)
        except _WatchInitializationIdentityConflict as exc:
            missing.append(str(pattern_id))
            identity_errors[str(pattern_id)] = str(exc)
            continue
        initialized.append({
            "pattern_id": str(pattern_id),
            "status": WATCH_STATUS,
            "artifact_kind": str(artifact.get("_watch_artifact_kind") or "intent_pattern"),
        })
    ok = bool(applied_pattern_ids) and not missing and len(initialized) == len(applied_pattern_ids)
    return {
        "ok": ok,
        "status": WATCH_STATUS if ok else "watch_init_failed",
        "patterns": initialized,
        "missing_artifact_ids": missing,
        "required_observations": REQUIRED_OBSERVATIONS,
        **({"identity_errors": identity_errors} if identity_errors else {}),
    }


def record_outcome_observations(
    runtime: GovernanceRuntime,
    *,
    event_id: str,
    outcome_payload: dict[str, Any],
    scope: dict[str, Any] | ScopeRef | None = None,
) -> list[dict[str, Any]]:
    reports: list[dict[str, Any]] = []
    if not _production_outcome(outcome_payload):
        return reports
    attribution = _outcome_policy_attribution(runtime, event_id=event_id, outcome_payload=outcome_payload, scope=scope)
    for pattern_id in attribution["pattern_ids"]:
        pattern = _load_pattern(runtime, pattern_id=pattern_id, scope=scope)
        watch = dict((pattern or {}).get("post_promotion_watch") or {})
        if watch.get("status") not in {WATCH_STATUS, "active"}:
            continue
        details = {
            "outcome_id": str(outcome_payload.get("id") or ""),
            "outcome_event_id": str(event_id or outcome_payload.get("event_id") or ""),
            "outcome_trace_id": str(outcome_payload.get("trace_id") or ""),
            "audit_record_id": str(attribution.get("audit_record_id") or ""),
            "selected_records": list(attribution.get("selected_records") or []),
            "policy_version_ids": dict(attribution.get("policy_version_ids") or {}),
        }
        reports.append(
            record_promotion_observation(
                runtime,
                pattern_id=pattern_id,
                scope=scope,
                event_id=event_id,
                hit=True,
                improved=_improved_from_outcome(outcome_payload),
                outcome=str(outcome_payload.get("outcome") or ""),
                reason=str(outcome_payload.get("reason") or outcome_payload.get("correction_from_user") or ""),
                details=details,
            )
        )
    return reports


def observe_code_evolution_transaction(
    runtime: GovernanceRuntime,
    *,
    transaction_id: str,
) -> dict[str, Any]:
    """Sample and record one observation from protected live authorities."""

    from eimemory.governance.evolution.code_evolution_effects import sample_code_evolution_observation
    from eimemory.governance.evolution.code_evolution_transaction import CodeEvolutionTransactionManager

    manager = CodeEvolutionTransactionManager(
        runtime,
        owner_id=f"learn-watch:observation:{uuid4().hex}",
    )
    transaction = manager.store.get_transaction(transaction_id)
    if transaction is None:
        return {"ok": False, "status": "not_found", "transaction_id": transaction_id}
    sample = sample_code_evolution_observation(runtime, transaction=transaction)
    if sample.get("ok") is False:
        return {
            "ok": False,
            "status": "observation_authority_unavailable",
            "transaction_id": transaction_id,
            "reason": str(sample.get("reason") or "observation_sample_unavailable"),
        }
    if sample.get("duplicate_phase") is True:
        return {
            "ok": True,
            "transaction_id": transaction_id,
            "status": "duplicate",
            "sample_key": str(sample.get("sample_key") or ""),
        }
    return _record_code_evolution_observation_sample(
        runtime,
        transaction_id=transaction_id,
        sample=sample,
        owner_id=manager.owner_id,
    )


def _record_code_evolution_observation_sample(
    runtime: GovernanceRuntime,
    *,
    transaction_id: str,
    sample: dict[str, Any],
    owner_id: str = "",
    observed_at: str = "",
) -> dict[str, Any]:
    """Append one lease-owned 8-hour transaction observation.

    Samples are ledger step events, not a parallel watch database.  The
    deterministic sample key makes timer restarts and duplicate deliveries
    idempotent while every external recovery edge remains intent-first.
    """

    from eimemory.governance.evolution.code_evolution_transaction import (
        CodeEvolutionTransactionManager,
    )
    from eimemory.storage.code_evolution_store import CodeEvolutionConflict, CodeEvolutionLeaseBusy, digest_json, utc_now

    if not isinstance(sample, dict):
        return {"ok": False, "status": "blocked", "reason": "observation_sample_invalid"}
    required = (
        "commit",
        "release_identity",
        "provider_advertisement_digest",
        "deployment_receipt_digest",
        "incident_measure",
    )
    missing = [
        field
        for field in required
        if field != "incident_measure" and not str(sample.get(field) or "").strip()
    ]
    if "incident_measure" not in sample or not isinstance(sample.get("incident_measure"), dict):
        missing.append("incident_measure")
    if missing:
        return {"ok": False, "status": "blocked", "reason": "observation_sample_fields_missing", "missing": missing}
    manager = CodeEvolutionTransactionManager(
        runtime,
        owner_id=owner_id or f"learn-watch:{transaction_id}",
    )
    lease_acquired = False
    try:
        transaction = manager.store.get_transaction(transaction_id)
        if transaction is None:
            return {"ok": False, "status": "not_found", "transaction_id": transaction_id}
        if bool(transaction.get("terminal")):
            return {"ok": True, "status": "terminal", "transaction_id": transaction_id}
        manager.acquire_lease(transaction_id)
        lease_acquired = True
        transaction = manager.store.get_transaction(transaction_id) or transaction
        current_state = str(transaction.get("current_state") or "")
        if current_state != "OBSERVING":
            return {
                "ok": False,
                "status": "observation_state_invalid",
                "transaction_id": transaction_id,
                "state": current_state,
            }
        claimed_at = str(observed_at or sample.get("observed_at") or utc_now())
        try:
            clock = verified_observation_clock(native_observation_clock())
            clock_error = observation_clock_discontinuity(None, clock, claimed_at)
        except (OSError, ValueError):
            clock, clock_error = {}, 'native_observation_clock_unavailable'
        checked_at = clock['wall_utc'] if clock else utc_now()
        receipt_digest = str(
            sample.get("deployment_receipt_digest")
            or sample.get("receipt_digest")
            or ""
        ).strip().lower()
        if len(receipt_digest) != 64 or any(char not in "0123456789abcdef" for char in receipt_digest):
            return {
                "ok": False,
                "status": "observation_receipt_digest_invalid",
                "transaction_id": transaction_id,
            }
        normalized_sample = {
            "transaction_id": transaction_id,
            "observed_at": checked_at,
            "claimed_at": claimed_at,
            "commit": str(sample.get("commit") or ""),
            "release_identity": str(sample.get("release_identity") or ""),
            "service_health": dict(sample.get("service_health") or {}),
            "provider_advertisement_digest": str(sample.get("provider_advertisement_digest") or ""),
            "deployment_receipt_digest": receipt_digest,
            "incident_measure": dict(sample.get("incident_measure") or {}),
            "health_ok": sample.get("health_ok") is True,
            "incident_regressed": sample.get("incident_regressed") is True,
            "hard_failure": sample.get("hard_failure") is True,
            "owner_clock": clock,
            "clock_error": clock_error,
        }
        # Optional for historical samples; new samples retain both the exact
        # proposal advertisement and the independently checked live refresh.
        live_advertisement_digest = str(sample.get("live_provider_advertisement_digest") or "")
        if live_advertisement_digest:
            if len(live_advertisement_digest) != 64 or any(char not in "0123456789abcdef" for char in live_advertisement_digest):
                return {"ok": False, "status": "blocked", "reason": "live_advertisement_digest_invalid"}
            normalized_sample["live_provider_advertisement_digest"] = live_advertisement_digest
            normalized_sample["provider_authority_error"] = str(sample.get("provider_authority_error") or "")
        payload = dict(transaction.get("payload") or {})
        if not clock_error:
            clock_error = observation_clock_discontinuity(payload.get('observation_last_clock'), clock, claimed_at)
            normalized_sample['clock_error'] = clock_error
        expected_receipt_digest = str(
            payload.get("deployment_receipt_digest")
            or payload.get("receipt_digest")
            or ""
        ).strip().lower()
        expected_advertisement_digest = str(
            transaction.get("advertisement_digest")
            or payload.get("provider_advertisement_digest")
            or ""
        ).strip().lower()
        expected_commit = str(
            transaction.get("deployed_commit")
            or transaction.get("candidate_commit")
            or payload.get("deployed_commit")
            or payload.get("candidate_commit")
            or ""
        ).strip()
        if payload.get("candidate_pushed_and_deployed") is not True:
            return {
                "ok": False,
                "status": "observation_evidence_unproven",
                "transaction_id": transaction_id,
                "reason": "candidate_deployment_receipt_missing",
            }
        if expected_receipt_digest and receipt_digest != expected_receipt_digest:
            return {
                "ok": False,
                "status": "observation_evidence_mismatch",
                "transaction_id": transaction_id,
                "reason": "deployment_receipt_digest_mismatch",
            }
        if expected_advertisement_digest and normalized_sample["provider_advertisement_digest"] != expected_advertisement_digest:
            return {
                "ok": False,
                "status": "observation_evidence_mismatch",
                "transaction_id": transaction_id,
                "reason": "provider_advertisement_digest_mismatch",
            }
        if expected_commit and normalized_sample["commit"] != expected_commit:
            return {
                "ok": False,
                "status": "observation_evidence_mismatch",
                "transaction_id": transaction_id,
                "reason": "deployed_commit_mismatch",
            }
        sample_key = str(sample.get("sample_key") or "").strip()
        if not sample_key:
            sample_key = sha256(digest_json(normalized_sample).encode("utf-8")).hexdigest()
        events = manager.store.list_step_events(transaction_id, limit=2_000)
        persisted_sample = next(
            (
                item
                for item in payload.get("observation_samples") or ()
                if isinstance(item, dict) and str(item.get("sample_key") or "") == sample_key
            ),
            None,
        )
        if persisted_sample is not None:
            # A duplicate does not create a second observation clock. Verify
            # its original public input against the original persisted clock.
            normalized_sample['owner_clock'] = persisted_sample.get('owner_clock', {})
            normalized_sample['clock_error'] = persisted_sample.get('clock_error', '')
            normalized_sample['observed_at'] = persisted_sample['observed_at']
            if payload.get("observation_failure") is True:
                transaction = manager.begin_intent(
                    transaction_id,
                    step="rollback",
                    intent_state="ROLLBACK_INTENT",
                    input_data={"sample_key": sample_key, "reason": "observation_failure_recovery"},
                )
                return {
                    "ok": True,
                    "status": "rollback_required",
                    "transaction_id": transaction_id,
                    "sample_key": sample_key,
                    "transaction": transaction,
                }
            if payload.get("observation_valid") is True:
                sedimentation_intent = next(
                    (
                        item
                        for item in events
                        if item.get("step") == "sedimentation" and item.get("phase") == "intent"
                    ),
                    None,
                )
                if sedimentation_intent is None:
                    return {
                        "ok": False,
                        "status": "observation_atomic_intent_missing",
                        "transaction_id": transaction_id,
                    }
                return _execute_code_evolution_sedimentation(
                    runtime,
                    manager=manager,
                    transaction=transaction,
                    checked_at=str(sedimentation_intent.get("created_at") or checked_at),
                    sample_key=sample_key,
                    intent_sequence=int(sedimentation_intent.get("sequence") or 0),
                )
            if str(persisted_sample.get("input_digest") or "") != digest_json(normalized_sample):
                return {
                    "ok": False,
                    "status": "observation_sample_identity_conflict",
                    "transaction_id": transaction_id,
                    "sample_key": sample_key,
                }
            return {
                "ok": True,
                "status": "duplicate",
                "transaction_id": transaction_id,
                "sample_key": sample_key,
            }
        observations = list(payload.get("observation_samples") or [])
        observations.append(
            {
                "sample_key": sample_key,
                "input_digest": digest_json(normalized_sample),
                "observed_at": checked_at,
                "claimed_at": claimed_at,
                "event_sequence": 0,
                "health_ok": normalized_sample["health_ok"],
                "incident_regressed": normalized_sample["incident_regressed"],
                "hard_failure": normalized_sample["hard_failure"],
                "commit": normalized_sample["commit"],
                "release_identity": normalized_sample["release_identity"],
                "provider_advertisement_digest": normalized_sample["provider_advertisement_digest"],
                "deployment_receipt_digest": normalized_sample["deployment_receipt_digest"],
                "incident_measure": normalized_sample["incident_measure"],
                "owner_clock": clock,
                "clock_error": clock_error,
            }
        )
        if live_advertisement_digest:
            observations[-1]["live_provider_advertisement_digest"] = live_advertisement_digest
            observations[-1]["provider_authority_error"] = normalized_sample["provider_authority_error"]
        start = _parse_observation_time(str(transaction.get("observation_started_at") or ""))
        if start is None or (payload.get("observation_anchor_pending") is True and not payload.get("observation_samples")):
            start = _parse_observation_time(checked_at)
        # Legacy samples retain their original events but cannot establish a
        # trusted monotonic/boot anchor for a newly certified window.
        restart_reason = clock_error
        if not restart_reason and payload.get('observation_samples') and not payload.get('observation_clock_anchor'):
            restart_reason = 'observation_clock_contract_unanchored'
        phase = _observation_phase(start, _parse_observation_time(checked_at))
        previous_phases = {_observation_phase(start, _parse_observation_time(str(item.get('observed_at') or '')))
                           for item in payload.get('observation_samples', [])}
        if not restart_reason and previous_phases and any(offset < phase and offset not in previous_phases
                                                         for offset in CODE_EVOLUTION_OBSERVATION_OFFSETS):
            restart_reason = 'observation_phase_missed'
        generation = payload.get('observation_window_generation', 0)
        if type(generation) is not int or not 0 <= generation <= MAX_WINDOW_RESTARTS:
            restart_reason = 'observation_window_generation_invalid'
            generation = MAX_WINDOW_RESTARTS
        history = list(payload.get('observation_window_history') or [])
        if len(history) != generation or any(not isinstance(item, dict)
                or item.get('schema') != 'code_observation_window.v1'
                or item.get('generation') != index or not isinstance(item.get('samples'), list)
                or not isinstance(item.get('sample_event_sequences'), list)
                for index, item in enumerate(history)):
            restart_reason = 'observation_window_generation_invalid'
            generation = MAX_WINDOW_RESTARTS
        # Caller timestamps are never an eligible new anchor. A genuine owner
        # clock discontinuity may restart once, using this actual sample time.
        can_restart = bool(restart_reason and clock and generation < MAX_WINDOW_RESTARTS
                           and not normalized_sample['hard_failure'] and not normalized_sample['incident_regressed']
                           and restart_reason not in {'caller_observation_time_untrusted',
                                                      'observation_window_generation_invalid'})
        if can_restart:
            history.append({'schema': 'code_observation_window.v1', 'generation': generation, 'reason': restart_reason,
                'started_at': str(transaction.get('observation_started_at') or ''),
                'deadline': str(payload.get('observation_effective_deadline') or transaction.get('observation_deadline') or ''),
                'samples': list(payload.get('observation_samples') or []),
                'sample_event_sequences': [item['sequence'] for item in events
                    if item.get('step') == 'observation' and item.get('phase') == 'result'],
                'clock_anchor': payload.get('observation_clock_anchor'), 'last_clock': payload.get('observation_last_clock'),
                'restarted_at': clock['wall_utc']})
            generation += 1
            start = _parse_observation_time(clock['wall_utc'])
            observations = [observations[-1]]
        elif not payload.get('observation_clock_anchor') and not payload.get('observation_samples') and clock:
            start = _parse_observation_time(clock['wall_utc'])
        observations = compact_observation_samples(observations, start)
        receipt_deadline = _parse_observation_time(str(transaction.get("observation_deadline") or ""))
        deadline = _parse_observation_time(str(payload.get("observation_effective_deadline") or "")) or receipt_deadline
        if start is not None:
            minimum_deadline = start + timedelta(hours=CODE_EVOLUTION_OBSERVATION_HOURS)
            deadline = max(deadline, minimum_deadline) if deadline else minimum_deadline
        phases = {
            _observation_phase(start, _parse_observation_time(str(item.get("observed_at") or "")))
            for item in observations
            if start is not None and _parse_observation_time(str(item.get("observed_at") or "")) is not None
        }
        # Noncritical availability degradation requires two consecutive
        # samples.  Explicit hard failures and incident regression remain
        # immediate rollback triggers.
        hard_failure = bool(
            normalized_sample["hard_failure"]
            or normalized_sample["incident_regressed"]
            or restart_reason and not can_restart
        )
        degraded_tail = [
            not bool(item.get("health_ok"))
            for item in observations[-2:]
        ]
        consecutive_degraded = len(degraded_tail) == 2 and all(degraded_tail)
        observation_valid = bool(
            not hard_failure
            and not consecutive_degraded
            and deadline is not None
            and _parse_observation_time(checked_at) is not None
            and _parse_observation_time(checked_at) >= deadline
            and set(CODE_EVOLUTION_OBSERVATION_OFFSETS) <= phases
            and observation_monotonic_complete(clock if can_restart else payload.get('observation_clock_anchor', clock), clock)
        )
        next_action = "rollback" if hard_failure or consecutive_degraded else "sedimentation" if observation_valid else ""
        persisted_payload = dict(payload)
        persisted_payload.update(
            {
                "observation_samples": observations,
                "observation_anchor_pending": False,
                "observation_sample_keys": [str(item.get("sample_key") or "") for item in observations],
                "observation_valid": observation_valid,
                "observation_digest": digest_json(observations) if observation_valid else str(payload.get("observation_digest") or ""),
                "observation_failure": hard_failure or consecutive_degraded,
                "observation_consecutive_degraded": consecutive_degraded,
                "observation_effective_deadline": deadline.isoformat(timespec="seconds") if deadline else "",
                "observation_clock_anchor": clock if can_restart or not payload.get('observation_clock_anchor') else payload['observation_clock_anchor'],
                "observation_last_clock": clock,
                "observation_window_generation": generation,
                "observation_window_history": history,
                "observation_recovery_reason": restart_reason,
            }
        )
        committed = manager.store.commit_observation_result(
            transaction_id,
            owner=manager.owner_id,
            sample_key=sample_key,
            normalized_sample=normalized_sample,
            transaction_payload=persisted_payload,
            observation_started_at=start.isoformat(timespec="seconds") if start is not None else "",
            observation_deadline=(receipt_deadline or deadline).isoformat(timespec="seconds") if deadline is not None else "",
            next_action=next_action,
            created_at=checked_at,
        )
        transaction = committed["transaction"]
        if hard_failure or consecutive_degraded:
            return {
                "ok": True,
                "status": "rollback_required",
                "transaction_id": transaction_id,
                "sample_key": sample_key,
                "consecutive_degraded": consecutive_degraded,
                "transaction": transaction,
            }
        if observation_valid:
            sedimentation_intent = committed.get("next_intent") or {}
            return _execute_code_evolution_sedimentation(
                runtime,
                manager=manager,
                transaction=transaction,
                checked_at=checked_at,
                sample_key=sample_key,
                intent_sequence=int(sedimentation_intent.get("sequence") or 0),
            )
        return {
            "ok": True,
            "status": "observing",
            "transaction_id": transaction_id,
            "sample_key": sample_key,
            "observation_valid": False,
            "required_phases": sorted(phases),
            "window_restarted": can_restart,
            "recovery_reason": restart_reason,
        }
    except CodeEvolutionLeaseBusy:
        return {"ok": True, "transaction_id": transaction_id, "status": "in_progress",
                "reason": "existing_lease_busy", "repair_complete": False}
    except CodeEvolutionConflict:
        return {"ok": False, "status": "lease_or_sample_conflict", "transaction_id": transaction_id}
    finally:
        if lease_acquired:
            try:
                manager.release_lease(transaction_id)
            except CodeEvolutionConflict:
                # A terminal transition or another reconciler may have
                # already cleared the lease; the durable result remains the
                # authority and does not need a second recovery attempt.
                pass


def _execute_code_evolution_sedimentation(
    runtime: GovernanceRuntime,
    *,
    manager: Any,
    transaction: dict[str, Any],
    checked_at: str,
    sample_key: str,
    intent_sequence: int,
) -> dict[str, Any]:
    """Atomically append and reconcile one deterministic terminal outcome."""

    from eimemory.governance.evolution.code_evolution_transaction import reconcile_sedimentation
    from eimemory.storage.code_evolution_store import digest_json

    transaction_id = str(transaction.get("transaction_id") or "")
    payload_value = transaction.get("payload")
    payload: dict[str, Any] = dict(payload_value) if isinstance(payload_value, dict) else {}
    scope_ref = ScopeRef.from_dict(payload.get("scope") if isinstance(payload.get("scope"), dict) else {})
    semantic_payload = {
        "schema_version": "code_evolution_terminal_outcome.v1",
        "transaction_id": transaction_id,
        "incident_digest": str(transaction.get("incident_digest") or ""),
        "provider_digest": str(transaction.get("implementation_digest") or ""),
        "policy_digest": str(transaction.get("policy_digest") or ""),
        "authorization_digest": str(transaction.get("authorization_digest") or ""),
        "base_commit": str(transaction.get("base_commit") or ""),
        "candidate_commit": str(transaction.get("candidate_commit") or ""),
        "deployed_commit": str(transaction.get("deployed_commit") or ""),
        "deployment_receipt_digest": str(payload.get("deployment_receipt_digest") or ""),
        "observation_digest": str(payload.get("observation_digest") or ""),
        "outcome": "succeeded_sedimented",
    }
    semantic_digest = digest_json(semantic_payload)
    trace_id = f"code-evolution-{transaction_id}"
    idempotency_key = f"code-evolution-sedimentation:{transaction_id}"
    business_meta = {
        "report_type": "outcome_trace",
        "schema_version": "outcome_trace.v1",
        "trace_id": trace_id,
        "idempotency_key": idempotency_key,
        "semantic_key": idempotency_key,
        "semantic_digest": semantic_digest,
        "primary_label": "success",
        "blame_layer": "none",
        "outcome_status": "success",
        "code_evolution_transaction_id": transaction_id,
    }
    record = RecordEnvelope.create(
        kind="reflection",
        title=f"Code evolution terminal outcome: {transaction_id}",
        summary="succeeded_sedimented: verified code-evolution transaction",
        detail=json.dumps(semantic_payload, ensure_ascii=True, sort_keys=True),
        content={
            "schema_version": "outcome_trace.v1",
            "payload": {
                "trace_id": trace_id,
                "idempotency_key": idempotency_key,
                "outcome": {"status": "success", "rehearsal": False},
                "recorded_at": checked_at,
                "code_evolution": semantic_payload,
            },
            "diagnosis": {"primary_label": "success", "blame_layer": "none", "signals": []},
        },
        tags=["experience", "outcome_trace", "code-evolution", "success"],
        source="eimemory.experience.outcome_trace",
        scope=scope_ref,
        provenance={**business_meta, "source": "eimemory.code_evolution.sedimentation"},
        meta={**business_meta, "business_meta": business_meta},
    )
    record_store = getattr(runtime, "store", runtime)
    atomic_append = getattr(record_store, "append_outcome_trace_if_absent", None)
    if not callable(atomic_append):
        return {"ok": False, "status": "sedimentation_store_unavailable", "transaction_id": transaction_id}
    try:
        append_once = cast(Callable[..., tuple[RecordEnvelope, bool]], atomic_append)
        stored, idempotent = append_once(
            record,
            scope=scope_ref,
            idempotency_key=idempotency_key,
            trace_id=trace_id,
        )
    except Exception:
        return {"ok": False, "status": "sedimentation_append_failed", "transaction_id": transaction_id}

    stored_digest = str(stored.meta.get("semantic_digest") or "")
    if stored_digest != semantic_digest:
        decision = reconcile_sedimentation({"conflicting_outcome_exists": True})
    else:
        manager.update_metadata(
            transaction_id,
            payload_updates={
                "sedimentation_record_id": stored.record_id,
                "sedimentation_digest": semantic_digest,
            },
        )
        decision = reconcile_sedimentation(
            {
                "matching_outcome_exists": True,
                "record_id": stored.record_id,
                "semantic_digest": semantic_digest,
            }
        )
    terminal = manager.reconcile(
        transaction_id,
        step="sedimentation",
        decision=decision,
        success_state="SUCCEEDED_SEDIMENTED" if decision.status == "succeeded" else None,
    )
    return {
        "ok": decision.status == "succeeded",
        "status": "succeeded_sedimented" if decision.status == "succeeded" else "recovery_quarantined",
        "transaction_id": transaction_id,
        "sample_key": sample_key,
        "observation_valid": True,
        "sedimentation_intent_sequence": intent_sequence,
        "sedimentation_record_id": stored.record_id,
        "sedimentation_digest": semantic_digest,
        "idempotent": bool(idempotent),
        "transaction": terminal,
    }


def _recover_failed_managed_observation(runtime, *, manager, transaction):
    """Turn an authenticated failed deployment into a durable rollback intent.

    Missing transport or an unknown native exit cannot authorize recovery.
    Native evidence is reread under the existing SQL lease independently of
    service restoration; no original worker is dispatched here.
    """
    from pathlib import Path
    from eimemory.contracts import runtime_manager as contract
    from eimemory.core import runtime_manager as native_manager
    from eimemory.governance.evolution import code_deployment_job as jobs
    from eimemory.storage.code_evolution_store import CodeEvolutionConflict, CodeEvolutionLeaseBusy, digest_json

    transaction_id = str(transaction.get("transaction_id") or "")
    if not ((transaction.get("payload") or {}).get("managed_deployment_jobs") or {}).get("deploy"):
        return None

    def read_failure(current):
        binding = jobs._bound_request(current, "deploy")
        if binding is None:
            raise ValueError("managed_failed_job_binding_missing")
        key, body = binding
        payload = current.get("payload") or {}
        observing = current.get("current_state") == "OBSERVING"
        scope = {name: current.get(name) for name in ("tenant_id", "agent_id", "workspace_id", "user_id")}
        if (body.get("transaction_id") != transaction_id or body.get("operation") != "deploy"
                or body.get("scope") != scope or payload.get("scope") != scope
                or body.get("base_commit") != current.get("base_commit")
                or body.get("candidate_commit") != current.get("candidate_commit")
                or body.get("target_commit") != current.get("candidate_commit")
                or current.get("deployed_commit") not in {None, "", body.get("candidate_commit")}
                or (observing and current.get("deployed_commit") != body.get("candidate_commit"))
                or payload.get("post_resume_business_job_key") not in {None, key}
                or (observing and payload.get("post_resume_business_job_key") != key)):
            raise ValueError("managed_failed_job_transaction_changed")
        native = native_manager.deployment_job_status(key)
        recovery = native.get("terminal_recovery")
        if recovery is None and native.get("phase") != "completed":
            state = native.get("state") or {}
            if (native.get("job_key") == key and native.get("unit") == contract.job_unit(key)
                    and native.get("manager") == jobs._manager_name()
                    and native.get("terminal_state") is None
                    and state.get("ActiveState") in {"active", "activating", "deactivating"}
                    and state.get("SubState") != "exited"):
                return None
        invocation = native.get("original_invocation")
        registry = native_manager.read_registry()
        allowed_current = ({body["base_commit"], body["candidate_commit"]}
            if current.get("current_state") == "DEPLOY_INTENT" else {body["candidate_commit"]})
        if (payload.get("post_resume_business_invocation") not in {None, invocation}
                or (observing and payload.get("post_resume_business_invocation") != invocation)
                or native.get("job_key") != key
                or native.get("manager") != jobs._manager_name() or native.get("unit") != contract.job_unit(key)
                or registry.get("runtime_commit") not in allowed_current
                or registry.get("controller_commit") != body["controller_commit"]):
            raise ValueError("managed_failed_job_identity_unverified")
        contract.hex_value(invocation, 32, "managed_failed_job_invocation_invalid")
        pinned = native.get("terminal_state")
        unit = contract.job_unit(key)
        if (recovery is None and contract.native_terminal_exit(pinned, invocation, unit)
                and pinned.get("Result") == "success" and pinned.get("ExecMainStatus") == "0"
                and contract.native_terminal_readback(pinned, native.get("state"), invocation, unit)):
            return None
        if recovery is None:
            # SQL recovery must not depend on healthy RPC or restored services:
            # those are prerequisites for the controller's restoration marker.
            # Preserve native evidence and derive only a rollback intent here.
            recovery = {"schema": "eimemory.failed_worker_evidence.v1", "job_key": key,
                "original_invocation": invocation,
                "registry_generation": registry["generation"], "current_commit": registry["runtime_commit"],
                "controller_commit": body["controller_commit"], "autonomous_repair_credit": False}
            if (contract.native_terminal_exit(pinned, invocation, unit)
                    and pinned.get("Result") in {"exit-code", "signal", "timeout", "core-dump", "watchdog"}
                    and contract.native_terminal_readback(pinned, native.get("state"), invocation, unit)):
                recovery.update(failure_kind="native_exit", native_exit=pinned, boot_change=None)
            else:
                current_boot = native_observation_clock()["boot_id"]
                record = {"job_key": key, "unit": unit, "original_invocation": invocation,
                    "native_hold": native.get("native_hold"), "restore_plan": native.get("restore_plan"),
                    "registry": {"generation": native.get("launch_registry_generation")}}
                change = {"schema": "eimemory.native_job_boot_interruption.v1",
                    "hold_sha256": contract.digest(record["native_hold"]),
                    "previous_boot_id": (record["native_hold"].get("boot_id")
                        if isinstance(record["native_hold"], dict) else None),
                    "current_boot_id": current_boot, "native_state": native.get("state")}
                if (pinned is not None or not contract.native_boot_interruption(record, change, native.get("state"),
                        current_boot=current_boot)):
                    raise ValueError("managed_failed_job_failure_unknown")
                recovery.update(failure_kind="boot_change", native_exit=None, boot_change=change)
            contract.hex_value(registry["generation"], 64, "managed_failed_job_registry_invalid")
            return verify_current(recovery, payload, key, invocation, body)
        fields = {"schema", "job_key", "original_invocation", "original_phase", "outcome",
            "failure_reason", "failure_kind", "native_exit", "boot_change", "registry_generation",
            "current_commit", "controller_commit", "restore_plan_sha256", "phase", "autonomous_repair_credit"}
        if (not isinstance(recovery, dict) or set(recovery) != fields
                or recovery.get("schema") != "eimemory.native_failed_job_restore.v1"
                or recovery.get("failure_kind") not in {"native_exit", "boot_change"}
                or recovery.get("outcome") != "failed"
                or recovery.get("autonomous_repair_credit") is not False
                or recovery.get("phase") not in {"failure_verified", "restoring", "restored"}
                or not isinstance(recovery.get("original_phase"), str) or not recovery["original_phase"]
                or recovery.get("job_key") != key or recovery.get("original_invocation") != invocation
                or native.get("complete") is True or native.get("finalized") is True
                or recovery.get("registry_generation") != registry.get("generation")
                or recovery.get("current_commit") != registry.get("runtime_commit")
                or recovery.get("controller_commit") != body["controller_commit"]
                or registry.get("controller_commit") != body["controller_commit"]):
            raise ValueError("managed_failed_job_recovery_unverified")
        contract.hex_value(recovery["registry_generation"], 64, "managed_failed_job_registry_invalid")
        contract.hex_value(recovery["restore_plan_sha256"], 64, "managed_failed_job_plan_invalid")
        if recovery["failure_kind"] == "native_exit":
            if (recovery["failure_reason"] != "worker_abnormal_native_exit" or recovery["boot_change"] is not None
                    or recovery["native_exit"] != pinned):
                raise ValueError("managed_failed_job_native_exit_unverified")
            verify_failed_exit(pinned, native, invocation, unit)
        else:
            change = recovery["boot_change"]
            if (recovery["failure_reason"] != "worker_interrupted_by_boot_change"
                    or recovery["native_exit"] is not None or pinned is not None
                    or not isinstance(change, dict) or set(change) != {"schema", "hold_sha256",
                        "previous_boot_id", "current_boot_id", "native_state"}
                    or change["schema"] != "eimemory.native_job_boot_interruption.v1"):
                raise ValueError("managed_failed_job_boot_unverified")
            record = {"job_key": key, "unit": unit, "original_invocation": invocation,
                "native_hold": native.get("native_hold"), "restore_plan": native.get("restore_plan"),
                "registry": {"generation": native.get("launch_registry_generation")}, "request": body,
                "resumed": native.get("resumed"), "finalized": native.get("complete"), "terminal_recovery": recovery}
            current_boot = native_observation_clock()["boot_id"]
            proven = (contract.restored_boot_failure(record, native.get("state"), current_boot=current_boot)
                if recovery["phase"] == "restored" else
                contract.native_boot_interruption_readback(record, change, native.get("state"), current_boot=current_boot))
            if (contract.digest(record["restore_plan"]) != recovery["restore_plan_sha256"]
                    or not proven):
                raise ValueError("managed_failed_job_boot_state_unverified")
        return verify_current(recovery, payload, key, invocation, body)

    def verify_failed_exit(pinned, native, invocation, unit):
        if (not contract.native_terminal_exit(pinned, invocation, unit)
                or pinned.get("Result") not in {"exit-code", "signal", "timeout", "core-dump", "watchdog"}
                or not contract.native_terminal_readback(pinned, native.get("state"), invocation, unit)):
            raise ValueError("managed_failed_job_native_exit_unverified")

    def verify_current(recovery, payload, key, invocation, body):
        started = jobs._read(jobs.JOBS_ROOT / key / "started.json")
        current_link = Path(payload["authorized_policy"]["deployment"]["current_link"]).resolve(strict=True)
        if (started != {"request_key": key, "invocation": invocation}
                or current_link.parent.name != "releases" or current_link.name != recovery["current_commit"]):
            raise ValueError("managed_failed_job_current_changed")
        return {"job_key": key, "invocation": invocation, "recovery": recovery,
            "recovery_digest": digest_json(recovery)}

    acquired = False
    try:
        first = read_failure(transaction)
        if first is None:
            return None
        manager.acquire_lease(transaction_id)
        acquired = True
        latest = manager.store.get_transaction(transaction_id)
        if (not latest or latest.get("current_state") != transaction.get("current_state")
                or latest.get("current_state") not in {"DEPLOY_INTENT", "DEPLOYED_VERIFIED", "HEALTHY", "OBSERVING"}
                or latest.get("terminal")):
            return {"ok": False, "status": "managed_failed_job_state_changed", "transaction_id": transaction_id}
        confirmed = read_failure(latest)
        if confirmed != first:
            raise ValueError("managed_failed_job_recovery_changed")
        reason = ("managed_worker_interrupted_by_boot_change"
            if confirmed["recovery"].get("failure_kind") == "boot_change" else "managed_worker_abnormal_native_exit")
        changed = manager.begin_intent(transaction_id, step="rollback", intent_state="ROLLBACK_INTENT",
            input_data={"reason": reason, **confirmed})
        return {"ok": True, "status": "rollback_required", "transaction_id": transaction_id,
            "reason": reason, "transaction": changed,
            "autonomous_repair_credit": False}
    except CodeEvolutionLeaseBusy:
        return {"ok": True, "transaction_id": transaction_id, "status": "in_progress",
                "reason": "existing_lease_busy", "repair_complete": False}
    except (OSError, RuntimeError, ValueError, KeyError, TypeError):
        return {"ok": False, "status": "managed_failed_job_recovery_unverified", "transaction_id": transaction_id}
    finally:
        if acquired:
            try:
                manager.release_lease(transaction_id)
            except CodeEvolutionConflict:
                pass



def _abort_stale_non_current_controlled_drill(
    runtime: GovernanceRuntime,
    *,
    manager: Any,
    transaction: dict[str, Any],
    scope: ScopeRef,
) -> dict[str, Any] | None:
    """Terminalize a verified controlled drill whose base release is no longer live.

    Controlled drills pin ``base_commit`` to the then-current immutable release.
    After a later official deploy, that transaction cannot resume (incident id and
    policy are release-bound) but still holds the repository lock and makes
    learn-watch/nightly report ``effect_execution_not_authorized``. Aborting with
    an auditable terminal receipt clears the lock without deleting ledger rows.
    Organic incidents are never auto-aborted here.
    """

    from eimemory.contracts.code_incident_provenance import (
        CONTROLLED_DRILL_DETECTOR,
        CONTROLLED_DRILL_ORIGIN,
        is_controlled_drill,
    )
    from eimemory.governance.release.evidence_contract import current_release_identity
    from eimemory.storage.code_evolution_store import (
        CodeEvolutionConflict,
        CodeEvolutionLeaseBusy,
        digest_json,
        utc_now,
    )

    if int(transaction.get("terminal") or 0):
        return None
    if not is_controlled_drill(transaction):
        return None
    if str(transaction.get("origin") or "") != CONTROLLED_DRILL_ORIGIN:
        return None
    if str(transaction.get("detector") or "") != CONTROLLED_DRILL_DETECTOR:
        return None
    if str(transaction.get("terminal_receipt_digest") or "").strip():
        return None
    base = str(transaction.get("base_commit") or "").strip().lower()
    if len(base) != 40 or any(char not in "0123456789abcdef" for char in base):
        return None
    release = current_release_identity(runtime, scope)
    if release is None:
        return None
    current = str(getattr(release, "commit", "") or "").strip().lower()
    if len(current) != 40 or any(char not in "0123456789abcdef" for char in current):
        return None
    if base == current:
        return None
    transaction_id = str(transaction.get("transaction_id") or "")
    if not transaction_id:
        return None
    reason = "stale_non_current_release_controlled_drill"
    evidence = digest_json(
        {
            "reason": reason,
            "base_commit": base,
            "current_commit": current,
            "transaction_id": transaction_id,
            "state": str(transaction.get("current_state") or ""),
        }
    )
    acquired = False
    try:
        manager.acquire_lease(transaction_id)
        acquired = True
    except CodeEvolutionLeaseBusy:
        return {
            "ok": True,
            "transaction_id": transaction_id,
            "status": "in_progress",
            "reason": "existing_lease_busy",
            "repair_complete": False,
        }
    except CodeEvolutionConflict:
        return None
    try:
        terminal = manager.terminalize(
            transaction_id,
            {
                "outcome": "aborted_candidate_restored",
                "incident_digest": str(transaction.get("incident_digest") or ""),
                "provider_digest": str(transaction.get("implementation_digest") or ""),
                "policy_digest": str(transaction.get("policy_digest") or ""),
                "authorization_digest": str(transaction.get("authorization_digest") or ""),
                "base_commit": base,
                "candidate_commit": str(transaction.get("candidate_commit") or ""),
                "deployed_commit": str(transaction.get("deployed_commit") or ""),
                "evidence_digest": evidence,
                "reason": reason,
                "created_at": utc_now(),
            },
            terminal_state="ABORTED_CANDIDATE_RESTORED",
        )
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        return {
            "ok": False,
            "transaction_id": transaction_id,
            "status": "stale_controlled_drill_abort_failed",
            "reason": type(exc).__name__,
            "state": str(transaction.get("current_state") or ""),
        }
    finally:
        if acquired:
            try:
                manager.release_lease(transaction_id)
            except CodeEvolutionConflict:
                pass
    return {
        "ok": True,
        "transaction_id": transaction_id,
        "status": reason,
        "state": str((terminal or {}).get("current_state") or "ABORTED_CANDIDATE_RESTORED"),
        "base_commit": base,
        "current_commit": current,
        "repair_complete": True,
        "terminal": True,
    }


def resume_code_evolution_transactions(
    runtime: GovernanceRuntime,
    *,
    scope: dict[str, Any] | ScopeRef | None = None,
    owner_id: str = "",
    limit: int = 50,
) -> dict[str, Any]:
    """Resume typed intent reconciliation through the same transaction owner."""

    from eimemory.governance.evolution.code_evolution_transaction import (
        CodeEvolutionTransactionManager,
        FORWARD_EFFECT_STATES,
        effect_execution_authorized,
        reconcile_rollback,
        recover_transaction,
    )

    from eimemory.storage.code_evolution_store import CodeEvolutionLeaseBusy

    run_owner_id = f"{owner_id or 'learn-watch:reconciler'}:{uuid4().hex}"
    manager = CodeEvolutionTransactionManager(runtime, owner_id=run_owner_id)
    scope_ref = _scope(scope)
    reports: list[dict[str, Any]] = []
    for transaction in manager.store.list_recovery_transactions_exact_scope(
        scope=scope_ref, limit=max(1, min(500, int(limit))),
    ):
        payload = transaction.get("payload") if isinstance(transaction.get("payload"), dict) else {}
        tx_scope = payload.get("scope") if isinstance(payload.get("scope"), dict) else {}
        if tx_scope and tx_scope != asdict(scope_ref):
            continue
        transaction_id = str(transaction.get("transaction_id") or "")
        if transaction.get("terminal"):
            proposal = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
            if proposal.get("dynamic_capability_context"):
                from eimemory.governance.evolution.code_evolution_hypothesis_feedback import record_transaction_hypothesis_feedback

                reports.append(record_transaction_hypothesis_feedback(runtime, transaction_id=transaction_id, scope=scope_ref))
            continue
        state = str(transaction.get("current_state") or "")
        # Controlled drills pin base_commit to a release. After a later official
        # deploy, abort before observation/effects so a superseded OBSERVING
        # (or authorized HEALTHY) drill cannot keep the repository lock or
        # fail learn-watch with an empty deployment_receipt_digest.
        if state in FORWARD_EFFECT_STATES or state == "OBSERVING":
            aborted = _abort_stale_non_current_controlled_drill(
                runtime,
                manager=manager,
                transaction=transaction,
                scope=scope_ref,
            )
            if aborted is not None:
                reports.append(aborted)
                continue
        if state in {"DEPLOY_INTENT", "DEPLOYED_VERIFIED", "HEALTHY", "OBSERVING"}:
            failed_worker = _recover_failed_managed_observation(runtime, manager=manager, transaction=transaction)
            if failed_worker is not None:
                reports.append(failed_worker)
                continue
        if state in FORWARD_EFFECT_STATES and state not in {"COMMIT_INTENT", "PUSH_INTENT", "DEPLOY_INTENT"}:
            if not effect_execution_authorized(transaction):
                reports.append({"ok": False, "transaction_id": transaction_id, "status": "effect_execution_not_authorized", "state": state})
                continue
            from eimemory.governance.evolution.code_evolution_effects import execute_code_evolution_effects

            try:
                reports.append(
                    execute_code_evolution_effects(
                        runtime,
                        transaction_id=transaction_id,
                        owner_id=run_owner_id,
                    )
                )
            except CodeEvolutionLeaseBusy:
                reports.append({"ok": True, "transaction_id": transaction_id, "status": "in_progress",
                                "reason": "existing_lease_busy", "repair_complete": False})
            except Exception as exc:
                reports.append({"transaction_id": transaction_id, "status": "recovery_error", "error": type(exc).__name__})
            continue
        if state not in {"COMMIT_INTENT", "PUSH_INTENT", "DEPLOY_INTENT", "ROLLBACK_INTENT", "OBSERVING"}:
            reports.append({"transaction_id": transaction_id, "status": "no_external_intent", "state": state})
            continue
        if state == "OBSERVING":
            from eimemory.governance.evolution.controlled_verification_evolution import (
                complete_observing_controlled_drill,
                is_current_release_bound_drill,
            )

            if is_current_release_bound_drill(transaction):
                reports.append(
                    complete_observing_controlled_drill(
                        runtime,
                        transaction=transaction,
                        transaction_id=transaction_id,
                        owner_id=run_owner_id,
                    )
                )
                continue
            from eimemory.governance.evolution.code_evolution_effects import sample_code_evolution_observation

            sample = sample_code_evolution_observation(runtime, transaction=transaction)
            if sample.get("ok") is False:
                reports.append(
                    {
                        "ok": False,
                        "transaction_id": transaction_id,
                        "status": "observation_authority_unavailable",
                        "reason": str(sample.get("reason") or "observation_sample_unavailable"),
                    }
                )
            elif sample.get("duplicate_phase") is True:
                reports.append(
                    {
                        "ok": True,
                        "transaction_id": transaction_id,
                        "status": "duplicate",
                        "sample_key": str(sample.get("sample_key") or ""),
                    }
                )
            else:
                reports.append(
                    _record_code_evolution_observation_sample(
                        runtime,
                        transaction_id=transaction_id,
                        sample=sample,
                        owner_id=run_owner_id,
                    )
                )
            continue
        from eimemory.governance.evolution.code_evolution_effects import read_code_evolution_external_state

        external = read_code_evolution_external_state(runtime, transaction=transaction)
        if not external:
            reports.append({"transaction_id": transaction_id, "status": "awaiting_external_reconciliation", "state": state})
            continue
        if state == "ROLLBACK_INTENT":
            decision = reconcile_rollback(external)
            try:
                if decision.status == "rolled_back_healthy":
                    reports.append(recover_transaction(manager, transaction_id, external_state=external))
                else:
                    from eimemory.governance.evolution.code_evolution_effects import execute_code_evolution_rollback

                    reports.append(execute_code_evolution_rollback(runtime, transaction_id=transaction_id, owner_id=run_owner_id))
            except CodeEvolutionLeaseBusy:
                reports.append({"ok": True, "transaction_id": transaction_id, "status": "in_progress",
                                "reason": "existing_lease_busy", "repair_complete": False})
            except Exception as exc:
                reports.append({"transaction_id": transaction_id, "status": "recovery_error", "error": type(exc).__name__})
            continue
        try:
            recovered = recover_transaction(manager, transaction_id, external_state=external)
            recovered_state = str(recovered.get("current_state") or "")
            if recovered_state in FORWARD_EFFECT_STATES and effect_execution_authorized(recovered):
                from eimemory.governance.evolution.code_evolution_effects import execute_code_evolution_effects

                reports.append(execute_code_evolution_effects(runtime, transaction_id=transaction_id, owner_id=run_owner_id))
            else:
                reports.append(recovered)
        except CodeEvolutionLeaseBusy:
            reports.append({"ok": True, "transaction_id": transaction_id, "status": "in_progress",
                            "reason": "existing_lease_busy", "repair_complete": False})
        except Exception as exc:
            reports.append({"transaction_id": transaction_id, "status": "recovery_error", "error": type(exc).__name__})
    return {"ok": all(
        ("ok" not in item or item["ok"] is True)
        and not item.get("error") and not item.get("errors")
        and item.get("status") != "recovery_error"
        and item.get("current_state") != "RECOVERY_QUARANTINED"
        for item in reports
    ), "reports": reports}


def _parse_observation_time(value: str) -> datetime | None:
    return _shared_parse_observation_time(value)


def _observation_phase(start: datetime | None, observed: datetime | None) -> int:
    return _shared_observation_phase(start, observed)


def record_promotion_observation(
    runtime: GovernanceRuntime,
    *,
    pattern_id: str,
    scope: dict[str, Any] | ScopeRef | None = None,
    event_id: str = "",
    hit: bool,
    improved: bool | None = None,
    outcome: str = "uncertain",
    reason: str = "",
    regressed: bool = False,
    details: dict[str, Any] | None = None,
    source_id: str | None = None,
) -> dict[str, Any]:
    """Observe a pattern or an initialized rule; source_id selects a rule partition.

    This direct API does not infer production outcome attribution for rules.
    Event deduplication retains the existing three-observation window.
    """
    def mutation(_sqlite: Any) -> tuple[dict[str, Any], list[RecordEnvelope], list]:
        changed_records: list[RecordEnvelope] = []
        result = _record_promotion_observation(
            runtime, pattern_id=pattern_id, scope=scope, event_id=event_id,
            hit=hit, improved=improved, outcome=outcome, reason=reason,
            regressed=regressed, details=details, changed_records=changed_records,
            source_id=source_id,
        )
        return result, changed_records, []

    return runtime.store.mutate_records_atomically(mutation)


def _record_promotion_observation(
    runtime: GovernanceRuntime, *, pattern_id: str, scope: dict[str, Any] | ScopeRef | None,
    event_id: str, hit: bool, improved: bool | None, outcome: str, reason: str,
    regressed: bool, details: dict[str, Any] | None,
    changed_records: list[RecordEnvelope],
    source_id: str | None = None,
) -> dict[str, Any]:
    pattern, identity_error = _resolve_watch_artifact(
        runtime, artifact_id=pattern_id, scope=scope, source_id=source_id,
    )
    if identity_error:
        return {"ok": False, "status": "blocked", "reason": identity_error, "pattern_id": str(pattern_id)}
    if pattern.get("_watch_artifact_kind") not in {None, "memory_rule"}:
        pattern = {}
    if not pattern:
        return {"ok": False, "status": "not_found", "pattern_id": str(pattern_id)}

    is_rule = pattern.get("_watch_artifact_kind") == "memory_rule"
    if is_rule and not pattern.get("post_promotion_watch"):
        return {"ok": False, "status": "ignored", "reason": "rule_watch_not_initialized", "pattern_id": str(pattern_id)}
    expected_versions = (details or {}).get("policy_version_ids")
    if is_rule and isinstance(expected_versions, dict):
        # The current production version binding is for intent patterns only.
        return {"ok": False, "status": "ignored", "reason": "rule_policy_version_unbound", "pattern_id": str(pattern_id)}
    if isinstance(expected_versions, dict) and expected_versions.get(pattern_id) != policy_version(pattern):
        return {"ok": False, "status": "ignored", "reason": "event_policy_version_conflict", "pattern_id": str(pattern_id)}

    watch = _watch_state(pattern, pattern_id=str(pattern_id))
    if pattern.get("status") in {"rolled_back", "quarantined"}:
        return {"ok": True, "status": str(pattern["status"]), "pattern_id": str(pattern_id), "watch": watch}
    if watch.get("status") in {"quarantined", "rolled_back"}:
        return {"ok": True, "status": str(watch["status"]), "pattern_id": str(pattern_id), "watch": watch}
    if is_rule and (pattern.get("status") not in {"shadow", "active"}
                    or watch.get("status") not in {WATCH_STATUS, "active"}):
        return {"ok": False, "status": "blocked", "reason": "rule_watch_state_conflict", "pattern_id": str(pattern_id)}
    if is_rule:
        try:
            _rule_watch_links(runtime, artifact=pattern, scope=scope, watch=watch)
        except RuntimeError as exc:
            if str(exc) not in {"watch_rule_link_identity_conflict", "watch_rule_link_state_conflict"}:
                raise
            return {"ok": False, "status": "blocked", "reason": str(exc), "pattern_id": str(pattern_id)}
    is_already_active = pattern.get("status") == "active"

    outcome_status = str(outcome or "uncertain").strip().lower()
    improved_value = _coerce_improved(improved, outcome=outcome_status)
    regressed_value = bool(regressed or outcome_status == "bad")
    observation = {
        "event_id": str(event_id or next_rollout_id(kind="promotion-observation", scope=_scope(scope), payload={"pattern_id": str(pattern_id), "count": int(watch.get("observed_count") or 0)})),
        "hit": bool(hit),
        "improved": bool(improved_value),
        "regressed": bool(regressed_value),
        "outcome": outcome_status,
        "reason": str(reason or ""),
        "details": dict(details or {}),
        "observed_at": now_utc(),
    }
    existing_ids = {str(item.get("event_id") or "") for item in watch.get("observations") or [] if isinstance(item, dict)}
    if observation["event_id"] not in existing_ids:
        observations = [item for item in watch.get("observations") or [] if isinstance(item, dict)]
        observations.append(observation)
        watch["observations"] = observations[-REQUIRED_OBSERVATIONS:]
        watch["observed_count"] = int(watch.get("observed_count") or 0) + 1
        if observation["hit"]:
            watch["hit_count"] = int(watch.get("hit_count") or 0) + 1
        if observation["improved"]:
            watch["improvement_count"] = int(watch.get("improvement_count") or 0) + 1
        if observation["regressed"]:
            watch["regression_count"] = int(watch.get("regression_count") or 0) + 1
        if observation["regressed"] or outcome_status == "bad":
            watch["failure_count"] = int(watch.get("failure_count") or 0) + 1
        if outcome_status == "bad":
            watch["bad_outcome_count"] = int(watch.get("bad_outcome_count") or 0) + 1
    watch["failure_rate"] = _failure_rate(watch)
    watch["updated_at"] = now_utc()
    pattern["post_promotion_watch"] = watch

    if int(watch.get("observed_count") or 0) >= int(watch.get("required_observations") or REQUIRED_OBSERVATIONS):
        failure_rate = _failure_rate(watch)
        watch["failure_rate"] = failure_rate
        if failure_rate >= 0.2:
            return _rollback_shadow_pattern(runtime, pattern=pattern, scope=scope, watch=watch, reason=reason or "canary failure rate exceeded threshold", changed_records=changed_records)
        if is_already_active:
            if is_rule:
                _write_watch_artifact(runtime, pattern, scope=scope, commit=False, changed_records=changed_records)
            else:
                _write_pattern(runtime, pattern, scope=scope, commit=False)
            return {"ok": True, "status": "active", "pattern_id": str(pattern_id), "watch": watch}
        if failure_rate <= 0.05 and _watch_can_activate(watch):
            return _activate_shadow_pattern(runtime, pattern=pattern, scope=scope, watch=watch, changed_records=changed_records)
        return _quarantine_shadow_pattern(runtime, pattern=pattern, scope=scope, watch=watch, changed_records=changed_records)

    if not is_already_active:
        pattern["status"] = "shadow"
        watch["status"] = WATCH_STATUS

    # Persist partial observations in the enclosing mutation transaction.
    if is_rule:
        _write_watch_artifact(runtime, pattern, scope=scope, commit=False, changed_records=changed_records)
    else:
        _write_pattern(runtime, pattern, scope=scope, commit=False)
    if not is_already_active:
        _record_watch_ledger(runtime, pattern=pattern, scope=scope, watch=watch, decision=WATCH_STATUS)
        return {"ok": True, "status": WATCH_STATUS, "pattern_id": str(pattern_id), "watch": watch}
    return {"ok": True, "status": "active", "pattern_id": str(pattern_id), "watch": watch}


def _initial_watch(*, candidate_id: str, promotion_request_id: str, pattern_id: str) -> dict[str, Any]:
    now = now_utc()
    return {
        "status": WATCH_STATUS,
        "candidate_id": str(candidate_id),
        "promotion_request_id": str(promotion_request_id),
        "pattern_id": str(pattern_id),
        "required_observations": REQUIRED_OBSERVATIONS,
        "observed_count": 0,
        "hit_count": 0,
        "improvement_count": 0,
        "regression_count": 0,
        "bad_outcome_count": 0,
        "failure_count": 0,
        "failure_rate": 0.0,
        "observations": [],
        "started_at": now,
        "updated_at": now,
    }


def _watch_state(pattern: dict[str, Any], *, pattern_id: str) -> dict[str, Any]:
    watch = dict(pattern.get("post_promotion_watch") or {})
    if not watch:
        watch = _initial_watch(candidate_id=str((pattern.get("source_opportunity") or {}).get("opportunity_id") or ""), promotion_request_id="", pattern_id=pattern_id)
    watch.setdefault("status", WATCH_STATUS)
    watch.setdefault("pattern_id", pattern_id)
    watch.setdefault("required_observations", REQUIRED_OBSERVATIONS)
    watch.setdefault("observed_count", 0)
    watch.setdefault("hit_count", 0)
    watch.setdefault("improvement_count", 0)
    watch.setdefault("regression_count", 0)
    watch.setdefault("bad_outcome_count", 0)
    watch.setdefault("failure_count", max(int(watch.get("regression_count") or 0), int(watch.get("bad_outcome_count") or 0)))
    watch.setdefault("failure_rate", _failure_rate(watch))
    watch.setdefault("observations", [])
    return watch


def _watch_can_activate(watch: dict[str, Any]) -> bool:
    return (
        int(watch.get("hit_count") or 0) > 0
        and int(watch.get("improvement_count") or 0) > 0
        and _failure_rate(watch) <= 0.05
    )


def _failure_rate(watch: dict[str, Any]) -> float:
    observed = int(watch.get("observed_count") or 0)
    if observed <= 0:
        return 0.0
    if "failure_count" in watch:
        failures = int(watch.get("failure_count") or 0)
    else:
        failures = max(int(watch.get("regression_count") or 0), int(watch.get("bad_outcome_count") or 0))
    return round(min(1.0, max(0.0, failures / observed)), 6)


def _activate_shadow_pattern(runtime: GovernanceRuntime, *, pattern: dict[str, Any], scope: dict[str, Any] | ScopeRef | None, watch: dict[str, Any], changed_records: list[RecordEnvelope]) -> dict[str, Any]:
    if pattern.get("_watch_artifact_kind") == "memory_rule":
        return _transition_rule_watch(runtime, artifact=pattern, scope=scope, watch=watch,
                                      status="active", changed_records=changed_records)
    watch["status"] = "active"
    watch["decision"] = "active"
    watch["decided_at"] = now_utc()
    pattern["status"] = "active"
    pattern["post_promotion_watch"] = watch
    _write_pattern(runtime, pattern, scope=scope, commit=False)
    _update_candidate_status(runtime, watch, scope=scope, status="promoted", changed_records=changed_records)
    _update_promotion_request_status(runtime, watch, scope=scope, status="active", changed_records=changed_records)
    _record_watch_ledger(runtime, pattern=pattern, scope=scope, watch=watch, decision="active")
    return {"ok": True, "status": "active", "activated": True, "pattern_id": str(pattern.get("id") or ""), "watch": watch}


def _quarantine_shadow_pattern(runtime: GovernanceRuntime, *, pattern: dict[str, Any], scope: dict[str, Any] | ScopeRef | None, watch: dict[str, Any], changed_records: list[RecordEnvelope]) -> dict[str, Any]:
    if pattern.get("_watch_artifact_kind") == "memory_rule":
        return _transition_rule_watch(runtime, artifact=pattern, scope=scope, watch=watch,
                                      status="quarantined", changed_records=changed_records)
    previous_status = str(pattern.get("status") or "shadow")
    watch["status"] = "quarantined"
    watch["decision"] = "quarantined"
    watch["decided_at"] = now_utc()
    pattern["status"] = "quarantined"
    pattern["post_promotion_watch"] = watch
    _write_pattern(runtime, pattern, scope=scope, commit=False)
    _update_candidate_status(runtime, watch, scope=scope, status="quarantined", changed_records=changed_records)
    _update_promotion_request_status(runtime, watch, scope=scope, status="quarantined", changed_records=changed_records)
    _record_watch_ledger(
        runtime,
        pattern=pattern,
        scope=scope,
        watch=watch,
        decision="quarantined",
        rollback_execution={
            "ok": True,
            "skipped": False,
            "execution_type": "intent_pattern_status_transition",
            "pattern_id": str(pattern.get("id") or ""),
            "candidate_id": str(watch.get("candidate_id") or ""),
            "status_transition": {
                "from": previous_status,
                "to": "quarantined",
                "pattern_id": str(pattern.get("id") or ""),
            },
        },
    )
    return {"ok": True, "status": "quarantined", "quarantined": True, "pattern_id": str(pattern.get("id") or ""), "watch": watch}


def _rollback_shadow_pattern(
    runtime: GovernanceRuntime,
    *,
    pattern: dict[str, Any],
    scope: dict[str, Any] | ScopeRef | None,
    watch: dict[str, Any],
    reason: str,
    changed_records: list[RecordEnvelope],
) -> dict[str, Any]:
    if pattern.get("_watch_artifact_kind") == "memory_rule":
        return _transition_rule_watch(runtime, artifact=pattern, scope=scope, watch=watch,
                                      status="rolled_back", changed_records=changed_records, reason=reason)
    previous_status = str(pattern.get("status") or "shadow")
    watch["status"] = "rolled_back"
    watch["decision"] = "rolled_back"
    watch["decided_at"] = now_utc()
    pattern["post_promotion_watch"] = watch
    rollback = runtime.store.sqlite.rollback_intent_pattern(str(pattern.get("id") or ""), scope=_scope_dict(scope), reason=str(reason or "bad outcome during shadow observe"), auto=True, commit=False)
    if not rollback.get("ok"):
        return {"ok": False, "status": "rollback_blocked", "pattern_id": str(pattern.get("id") or ""), "rollback": rollback}
    pattern["status"] = "rolled_back"
    pattern["last_rollback_reason"] = str(reason or "bad outcome during shadow observe")
    _write_pattern(runtime, pattern, scope=scope, commit=False)
    _update_candidate_status(runtime, watch, scope=scope, status="rolled_back", changed_records=changed_records)
    _update_promotion_request_status(runtime, watch, scope=scope, status="rolled_back", changed_records=changed_records)
    _record_watch_ledger(
        runtime,
        pattern=pattern,
        scope=scope,
        watch=watch,
        decision="rolled_back",
        rollback_execution={
            "ok": rollback.get("ok") is True,
            "skipped": False,
            "execution_type": "intent_pattern_status_transition",
            "pattern_id": str(pattern.get("id") or ""),
            "candidate_id": str(watch.get("candidate_id") or ""),
            "status_transition": {
                "from": str(rollback.get("previous_status") or previous_status),
                "to": str(rollback.get("status") or "rolled_back"),
                "pattern_id": str(pattern.get("id") or ""),
            },
            "ledger_id": str(rollback.get("ledger_id") or ""),
        },
    )
    return {"ok": bool(rollback.get("ok")), "status": "rolled_back", "rolled_back": bool(rollback.get("ok")), "pattern_id": str(pattern.get("id") or ""), "rollback": rollback, "watch": watch}


def _load_pattern(runtime: GovernanceRuntime, *, pattern_id: str, scope: dict[str, Any] | ScopeRef | None) -> dict[str, Any]:
    scope_ref = _scope(scope)
    row = runtime.store.pattern_row_for_scope(str(pattern_id), scope_ref)
    if row is None:
        return {}
    if any(row[key] != getattr(scope_ref, key) for key in ("tenant_id", "agent_id", "workspace_id", "user_id")):
        return {}
    try:
        payload = json.loads(str(row["payload_json"]))
    except json.JSONDecodeError:
        payload = {}
    return payload if isinstance(payload, dict) else {}


def _exact_watch_record(
    runtime: GovernanceRuntime, record_id: str, *,
    scope: dict[str, Any] | ScopeRef | None, source_id: str | None = None,
) -> RecordEnvelope | None:
    """Use the writer-backed exact lookup, never pooled/expanded-scope reads."""
    if not record_id:
        return None
    lookup = getattr(runtime.store, "list_by_record_id_exact_scope", None)
    if not callable(lookup):
        return None
    scope_ref = _scope(scope)
    if source_id is not None:
        source_id = normalize_source_id(source_id)
    records = lookup(str(record_id), scope=scope_ref,
                     source_ids=[source_id] if source_id is not None else None)
    if len(records) != 1:
        return None
    record = records[0]
    if record.record_id != str(record_id) or record.scope != scope_ref:
        return None
    if source_id is not None and record.source_id != source_id:
        return None
    return record


def _resolve_rule_artifact(
    runtime: GovernanceRuntime, *, artifact_id: str,
    scope: dict[str, Any] | ScopeRef | None, source_id: str | None = None,
) -> tuple[dict[str, Any], str]:
    """Distinguish an absent record from an invalid or ambiguous identity.

    The hydrating exact lookup omits invalid rows. Check exact projection rows
    under the same writer lock so those rows cannot authorize another artifact.
    """
    scope_ref = _scope(scope)
    if source_id is not None:
        source_id = normalize_source_id(source_id)
    with runtime.store.locked() as sqlite:
        where = "record_id=? AND tenant_id=? AND agent_id=? AND workspace_id=? AND user_id=?"
        params = [str(artifact_id), scope_ref.tenant_id or "default", scope_ref.agent_id,
                  scope_ref.workspace_id, scope_ref.user_id]
        if source_id is not None:
            where += " AND source_id=?"
            params.append(source_id)
        rows = sqlite.execute("SELECT kind FROM records WHERE " + where, params).fetchall()
        if not rows:
            return {}, ""
        if len(rows) != 1:
            return {}, "watch_rule_identity_ambiguous"
        record = _exact_watch_record(runtime, str(artifact_id), scope=scope_ref, source_id=source_id)
        if record is None:
            return {}, "watch_rule_identity_invalid"
        kind = str(getattr(record, "kind", "") or "")
        if kind not in {"rule", "memory_rule", "playbook", "learning_playbook"}:
            return {}, ""
        content = dict(getattr(record, "content", {}) or {})
        meta = dict(getattr(record, "meta", {}) or {})
        watch = content.get("post_promotion_watch") or meta.get("post_promotion_watch") or {}
        if not isinstance(watch, dict) or (
            watch.get("artifact_source_id") not in {None, "", record.source_id}
            or watch.get("pattern_id", record.record_id) != record.record_id
        ):
            return {}, "watch_rule_identity_invalid"
        return {
            "id": record.record_id,
            "status": str(record.status or content.get("status") or "shadow"),
            "post_promotion_watch": dict(watch),
            "_watch_artifact_kind": "memory_rule" if kind in {"rule", "memory_rule"} else kind,
            "_watch_record": record,
        }, ""


def _load_rule_artifact(
    runtime: GovernanceRuntime, *, artifact_id: str,
    scope: dict[str, Any] | ScopeRef | None, source_id: str | None = None,
) -> dict[str, Any]:
    artifact, _ = _resolve_rule_artifact(runtime, artifact_id=artifact_id, scope=scope, source_id=source_id)
    return artifact


def _resolve_watch_artifact(
    runtime: GovernanceRuntime, *, artifact_id: str,
    scope: dict[str, Any] | ScopeRef | None, source_id: str | None = None,
) -> tuple[dict[str, Any], str]:
    """Resolve a single namespace without invalid-to-other-artifact fallback."""
    with runtime.store.locked() as sqlite:
        pattern = {}
        if source_id is None:
            scope_ref = _scope(scope)
            row = sqlite.execute(
                "SELECT id FROM intent_patterns WHERE id=? AND tenant_id=? AND agent_id=? AND workspace_id=? AND user_id=?",
                (str(artifact_id), scope_ref.tenant_id or "default", scope_ref.agent_id,
                 scope_ref.workspace_id, scope_ref.user_id),
            ).fetchone()
            if row is not None:
                pattern = _load_pattern(runtime, pattern_id=str(artifact_id), scope=scope_ref)
                if not pattern or pattern.get("id") != str(artifact_id):
                    return {}, "watch_pattern_identity_invalid"
        rule, identity_error = _resolve_rule_artifact(runtime, artifact_id=str(artifact_id), scope=scope, source_id=source_id)
        if identity_error:
            return {}, identity_error
        if pattern and rule:
            return {}, "watch_artifact_identity_ambiguous"
        return pattern or rule, ""


def _load_watch_artifact(runtime: GovernanceRuntime, *, artifact_id: str, scope: dict[str, Any] | ScopeRef | None) -> dict[str, Any]:
    artifact, _ = _resolve_watch_artifact(runtime, artifact_id=artifact_id, scope=scope)
    if artifact:
        artifact = dict(artifact)
        artifact.setdefault("id", str(artifact_id))
        artifact.setdefault("_watch_artifact_kind", "intent_pattern")
    return artifact


def _write_watch_artifact(
    runtime: GovernanceRuntime,
    artifact: dict[str, Any],
    *,
    scope: dict[str, Any] | ScopeRef | None,
    commit: bool = True,
    changed_records: list[RecordEnvelope] | None = None,
) -> None:
    kind = str(artifact.get("_watch_artifact_kind") or "intent_pattern")

    def recheck_initialization_identity():
        current, error = _resolve_watch_artifact(runtime, artifact_id=str(artifact.get("id") or ""), scope=scope)
        if error or not current or str(current.get("_watch_artifact_kind") or "intent_pattern") != kind:
            raise _WatchInitializationIdentityConflict(error or "watch_artifact_identity_changed")

    if kind == "intent_pattern":
        payload = {k: v for k, v in artifact.items() if not str(k).startswith("_watch_")}
        if commit:
            def pattern_mutation(_sqlite):
                recheck_initialization_identity()
                _write_pattern(runtime, payload, scope=scope, commit=False)
                return None, [], []
            runtime.store.mutate_records_atomically(pattern_mutation)
        else:
            _write_pattern(runtime, payload, scope=scope, commit=False)
        return
    record = artifact.get("_watch_record")
    if record is None or record.scope != _scope(scope):
        raise RuntimeError("watch_rule_record_missing")

    def mutation(sqlite):
        if commit:
            recheck_initialization_identity()
        current = sqlite.get_by_exact_ref(record.record_id, scope=record.scope, source_id=record.source_id)
        if (current is None or current.record_id != record.record_id
                or current.scope != record.scope or current.source_id != record.source_id
                or current.kind != record.kind or current.status != record.status
                or (current.content.get("post_promotion_watch") or current.meta.get("post_promotion_watch") or {})
                    != (record.content.get("post_promotion_watch") or record.meta.get("post_promotion_watch") or {})):
            raise RuntimeError("watch_rule_state_conflict")
        watch = dict(artifact.get("post_promotion_watch") or {})
        if kind == "memory_rule":
            for linked in _rule_watch_links(runtime, artifact=artifact, scope=scope, watch=watch):
                field = "candidate_source_id" if linked.kind == "capability_candidate" else "promotion_request_source_id"
                watch[field] = linked.source_id
        watch["artifact_source_id"] = current.source_id
        current.content = {**current.content, "post_promotion_watch": watch}
        current.meta = {**current.meta, "post_promotion_watch": watch}
        current.status = str(artifact.get("status") or current.status)
        if artifact.get("last_rollback_reason"):
            current.meta["rolled_back_reason"] = str(artifact["last_rollback_reason"])
        sqlite.rewrite(current, commit=False)
        artifact["post_promotion_watch"].update(watch)
        artifact["_watch_record"] = current
        return current, [current], []

    if commit:
        runtime.store.mutate_records_atomically(mutation)
    else:
        # This path belongs to record_promotion_observation's writer callback.
        if changed_records is None or not runtime.store.sqlite.in_transaction:
            raise RuntimeError("watch_rule_mutation_context_missing")
        _, changed, _ = mutation(runtime.store.sqlite)
        changed_records.extend(changed)


def _rule_watch_links(
    runtime: GovernanceRuntime, *, artifact: dict[str, Any],
    scope: dict[str, Any] | ScopeRef | None, watch: dict[str, Any],
) -> list[RecordEnvelope]:
    """Resolve linked rows under the writer transaction; reject conflicting evidence.

    Older initialized watches may lack source or relationship metadata. They can
    use only a unique exact-scope row, and any present binding must agree.
    """
    artifact_id = str(artifact["id"])
    candidate_id = str(watch.get("candidate_id") or "")
    if not candidate_id or watch.get("pattern_id") != artifact_id:
        raise RuntimeError("watch_rule_link_identity_conflict")
    linked_records = []
    for field, source_field, kind, allowed_states in (
        ("candidate_id", "candidate_source_id", "capability_candidate", {WATCH_STATUS, "promoted"}),
        ("promotion_request_id", "promotion_request_source_id", "promotion_request", {WATCH_STATUS, "active"}),
    ):
        linked_id = str(watch.get(field) or "")
        if not linked_id:
            continue
        linked = _exact_watch_record(runtime, linked_id, scope=scope,
                                     source_id=watch.get(source_field) or None)
        if linked is None or linked.kind != kind:
            raise RuntimeError("watch_rule_link_identity_conflict")
        if linked.status not in allowed_states:
            raise RuntimeError("watch_rule_link_state_conflict")
        if kind == "promotion_request":
            for data in (linked.content, linked.meta):
                if data.get("candidate_id") and data["candidate_id"] != candidate_id:
                    raise RuntimeError("watch_rule_link_identity_conflict")
            evidence = linked.content.get("side_effect") or {}
        else:
            evidence = linked.meta
        applied_ids = evidence.get("applied_artifact_ids")
        if applied_ids is not None and (not isinstance(applied_ids, list) or artifact_id not in applied_ids):
            raise RuntimeError("watch_rule_link_identity_conflict")
        linked_records.append(linked)
    return linked_records


def _transition_rule_watch(
    runtime: GovernanceRuntime, *, artifact: dict[str, Any],
    scope: dict[str, Any] | ScopeRef | None, watch: dict[str, Any],
    status: str, changed_records: list[RecordEnvelope], reason: str = "",
) -> dict[str, Any]:
    previous_status = str(artifact.get("status") or "shadow")
    watch.update(status=status, decision=status, decided_at=now_utc())
    artifact["status"] = status
    artifact["post_promotion_watch"] = watch
    if reason:
        artifact["last_rollback_reason"] = reason
    _write_watch_artifact(runtime, artifact, scope=scope, commit=False, changed_records=changed_records)
    for linked in _rule_watch_links(runtime, artifact=artifact, scope=scope, watch=watch):
        kind = linked.kind
        linked.status = "promoted" if kind == "capability_candidate" and status == "active" else status
        summary = _watch_summary(watch, status=status)
        linked.meta = {**linked.meta, "post_promotion_watch": summary}
        if kind == "promotion_request":
            linked.content = {**linked.content, "post_promotion_status": status, "post_promotion_watch": summary}
            linked.meta["post_promotion_status"] = status
        runtime.store.sqlite.rewrite(linked, commit=False)
        changed_records.append(linked)
    rollback = None
    if status in {"rolled_back", "quarantined"}:
        rollback = {
            "ok": True, "skipped": False, "execution_type": "record_status_transition",
            "record_id": str(artifact["id"]), "source_id": artifact["_watch_record"].source_id,
            "artifact_kind": "memory_rule", "candidate_id": str(watch.get("candidate_id") or ""),
            "status_transition": {"from": previous_status, "to": status, "record_id": str(artifact["id"])},
        }
    _record_watch_ledger(runtime, pattern=artifact, scope=scope, watch=watch,
                         decision=status, rollback_execution=rollback)
    result = {"ok": True, "status": status, "pattern_id": str(artifact["id"]), "watch": watch}
    result[{"active": "activated", "quarantined": "quarantined", "rolled_back": "rolled_back"}[status]] = True
    if status == "rolled_back":
        result["rollback"] = rollback
    return result


def _write_pattern(runtime: GovernanceRuntime, pattern: dict[str, Any], *, scope: dict[str, Any] | ScopeRef | None, commit: bool = True) -> None:
    scope_ref = _scope(scope)
    status = str(pattern.get("status") or "shadow")
    rowcount = runtime.store.update_intent_pattern_row(
        pattern_id=str(pattern.get("id") or ""),
        scope_ref=scope_ref,
        status=status,
        payload_json=json.dumps(pattern, ensure_ascii=False, sort_keys=True),
        last_rollback_reason=str(pattern.get("last_rollback_reason") or ""),
        updated_at=now_utc(),
        commit=commit,
    )
    if rowcount != 1:
        raise RuntimeError("policy_state_conflict")
    if commit:
        runtime.store.flush_exports()


def _record_watch_ledger(
    runtime: GovernanceRuntime,
    *,
    pattern: dict[str, Any],
    scope: dict[str, Any] | ScopeRef | None,
    watch: dict[str, Any],
    decision: str,
    rollback_execution: dict[str, Any] | None = None,
) -> None:
    scope_ref = _scope(scope)
    pattern_id = str(pattern.get("id") or watch.get("pattern_id") or "")
    last_observation = {}
    observations = [item for item in list(watch.get("observations") or []) if isinstance(item, dict)]
    if observations:
        last_observation = dict(observations[-1])
    evidence = dict(last_observation.get("details") or {})
    action_type = _watch_action_for_decision(decision)
    details = {
        "decision": str(decision),
        "pattern_id": pattern_id,
        "candidate_id": str(watch.get("candidate_id") or ""),
        "audit_record_id": str(evidence.get("audit_record_id") or ""),
        "outcome_trace_id": str(evidence.get("outcome_trace_id") or ""),
        "outcome_event_id": str(evidence.get("outcome_event_id") or last_observation.get("event_id") or ""),
        "selected_records": list(evidence.get("selected_records") or []),
        "policy_version_ids": dict(evidence.get("policy_version_ids") or {}),
        "observed_count": int(watch.get("observed_count") or 0),
        "hit_count": int(watch.get("hit_count") or 0),
        "improvement_count": int(watch.get("improvement_count") or 0),
        "regression_count": int(watch.get("regression_count") or 0),
        "bad_outcome_count": int(watch.get("bad_outcome_count") or 0),
        "failure_count": int(watch.get("failure_count") or 0),
        "failure_rate": _failure_rate(watch),
    }
    is_rule = pattern.get("_watch_artifact_kind") == "memory_rule"
    if is_rule:
        details["artifact_kind"] = "memory_rule"
        details["artifact_source_id"] = pattern["_watch_record"].source_id
    if rollback_execution:
        details["rollback"] = dict(rollback_execution)
    lifecycle = record_lifecycle_event(
        runtime,
        scope=scope_ref,
        action_type=action_type,
        candidate_id=str(watch.get("candidate_id") or ""),
        promotion_id=str(watch.get("promotion_request_id") or ""),
        patch_id=pattern_id,
        observed_count=int(watch.get("observed_count") or 0),
        failure_rate=_failure_rate(watch),
        source_opportunity={"candidate_id": str(watch.get("candidate_id") or ""), "pattern_id": pattern_id},
        replay_report={"post_promotion_watch": watch},
        reason=str(watch.get("decision_reason") or ""),
        details=details,
        applied_artifact_id=pattern_id if decision in {"active", "rolled_back", "quarantined"} else "",
        budget_decision="ok" if decision in {"active", WATCH_STATUS} else "blocked",
        commit=False,
    )
    if is_rule and (not isinstance(lifecycle, dict) or lifecycle.get("ok") is not True or not lifecycle.get("id")):
        raise RuntimeError("watch_rule_lifecycle_write_failed")
    ledger = runtime.store.sqlite._record_policy_rollout_ledger(
        action_type="shadow_observe",
        scope=scope_ref,
        promotion_id=str(watch.get("promotion_request_id") or next_rollout_id(kind="promotion-watch", scope=scope_ref, payload={"pattern_id": pattern_id})),
        source_opportunity_id=str(watch.get("candidate_id") or ""),
        source_opportunity={"candidate_id": str(watch.get("candidate_id") or ""), "pattern_id": pattern_id},
        trust_report={},
        replay_report={"post_promotion_watch": watch},
        is_auto=True,
        applied_pattern_id=pattern_id if decision == "active" else "",
        budget_decision="ok",
        reason=str(watch.get("decision_reason") or ""),
        details=details,
    )

    if is_rule and (not isinstance(ledger, dict) or ledger.get("ok") is False or not ledger.get("id")):
        raise RuntimeError("watch_rule_ledger_write_failed")


def _watch_action_for_decision(decision: str) -> str:
    if decision == "active":
        return "promoted_active"
    if decision == "quarantined":
        return "quarantined"
    if decision == "rolled_back":
        return "rolled_back"
    return "shadow_observed"


def _update_candidate_status(runtime: GovernanceRuntime, watch: dict[str, Any], *, scope: dict[str, Any] | ScopeRef | None, status: str, changed_records: list[RecordEnvelope]) -> None:
    candidate_id = str(watch.get("candidate_id") or "")
    if not candidate_id:
        return
    candidate = runtime.store.get_by_id(candidate_id, scope=scope)
    if candidate is None:
        return
    candidate.status = str(status)
    candidate.meta["post_promotion_watch"] = {
        "status": str(watch.get("status") or status),
        "pattern_id": str(watch.get("pattern_id") or ""),
        "observed_count": int(watch.get("observed_count") or 0),
        "hit_count": int(watch.get("hit_count") or 0),
        "improvement_count": int(watch.get("improvement_count") or 0),
        "regression_count": int(watch.get("regression_count") or 0),
        "bad_outcome_count": int(watch.get("bad_outcome_count") or 0),
        "failure_count": int(watch.get("failure_count") or 0),
    }
    runtime.store.sqlite.rewrite(candidate, commit=False)
    changed_records.append(candidate)


def _update_promotion_request_status(runtime: GovernanceRuntime, watch: dict[str, Any], *, scope: dict[str, Any] | ScopeRef | None, status: str, changed_records: list[RecordEnvelope]) -> None:
    promotion_request_id = str(watch.get("promotion_request_id") or "")
    if not promotion_request_id:
        return
    record = runtime.store.get_by_id(promotion_request_id, scope=scope)
    if record is None:
        return
    summary = _watch_summary(watch, status=status)
    record.status = str(status)
    record.content = {
        **dict(record.content or {}),
        "post_promotion_status": str(status),
        "post_promotion_watch": summary,
    }
    record.meta = {
        **dict(record.meta or {}),
        "post_promotion_status": str(status),
        "post_promotion_watch": summary,
    }
    runtime.store.sqlite.rewrite(record, commit=False)
    changed_records.append(record)


def _watch_summary(watch: dict[str, Any], *, status: str) -> dict[str, Any]:
    return {
        "status": str(watch.get("status") or status),
        "pattern_id": str(watch.get("pattern_id") or ""),
        "observed_count": int(watch.get("observed_count") or 0),
        "hit_count": int(watch.get("hit_count") or 0),
        "improvement_count": int(watch.get("improvement_count") or 0),
        "regression_count": int(watch.get("regression_count") or 0),
        "bad_outcome_count": int(watch.get("bad_outcome_count") or 0),
        "failure_count": int(watch.get("failure_count") or 0),
        "failure_rate": _failure_rate(watch),
    }


def _coerce_improved(value: bool | None, *, outcome: str) -> bool:
    if value is not None:
        return bool(value)
    return _improved_from_outcome({"outcome": outcome})


def _improved_from_outcome(payload: dict[str, Any]) -> bool:
    if "improved" in payload:
        return bool(payload.get("improved"))
    if "improvement" in payload:
        return bool(payload.get("improvement"))
    return str(payload.get("outcome") or "").strip().lower() in {"good", "success", "improved", "better"}


def _outcome_policy_attribution(
    runtime: GovernanceRuntime,
    *,
    event_id: str,
    outcome_payload: dict[str, Any],
    scope: dict[str, Any] | ScopeRef | None,
) -> dict[str, Any]:
    return runtime.store.sqlite.resolve_outcome_policy_attribution(
        event_id, outcome_payload, scope=_scope(scope),
    )


def _production_outcome(payload: dict[str, Any]) -> bool:
    return outcome_evidence(payload)["production_eligible"] is True


def _event_for_outcome(runtime: GovernanceRuntime, *, event_id: str, scope: dict[str, Any] | ScopeRef | None) -> dict[str, Any]:
    return runtime.store.fetch_event_payload(str(event_id), _scope(scope))


def _session_id_from_outcome(
    runtime: GovernanceRuntime,
    *,
    event_id: str,
    outcome_payload: dict[str, Any],
    scope: dict[str, Any] | ScopeRef | None,
) -> str:
    for value in (
        outcome_payload.get("session_id"),
        (outcome_payload.get("policy_attribution") or {}).get("session_id")
        if isinstance(outcome_payload.get("policy_attribution"), dict)
        else "",
    ):
        text = str(value or "").strip()
        if text:
            return text
    try:
        event_payload = runtime.store.fetch_event_payload(str(event_id), _scope(scope))
    except Exception:
        return ""
    return str(event_payload.get("session_id") or "").strip()


def _latest_recall_audit_for_session(
    runtime: GovernanceRuntime,
    *,
    session_id: str,
    scope: dict[str, Any] | ScopeRef | None,
) -> RecordEnvelope | None:
    scope_ref = _scope(scope)
    lookup = getattr(runtime.store, "list_recall_audits_compact_by_session", None)
    if not callable(lookup):
        return None
    try:
        records = lookup(
            scope=scope_ref,
            session_id=session_id,
            limit=10,
        )
    except Exception:
        return None
    if not isinstance(records, list):
        return None
    for record in records:
        if record.scope != scope_ref:
            continue
        if str(record.source or "") != "openclaw.before_prompt_build":
            continue
        content = record.content if isinstance(record.content, dict) else {}
        meta = record.meta if isinstance(record.meta, dict) else {}
        if str(content.get("session_id") or meta.get("session_id") or "").strip() != session_id:
            continue
        if _coerce_string_list(content.get("policy_suggestion_ids") or meta.get("policy_suggestion_ids")):
            return record
    return None


def _coerce_string_list(value: Any) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _scope(scope: dict[str, Any] | ScopeRef | None) -> ScopeRef:
    return normalize_scope(scope)


def _scope_dict(scope: dict[str, Any] | ScopeRef | None) -> dict[str, Any]:
    scope_ref = _scope(scope)
    return asdict(scope_ref)


def check_promotion_watch_orphans(
    runtime: GovernanceRuntime,
    *,
    scope: dict[str, Any] | ScopeRef | None = None,
    limit: int = 200,
) -> dict[str, Any]:
    """SECURITY §4: report watch patterns missing candidate/request linkage.

    Fail-closed summary only — does not auto-repair production state.
    """
    scope_ref = scope if isinstance(scope, ScopeRef) else ScopeRef.from_dict(scope or {})
    bounded = max(1, min(1000, int(limit)))
    orphans: list[dict[str, Any]] = []
    scanned = 0
    list_fn = getattr(getattr(runtime, "store", None), "list_records", None)
    if not callable(list_fn):
        return {"ok": False, "blocked_reason": "store_list_unavailable", "orphans": [], "scanned": 0}
    try:
        candidates = list_fn(kinds=["capability_candidate"], scope=scope_ref, limit=bounded) or []
    except Exception as exc:
        return {"ok": False, "blocked_reason": f"watch_scan_failed:{exc}", "orphans": [], "scanned": 0}
    for candidate in candidates:
        scanned += 1
        status = str(getattr(candidate, "status", "") or "")
        if status not in {WATCH_STATUS, "watch", "shadow"}:
            continue
        artifact_ids = [
            str(item)
            for item in (getattr(candidate, "meta", {}) or {}).get("applied_artifact_ids") or []
            if str(item).strip()
        ]
        if not artifact_ids:
            orphans.append(
                {
                    "candidate_id": candidate.record_id,
                    "reason": "watch_without_applied_artifacts",
                }
            )
            continue
        for pattern_id in artifact_ids:
            pattern = _load_watch_artifact(runtime, artifact_id=pattern_id, scope=scope_ref)
            if not pattern:
                orphans.append(
                    {
                        "candidate_id": candidate.record_id,
                        "pattern_id": pattern_id,
                        "reason": "applied_artifact_missing",
                    }
                )
                continue
            watch = dict(pattern.get("post_promotion_watch") or {})
            if watch.get("status") != WATCH_STATUS and status == WATCH_STATUS:
                orphans.append(
                    {
                        "candidate_id": candidate.record_id,
                        "pattern_id": pattern_id,
                        "reason": "watch_status_missing_on_pattern",
                    }
                )
    return {
        "ok": len(orphans) == 0,
        "scanned": scanned,
        "orphan_count": len(orphans),
        "orphans": orphans[:50],
        "requires_reconciliation": bool(orphans),
    }
