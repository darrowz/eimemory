"""Protected code-evolution test plans and typed argv construction.

Test plans are trusted release code.  Incident/provider payloads can select a
registered plan by identifier but cannot add paths, options, interpreters, or
commands to it.
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any, Sequence
import json


TEST_PLAN_SCHEMA = "code_evolution_test_plan.v1"
L5_PRODUCT_COMPLETION_TEST_PLAN_ID = "l5.product-completion-reporting.v1"
RUNTIME_IDENTITY_DRIFT_TEST_PLAN_ID = "deployment.runtime-identity-drift.v1"
RELEASE_CLOSURE_FAILURE_TEST_PLAN_ID = "release.closure-self-repair.v1"
RELEASE_REPORT_FAILURE_TEST_PLAN_ID = "release.closure-report-repair.v1"
INCIDENT_ROUTING_REPAIR_TEST_PLAN_ID = "code.incident-routing-repair.v1"
CODE_IMPLEMENTATION_CATALOG_TEST_PLAN_ID = "hongtu.code-implementation-provider.v1"
DYNAMIC_CAPABILITY_GAP_TEST_PLAN_ID = "capability.gap-maintenance.v1"
RECALL_QUALITY_WIRING_TEST_PLAN_ID = "memory.recall-quality-wiring.v1"
CAPABILITY_EVOLUTION_WIRING_TEST_PLAN_ID = "capability.evolution-wiring.v1"
L5_CONTROL_PLANE_WIRING_TEST_PLAN_ID = "l5.control-plane-wiring.v1"
CONTROLLED_VERIFICATION_TEST_PLAN_ID = "l5.controlled-verification-evolution.v1"


@dataclass(frozen=True, slots=True)
class ProtectedTestPlan:
    plan_id: str
    allowed_files: tuple[str, ...]
    phases: tuple[tuple[str, tuple[str, ...]], ...]
    full_suite_required: bool = True
    allowed_path_globs: tuple[str, ...] = ()

    @property
    def digest(self) -> str:
        payload = {
            "schema": TEST_PLAN_SCHEMA,
            "plan_id": self.plan_id,
            "allowed_files": list(self.allowed_files),
            "allowed_path_globs": list(self.allowed_path_globs),
            "phases": [[phase, list(paths)] for phase, paths in self.phases],
            "full_suite_required": self.full_suite_required,
        }
        return sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    def allows_path(self, path: str) -> bool:
        from eimemory.governance.evolution.code_evolution_path_policy import plan_allows_path

        return plan_allows_path(
            allowed_files=self.allowed_files,
            allowed_path_globs=self.allowed_path_globs,
            path=path,
        )

    def argv(self, phase: str, *, candidate_python: str | Path) -> list[str]:
        normalized = str(phase or "").strip().lower()
        paths = dict(self.phases).get(normalized)
        if paths is None:
            raise ValueError("test_plan_phase_unknown")
        interpreter = Path(candidate_python)
        if not interpreter.is_absolute() or not interpreter.name.startswith("python"):
            raise ValueError("candidate_python_untrusted")
        argv = [str(interpreter), "-B", "-m", "pytest", "-q", *paths]
        if normalized == "full_suite":
            argv.insert(5, "--strict-markers")
        return argv


L5_PRODUCT_COMPLETION_TEST_PLAN = ProtectedTestPlan(
    plan_id=L5_PRODUCT_COMPLETION_TEST_PLAN_ID,
    allowed_files=("eimemory/governance/l5/l5_reader.py",),
    allowed_path_globs=("eimemory/governance/**",),
    phases=(
        (
            "focused",
            (
                "tests/test_l5_product_completion.py",
                "tests/test_l5_readiness.py",
                "tests/test_cli_governance.py",
            ),
        ),
        (
            "regression",
            (
                "tests/test_l5_v3_release_independence.py",
                "tests/test_capability_profiles.py",
                "tests/test_governance_console.py",
                "tests/test_no_fixed_l5_taxonomy.py",
            ),
        ),
        ("full_suite", ("tests",)),
    ),
)

CODE_IMPLEMENTATION_CATALOG_TEST_PLAN = ProtectedTestPlan(
    plan_id=CODE_IMPLEMENTATION_CATALOG_TEST_PLAN_ID,
    allowed_files=("fixture.py",),
    phases=(),
    full_suite_required=False,
)

# Known capability gaps use their own immutable plan. A machine policy must
# name exact files inside this existing radius; a gap or model cannot widen it.
DYNAMIC_CAPABILITY_GAP_TEST_PLAN = ProtectedTestPlan(
    plan_id=DYNAMIC_CAPABILITY_GAP_TEST_PLAN_ID,
    allowed_files=(),
    allowed_path_globs=("eimemory/governance/**", "eimemory/ops/**"),
    phases=(
        ("focused", (
            "tests/test_dynamic_code_patch_context.py",
            "tests/test_capability_hypothesis_producer.py",
            "tests/test_dynamic_capability_evals.py",
        )),
        ("regression", (
            "tests/test_code_evolution_bridge_v2.py",
            "tests/test_code_evolution_security.py",
            "tests/test_code_automation_policy_v2.py",
            "tests/test_knowledge_capability_bridge.py",
        )),
        ("full_suite", ("tests",)),
    ),
    full_suite_required=True,
)


RECALL_QUALITY_WIRING_TEST_PLAN = ProtectedTestPlan(
    plan_id=RECALL_QUALITY_WIRING_TEST_PLAN_ID,
    allowed_files=("eimemory/evaluation/recall_quality_contract.py",),
    allowed_path_globs=(
        "eimemory/evaluation/**",
        "eimemory/config/**",
        "eimemory/scheduler/**",
    ),
    phases=(
        ("focused", (
            "tests/test_repairable_evolution_defects.py",
            "tests/test_production_real_query_gate.py",
        )),
        ("regression", (
            "tests/test_code_evolution_security.py",
            "tests/test_code_automation_policy_v2.py",
        )),
        ("full_suite", ("tests",)),
    ),
    full_suite_required=True,
)

CAPABILITY_EVOLUTION_WIRING_TEST_PLAN = ProtectedTestPlan(
    plan_id=CAPABILITY_EVOLUTION_WIRING_TEST_PLAN_ID,
    allowed_files=("eimemory/governance/capability/capability_incubation.py",),
    allowed_path_globs=("eimemory/governance/**", "eimemory/ops/**"),
    phases=(
        ("focused", (
            "tests/test_repairable_evolution_defects.py",
            "tests/test_dynamic_capability_evals.py",
            "tests/test_capability_hypothesis_producer.py",
        )),
        ("regression", (
            "tests/test_code_evolution_bridge_v2.py",
            "tests/test_code_evolution_security.py",
            "tests/test_code_automation_policy_v2.py",
            "tests/test_knowledge_capability_bridge.py",
        )),
        ("full_suite", ("tests",)),
    ),
    full_suite_required=True,
)

L5_CONTROL_PLANE_WIRING_TEST_PLAN = ProtectedTestPlan(
    plan_id=L5_CONTROL_PLANE_WIRING_TEST_PLAN_ID,
    allowed_files=(
        "eimemory/governance/l5/l5_reader.py",
        "deploy/refresh_user_control_plane_commit.py",
    ),
    allowed_path_globs=("eimemory/governance/**",),
    phases=(
        ("focused", (
            "tests/test_repairable_evolution_defects.py",
            "tests/test_l5_product_completion.py",
            "tests/test_l5_readiness.py",
        )),
        ("regression", (
            "tests/test_l5_v3_release_independence.py",
            "tests/test_code_evolution_security.py",
            "tests/test_code_automation_policy_v2.py",
        )),
        ("full_suite", ("tests",)),
    ),
    full_suite_required=True,
)

RUNTIME_IDENTITY_DRIFT_TEST_PLAN = ProtectedTestPlan(
    plan_id=RUNTIME_IDENTITY_DRIFT_TEST_PLAN_ID,
    allowed_files=(
        "deploy/runtime_identity_policy.py",
    ),
    phases=(
        ("focused", ("tests/test_runtime_identity_policy.py",)),
        (
            "regression",
            (
                "tests/test_code_evolution_security.py",
                "tests/test_code_automation_policy_v2.py",
            ),
        ),
        ("full_suite", ("tests",)),
    ),
)

RELEASE_CLOSURE_FAILURE_TEST_PLAN = ProtectedTestPlan(
    plan_id=RELEASE_CLOSURE_FAILURE_TEST_PLAN_ID,
    allowed_files=(
        "eimemory/governance/release/release_closure_gate_evidence.py",
    ),
    allowed_path_globs=(
        "eimemory/governance/**",
        "eimemory/ops/**",
    ),
    phases=(
        (
            "focused",
            (
                "tests/test_release_closure_failure.py",
                "tests/test_release_closure.py",
                "tests/test_release_lineage.py",
                "tests/test_code_evolution_semantic_validation.py",
            ),
        ),
        (
            "regression",
            (
                "tests/test_code_evolution_security.py",
                "tests/test_code_automation_policy_v2.py",
                "tests/test_deployment_tools.py",
            ),
        ),
        ("full_suite", ("tests",)),
    ),
    full_suite_required=True,
)

INCIDENT_ROUTING_REPAIR_TEST_PLAN = ProtectedTestPlan(
    plan_id=INCIDENT_ROUTING_REPAIR_TEST_PLAN_ID,
    # Candidate may fix routing within governance/ops; never policy/entrypoint/tests.
    allowed_files=("eimemory/governance/evolution/system_code_repair.py",),
    allowed_path_globs=(
        "eimemory/governance/**",
        "eimemory/ops/**",
    ),
    phases=(
        ("focused", ("tests/test_system_code_repair.py",)),
        ("regression", (
            "tests/test_code_maintenance.py",
            "tests/test_code_evolution_security.py",
            "tests/test_code_automation_policy_v2.py",
            "tests/test_code_evolution_bridge_v2.py",
            "tests/test_release_closure_failure.py",
            "tests/test_runtime_identity_drift.py",
        )),
        ("full_suite", ("tests",)),
    ),
    full_suite_required=True,
)

# Report validation is not receipt construction. Keep a distinct, narrow
# write set; no deployment entrypoints, tests, policies or receipt gates.
RELEASE_REPORT_FAILURE_TEST_PLAN = ProtectedTestPlan(
    plan_id=RELEASE_REPORT_FAILURE_TEST_PLAN_ID,
    allowed_files=("eimemory/governance/release/closure_report_summary.py",),
    phases=(
        ("focused", ("tests/test_closure_pipeline_contract.py",)),
        ("regression", (
            "tests/test_closure_capture_pipeline.py",
            "tests/test_closure_repair_routing.py",
            "tests/test_release_closure_failure.py",
            "tests/test_governance_env.py",
        )),
        ("full_suite", ("tests",)),
    ),
    full_suite_required=True,
)

CONTROLLED_VERIFICATION_TEST_PLAN = ProtectedTestPlan(
    plan_id=CONTROLLED_VERIFICATION_TEST_PLAN_ID,
    allowed_files=(
        "eimemory/governance/l5/l5_product_completion.py",
        "eimemory/governance/evolution/controlled_verification_evolution.py",
    ),
    allowed_path_globs=("eimemory/governance/**", "eimemory/contracts/**"),
    phases=(
        (
            "focused",
            (
                "tests/test_l5_product_completion.py",
                "tests/test_controlled_verification_evolution.py",
            ),
        ),
        (
            "regression",
            (
                "tests/test_code_incident_coverage.py",
                "tests/test_code_evolution_security.py",
            ),
        ),
        (
            "full_suite",
            (
                "tests/test_l5_product_completion.py",
                "tests/test_controlled_verification_evolution.py",
                "tests/test_code_incident_coverage.py",
                "tests/test_code_evolution_security.py",
            ),
        ),
    ),
    full_suite_required=True,
)


_PLANS = {
    DYNAMIC_CAPABILITY_GAP_TEST_PLAN_ID: DYNAMIC_CAPABILITY_GAP_TEST_PLAN,
    RELEASE_REPORT_FAILURE_TEST_PLAN_ID: RELEASE_REPORT_FAILURE_TEST_PLAN,
    L5_PRODUCT_COMPLETION_TEST_PLAN_ID: L5_PRODUCT_COMPLETION_TEST_PLAN,
    CODE_IMPLEMENTATION_CATALOG_TEST_PLAN_ID: CODE_IMPLEMENTATION_CATALOG_TEST_PLAN,
    RUNTIME_IDENTITY_DRIFT_TEST_PLAN_ID: RUNTIME_IDENTITY_DRIFT_TEST_PLAN,
    RELEASE_CLOSURE_FAILURE_TEST_PLAN_ID: RELEASE_CLOSURE_FAILURE_TEST_PLAN,
    INCIDENT_ROUTING_REPAIR_TEST_PLAN_ID: INCIDENT_ROUTING_REPAIR_TEST_PLAN,
    RECALL_QUALITY_WIRING_TEST_PLAN_ID: RECALL_QUALITY_WIRING_TEST_PLAN,
    CAPABILITY_EVOLUTION_WIRING_TEST_PLAN_ID: CAPABILITY_EVOLUTION_WIRING_TEST_PLAN,
    L5_CONTROL_PLANE_WIRING_TEST_PLAN_ID: L5_CONTROL_PLANE_WIRING_TEST_PLAN,
    CONTROLLED_VERIFICATION_TEST_PLAN_ID: CONTROLLED_VERIFICATION_TEST_PLAN,
}


def protected_test_plan(plan_id: str) -> ProtectedTestPlan | None:
    return _PLANS.get(str(plan_id or "").strip())


def protected_test_plan_digest(plan_id: str) -> str:
    plan = protected_test_plan(plan_id)
    return plan.digest if plan is not None else ""


def allowed_files_for_incident(incident_class: str, *, test_plan_id: str = "") -> tuple[str, ...]:
    incident = str(incident_class or "").strip()
    plan_by_incident = {
        "l5.product_completion_semantic_misreport": L5_PRODUCT_COMPLETION_TEST_PLAN_ID,
        "deployment.runtime_commit_drift": RUNTIME_IDENTITY_DRIFT_TEST_PLAN_ID,
        "release.closure_internal_failure": RELEASE_CLOSURE_FAILURE_TEST_PLAN_ID,
        "release.closure_report_failure": RELEASE_REPORT_FAILURE_TEST_PLAN_ID,
        "code.incident_routing_stale": INCIDENT_ROUTING_REPAIR_TEST_PLAN_ID,
        "code.system_repair_policy_stale": INCIDENT_ROUTING_REPAIR_TEST_PLAN_ID,
        "capability.gap_maintenance": DYNAMIC_CAPABILITY_GAP_TEST_PLAN_ID,
        "memory.recall_quality_wiring": RECALL_QUALITY_WIRING_TEST_PLAN_ID,
        "capability.evolution_wiring": CAPABILITY_EVOLUTION_WIRING_TEST_PLAN_ID,
        "l5.control_plane_wiring": L5_CONTROL_PLANE_WIRING_TEST_PLAN_ID,
    }
    expected_plan = plan_by_incident.get(incident)
    if expected_plan is None:
        return ()
    selected_plan = str(test_plan_id or expected_plan)
    if selected_plan != expected_plan:
        return ()
    plan = protected_test_plan(selected_plan)
    return plan.allowed_files if plan is not None else ()



def path_allowed_for_incident(incident_class: str, path: str, *, test_plan_id: str = "") -> bool:
    """True when ``path`` is authorized by the incident's protected test plan."""

    incident = str(incident_class or "").strip()
    plan_by_incident = {
        "l5.product_completion_semantic_misreport": L5_PRODUCT_COMPLETION_TEST_PLAN_ID,
        "deployment.runtime_commit_drift": RUNTIME_IDENTITY_DRIFT_TEST_PLAN_ID,
        "release.closure_internal_failure": RELEASE_CLOSURE_FAILURE_TEST_PLAN_ID,
        "release.closure_report_failure": RELEASE_REPORT_FAILURE_TEST_PLAN_ID,
        "code.incident_routing_stale": INCIDENT_ROUTING_REPAIR_TEST_PLAN_ID,
        "code.system_repair_policy_stale": INCIDENT_ROUTING_REPAIR_TEST_PLAN_ID,
        "capability.gap_maintenance": DYNAMIC_CAPABILITY_GAP_TEST_PLAN_ID,
        "memory.recall_quality_wiring": RECALL_QUALITY_WIRING_TEST_PLAN_ID,
        "capability.evolution_wiring": CAPABILITY_EVOLUTION_WIRING_TEST_PLAN_ID,
        "l5.control_plane_wiring": L5_CONTROL_PLANE_WIRING_TEST_PLAN_ID,
    }
    expected_plan = plan_by_incident.get(incident)
    if expected_plan is None:
        return False
    selected_plan = str(test_plan_id or expected_plan)
    if selected_plan != expected_plan:
        return False
    plan = protected_test_plan(selected_plan)
    if plan is None:
        return False
    return plan.allows_path(path)


def build_test_plan_argv(plan_id: str, phase: str, *, candidate_python: str | Path) -> list[str]:
    plan = protected_test_plan(plan_id)
    if plan is None:
        raise ValueError("test_plan_not_registered")
    return plan.argv(phase, candidate_python=candidate_python)


def protected_test_plan_command_error(
    commands: Any,
    *,
    plan_id: str,
    candidate_python: str | Path,
) -> str:
    """Validate commands against the immutable plan-owned argv matrix.

    This helper is intentionally stricter than the legacy command grammar:
    every argv must be byte-for-byte equal to one of the trusted phase
    commands.  A proposal/provider cannot add an option, target, interpreter,
    or shell wrapper.  Production v2 callers construct the argv directly from
    :class:`ProtectedTestPlan`; this validator protects compatibility callers
    that still carry a serialized command list.
    """

    plan = protected_test_plan(plan_id)
    if plan is None:
        return "test_plan_not_registered"
    if not isinstance(commands, list) or not commands:
        return "protected_test_plan_commands_required"
    expected = {
        tuple(plan.argv(phase, candidate_python=candidate_python))
        for phase, _paths in plan.phases
    }
    for command in commands:
        if not isinstance(command, (list, tuple)) or not command:
            return "protected_test_plan_commands_must_be_argv"
        if tuple(str(part) for part in command) not in expected:
            return "protected_test_plan_command_not_allowed"
    return ""


def test_plan_manifest() -> dict[str, Any]:
    return {
        "schema": TEST_PLAN_SCHEMA,
        "plans": [
            {
                "plan_id": plan.plan_id,
                "digest": plan.digest,
                "allowed_files": list(plan.allowed_files),
                "allowed_path_globs": list(plan.allowed_path_globs),
                "full_suite_required": plan.full_suite_required,
                "phases": {phase: list(paths) for phase, paths in plan.phases},
            }
            for plan in _PLANS.values()
        ],
    }


__all__ = [
    "DYNAMIC_CAPABILITY_GAP_TEST_PLAN",
    "DYNAMIC_CAPABILITY_GAP_TEST_PLAN_ID",
    "CODE_IMPLEMENTATION_CATALOG_TEST_PLAN",
    "CODE_IMPLEMENTATION_CATALOG_TEST_PLAN_ID",
    "L5_PRODUCT_COMPLETION_TEST_PLAN",
    "L5_PRODUCT_COMPLETION_TEST_PLAN_ID",
    "RUNTIME_IDENTITY_DRIFT_TEST_PLAN",
    "RUNTIME_IDENTITY_DRIFT_TEST_PLAN_ID",
    "RELEASE_CLOSURE_FAILURE_TEST_PLAN",
    "RELEASE_CLOSURE_FAILURE_TEST_PLAN_ID",
    "RELEASE_REPORT_FAILURE_TEST_PLAN_ID",
    "RELEASE_REPORT_FAILURE_TEST_PLAN",
    "INCIDENT_ROUTING_REPAIR_TEST_PLAN",
    "INCIDENT_ROUTING_REPAIR_TEST_PLAN_ID",
    "RECALL_QUALITY_WIRING_TEST_PLAN",
    "RECALL_QUALITY_WIRING_TEST_PLAN_ID",
    "CAPABILITY_EVOLUTION_WIRING_TEST_PLAN",
    "CAPABILITY_EVOLUTION_WIRING_TEST_PLAN_ID",
    "L5_CONTROL_PLANE_WIRING_TEST_PLAN",
    "L5_CONTROL_PLANE_WIRING_TEST_PLAN_ID",
    "ProtectedTestPlan",
    "allowed_files_for_incident",
    "path_allowed_for_incident",
    "build_test_plan_argv",
    "protected_test_plan_command_error",
    "protected_test_plan",
    "protected_test_plan_digest",
    "test_plan_manifest",
]
