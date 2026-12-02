"""Every tracked production file must have a release-lineage domain.

1.14.46 shipped 33 tracked production files without a domain owner.  The
post-deploy closure therefore reported ``unknown_production_paths``; the
code-evolution auto-authorization refused to mint (correctly), and the
lineage stayed ``release_lineage_not_compatible``.  This guard keeps the
tracked tree fully classified while new, unregistered files still fail closed.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from eimemory.governance.release.release_impact import (
    DOMAIN_PATHS,
    IGNORED_PATH_PREFIXES,
    IGNORED_PATHS,
    INTEGRATION_VERSION_PATHS,
    _path_matches_rule,
)

ROOT = Path(__file__).resolve().parents[1]
_SPECIAL = {"pyproject.toml", "eimemory/version.py", *INTEGRATION_VERSION_PATHS}


def _tracked() -> list[str]:
    try:
        out = subprocess.run(
            ["git", "-C", str(ROOT), "ls-files", "-z"],
            check=True, capture_output=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("git checkout unavailable")
    return [p.decode() for p in out.split(b"\0") if p]


def _ignored(path: str) -> bool:
    return (
        path in IGNORED_PATHS
        or path.startswith(IGNORED_PATH_PREFIXES)
        or path.startswith(("README", "CHANGELOG", "FAQ", "CONTRIBUTING"))
        or path == "LICENSE"
    )


def _domains(path: str) -> set[str]:
    return {d for d, rules in DOMAIN_PATHS.items() if any(_path_matches_rule(path, r) for r in rules)}


def test_every_tracked_production_file_has_a_domain() -> None:
    missing = [
        p for p in _tracked()
        if p not in _SPECIAL and not _ignored(p) and not _domains(p)
    ]
    assert missing == []


@pytest.mark.parametrize(
    ("path", "required"),
    [
        ("eimemory/knowledge/l1_queue.py", {"memory.recall", "memory.governance", "deployment.runtime"}),
        ("eimemory/adapters/runtime/service.py", {"memory.recall", "memory.governance", "deployment.runtime"}),
        ("eimemory/adapters/eibrain/rpc_server.py", {"channel.delivery", "deployment.runtime"}),
        ("eimemory/core/nightly_deployment_admission.py", set(DOMAIN_PATHS)),
        ("eimemory/adapters/hermes/profile_context.py", set(DOMAIN_PATHS)),
        ("eimemory/ops/hermes_native_topology.py", set(DOMAIN_PATHS)),
        ("eimemory/ops/repairable_evolution_defects.py", {"memory.governance", "code.evolution", "deployment.runtime"}),
        ("eimemory/ops/projection_acceptance_restore.py", {"memory.recall", "memory.governance", "storage.integrity", "deployment.runtime"}),
        ("deploy/retire_manual_code_policy.py", {"memory.governance", "deployment.runtime", "code.evolution"}),
        ("eimemory/adapters/eibrain/health_probe.py", {"channel.delivery", "deployment.runtime"}),
        ("eimemory/adapters/hermes/outbox.py", {"memory.recall", "channel.delivery"}),
        ("eimemory/knowledge/l1_diagnostics.py", {"memory.recall", "memory.governance"}),
        ("eimemory/cli/l1_recovery.py", {"memory.recall", "memory.governance"}),
        ("eimemory/adapters/runtime/service.py", {"memory.recall", "memory.governance", "channel.delivery"}),
        ("eimemory/storage/runtime_store.py", {"memory.recall", "memory.governance", "channel.delivery", "storage.integrity"}),
        ("integrations/hermes/eimemory/__init__.py", {"memory.recall", "channel.delivery", "deployment.runtime"}),
        ("eimemory/scheduler/collection_diagnostics.py", {"memory.governance", "deployment.runtime", "code.evolution"}),
        ("eimemory/scheduler/memory_benchmark_context.py", {"memory.recall", "memory.governance", "channel.delivery", "deployment.runtime", "code.evolution"}),
        ("eimemory/scheduler/review_references.py", {"memory.recall", "memory.governance", "deployment.runtime", "code.evolution"}),
        ("deploy/capture_prior_health_snapshot.py", {"deployment.runtime"}),
        ("deploy/eimemory-deploy-worker", {"deployment.runtime"}),
        ("deploy/preflight_runtime_metadata.py", {"deployment.runtime"}),
        ("deploy/repair_capture_scope_dropin.py", {"deployment.runtime"}),
        ("deploy/reconcile_managed_authority_to_current.py", {"deployment.runtime"}),
        ("deploy/retire_completed_user_transition.py", {"deployment.runtime"}),
        ("deploy/prepare_qwen_reranker.py", {"memory.recall", "deployment.runtime"}),
        ("eimemory/adapters/hermes/native_memory.py", {"memory.recall", "channel.delivery"}),
        ("eimemory/adapters/codex/mcp_server.py", {"channel.delivery"}),
        ("eimemory/capabilities/seed_manifest.py", {"memory.governance", "code.evolution"}),
        ("eimemory/config/loader.py", {"memory.recall", "deployment.runtime"}),
        ("eimemory/knowledge/ingest.py", {"memory.recall", "memory.governance"}),
        ("eimemory/persona/context_router.py", {"memory.recall"}),
        ("eimemory/raw/synthetic.py", {"memory.recall"}),
        ("eimemory/identity_authority.py", {"memory.recall", "memory.governance", "storage.integrity"}),
        ("eimemory/identity_governance.py", {"memory.recall", "memory.governance", "storage.integrity"}),
        ("integrations/hermes/host-patches/memory-sync-snapshot.patch", {"channel.delivery", "deployment.runtime"}),
    ],
)
def test_1_14_46_unknown_paths_now_have_owners(path: str, required: set[str]) -> None:
    assert required <= _domains(path)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (".gitattributes", {"deployment.runtime"}),
        ("eimemory/raw/answer_support.py", {"memory.recall", "channel.delivery"}),
        ("eimemory/raw/applicability.py", {"memory.recall", "channel.delivery"}),
        ("eimemory/raw/support_candidates.py", {"memory.recall", "channel.delivery"}),
        ("integrations/hermes/host-patches/README.md", {"memory.recall", "channel.delivery", "deployment.runtime"}),
        ("integrations/hermes/host-patches/memory-lifecycle-2bd378ed.manifest.json", {"memory.recall", "channel.delivery", "deployment.runtime"}),
        ("integrations/hermes/host-patches/memory-lifecycle-2bd378ed.patch", {"memory.recall", "channel.delivery", "deployment.runtime"}),
    ],
)
def test_1_15_82_support_and_host_package_have_exact_owners(path: str, expected: set[str]) -> None:
    assert not _ignored(path)
    assert _domains(path) == expected


@pytest.mark.parametrize(
    "path",
    [
        "deploy/brand_new_helper.py",
        "eimemory/knowledge/brand_new.py",
        "scripts/brand_new.py",
        "eimemory/adapters/hermes/brand_new.py",
        "eimemory/scheduler/brand_new.py",
        "eimemory/ops/projection_acceptance_restore_extra.py",
        "eimemory/raw/answer_support_extra.py",
        "integrations/hermes/host-patches/memory-lifecycle-future.patch",
        "integrations/hermes/host-patches/memory-lifecycle-future.manifest.json",
    ],
)
def test_new_unregistered_files_still_fail_closed(path: str) -> None:
    assert not _ignored(path)
    assert _domains(path) == set()
