"""Official exact code.implementation Profile bootstrap, without changing l5.default."""

from __future__ import annotations

from dataclasses import asdict

import pytest

from eimemory.api.runtime import Runtime
from eimemory.capabilities.models import (
    CapabilityBinding,
    CapabilityDefinition,
    CapabilityRevision,
)
from eimemory.capabilities.profile_bootstrap import (
    CODE_IMPLEMENTATION_CAPABILITY_ID,
    CODE_IMPLEMENTATION_EXACT_PROFILE_KEY,
    DEFAULT_L5_PROFILE_KEY,
    code_implementation_exact_profile,
    default_l5_profile,
)
from eimemory.capabilities.profiles import CapabilityProfileError, CapabilityProfiles
from eimemory.governance.evolution.code_automation_policy_owner import _verify_profile
from eimemory.governance.evolution.code_evolution_provider_authority import _profile
from eimemory.models.records import ScopeRef


SCOPE = ScopeRef(
    tenant_id="tenant-exact-profile",
    agent_id="agent-exact-profile",
    workspace_id="workspace-exact-profile",
    user_id="user-exact-profile",
)
CAPABILITY_SCOPE = "global"
STAMP = "2026-12-02T00:00:00+00:00"
SECOND_CAPABILITY_ID = "memory.recall"


def _definition(capability_id: str) -> CapabilityDefinition:
    return CapabilityDefinition(
        capability_id=capability_id,
        display_name=capability_id.replace(".", " ").title(),
        description=f"A capability for {capability_id}.",
        owner="exact-profile-tests",
        risk_tier="bounded_read",
        tags=(capability_id.split(".", 1)[0],),
        provenance={"source": "test"},
        created_at=STAMP,
        scope=CAPABILITY_SCOPE,
    )


def _revision(definition: CapabilityDefinition) -> CapabilityRevision:
    return CapabilityRevision(
        revision_id=f"{definition.capability_id}:v1",
        capability_id=definition.capability_id,
        contract={
            "input_schema": {"type": "object"},
            "output_schema": {"type": "object"},
            "success_invariants": ["outcome_is_recorded"],
            "failure_invariants": ["unsupported_input_is_reported"],
            "evidence_requirements": {"minimum_refs": 1},
            "dependencies": [],
            "composition": [],
            "risk_tier": "bounded_read",
            "side_effect_class": "none",
        },
        compatibility="incompatible",
        provenance={"source": "test"},
        created_at=STAMP,
        scope=CAPABILITY_SCOPE,
    )


def _binding(definition: CapabilityDefinition, revision: CapabilityRevision) -> CapabilityBinding:
    return CapabilityBinding(
        binding_id=f"binding.{definition.capability_id}:v1",
        capability_id=definition.capability_id,
        capability_revision_id=revision.revision_id,
        provider_kind="module",
        provider_instance_id="exact-profile-runtime",
        implementation_digest="b" * 64,
        operations=("inspect", "plan"),
        limits={"max_items": 32},
        environment_fingerprint={"runtime": "isolated"},
        applicability={"scope": "global"},
        advertisement_evidence_refs=(f"artifact://advertisements/{definition.capability_id}.json",),
        provenance={"source": "test"},
        created_at=STAMP,
        scope=CAPABILITY_SCOPE,
    )


def _register_capability(runtime: Runtime, capability_id: str) -> None:
    definition = _definition(capability_id)
    revision = _revision(definition)
    binding = _binding(definition, revision)
    runtime.capabilities.register_definition(definition, runtime_scope=SCOPE, request_key=f"def:{capability_id}")
    runtime.capabilities.register_revision(revision, runtime_scope=SCOPE, request_key=f"rev:{capability_id}")
    runtime.capabilities.bind(binding, runtime_scope=SCOPE, request_key=f"bind:{capability_id}")


def _activate_if_needed(runtime: Runtime, capability_id: str) -> None:
    transition = getattr(runtime.capabilities, "transition_definition", None)
    if not callable(transition):
        return
    try:
        transition(
            capability_id,
            "active",
            runtime_scope=SCOPE,
            capability_scope=CAPABILITY_SCOPE,
            request_key=f"activate:{capability_id}",
        )
    except Exception:
        # Already active or activation is implicit after registration.
        return


@pytest.fixture
def runtime(tmp_path):
    instance = Runtime.create(root=tmp_path / "exact-profile-runtime")
    _register_capability(instance, CODE_IMPLEMENTATION_CAPABILITY_ID)
    _register_capability(instance, SECOND_CAPABILITY_ID)
    _activate_if_needed(instance, CODE_IMPLEMENTATION_CAPABILITY_ID)
    _activate_if_needed(instance, SECOND_CAPABILITY_ID)
    yield instance
    instance.close()


def _capability_ids(resolved: dict) -> list[str]:
    return [item.get("capability_id") for item in resolved["requirements"]]


def _l5_gate_fields(requirements: dict) -> dict:
    payload = dict(requirements["all_active_capabilities"])
    payload.pop("selector")
    return payload


def test_default_l5_profile_descriptor_digest_is_unchanged():
    profile = default_l5_profile()
    assert profile.profile_key == DEFAULT_L5_PROFILE_KEY
    assert profile.profile_digest == "6457921318582d02f7f9d5b6882f01e1b3979911b2a04c75284829c5d1d24d31"
    assert "selector" in profile.requirements["all_active_capabilities"]


def test_exact_profile_names_only_code_implementation_with_same_gates():
    profile = code_implementation_exact_profile()
    assert profile.profile_key == CODE_IMPLEMENTATION_EXACT_PROFILE_KEY
    assert list(profile.requirements) == [CODE_IMPLEMENTATION_CAPABILITY_ID]
    exact = dict(profile.requirements[CODE_IMPLEMENTATION_CAPABILITY_ID])
    # CapabilityProfile mirrors the requirement key as capability_id.
    exact.pop("capability_id", None)
    assert "selector" not in exact
    assert exact == _l5_gate_fields(default_l5_profile().requirements)


def test_exact_bootstrap_leaves_l5_default_untouched_and_satisfies_provider_contract(runtime):
    l5_receipt = runtime.ensure_default_l5_profile(scope=SCOPE, capability_scope=CAPABILITY_SCOPE)
    profiles = CapabilityProfiles(runtime.store)
    l5 = profiles.resolve(DEFAULT_L5_PROFILE_KEY, runtime_scope=SCOPE, capability_scope=CAPABILITY_SCOPE)
    assert set(_capability_ids(l5)) == {CODE_IMPLEMENTATION_CAPABILITY_ID, SECOND_CAPABILITY_ID}
    with pytest.raises(ValueError, match="code_provider_profile_requires_exact_code_implementation"):
        _profile(runtime, asdict(SCOPE), DEFAULT_L5_PROFILE_KEY)

    exact_receipt = runtime.ensure_code_implementation_exact_profile(
        scope=SCOPE, capability_scope=CAPABILITY_SCOPE
    )
    exact = profiles.resolve(
        CODE_IMPLEMENTATION_EXACT_PROFILE_KEY,
        runtime_scope=SCOPE,
        capability_scope=CAPABILITY_SCOPE,
    )
    assert _capability_ids(exact) == [CODE_IMPLEMENTATION_CAPABILITY_ID]
    assert _profile(runtime, asdict(SCOPE), CODE_IMPLEMENTATION_EXACT_PROFILE_KEY) == exact["profile"]["profile_digest"]

    l5_after = profiles.resolve(DEFAULT_L5_PROFILE_KEY, runtime_scope=SCOPE, capability_scope=CAPABILITY_SCOPE)
    assert l5_after["profile"]["profile_digest"] == l5["profile"]["profile_digest"]
    assert set(_capability_ids(l5_after)) == {CODE_IMPLEMENTATION_CAPABILITY_ID, SECOND_CAPABILITY_ID}
    assert l5_receipt["entity_id"] == "l5.default:v1"

    replay = runtime.ensure_code_implementation_exact_profile(
        scope=SCOPE, capability_scope=CAPABILITY_SCOPE
    )
    assert replay["entity_digest"] == exact_receipt["entity_digest"]
    assert replay.get("idempotent") is True


def test_exact_profile_identity_survives_temporary_definition_inactivity(runtime):
    """Official 1.15.98 learn-watch/code_evolution failed while the exact
    profile was correctly selected: resolve required an active definition.
    Grant and provider-authority identity must still admit the profile digest.
    """

    runtime.ensure_code_implementation_exact_profile(scope=SCOPE, capability_scope=CAPABILITY_SCOPE)
    profiles = CapabilityProfiles(runtime.store)
    exact = profiles.resolve(
        CODE_IMPLEMENTATION_EXACT_PROFILE_KEY,
        runtime_scope=SCOPE,
        capability_scope=CAPABILITY_SCOPE,
    )
    digest = exact["profile"]["profile_digest"]
    assert _profile(runtime, asdict(SCOPE), CODE_IMPLEMENTATION_EXACT_PROFILE_KEY) == digest

    current = next(
        row
        for row in runtime.capabilities.list_definitions(
            runtime_scope=SCOPE,
            capability_scope=CAPABILITY_SCOPE,
            status="active",
            limit=20,
        )
        if row["entity_id"] == CODE_IMPLEMENTATION_CAPABILITY_ID
    )
    runtime.capabilities.transition_status(
        entity_type="definition",
        entity_id=current["entity_id"],
        entity_digest=current["entity_digest"],
        target_status="quarantined",
        runtime_scope=SCOPE,
        capability_scope=CAPABILITY_SCOPE,
        expected_state_version=int(current["state_version"]),
        expected_state_digest=current["state_digest"],
        effective_at="2026-12-03T00:00:00+00:00",
        reason="post_activation_acceptance_failed",
        provenance={"source": "test.standing_grant_profile_identity"},
        request_key=f"test-quarantine:{current['entity_id']}:{current['state_digest']}",
    )

    with pytest.raises(CapabilityProfileError, match="no active capability definition"):
        profiles.resolve(
            CODE_IMPLEMENTATION_EXACT_PROFILE_KEY,
            runtime_scope=SCOPE,
            capability_scope=CAPABILITY_SCOPE,
        )

    identity = profiles.active_identity(
        CODE_IMPLEMENTATION_EXACT_PROFILE_KEY,
        runtime_scope=SCOPE,
        capability_scope=CAPABILITY_SCOPE,
    )
    assert identity["profile_digest"] == digest
    assert list(identity["requirements"]) == [CODE_IMPLEMENTATION_CAPABILITY_ID]
    assert "selector" not in identity["requirements"][CODE_IMPLEMENTATION_CAPABILITY_ID]
    assert _profile(runtime, asdict(SCOPE), CODE_IMPLEMENTATION_EXACT_PROFILE_KEY) == digest
    _verify_profile(
        runtime,
        SCOPE,
        {
            "profile_key": CODE_IMPLEMENTATION_EXACT_PROFILE_KEY,
            "profile_digest": digest,
        },
    )
    runtime.ensure_default_l5_profile(scope=SCOPE, capability_scope=CAPABILITY_SCOPE)
    # The generic selector is unchanged and still not an exact provider profile.
    with pytest.raises(ValueError, match="code_provider_profile_requires_exact_code_implementation"):
        _profile(runtime, asdict(SCOPE), DEFAULT_L5_PROFILE_KEY)

