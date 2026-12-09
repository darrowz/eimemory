"""Register the stable code-implementation contract and the current binding."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import time
from typing import Any

from eimemory.adapters.hermes.code_implementation import (
    BINDING_ID,
    CAPABILITY_ID,
    IMPLEMENTATION_DIGEST,
    OPERATION,
    PROVIDER_RATE_LIMIT,
    PROVIDER_RATE_WINDOW_SECONDS,
    PROVIDER_INSTANCE_ID,
    PROVIDER_KIND,
    REVISION_ID,
    REQUEST_SCHEMA,
    RESPONSE_SCHEMA,
    CodeImplementationError,
    CodeImplementationSocketClient,
    canonical_json,
    implementation_digest,
)
from eimemory.capabilities.models import CapabilityBinding, CapabilityRevision
from eimemory.capabilities.registry import exact_runtime_scope
from eimemory.core.clock import now_iso


CODE_IMPLEMENTATION_BOOTSTRAP_SCHEMA = "code.implementation.bootstrap.v2"
# The workspace clock is UTC on the previous calendar day while the operator
# date is Asia/Shanghai.  Keep the immutable bootstrap fact at a non-future
# UTC instant so the registry's online timestamp guard remains effective.
CODE_IMPLEMENTATION_CREATED_AT = "2026-08-22T00:00:00Z"
CODE_IMPLEMENTATION_ADAPTER_ID = "hermes.code-implementation"
def _code_implementation_socket() -> str:
    from eimemory.adapters.hermes.code_implementation import resolve_code_implementation_socket_path
    return str(resolve_code_implementation_socket_path())

def CODE_IMPLEMENTATION_SOCKET() -> str:  # noqa: N802 — call-time path, never import-frozen
    return _code_implementation_socket()
LEGACY_REVISION_ID = "code.implementation:v1"
# Historical counter revisions this product once minted. Registration does not
# consult this tuple: it retires whatever other revision is active. The stable
# contract id is REVISION_ID and is intentionally absent here.
SUPERSEDED_REVISION_IDS = (
    LEGACY_REVISION_ID,
    "code.implementation:v3",
    "code.implementation:v4",
    "code.implementation:v5",
    "code.implementation:v6",
    "code.implementation:v7",
    "code.implementation:v8",
    "code.implementation:v9",
    "code.implementation:v10",
    "code.implementation:v11",
    "code.implementation:v12",
)
PROVIDER_HEALTH_RETRY_ATTEMPTS = 15
PROVIDER_HEALTH_RETRY_DELAY_SECONDS = 2.0
_TRANSIENT_PROVIDER_HEALTH_ERRORS = frozenset(
    {"provider_transport_unavailable", "socket_eof"}
)


def code_implementation_contract() -> dict[str, Any]:
    return {
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "resource": "code_implementation_request.v2",
            "required": ["transaction_id", "request_id", "nonce", "incident", "base", "allowed_files", "bounds", "test_plan_id", "test_plan_digest"],
        },
        "output_schema": {
            "type": "object",
            "additionalProperties": False,
            "resource": "code_implementation_response.v2",
            "required": ["request_id", "request_digest", "file_updates", "rationale", "assumptions"],
        },
        "observable_invariants": [
            "response_is_proposal_only",
            "source_fixture_unchanged",
            "provider_attestation_matches_binding",
        ],
        "success_invariants": ["bounded_schema_valid_proposal"],
        "failure_invariants": ["provider_unavailable_is_blocked", "contract_mismatch_is_blocked"],
        "evidence_requirements": {
            "advertisement_ttl_seconds": 3600,
            "catalog_passes": 2,
        },
        "dependencies": [],
        "composition": [],
        "risk_tier": "bounded_write",
        "side_effect_class": "network",
    }


def code_implementation_revision() -> CapabilityRevision:
    return CapabilityRevision(
        revision_id=REVISION_ID,
        capability_id=CAPABILITY_ID,
        contract=code_implementation_contract(),
        compatibility="incompatible",
        created_at=CODE_IMPLEMENTATION_CREATED_AT,
        status="active",
        scope="global",
        provenance={
            "source": "eimemory.code_implementation_bootstrap",
            "schema": CODE_IMPLEMENTATION_BOOTSTRAP_SCHEMA,
            "manual_bootstrap": True,
            "qualifying": False,
        },
        evidence_refs=("bootstrap://code-implementation-contract",),
    )


def code_implementation_binding(*, implementation_digest_value: str = "") -> CapabilityBinding:
    actual_digest = str(IMPLEMENTATION_DIGEST or implementation_digest()).strip().lower()
    supplied_digest = str(implementation_digest_value or "").strip().lower()
    if supplied_digest and supplied_digest != actual_digest:
        raise ValueError("implementation_digest_mismatch")
    digest = actual_digest
    return CapabilityBinding(
        binding_id=BINDING_ID,
        capability_id=CAPABILITY_ID,
        capability_revision_id=REVISION_ID,
        provider_kind=PROVIDER_KIND,
        provider_instance_id=PROVIDER_INSTANCE_ID,
        implementation_digest=digest,
        operations=(OPERATION,),
        limits={
            "request_bytes": 128 * 1024,
            "response_bytes": 256 * 1024,
            "concurrency": 1,
            "requests_per_minute": PROVIDER_RATE_LIMIT,
            "rate_window_seconds": int(PROVIDER_RATE_WINDOW_SECONDS),
            "timeout_seconds": 120,
        },
        environment_fingerprint={
            "implementation_digest": digest,
            "socket_path": _code_implementation_socket(),
            "operation": OPERATION,
            "structured_completion": True,
        },
        created_at=CODE_IMPLEMENTATION_CREATED_AT,
        status="active",
        scope="global",
        applicability={"capability_id": CAPABILITY_ID, "revision_id": REVISION_ID, "provider_kind": PROVIDER_KIND},
        advertisement_evidence_refs=("bootstrap://code-implementation-binding",),
        provenance={
            "source": "eimemory.code_implementation_bootstrap",
            "schema": CODE_IMPLEMENTATION_BOOTSTRAP_SCHEMA,
            "manual_bootstrap": True,
            "qualifying": False,
        },
    )


def register_code_implementation_v2(
    runtime: Any,
    *,
    runtime_scope: Mapping[str, Any],
    capability_scope: str = "global",
    implementation_digest_value: str = "",
) -> dict[str, Any]:
    """Register the stable contract and the digest binding, then retire other revisions."""

    scope = exact_runtime_scope(runtime_scope)
    resolution = runtime.capabilities.resolve(
        CAPABILITY_ID,
        runtime_scope=scope,
        capability_scope=capability_scope,
        revision_id="",
        binding_id="",
        at_time=CODE_IMPLEMENTATION_CREATED_AT,
    )
    definition = resolution.definition
    if definition is None:
        return {"ok": False, "status": "blocked", "reason": "legacy_definition_required", "qualifying": False}
    expected_definition = {
        "capability_id": CAPABILITY_ID,
        "display_name": "Code implementation",
        "description": "Produce a bounded implementation artifact from a declared contract.",
        "owner": "eimemory",
    }
    definition_descriptor = definition.get("descriptor") if isinstance(definition.get("descriptor"), Mapping) else definition
    if any(str(definition_descriptor.get(key) or "") != value for key, value in expected_definition.items()):
        return {"ok": False, "status": "blocked", "reason": "legacy_definition_changed", "qualifying": False}
    revision = code_implementation_revision()
    binding = code_implementation_binding(implementation_digest_value=implementation_digest_value)
    try:
        revision_receipt = runtime.capabilities.register_revision(
            revision,
            runtime_scope=scope,
            request_key=f"code-implementation:revision:{revision.contract_digest}",
        )
        binding_receipt = runtime.capabilities.bind(
            binding,
            runtime_scope=scope,
            request_key=f"code-implementation:binding:{binding.binding_digest}",
        )
    except Exception as exc:
        return {"ok": False, "status": "blocked", "reason": f"registration_failed:{type(exc).__name__}", "qualifying": False}
    # Other active revisions make an unscoped resolve ambiguous. Register the
    # stable contract first, then retire every other active revision that is
    # actually present. A new checkout does not edit a version list to do this.
    try:
        context = runtime.capabilities.incubation_context(
            CAPABILITY_ID,
            runtime_scope=scope,
            capability_scope=capability_scope,
            limit=100,
        )
        active_revisions = {
            str(row.get("entity_id") or ""): row
            for row in context.get("revisions") or ()
            if str(row.get("status") or "") == "active" and str(row.get("entity_id") or "")
        }
    except Exception as exc:
        return {
            "ok": False,
            "status": "blocked",
            "reason": f"revision_lifecycle_query_failed:{type(exc).__name__}",
            "qualifying": False,
        }
    if REVISION_ID not in active_revisions:
        return {
            "ok": False,
            "status": "blocked",
            "reason": "active_revision_set_invalid",
            "active_revision_ids": sorted(active_revisions),
            "qualifying": False,
        }
    superseded_transitions: list[dict[str, Any]] = []
    for superseded_revision_id in sorted(active_revisions):
        if superseded_revision_id == REVISION_ID:
            continue
        superseded = active_revisions.get(superseded_revision_id)
        if superseded is None:
            continue
        try:
            transition = runtime.capabilities.transition_status(
                entity_type="revision",
                entity_id=superseded_revision_id,
                entity_digest=str(superseded.get("entity_digest") or ""),
                target_status="deprecated",
                runtime_scope=scope,
                capability_scope=capability_scope,
                expected_state_version=int(superseded.get("state_version") or 0),
                expected_state_digest=str(superseded.get("state_digest") or ""),
                effective_at=now_iso(),
                reason=f"{REVISION_ID} supersedes {superseded_revision_id}",
                provenance={
                    "source": "eimemory.code_implementation_bootstrap",
                    "schema": CODE_IMPLEMENTATION_BOOTSTRAP_SCHEMA,
                    "superseded_by": REVISION_ID,
                    "manual_bootstrap": True,
                    "qualifying": False,
                },
                request_key=(
                    f"code-implementation:deprecate:{superseded_revision_id}:"
                    f"{superseded.get('state_digest')}:{revision.contract_digest}"
                ),
            )
        except Exception as exc:
            return {
                "ok": False,
                "status": "blocked",
                "reason": f"superseded_revision_deprecation_failed:{type(exc).__name__}",
                "qualifying": False,
            }
        superseded_transitions.append(transition.to_dict())
    legacy_transition = next(
        (
            item
            for item in superseded_transitions
            if item.get("entity_id") == LEGACY_REVISION_ID
        ),
        None,
    )
    return {
        "ok": True,
        "status": "registered",
        "capability_id": CAPABILITY_ID,
        "revision_id": REVISION_ID,
        "binding_id": BINDING_ID,
        "provider_kind": PROVIDER_KIND,
        "provider_instance_id": PROVIDER_INSTANCE_ID,
        "implementation_digest": binding.implementation_digest,
        "contract_digest": revision.contract_digest,
        "revision_receipt": revision_receipt.to_dict(),
        "binding_receipt": binding_receipt.to_dict(),
        "legacy_revision_transition": legacy_transition,
        "superseded_revision_transitions": superseded_transitions,
        "manual_bootstrap": True,
        "qualifying": False,
    }


def advertise_code_implementation_v2(
    runtime: Any,
    *,
    runtime_scope: Mapping[str, Any],
    advertised_at: str,
    expires_at: str,
    capability_scope: str = "global",
    implementation_digest_value: str = "",
) -> dict[str, Any]:
    from eimemory.adapters.runtime.capability import AdapterCapabilityService

    try:
        advertised_time = datetime.fromisoformat(str(advertised_at).replace("Z", "+00:00"))
        expiry_time = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
    except ValueError:
        return {"ok": False, "status": "blocked", "reason": "advertisement_timestamp_invalid", "qualifying": False}
    if (
        advertised_time.tzinfo is None
        or expiry_time.tzinfo is None
        or (expiry_time - advertised_time).total_seconds() != 3600
    ):
        return {"ok": False, "status": "blocked", "reason": "advertisement_ttl_invalid", "qualifying": False}
    binding = code_implementation_binding(implementation_digest_value=implementation_digest_value)
    revision = code_implementation_revision()
    nonce = sha256(f"advertise:{advertised_at}:{expires_at}:{binding.implementation_digest}".encode()).hexdigest()[:32]
    client = CodeImplementationSocketClient()
    health: dict[str, Any] | None = None
    for attempt in range(1, PROVIDER_HEALTH_RETRY_ATTEMPTS + 1):
        try:
            health = client.health(nonce=nonce)
            break
        except CodeImplementationError as exc:
            transient = str(exc) in _TRANSIENT_PROVIDER_HEALTH_ERRORS
            if not transient or attempt >= PROVIDER_HEALTH_RETRY_ATTEMPTS:
                return {
                    "ok": False,
                    "status": "blocked",
                    "reason": "provider_health_unavailable",
                    "qualifying": False,
                }
            time.sleep(PROVIDER_HEALTH_RETRY_DELAY_SECONDS)
    if health is None:
        raise AssertionError("provider health retry loop exited without a result")
    if (health.get("ok") is not True or health.get("nonce") != nonce
            or health.get("provider_instance_id") != binding.provider_instance_id
            or health.get("implementation_digest") != binding.implementation_digest):
        return {"ok": False, "status": "blocked", "reason": "provider_health_binding_mismatch", "qualifying": False}
    health_digest = sha256(canonical_json(health).encode()).hexdigest()
    # Check restoration authority and the full bounded active-binding set
    # before the first advertisement/lifecycle write. A rejected advertisement
    # must leave a previously replaced binding stale.
    try:
        _checked_current_binding(runtime, runtime_scope, capability_scope, binding)
        runtime.capabilities.incubation_context(
            binding.capability_id, runtime_scope=runtime_scope, capability_scope=capability_scope, limit=100)
    except Exception as exc:
        return {"ok": False, "status": "blocked", "reason": f"binding_lifecycle_preflight_failed:{type(exc).__name__}",
                "qualifying": False}
    service = AdapterCapabilityService(runtime, adapter_id=CODE_IMPLEMENTATION_ADAPTER_ID, provider_kind=PROVIDER_KIND)
    result = service.advertise_capabilities(
        {
            "advertisement_id": f"advertisement.hermes.code-implementation:{sha256(f'{advertised_at}:{expires_at}'.encode()).hexdigest()[:24]}",
            "advertisement_revision": "v6",
            "binding_id": binding.binding_id,
            "capability_revision_id": revision.revision_id,
            "provider_instance_id": binding.provider_instance_id,
            "contract_digest": revision.contract_digest,
            "operations": [OPERATION],
            "limits": dict(binding.limits),
            "side_effect_class": "network",
            "host_event_types": ["code.implementation.propose_patch_v2"],
            "environment_fingerprint": {
                "implementation_digest": binding.implementation_digest,
                "provider_instance_id": binding.provider_instance_id,
                "operation": OPERATION,
                "health_attestation_digest": health_digest,
            },
            "applicability": {"capability_id": CAPABILITY_ID, "revision_id": REVISION_ID},
            "evidence_refs": [
                "bootstrap://code-implementation-advertisement",
                f"provider-health://{health_digest}",
            ],
            "advertised_at": advertised_at,
            "expires_at": expires_at,
            "created_at": advertised_at,
            "status": "active",
            "capability_scope": capability_scope,
            "provenance": {
                "source": "eimemory.code_implementation_bootstrap",
                "manual_bootstrap": True,
                "qualifying": False,
            },
        },
        runtime_scope=runtime_scope,
        now=advertised_at,
    )
    replaced = []
    if result.get("ok") is True:
        try:
            # Restore only our own replacement event after the successful live
            # health proof and advertisement, then stale obsolete digests.
            _restore_replaced_binding(runtime, runtime_scope, capability_scope, binding, health_digest)
            replaced = _replace_previous_bindings(runtime, runtime_scope, capability_scope, binding, health_digest)
        except Exception as exc:
            return {**result, "ok": False, "status": "blocked",
                    "reason": f"binding_replacement_failed:{type(exc).__name__}", "qualifying": False}
    return {
        **result,
        "capability_id": CAPABILITY_ID,
        "revision_id": REVISION_ID,
        "binding_id": BINDING_ID,
        "implementation_digest": binding.implementation_digest,
        "health_attestation_digest": health_digest,
        "replaced_binding_transitions": replaced,
        "manual_bootstrap": True,
        "qualifying": False,
    }


def _binding_transition(runtime, runtime_scope, capability_scope, row, status, binding, health_digest):
    return runtime.capabilities.transition_status(
        entity_type="binding", entity_id=row["entity_id"], entity_digest=row["entity_digest"],
        target_status=status, runtime_scope=runtime_scope, capability_scope=capability_scope,
        expected_state_version=row["state_version"], expected_state_digest=row["state_digest"],
        effective_at=now_iso(), reason="provider_instance_replaced" if status == "stale" else "provider_instance_restored",
        provenance={"source": "eimemory.code_implementation_bootstrap", "schema": CODE_IMPLEMENTATION_BOOTSTRAP_SCHEMA,
                    "replacement_binding_id": binding.binding_id, "health_attestation_digest": health_digest,
                    "manual_bootstrap": True, "qualifying": False},
        request_key=f"code-implementation:binding:{status}:{row['entity_id']}:{row['state_digest']}:{binding.binding_digest}",
    ).to_dict()


def _checked_current_binding(runtime, runtime_scope, capability_scope, binding):
    row = runtime.capabilities.binding_context(
        binding.binding_id, runtime_scope=runtime_scope, capability_scope=capability_scope)
    if row is None or row["entity_digest"] != binding.binding_digest:
        raise ValueError("current_binding_not_registered")
    if row["status"] == "active":
        return row
    history = runtime.capabilities.list_lifecycle_events(
        entity_type="binding", entity_id=binding.binding_id, runtime_scope=runtime_scope,
        capability_scope=capability_scope, limit=100)
    if (row["status"] != "stale" or not history or len(history) >= 100
            or history[-1]["state_digest"] != row["state_digest"]
            or history[-1]["reason"] != "provider_instance_replaced"
            or history[-1]["provenance"].get("source") != "eimemory.code_implementation_bootstrap"):
        raise ValueError("current_binding_not_active")
    return row


def _restore_replaced_binding(runtime, runtime_scope, capability_scope, binding, health_digest):
    # A previous release can become current again, but an operator's stale,
    # disabled or revoked state is never replaced by this automatic refresh.
    row = _checked_current_binding(runtime, runtime_scope, capability_scope, binding)
    if row["status"] == "active":
        return
    _binding_transition(runtime, runtime_scope, capability_scope, row, "active", binding, health_digest)


def _replace_previous_bindings(runtime, runtime_scope, capability_scope, binding, health_digest):
    """One live provider instance cannot serve several implementation digests.

    Keep all immutable descriptors and evidence. Only bindings owned by this
    bootstrap, for this exact provider instance and revision, become stale.
    Other providers, revisions, scopes and operator lifecycle decisions remain
    independent. The successful health check and advertisement precede this.
    """
    context = runtime.capabilities.incubation_context(
        binding.capability_id, runtime_scope=runtime_scope, capability_scope=capability_scope, limit=100)
    rows = context.get("bindings") or []
    current = [row for row in rows if row["entity_id"] == binding.binding_id
               and row["entity_digest"] == binding.binding_digest and row["status"] == "active"]
    if len(current) != 1:
        raise ValueError("current_binding_not_active")
    transitions = []
    for row in rows:
        descriptor = row.get("descriptor") or {}
        if (row["entity_id"] == binding.binding_id
                or descriptor.get("capability_revision_id") != binding.capability_revision_id
                or descriptor.get("provider_kind") != binding.provider_kind
                or descriptor.get("provider_instance_id") != binding.provider_instance_id
                or descriptor.get("implementation_digest") == binding.implementation_digest
                or tuple(descriptor.get("operations") or ()) != tuple(binding.operations)
                or (descriptor.get("provenance") or {}).get("source") != "eimemory.code_implementation_bootstrap"):
            continue
        transitions.append(_binding_transition(
            runtime, runtime_scope, capability_scope, row, "stale", binding, health_digest))
    return transitions


__all__ = [
    "BINDING_ID",
    "CAPABILITY_ID",
    "CODE_IMPLEMENTATION_ADAPTER_ID",
    "CODE_IMPLEMENTATION_BOOTSTRAP_SCHEMA",
    "LEGACY_REVISION_ID",
    "OPERATION",
    "PROVIDER_INSTANCE_ID",
    "REVISION_ID",
    "SUPERSEDED_REVISION_IDS",
    "advertise_code_implementation_v2",
    "code_implementation_binding",
    "code_implementation_contract",
    "code_implementation_revision",
    "register_code_implementation_v2",
]
