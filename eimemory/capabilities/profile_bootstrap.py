"""Explicit, taxonomy-free bootstrap for official capability Profiles.

The default L5 profile is a selector over whatever definitions are active
in an exact runtime/capability scope. A separate exact code.implementation
profile exists only for contracts that require that single capability, such
as standing-grant preparation. Neither profile is installed during Runtime
construction: an operator or migration must explicitly invoke the matching
bootstrap, which keeps an empty registry truthful and avoids silently
creating a legacy capability universe.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from eimemory.capabilities.models import CapabilityProfile
from eimemory.capabilities.registry import MutationReceipt, exact_runtime_scope
from eimemory.models.records import ScopeRef


DEFAULT_L5_PROFILE_ID = "l5.default:v1"
DEFAULT_L5_PROFILE_KEY = "l5.default"
DEFAULT_L5_PROFILE_REVISION = "v1"
DEFAULT_L5_PROFILE_CREATED_AT = "2026-08-19T00:00:00+00:00"
DEFAULT_L5_PROFILE_SCHEMA = "capability.profile.bootstrap.v1"

CODE_IMPLEMENTATION_EXACT_PROFILE_ID = "code.implementation.exact:v1"
CODE_IMPLEMENTATION_EXACT_PROFILE_KEY = "code.implementation.exact"
CODE_IMPLEMENTATION_EXACT_PROFILE_REVISION = "v1"
CODE_IMPLEMENTATION_EXACT_PROFILE_CREATED_AT = "2026-12-02T00:00:00+00:00"
CODE_IMPLEMENTATION_EXACT_PROFILE_SCHEMA = "capability.profile.bootstrap.v1"
CODE_IMPLEMENTATION_CAPABILITY_ID = "code.implementation"

_SHARED_GATES = {
    "minimum_maturity": "reliable",
    "min_pass_rate": 0.8,
    "min_evidence_count": 3,
    "min_sample_count": 3,
    "min_consecutive_passes": 2,
    "require_dependencies": True,
    "priority": 100,
    "planning_policy": {
        "user_value": 0.5,
        "risk": 0.5,
        "cost": 0.5,
        "priority_weight": 0.5,
    },
}


def default_l5_profile(*, capability_scope: str = "global") -> CapabilityProfile:
    """Build the immutable generic L5 profile descriptor.

    A newly activated definition automatically enters this profile through the
    constrained lifecycle selector.  Its own revision, binding, catalog
    cases, evidence, dependencies, and deployment applicability still decide
    whether it can ever become ready; the profile does not grant maturity.
    """

    return CapabilityProfile(
        profile_id=DEFAULT_L5_PROFILE_ID,
        profile_key=DEFAULT_L5_PROFILE_KEY,
        requirements={
            "all_active_capabilities": {
                "selector": {"statuses_any": ["active"]},
                **_SHARED_GATES,
            }
        },
        created_at=DEFAULT_L5_PROFILE_CREATED_AT,
        status="active",
        scope=capability_scope,
        revision=DEFAULT_L5_PROFILE_REVISION,
        provenance={
            "source": "eimemory.capabilities.profile_bootstrap",
            "schema": DEFAULT_L5_PROFILE_SCHEMA,
            "selection": "active_definitions_only",
        },
    )


def code_implementation_exact_profile(*, capability_scope: str = "global") -> CapabilityProfile:
    """Build the immutable exact code.implementation Profile descriptor.

    Standing-grant identity requires a Profile whose stored requirements
    name only ``code.implementation``. This descriptor names that one
    capability exactly. Live readiness still uses ``resolve()`` and still
    needs an active definition; identity admission does not. It does not
    replace, rewrite, or weaken ``l5.default``. Thresholds match the official
    L5 generic profile and are not lowered.
    """

    return CapabilityProfile(
        profile_id=CODE_IMPLEMENTATION_EXACT_PROFILE_ID,
        profile_key=CODE_IMPLEMENTATION_EXACT_PROFILE_KEY,
        requirements={
            CODE_IMPLEMENTATION_CAPABILITY_ID: dict(_SHARED_GATES),
        },
        created_at=CODE_IMPLEMENTATION_EXACT_PROFILE_CREATED_AT,
        status="active",
        scope=capability_scope,
        revision=CODE_IMPLEMENTATION_EXACT_PROFILE_REVISION,
        provenance={
            "source": "eimemory.capabilities.profile_bootstrap",
            "schema": CODE_IMPLEMENTATION_EXACT_PROFILE_SCHEMA,
            "selection": "exact_code_implementation_only",
        },
    )


def ensure_default_l5_profile(
    runtime: Any,
    *,
    runtime_scope: ScopeRef | Mapping[str, Any],
    capability_scope: str = "global",
    request_key: str = "",
) -> MutationReceipt:
    """Explicitly install or replay the generic L5 profile through the service.

    The operation is idempotent because the profile descriptor and request key
    are stable.  It deliberately does not activate definitions, register
    bindings, or add evaluation cases.
    """

    scope = exact_runtime_scope(runtime_scope)
    service = getattr(runtime, "capabilities", None)
    register = getattr(service, "register_profile", None)
    if not callable(register):
        raise RuntimeError("runtime capability profile service is unavailable")
    profile = default_l5_profile(capability_scope=capability_scope)
    return register(
        profile,
        runtime_scope=scope,
        request_key=request_key or f"profile-bootstrap:{profile.profile_digest}",
    )


def ensure_code_implementation_exact_profile(
    runtime: Any,
    *,
    runtime_scope: ScopeRef | Mapping[str, Any],
    capability_scope: str = "global",
    request_key: str = "",
) -> MutationReceipt:
    """Explicitly install or replay the exact code.implementation Profile.

    The operation is idempotent and never mutates ``l5.default``. It does not
    activate definitions, register bindings, or add evaluation cases.
    """

    scope = exact_runtime_scope(runtime_scope)
    service = getattr(runtime, "capabilities", None)
    register = getattr(service, "register_profile", None)
    if not callable(register):
        raise RuntimeError("runtime capability profile service is unavailable")
    profile = code_implementation_exact_profile(capability_scope=capability_scope)
    return register(
        profile,
        runtime_scope=scope,
        request_key=request_key or f"profile-bootstrap:{profile.profile_digest}",
    )


__all__ = [
    "CODE_IMPLEMENTATION_CAPABILITY_ID",
    "CODE_IMPLEMENTATION_EXACT_PROFILE_CREATED_AT",
    "CODE_IMPLEMENTATION_EXACT_PROFILE_ID",
    "CODE_IMPLEMENTATION_EXACT_PROFILE_KEY",
    "CODE_IMPLEMENTATION_EXACT_PROFILE_REVISION",
    "CODE_IMPLEMENTATION_EXACT_PROFILE_SCHEMA",
    "DEFAULT_L5_PROFILE_CREATED_AT",
    "DEFAULT_L5_PROFILE_ID",
    "DEFAULT_L5_PROFILE_KEY",
    "DEFAULT_L5_PROFILE_REVISION",
    "DEFAULT_L5_PROFILE_SCHEMA",
    "code_implementation_exact_profile",
    "default_l5_profile",
    "ensure_code_implementation_exact_profile",
    "ensure_default_l5_profile",
]
