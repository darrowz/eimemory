"""Directory-level and invariant-level path authorization for code evolution.

Single source of truth for whether a relative repo path may be patched by an
autonomous code-evolution transaction. Exact pins, directory globs, hard
denies, and deny-self (evolution-plane) rules compose here.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from pathlib import PurePosixPath

# Default allow radius when a v2 policy opts into directory mode without
# supplying its own globs. tests/** and deploy/** stay closed except for the
# explicit exact legacy pins below.
DEFAULT_ALLOWED_PATH_GLOBS: tuple[str, ...] = (
    "eimemory/governance/**",
    "eimemory/ops/**",
)

# Legacy exact pins outside the default directory trees (runtime-identity plan).
DEFAULT_EXACT_ALLOW_FILES: tuple[str, ...] = (
    "deploy/runtime_identity_policy.py",
    "deploy/refresh_user_control_plane_commit.py",
)

# Hard denials. Exact pins may bypass these directory denials after deny-self.
DEFAULT_DENIED_PATH_GLOBS: tuple[str, ...] = (
    "deploy/**",
    "integrations/**",
    ".github/**",
    "**/secrets/**",
    "**/*secret*",
    "**/*.pem",
    "**/*.key",
)

# Evolution authority plane — never patchable, even under governance/**.
# Entries are listed in legacy-flat and current-subpackage pairs: the flat
# paths now alias compatibility shims and the subpackage paths hold the real
# implementations, and neither side may be patched by the evolution plane.
DENY_SELF_PATH_GLOBS: tuple[str, ...] = (
    'eimemory/__init__.py',
    'eimemory/contracts/__init__.py',
    'eimemory/governance/__init__.py',
    'eimemory/governance/evolution/__init__.py',
    'eimemory/governance/learning/__init__.py',
    'eimemory/governance/release/__init__.py',
    'eimemory/ops/__init__.py',
    'eimemory/storage/payload_segments.py',
    'eimemory/models/records.py',
    'eimemory/core/clock.py',
    'eimemory/core/ids.py',
    'eimemory/core/record_ids.py',
    'eimemory/core/key_components.py',
    'eimemory/models/source_partitions.py',
    'eimemory/models/identity_aliases.py',
    'eimemory/metadata.py',
    'eimemory/storage/jsonl.py',
    'eimemory/storage/sqlite_store.py',
    'eimemory/storage/runtime_store.py',
    "eimemory/contracts/managed_code_incident_proof.py",
    "eimemory/core/managed_incident_proof_authority.py",
    "eimemory/governance/evolution/managed_code_incident_proof.py",
    "eimemory/ops/prepare_managed_incident_authority.py",
    "eimemory/governance/evolution/code_maintenance.py",
    "eimemory/governance/code_maintenance.py",
    "eimemory/governance/learning/effect_policy.py",
    "eimemory/governance/release/closure_verdict.py",
    "eimemory/governance/release/closure_blockers.py",
    "eimemory/ops/runtime_identity_drift.py",
    "eimemory/ops/repairable_evolution_defects.py",
    "eimemory/ops/release_closure_failure.py",
    "eimemory/governance/l5/l5_product_completion.py",
    "eimemory/governance/l5_product_completion.py",
    "eimemory/governance/l5/native_assessment.py",
    "eimemory/governance/release/controlled_release_lineage.py",
    "eimemory/governance/release/release_lineage.py",
    "eimemory/governance/release_lineage.py",
    "eimemory/governance/release/closure_contracts.py",
    "eimemory/governance/closure_contracts.py",
    "eimemory/governance/release/evidence_contract.py",
    "eimemory/governance/evidence_contract.py",
    "eimemory/governance/release/deployment_receipt.py",
    "eimemory/governance/deployment_receipt.py",
    "eimemory/governance/release/release_pre_observation.py",
    "eimemory/governance/release_pre_observation.py",
    "eimemory/contracts/runtime_manager.py",
    "eimemory/contracts/user_control_plane.py",
    "eimemory/contracts/hermes_topology.py",
    "eimemory/contracts/current_user_enrollment.py",
    "eimemory/ops/hermes_native_topology.py",
    "eimemory/evaluation/hermes_profile_coverage.py",
    "eimemory/identity_authority.py",
    "deploy/install_user_runtime_manager.py",
    "deploy/reconcile_managed_authority_to_current.py",
    "deploy/retire_manual_code_policy.py",
    "eimemory/evaluation/controlled_acceptance_window.py",
    "deploy/prepare_user_release.py",
    "eimemory/governance/capability/provider_selection.py",
    "eimemory/core/runtime_manager.py",
    "eimemory/contracts/code_deployment_job.py",
    "eimemory/governance/evolution/code_deployment_job.py",
    "deploy/run_code_deployment_job.py",
    "deploy/runtime_manager_*.py",
    "deploy/bootstrap_runtime_manager.py",
    "deploy/build_runtime_manager_bundle.py",
    "eimemory/governance/release/release_closure.py",
    "eimemory/governance/release_closure.py",
    "deploy/run_code_deployment_validation.py",
    "deploy/run_code_deployment_gate.py",
    "eimemory/ops/closure_capture.py",
    "eimemory/ops/system_code_repair_failure.py",
    "eimemory/contracts/code_incident_provenance.py",
    "eimemory/contracts/code_incident_coverage.py",
    "eimemory/contracts/nightly_step_evidence.py",
    "eimemory/governance/learning/nightly_step_evidence.py",
    "eimemory/storage/code_incident_coverage_store.py",
    "eimemory/storage/code_incident_coverage_archive.py",
    "eimemory/storage/migrations/code_incident_coverage_archive.py",
    "eimemory/storage/migrations/code_incident_coverage.py",
    "eimemory/storage/migrations/__init__.py",
    "eimemory/contracts/code_provider_authority.py",
    "eimemory/governance/code_evolution*",
    "eimemory/governance/evolution/code_evolution*",
    "eimemory/governance/code_automation_policy*",
    "eimemory/governance/evolution/code_automation_policy*",
    "eimemory/governance/promotion_manager.py",
    "eimemory/governance/promotion/promotion_manager.py",
    "eimemory/governance/promotion_code_apply.py",
    "eimemory/governance/promotion/promotion_code_apply.py",
    "eimemory/governance/promotion_watch.py",
    "eimemory/governance/promotion/promotion_watch.py",
    "eimemory/governance/isolated_evaluator.py",
    "eimemory/governance/capability/isolated_evaluator.py",
    "eimemory/governance/autonomous_learning.py",
    "eimemory/governance/learning/autonomous_learning.py",
    "eimemory/governance/autonomous_evolution.py",
    "eimemory/governance/evolution/autonomous_evolution.py",
    "eimemory/governance/capability_acceptance.py",
    "eimemory/governance/capability/capability_acceptance.py",
    "eimemory/governance/capability_replay_executor.py",
    "eimemory/governance/capability/capability_replay_executor.py",
    "eimemory/governance/capability_replay_packs.py",
    "eimemory/governance/capability/capability_replay_packs.py",
    "eimemory/governance/l5_readiness.py",
    "eimemory/governance/l5/l5_readiness.py",
    "eimemory/storage/code_evolution_store.py",
    "eimemory/adapters/hermes/code_implementation.py",
)

# Concrete catalog retained for tests / documentation (subset of DENY_SELF globs).
# Legacy-flat entries alias compatibility shims; subpackage entries hold the
# real implementations. Both sides stay in the deny-self authority plane.
DENY_SELF_PATHS: frozenset[str] = frozenset(
    {
        "eimemory/contracts/hermes_topology.py",
        "eimemory/ops/hermes_native_topology.py",
        "eimemory/evaluation/hermes_profile_coverage.py",
        "eimemory/governance/release/release_closure.py",
        "eimemory/governance/release_closure.py",
        "deploy/run_code_deployment_validation.py",
        "deploy/run_code_deployment_gate.py",
        "deploy/retire_manual_code_policy.py",
        "eimemory/evaluation/controlled_acceptance_window.py",
        "eimemory/governance/dynamic_capability_evolution.py",
        "eimemory/governance/evolution/dynamic_capability_evolution.py",
        "eimemory/governance/evolution/code_evolution_dynamic_context.py",
        "eimemory/governance/capability_hypotheses.py",
        "eimemory/governance/capability/capability_hypotheses.py",
        "eimemory/governance/capability/hypothesis_producer.py",
        "eimemory/governance/capability/knowledge_gap_review.py",
        "eimemory/storage/knowledge_review_inventory.py",
        "eimemory/knowledge/capabilities.py",
        "eimemory/governance/code_evolution.py",
        "eimemory/governance/code_evolution_bridge.py",
        "eimemory/governance/code_evolution_effects.py",
        "eimemory/governance/code_evolution_observation.py",
        "eimemory/governance/code_evolution_path_policy.py",
        "eimemory/governance/code_evolution_repository.py",
        "eimemory/governance/code_evolution_semantic_validation.py",
        "eimemory/governance/code_evolution_test_plans.py",
        "eimemory/governance/code_evolution_transaction.py",
        "eimemory/governance/code_automation_policy.py",
        "eimemory/governance/code_automation_policy_issue.py",
        "eimemory/governance/evolution/code_evolution.py",
        "eimemory/governance/evolution/code_evolution_bridge.py",
        "eimemory/governance/evolution/code_evolution_effects.py",
        "eimemory/governance/evolution/code_evolution_observation.py",
        "eimemory/governance/evolution/code_evolution_path_policy.py",
        "eimemory/governance/evolution/code_evolution_repository.py",
        "eimemory/governance/evolution/code_evolution_semantic_validation.py",
        "eimemory/governance/evolution/code_evolution_test_plans.py",
        "eimemory/governance/evolution/code_evolution_transaction.py",
        "eimemory/governance/evolution/code_automation_policy.py",
        "eimemory/governance/evolution/code_automation_policy_issue.py",
        "eimemory/governance/promotion_manager.py",
        "eimemory/governance/promotion_code_apply.py",
        "eimemory/governance/promotion_watch.py",
        "eimemory/governance/promotion/promotion_manager.py",
        "eimemory/governance/promotion/promotion_code_apply.py",
        "eimemory/governance/promotion/promotion_watch.py",
        "eimemory/governance/isolated_evaluator.py",
        "eimemory/governance/capability/isolated_evaluator.py",
        "eimemory/governance/autonomous_learning.py",
        "eimemory/governance/learning/autonomous_learning.py",
        "eimemory/governance/autonomous_evolution.py",
        "eimemory/governance/evolution/autonomous_evolution.py",
        "eimemory/governance/capability_acceptance.py",
        "eimemory/governance/capability_replay_executor.py",
        "eimemory/governance/capability_replay_packs.py",
        "eimemory/governance/capability/capability_acceptance.py",
        "eimemory/governance/capability/capability_replay_executor.py",
        "eimemory/governance/capability/capability_replay_packs.py",
        "eimemory/governance/l5_readiness.py",
        "eimemory/governance/l5/l5_readiness.py",
        "eimemory/storage/code_evolution_store.py",
        "eimemory/adapters/hermes/code_implementation.py",
    }
)


def normalize_repo_path(path: str) -> str:
    """Return a posix relative path or empty string when the path is illegal."""

    original = str(path or "")
    if "\\" in original:
        return ""
    text = original.strip()
    if not text or text.startswith("/"):
        return ""
    pure = PurePosixPath(text)
    if pure.is_absolute() or ".." in pure.parts or "." in pure.parts:
        return ""
    if any(part == "" for part in pure.parts):
        return ""
    return pure.as_posix()


def validate_path_glob(pattern: str) -> str:
    """Validate one allow/deny glob. Returns an error code or empty string."""

    raw = str(pattern or "")
    if not raw or "\\" in raw or raw.startswith("/"):
        return "path_glob_invalid"
    for part in raw.split("/"):
        if part == "":
            return "path_glob_invalid"
        if part == "**":
            continue
        if "**" in part:
            return "path_glob_invalid"
        if ".." == part or part == ".":
            return "path_glob_invalid"
        cleaned = part.replace("*", "")
        if any(ch in cleaned for ch in "[]?{}"):
            return "path_glob_invalid"
    return ""


def match_path_glob(path: str, pattern: str) -> bool:
    """Match a normalized relative path against a ** / * glob."""

    path_parts = PurePosixPath(path).parts
    pattern_parts = tuple(str(pattern).split("/"))

    def walk(pi: int, gi: int) -> bool:
        if gi == len(pattern_parts):
            return pi == len(path_parts)
        token = pattern_parts[gi]
        if token == "**":
            if gi == len(pattern_parts) - 1:
                return True
            for consumed in range(pi, len(path_parts) + 1):
                if walk(consumed, gi + 1):
                    return True
            return False
        if pi >= len(path_parts):
            return False
        if _segment_match(path_parts[pi], token):
            return walk(pi + 1, gi + 1)
        return False

    return walk(0, 0)


def _segment_match(segment: str, token: str) -> bool:
    if token == "*":
        return True
    if "*" not in token:
        return segment == token
    parts = token.split("*")
    if not segment.startswith(parts[0]):
        return False
    cursor = len(parts[0])
    for index, piece in enumerate(parts[1:], start=1):
        if piece == "":
            if index == len(parts) - 1:
                return True
            continue
        if index == len(parts) - 1:
            # A terminal literal is a suffix, not an arbitrary substring.
            # It also cannot overlap a literal already consumed by the glob.
            return segment.endswith(piece) and len(segment) - len(piece) >= cursor
        found = segment.find(piece, cursor)
        if found < 0:
            return False
        cursor = found + len(piece)
    return True


def matches_any_glob(path: str, patterns: Iterable[str]) -> bool:
    return any(match_path_glob(path, pattern) for pattern in patterns)


def path_denied_by_self(path: str) -> bool:
    normalized = normalize_repo_path(path)
    if not normalized:
        return True
    if normalized in DENY_SELF_PATHS:
        return True
    return matches_any_glob(normalized, DENY_SELF_PATH_GLOBS)


def path_allowed_for_evolution(
    path: str,
    *,
    allowed_path_globs: Sequence[str] = (),
    denied_path_globs: Sequence[str] | None = None,
    exact_allow_files: Sequence[str] = (),
    deny_self_paths: Sequence[str] | None = None,
) -> tuple[bool, str]:
    """Authorize one relative path for code-evolution patching.

    Order:
      1. normalize / reject absolute, ``..``, empty, backslash
      2. deny-self (evolution plane)
      3. exact allow pins (bypass hard directory denials only)
      4. hard denied globs
      5. allowed globs
    """

    normalized = normalize_repo_path(path)
    if not normalized:
        return False, "path_invalid"
    if deny_self_paths is not None:
        deny_set = {normalize_repo_path(item) for item in deny_self_paths}
        deny_set.discard("")
        if normalized in deny_set or matches_any_glob(normalized, DENY_SELF_PATH_GLOBS):
            return False, "deny_self"
    elif path_denied_by_self(normalized):
        return False, "deny_self"

    exact = {normalize_repo_path(item) for item in exact_allow_files}
    exact.discard("")
    if normalized in exact:
        return True, ""

    denied = (
        tuple(denied_path_globs)
        if denied_path_globs is not None
        else DEFAULT_DENIED_PATH_GLOBS
    )
    if matches_any_glob(normalized, denied):
        return False, "path_denied"

    globs = tuple(allowed_path_globs or ())
    if globs and matches_any_glob(normalized, globs):
        return True, ""
    return False, "path_not_allowed"


def plan_allows_path(
    *,
    allowed_files: Sequence[str],
    allowed_path_globs: Sequence[str] = (),
    path: str,
) -> bool:
    """Whether a protected test plan authorizes ``path``."""

    ok, _reason = path_allowed_for_evolution(
        path,
        allowed_path_globs=allowed_path_globs,
        exact_allow_files=allowed_files,
        denied_path_globs=DEFAULT_DENIED_PATH_GLOBS,
    )
    return ok


__all__ = [
    "DEFAULT_ALLOWED_PATH_GLOBS",
    "DEFAULT_DENIED_PATH_GLOBS",
    "DEFAULT_EXACT_ALLOW_FILES",
    "DENY_SELF_PATH_GLOBS",
    "DENY_SELF_PATHS",
    "match_path_glob",
    "matches_any_glob",
    "normalize_repo_path",
    "path_allowed_for_evolution",
    "path_denied_by_self",
    "plan_allows_path",
    "validate_path_glob",
]
