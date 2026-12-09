"""Official bounded controlled-verification evolution.

This path runs a real code-evolution ledger transaction under the installed
standing grant: real verification receipts, official post-transaction
observation, and a real terminal receipt. It is explicitly tagged
origin=controlled_drill and is never rewritten as an organic
system_detector incident.

The candidate is the already-deployed current release (an identity patch).
The runner does not commit, push, or deploy a new SHA, and it does not
bypass grant, policy, or safety checks. Empty or fabricated receipts are
rejected.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
import json
import os
import subprocess
import stat
from typing import Any

from eimemory.contracts.code_incident_provenance import (
    CONTROLLED_DRILL_DETECTOR,
    CONTROLLED_DRILL_ORIGIN,
    controlled_drill_provenance,
)
from eimemory.governance.evolution.code_evolution_test_plans import (
    CONTROLLED_VERIFICATION_TEST_PLAN_ID,
    build_test_plan_argv,
    protected_test_plan_digest,
)
from eimemory.governance.evolution.code_evolution_transaction import (
    CodeEvolutionTransactionManager,
)
from eimemory.models.records import ScopeRef
from eimemory.storage.code_evolution_store import digest_json, utc_now


INCIDENT_CLASS = "l5.control_plane_wiring"
OWNER_ID = "eimemory-controlled-verification"
POLICY_RELATIVE = Path("state") / "controlled-verification" / "policy.json"
DRILL_INCIDENT_SCHEMA = "controlled_verification_incident.v1"


def _fail(reason: str, **extra: Any) -> dict[str, Any]:
    return {
        "ok": False,
        "reason": reason,
        "qualification_basis": "controlled_drill",
        "origin": CONTROLLED_DRILL_ORIGIN,
        "detector": CONTROLLED_DRILL_DETECTOR,
        "bounded_verification": True,
        **extra,
    }


def _scope_ref(scope: ScopeRef | Mapping[str, Any]) -> ScopeRef:
    return scope if isinstance(scope, ScopeRef) else ScopeRef.from_dict(dict(scope))


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha256_text(value: str | bytes) -> str:
    data = value if isinstance(value, bytes) else value.encode("utf-8")
    return sha256(data).hexdigest()


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def _private_dir(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.stat()
    if path.is_symlink() or (os.name == "posix" and (info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077)):
        raise ValueError("controlled_verification_state_not_private")


def official_current_release_deployment_digest(
    runtime: Any,
    scope: ScopeRef | Mapping[str, Any],
    *,
    expected_commit: str,
) -> dict[str, Any]:
    """Digest the official current-release deployment receipt; never invent one.

    inspect_immutable_deployment only fills deployment_receipt_digest when a
    promotion request is bound to a transaction_id. A current-release-bound
    drill did not create that deploy, so it must reuse the official receipt
    already bound to the live commit.
    """

    from eimemory.governance.release.deployment_receipt import _deployment_receipt_response
    from eimemory.governance.release.evidence_contract import (
        current_release_identity,
        deployment_receipt_for_scope,
    )

    scope_ref = _scope_ref(scope)
    commit = str(expected_commit or "").strip().lower()
    release = current_release_identity(runtime, scope_ref)
    receipt_id = str(getattr(release, "receipt_id", "") or "")
    if release is None or str(getattr(release, "commit", "") or "").strip().lower() != commit or not receipt_id:
        return {"ok": False, "reason": "current_release_receipt_unverified", "digest": "", "receipt_id": receipt_id}
    record = deployment_receipt_for_scope(runtime, receipt_id, scope_ref)
    if record is None:
        return {"ok": False, "reason": "current_release_receipt_record_missing", "digest": "", "receipt_id": receipt_id}
    response = _deployment_receipt_response(record)
    if str(response.get("commit") or "").strip().lower() != commit:
        return {"ok": False, "reason": "current_release_receipt_commit_mismatch", "digest": "", "receipt_id": receipt_id}
    digest = digest_json(response)
    if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
        return {"ok": False, "reason": "current_release_receipt_digest_invalid", "digest": "", "receipt_id": receipt_id}
    return {
        "ok": True,
        "reason": "",
        "digest": digest,
        "receipt_id": receipt_id,
        "version": str(getattr(release, "version", "") or response.get("version") or ""),
    }


def is_current_release_bound_drill(value: Mapping[str, Any] | None) -> bool:
    """True when a ledger payload is an explicit current-release-bound drill."""

    from eimemory.contracts.code_incident_provenance import is_controlled_drill

    if not is_controlled_drill(value):
        return False
    layers = [value]
    payload = value.get("payload") if isinstance(value, Mapping) else None
    if isinstance(payload, Mapping):
        layers.append(payload)
        nested = payload.get("payload")
        if isinstance(nested, Mapping):
            layers.append(nested)
    return any(
        layer.get("bounded_verification") is True and layer.get("current_release_bound") is True
        for layer in layers
        if isinstance(layer, Mapping)
    )



def _resumable_verified_drill(
    existing: Mapping[str, Any],
    *,
    manager: CodeEvolutionTransactionManager,
    policy_path: Path,
) -> dict[str, Any] | None:
    """Return resume coordinates for a verified drill waiting on policy consume."""
    from eimemory.governance.evolution.code_automation_policy import load_code_automation_policy

    if int(existing.get("terminal") or 0):
        return None
    if str(existing.get("current_state") or "") != "FULL_SUITE_VERIFIED":
        return None
    if str(existing.get("origin") or "") != CONTROLLED_DRILL_ORIGIN:
        return None
    if str(existing.get("detector") or "") != CONTROLLED_DRILL_DETECTOR:
        return None
    if str(existing.get("terminal_receipt_digest") or "").strip():
        return None
    policy_digest = str(existing.get("policy_digest") or "")
    if len(policy_digest) != 64 or str(existing.get("authorization_digest") or "").strip():
        return None
    payload = existing.get("payload") if isinstance(existing.get("payload"), Mapping) else {}
    bound = existing.get("current_release_bound") is True or payload.get("current_release_bound") is True
    bounded = existing.get("bounded_verification") is True or payload.get("bounded_verification") is True
    if not bound or not bounded:
        return None
    if not policy_path.is_file():
        return None
    loaded = load_code_automation_policy(path=policy_path)
    if loaded.get("ok") is not True or str(loaded.get("policy_digest") or "") != policy_digest:
        return None
    receipts = manager.store.list_verification_receipts(str(existing.get("transaction_id") or ""))
    by_kind = {str(receipt.get("verification_kind") or ""): receipt for receipt in receipts}
    if set(by_kind) != {"focused", "regression", "full_suite"}:
        return None
    if any(
        receipt.get("result") != "pass" or int(receipt.get("exit_status", 1)) != 0
        for receipt in by_kind.values()
    ):
        return None
    return {
        "transaction_id": str(existing["transaction_id"]),
        "policy_digest": policy_digest,
    }


def _authorize_observe_and_sediment(
    runtime: Any,
    *,
    manager: CodeEvolutionTransactionManager,
    grant: Mapping[str, Any],
    official_receipt: Mapping[str, Any],
    deployment_digest: str,
    policy_path: Path,
    policy_digest: str,
    transaction_id: str,
    incident_id: str,
    incident_digest: str,
    implementation_digest: str,
    base_commit: str,
    resumed: bool = False,
) -> dict[str, Any]:
    from eimemory.governance.evolution.code_automation_policy import consume_code_automation_policy
    from eimemory.governance.evolution.code_automation_policy_owner import report_digest
    from eimemory.governance.evolution.code_evolution_effects import sample_code_evolution_observation

    try:
        consumed = consume_code_automation_policy(
            path=policy_path,
            transaction_id=transaction_id,
            expected_digest=policy_digest,
            store=runtime.store,
        )
        if consumed.get("ok") is not True:
            return _fail(
                str(consumed.get("reason") or "policy_consumption_failed"),
                transaction_id=transaction_id,
                detail=str(consumed.get("detail") or "")[:300],
                resumed=resumed,
            )
        authorization_digest = str(
            consumed.get("authorization_receipt_digest") or consumed.get("authorization_digest") or ""
        )
        if len(authorization_digest) != 64:
            return _fail("authorization_digest_invalid", transaction_id=transaction_id, consumed=consumed, resumed=resumed)
        transaction = manager.record_result(
            transaction_id,
            step="policy_authorization",
            result_state="POLICY_AUTHORIZED",
            output_data={"authorization_digest": authorization_digest},
            updates={"authorization_digest": authorization_digest, "policy_digest": policy_digest},
        )
        transaction = manager.record_result(
            transaction_id,
            step="current_release_bound_health",
            result_state="HEALTHY",
            output_data={"qualification_basis": "controlled_drill"},
            updates={
                "candidate_commit": base_commit,
                "deployed_commit": base_commit,
            },
        )
        started_at = utc_now()
        transaction = manager.record_result(
            transaction_id,
            step="observation_start",
            result_state="OBSERVING",
            updates={"observation_started_at": started_at},
        )
        observation = sample_code_evolution_observation(runtime, transaction=transaction)
        if observation.get("ok") is False or observation.get("health_ok") is not True:
            return _fail(
                str(observation.get("reason") or "observation_not_valid"),
                transaction_id=transaction_id,
                observation=observation,
                resumed=resumed,
            )
        observation_digest = digest_json(observation)
        receipt_payload = {
            "qualification_basis": "controlled_drill",
            "bounded_verification": True,
            "current_release_bound": True,
            "organic_incident": False,
            "candidate_pushed_and_deployed": False,
            "observation_valid": True,
            "deployment_receipt_digest": str(observation.get("deployment_receipt_digest") or deployment_digest),
            "origin": CONTROLLED_DRILL_ORIGIN,
            "detector": CONTROLLED_DRILL_DETECTOR,
        }
        # Qualification facts sit at receipt top-level like organic sedimentation
        # so L5 readers do not depend on a nested payload envelope. Keep the
        # nested copy for older resume/tests that still unwrap payload.payload.
        receipt_body = {
            "outcome": "succeeded_sedimented",
            "incident_digest": incident_digest,
            "provider_digest": implementation_digest,
            "policy_digest": policy_digest,
            "authorization_digest": authorization_digest,
            "base_commit": base_commit,
            "candidate_commit": base_commit,
            "deployed_commit": base_commit,
            "observation_digest": observation_digest,
            "evidence_digest": digest_json(
                {
                    "qualification_basis": "controlled_drill",
                    "transaction_id": transaction_id,
                    "observation_digest": observation_digest,
                    "policy_digest": policy_digest,
                }
            ),
            **receipt_payload,
            "payload": receipt_payload,
        }
        current = manager.store.get_transaction(transaction_id)
        terminal = manager.store.add_terminal_receipt(
            transaction_id,
            receipt_body,
            terminal_state="SUCCEEDED_SEDIMENTED",
            expected_state="OBSERVING",
            expected_state_version=int(current["state_version"]),
        )
    except Exception as exc:
        return _fail(
            f"controlled_verification_failed:{type(exc).__name__}",
            transaction_id=transaction_id,
            detail=str(exc)[:400],
            resumed=resumed,
        )
    return {
        "ok": True,
        "status": "succeeded_sedimented",
        "qualification_basis": "controlled_drill",
        "origin": CONTROLLED_DRILL_ORIGIN,
        "detector": CONTROLLED_DRILL_DETECTOR,
        "organic_incident": False,
        "bounded_verification": True,
        "current_release_bound": True,
        "resumed": resumed,
        "transaction_id": transaction_id,
        "incident_id": incident_id,
        "incident_digest": incident_digest,
        "terminal_receipt_digest": terminal.get("receipt_digest"),
        "observation_digest": observation_digest,
        "policy_digest": policy_digest,
        "authorization_digest": authorization_digest,
        "grant_digest": report_digest(grant),
        "base_commit": base_commit,
        "candidate_commit": base_commit,
        "deployed_commit": base_commit,
        "deployment_receipt_digest": receipt_payload["deployment_receipt_digest"],
        "deployment_receipt_id": official_receipt.get("receipt_id") or "",
        "test_plan_id": CONTROLLED_VERIFICATION_TEST_PLAN_ID,
        "outcome": "succeeded_sedimented",
    }


def run_controlled_verification_evolution(
    runtime: Any,
    *,
    scope: ScopeRef | Mapping[str, Any],
    profile_key: str = "l5.default",
    repo_root: str | Path | None = None,
    apply: bool = False,
) -> dict[str, Any]:
    """Plan or execute one bounded, auditable controlled-verification transaction."""

    from datetime import datetime, timezone

    from eimemory.config.trusted import trusted_repository_root
    from eimemory.governance.evolution.code_automation_policy import load_code_automation_policy
    from eimemory.governance.evolution.code_automation_policy_issue import issue_code_automation_policy
    from eimemory.governance.evolution.code_automation_policy_owner import (
        _grant,
        _selection,
        _verify_profile,
        standing_grant_path,
    )
    from eimemory.governance.evolution.code_evolution_effects import (
        _trusted_python,
        _trusted_root,
        sample_code_evolution_observation,
    )
    from eimemory.governance.evolution.code_evolution_repository import (
        protected_paths_digest,
        remote_url_digest,
    )
    from eimemory.governance.release.deployment_receipt import (
        default_deployment_current_link,
        default_deployment_health_url,
        inspect_immutable_deployment,
    )
    from eimemory.governance.release.evidence_contract import current_release_identity
    from eimemory.adapters.hermes import code_implementation as provider_mod
    from eimemory.adapters.hermes.code_implementation import resolve_code_implementation_provider
    from eimemory.governance.evolution.code_automation_policy import consume_code_automation_policy

    scope_ref = _scope_ref(scope)
    profile = str(profile_key or "").strip()
    if not profile:
        return _fail("profile_key_required")
    try:
        root = Path(repo_root or _trusted_root() or trusted_repository_root()).expanduser().resolve()
    except Exception as exc:
        return _fail(f"repository_root_unavailable:{type(exc).__name__}")
    now = datetime.now(timezone.utc)
    try:
        if not standing_grant_path(scope_ref).exists():
            return _fail("standing_grant_not_configured")
        grant = _grant(scope_ref, root, now)
        _verify_profile(runtime, scope_ref, grant)
        selected = _selection(runtime, scope_ref, root)
    except Exception as exc:
        reason = str(exc) if isinstance(exc, ValueError) and str(exc) else f"standing_grant_unverified:{type(exc).__name__}"
        return _fail(reason)
    if selected.get("status") == "current":
        return _fail("organic_incident_current", selection_status=selected.get("status"))
    if selected.get("status") != "idle":
        return _fail("incident_selection_not_idle", selection_status=selected.get("status"))
    if INCIDENT_CLASS not in set(grant.get("routes") or ()):
        return _fail("standing_grant_route_not_authorized")
    release = current_release_identity(runtime, scope_ref)
    if release is None or not getattr(release, "complete", False):
        return _fail("current_release_identity_unverified")
    try:
        base_commit = _git(root, "rev-parse", "HEAD")
        branch = _git(root, "symbolic-ref", "--short", "HEAD")
        if _git(root, "status", "--porcelain"):
            return _fail("repository_not_clean")
    except Exception as exc:
        return _fail(f"git_identity_unavailable:{type(exc).__name__}")
    if release.commit != base_commit:
        return _fail(
            "current_release_commit_mismatch",
            release_commit=release.commit,
            head_commit=base_commit,
        )
    try:
        deployment = inspect_immutable_deployment(
            runtime,
            scope=scope_ref,
            repo=root,
            current_link=default_deployment_current_link(),
            health_url=default_deployment_health_url(),
            expected_commit=base_commit,
        )
    except Exception as exc:
        detail = str(exc).strip().replace("\n", " ")[:200]
        reason = f"current_deployment_unverified:{type(exc).__name__}"
        if detail:
            reason = reason + ":" + detail
        return _fail(reason)
    if deployment.get("ok") is not True:
        return _fail("current_deployment_not_healthy", deployment=deployment)
    official_receipt = official_current_release_deployment_digest(
        runtime, scope_ref, expected_commit=base_commit
    )
    deployment_digest = str(official_receipt.get("digest") or "")
    if official_receipt.get("ok") is not True or len(deployment_digest) != 64:
        return _fail(
            str(official_receipt.get("reason") or "current_deployment_receipt_digest_invalid"),
            receipt_id=official_receipt.get("receipt_id") or "",
        )
    try:
        provider = resolve_code_implementation_provider(
            runtime,
            runtime_scope=asdict(scope_ref),
            capability_scope="global",
            checked_at=now.isoformat(),
            probe=True,
        )
    except Exception as exc:
        return _fail(f"provider_resolve_failed:{type(exc).__name__}")
    if (
        provider.get("ok") is not True
        or provider.get("provider_ready") is not True
        or provider.get("advertisement_fresh") is not True
        or provider.get("health", {}).get("ok") is not True
    ):
        return _fail("native_provider_unavailable", provider_ok=provider.get("ok"))
    implementation_digest = str(provider.get("implementation_digest") or "")
    advertisement_id = str(provider.get("advertisement_id") or "")
    advertisement_digest = str(provider.get("advertisement_digest") or "")
    catalog_case_id = str(provider.get("catalog_case_id") or "")
    catalog_snapshot_digest = str(provider.get("catalog_snapshot_digest") or "")
    if catalog_case_id != "hongtu_code_implementation_v2":
        return _fail("terminal_catalog_case_mismatch", catalog_case_id=catalog_case_id)
    for label, value, size in (
        ("implementation_digest", implementation_digest, 64),
        ("advertisement_digest", advertisement_digest, 64),
        ("catalog_snapshot_digest", catalog_snapshot_digest, 64),
        ("base_commit", base_commit, 40),
    ):
        text = str(value or "").strip().lower()
        if len(text) != size or any(char not in "0123456789abcdef" for char in text):
            return _fail(f"{label}_invalid")

    incident_material = {
        "schema": DRILL_INCIDENT_SCHEMA,
        "origin": CONTROLLED_DRILL_ORIGIN,
        "detector": CONTROLLED_DRILL_DETECTOR,
        "qualification_basis": "controlled_drill",
        "incident_class": INCIDENT_CLASS,
        "base_commit": base_commit,
        "profile_key": profile,
        "scope": asdict(scope_ref),
        "bounded_verification": True,
        "current_release_bound": True,
    }
    incident_digest = _sha256_text(_canonical(incident_material))
    incident_id = f"controlled-verification:{base_commit}"
    plan = {
        "ok": True,
        "apply": bool(apply),
        "qualification_basis": "controlled_drill",
        "origin": CONTROLLED_DRILL_ORIGIN,
        "detector": CONTROLLED_DRILL_DETECTOR,
        "incident_class": INCIDENT_CLASS,
        "incident_id": incident_id,
        "incident_digest": incident_digest,
        "base_commit": base_commit,
        "candidate_commit": base_commit,
        "deployed_commit": base_commit,
        "profile_key": profile,
        "test_plan_id": CONTROLLED_VERIFICATION_TEST_PLAN_ID,
        "bounded_verification": True,
        "current_release_bound": True,
        "organic_incident": False,
        "deployment_receipt_id": official_receipt.get("receipt_id") or "",
        "deployment_receipt_digest": deployment_digest,
    }
    from eimemory.governance.evolution.code_automation_policy_owner import report_digest

    plan["grant_digest"] = report_digest(grant)
    if apply is not True:
        plan["status"] = "planned"
        plan["reason"] = "apply_required"
        return plan

    manager = CodeEvolutionTransactionManager(runtime, owner_id=OWNER_ID)
    policy_path = Path(runtime.store.root) / POLICY_RELATIVE
    existing = manager.store.find_incident_transaction(
        scope=scope_ref,
        repository_root=str(root),
        incident_id=incident_id,
        incident_digest=incident_digest,
        base_commit=base_commit,
    )
    if existing is not None:
        resume = _resumable_verified_drill(existing, manager=manager, policy_path=policy_path)
        if resume is not None:
            return _authorize_observe_and_sediment(
                runtime,
                manager=manager,
                grant=grant,
                official_receipt=official_receipt,
                deployment_digest=deployment_digest,
                policy_path=policy_path,
                policy_digest=resume["policy_digest"],
                transaction_id=resume["transaction_id"],
                incident_id=incident_id,
                incident_digest=incident_digest,
                implementation_digest=implementation_digest,
                base_commit=base_commit,
                resumed=True,
            )

    # Identity-only patch of a path inside the official allow radius. The L5
    # product-completion module is deny-self and cannot be registered as an
    # allowed_files pin even for a no-op current-release verification.
    identity_path = "eimemory/governance/l5/l5_reader.py"
    identity_file = root / identity_path
    if not identity_file.is_file():
        return _fail("identity_patch_source_missing")
    identity_bytes = identity_file.read_bytes()
    file_updates = [
        {
            "path": identity_path,
            "prior_sha256": sha256(identity_bytes).hexdigest(),
            "content": identity_bytes.decode("utf-8"),
        }
    ]
    policy_dir = Path(runtime.store.root) / POLICY_RELATIVE.parent
    try:
        _private_dir(policy_dir)
    except ValueError as exc:
        return _fail(str(exc))
    policy_path = Path(runtime.store.root) / POLICY_RELATIVE
    issued = issue_code_automation_policy(
        repo_root=root,
        incident_class=INCIDENT_CLASS,
        detector_id=CONTROLLED_DRILL_DETECTOR,
        test_plan_id=CONTROLLED_VERIFICATION_TEST_PLAN_ID,
        allowed_files=(identity_path,),
        effects_mode="all-disabled",
        profile_key=profile,
        max_transactions=1,
        install_path=policy_path,
        incident_digest=incident_digest,
    )
    if issued.get("ok") is not True:
        return _fail(str(issued.get("reason") or "policy_issue_failed"), policy=issued)
    loaded = load_code_automation_policy(path=policy_path)
    if loaded.get("ok") is not True:
        return _fail(str(loaded.get("reason") or "issued_policy_unreadable"))
    policy = loaded
    policy_digest = str(policy.get("policy_digest") or "")
    if len(policy_digest) != 64:
        return _fail("issued_policy_digest_invalid")
    repository = policy.get("repository") if isinstance(policy.get("repository"), Mapping) else {}
    base_tree_digest = str(repository.get("base_tree_digest") or "")
    if len(base_tree_digest) != 64:
        # Fall back to the same official helper the issuer uses.
        base_tree_digest = protected_paths_digest(root, (identity_path,))
    if len(base_tree_digest) != 64:
        return _fail("base_tree_digest_invalid")
    patch_material = {
        "kind": "identity",
        "qualification_basis": "controlled_drill",
        "bounded_verification": True,
        "file_updates": [
            {"path": item["path"], "prior_sha256": item["prior_sha256"]}
            for item in file_updates
        ],
        "base_commit": base_commit,
        "base_tree_digest": base_tree_digest,
    }
    patch_digest = _sha256_text(_canonical(patch_material))
    candidate_tree_digest = base_tree_digest
    proposal_material = {
        "schema_version": "code_implementation_proposal.v2",
        "qualification_basis": "controlled_drill",
        "bounded_verification": True,
        "current_release_bound": True,
        "incident_digest": incident_digest,
        "patch_digest": patch_digest,
        "file_updates": patch_material["file_updates"],
        "base_commit": base_commit,
    }
    proposal_digest = _sha256_text(_canonical(proposal_material))
    transaction_id = _sha256_text(
        _canonical(
            {
                "kind": "controlled-verification",
                "incident_digest": incident_digest,
                "base_commit": base_commit,
                "policy_digest": policy_digest,
                "scope": asdict(scope_ref),
            }
        )
    )
    provenance = controlled_drill_provenance()
    facts = provenance["facts"]
    payload = {
        "schema_version": "code_evolution_transaction.v2",
        "transaction_id": transaction_id,
        "idempotency_key": f"controlled-verification:{transaction_id}",
        "profile_key": profile,
        "origin": facts["origin"],
        "detector": facts["detector"],
        "known_before_detection": facts["known_before_detection"],
        "prior_user_reported": facts["prior_user_reported"],
        "manual_bootstrap": facts["manual_bootstrap"],
        "qualification_basis": "controlled_drill",
        "bounded_verification": True,
        "current_release_bound": True,
        "organic_incident": False,
        "scope": asdict(scope_ref),
        "incident": {
            "incident_id": incident_id,
            "incident_digest": incident_digest,
            "incident_class": INCIDENT_CLASS,
            "title": "Controlled verification evolution (auditable drill)",
            "summary": (
                "An explicitly tagged controlled drill of the official bounded "
                "self-evolution path against the already-deployed current release. "
                "This is not an organic system-detected incident."
            ),
        },
        "repository": {
            "repository_root": str(repository.get("root") or root),
            "repository_remote": str(repository.get("remote") or "origin"),
            "repository_ref": branch,
            "remote_url_digest": str(repository.get("remote_url_digest") or ""),
            "base_commit": base_commit,
            "base_tree_digest": base_tree_digest,
        },
        "provider": {
            "capability_id": provider_mod.CAPABILITY_ID,
            "revision_id": provider_mod.REVISION_ID,
            "binding_id": provider_mod.BINDING_ID,
            "provider_kind": provider_mod.PROVIDER_KIND,
            "provider_instance_id": provider_mod.PROVIDER_INSTANCE_ID,
            "implementation_digest": implementation_digest,
            "operation": provider_mod.OPERATION,
            "advertisement_id": advertisement_id,
            "advertisement_digest": advertisement_digest,
            "catalog_case_id": catalog_case_id,
            "catalog_snapshot_digest": catalog_snapshot_digest,
        },
        "proposal_digest": proposal_digest,
        "patch_digest": patch_digest,
        "candidate_tree_digest": candidate_tree_digest,
        "policy_digest": policy_digest,
        "candidate_commit": base_commit,
        "prior_commit": base_commit,
        "deployed_commit": base_commit,
        "file_updates": file_updates,
        "test_plan": {"id": CONTROLLED_VERIFICATION_TEST_PLAN_ID},
    }
    # Keep a nested proposal copy so policy consumption can see file_updates.
    payload["payload"] = {
        "profile_key": profile,
        "origin": facts["origin"],
        "detector": facts["detector"],
        "known_before_detection": facts["known_before_detection"],
        "prior_user_reported": facts["prior_user_reported"],
        "manual_bootstrap": facts["manual_bootstrap"],
        "file_updates": file_updates,
        "provider": payload["provider"],
        "repository": payload["repository"],
        "test_plan": payload["test_plan"],
        "qualification_basis": "controlled_drill",
        "bounded_verification": True,
        "current_release_bound": True,
    }
    manager = CodeEvolutionTransactionManager(runtime, owner_id=OWNER_ID)
    try:
        transaction = manager.create_detected(payload)
    except Exception as exc:
        return _fail(f"transaction_create_failed:{type(exc).__name__}", detail=str(exc)[:300])
    transaction_id = str(transaction["transaction_id"])
    try:
        python = _trusted_python()
        for state, step in (
            ("DIAGNOSED", "diagnosis"),
            ("PROVIDER_RESOLVED", "provider_resolution"),
            ("PATCH_PROPOSED", "patch_proposal"),
            ("PATCH_VALIDATED", "patch_validation"),
            ("CANDIDATE_MATERIALIZED", "candidate_materialization"),
        ):
            transaction = manager.record_result(
                transaction_id,
                step=step,
                result_state=state,
                output_data={"qualification_basis": "controlled_drill"},
                updates={
                    "proposal_digest": proposal_digest,
                    "patch_digest": patch_digest,
                    "candidate_tree_digest": candidate_tree_digest,
                    "candidate_commit": base_commit,
                    "deployed_commit": base_commit,
                    # policy_digest is bound atomically with authorization
                    # during consume_code_automation_policy. Pinning it earlier
                    # leaves authorization_digest empty and consume fails closed.
                },
            )
        for phase, state in (
            ("focused", "FOCUSED_VERIFIED"),
            ("regression", "REGRESSION_VERIFIED"),
            ("full_suite", "FULL_SUITE_VERIFIED"),
        ):
            argv = build_test_plan_argv(
                CONTROLLED_VERIFICATION_TEST_PLAN_ID, phase, candidate_python=python
            )
            started = utc_now()
            completed = subprocess.run(
                argv,
                cwd=str(root),
                capture_output=True,
                text=True,
                env={k: v for k, v in os.environ.items() if k not in {"PYTEST_CURRENT_TEST", "PYTEST_ADDOPTS"}},
            )
            finished = utc_now()
            log = ((completed.stdout or "") + "\n" + (completed.stderr or "")).encode("utf-8", "replace")
            artifact = manager.store.store_artifact(
                transaction_id,
                artifact_kind=f"verification_log_{phase}",
                artifact_schema="code_evolution_verification_log.v1",
                data=log[: 1024 * 1024],
            )
            receipt = manager.store.add_verification_receipt(
                transaction_id,
                {
                    "verification_kind": phase,
                    "base_commit": base_commit,
                    "patch_digest": patch_digest,
                    "candidate_tree_digest": candidate_tree_digest,
                    "test_plan_id": CONTROLLED_VERIFICATION_TEST_PLAN_ID,
                    "test_plan_digest": protected_test_plan_digest(CONTROLLED_VERIFICATION_TEST_PLAN_ID),
                    "command_digest": digest_json(list(argv)),
                    "environment_digest": digest_json({"python": str(python), "cwd": str(root)}),
                    "verifier_id": "eimemory.protected-test-plan",
                    "verifier_revision": "v1",
                    "started_at": started,
                    "finished_at": finished,
                    "exit_status": int(completed.returncode),
                    "test_count": 0,
                    "passed_count": 0,
                    "failed_count": 0 if completed.returncode == 0 else 1,
                    "skipped_count": 0,
                    "result": "pass" if completed.returncode == 0 else "fail",
                    "log_artifact_digest": str(artifact.get("sha256") or ""),
                },
            )
            if completed.returncode != 0:
                return _fail(
                    f"{phase}_verification_failed",
                    transaction_id=transaction_id,
                    exit_status=int(completed.returncode),
                    verification_receipt_digest=receipt.get("receipt_digest"),
                    log_tail=(completed.stdout or completed.stderr or "")[-2000:],
                )
            transaction = manager.record_result(
                transaction_id,
                step=f"verification:{phase}",
                result_state=state,
                output_data={"receipt_digest": receipt.get("receipt_digest")},
            )
    except Exception as exc:
        return _fail(
            f"controlled_verification_failed:{type(exc).__name__}",
            transaction_id=transaction_id,
            detail=str(exc)[:400],
        )
    return _authorize_observe_and_sediment(
        runtime,
        manager=manager,
        grant=grant,
        official_receipt=official_receipt,
        deployment_digest=deployment_digest,
        policy_path=policy_path,
        policy_digest=policy_digest,
        transaction_id=transaction_id,
        incident_id=incident_id,
        incident_digest=incident_digest,
        implementation_digest=implementation_digest,
        base_commit=base_commit,
        resumed=False,
    )


def complete_observing_controlled_drill(
    runtime: Any,
    *,
    transaction_id: str = "",
    transaction: Mapping[str, Any] | None = None,
    owner_id: str = "",
) -> dict[str, Any]:
    """Finish a current-release-bound drill left in OBSERVING after a failed sample.

    Controlled drills do not push a candidate (`candidate_pushed_and_deployed` stays
    false) and sediment from a single healthy observation sample. Learn-watch's
    organic observation recorder rejects that shape; resume must reuse this path
    instead of inventing a push/deploy receipt.
    """

    from eimemory.governance.evolution.code_evolution_effects import sample_code_evolution_observation

    manager = CodeEvolutionTransactionManager(
        runtime,
        owner_id=owner_id or f"{OWNER_ID}:observe-complete",
    )
    current = dict(transaction or {})
    if not current:
        if not transaction_id:
            return _fail("transaction_id_required")
        loaded = manager.store.get_transaction(transaction_id)
        if loaded is None:
            return _fail("transaction_not_found", transaction_id=transaction_id)
        current = loaded
    transaction_id = str(current.get("transaction_id") or transaction_id or "")
    if not transaction_id:
        return _fail("transaction_id_required")
    if int(current.get("terminal") or 0):
        return {
            "ok": True,
            "status": "already_terminal",
            "transaction_id": transaction_id,
            "state": str(current.get("current_state") or ""),
            "terminal": True,
        }
    if str(current.get("current_state") or "") != "OBSERVING":
        return _fail(
            "controlled_drill_not_observing",
            transaction_id=transaction_id,
            state=str(current.get("current_state") or ""),
        )
    if not is_current_release_bound_drill(current):
        return _fail("not_current_release_bound_controlled_drill", transaction_id=transaction_id)
    if str(current.get("origin") or "") != CONTROLLED_DRILL_ORIGIN:
        return _fail("origin_not_controlled_drill", transaction_id=transaction_id)
    if str(current.get("detector") or "") != CONTROLLED_DRILL_DETECTOR:
        return _fail("detector_not_controlled_drill", transaction_id=transaction_id)

    base_commit = str(current.get("base_commit") or current.get("deployed_commit") or "").strip().lower()
    scope_payload = current.get("payload") if isinstance(current.get("payload"), Mapping) else {}
    scope = scope_payload.get("scope") if isinstance(scope_payload.get("scope"), Mapping) else {}
    # Fall back to top-level scope fields when payload nesting differs.
    if not scope:
        scope = {
            key: current.get(key)
            for key in ("tenant_id", "agent_id", "workspace_id", "user_id")
            if current.get(key)
        }
    scope_ref = _scope_ref(scope)
    official_receipt = official_current_release_deployment_digest(
        runtime, scope_ref, expected_commit=base_commit
    )
    if official_receipt.get("ok") is not True:
        return _fail(
            str(official_receipt.get("reason") or "current_release_receipt_unverified"),
            transaction_id=transaction_id,
        )
    deployment_digest = str(official_receipt.get("digest") or "")
    observation = sample_code_evolution_observation(runtime, transaction=current)
    if observation.get("ok") is False or observation.get("health_ok") is not True:
        return _fail(
            str(observation.get("reason") or "observation_not_valid"),
            transaction_id=transaction_id,
            observation=observation,
        )
    observation_digest = digest_json(observation)
    authorization_digest = str(current.get("authorization_digest") or "")
    policy_digest = str(current.get("policy_digest") or "")
    incident_digest = str(current.get("incident_digest") or "")
    implementation_digest = str(current.get("implementation_digest") or "")
    incident_id = str(current.get("incident_id") or "")
    receipt_payload = {
        "qualification_basis": "controlled_drill",
        "bounded_verification": True,
        "current_release_bound": True,
        "organic_incident": False,
        "candidate_pushed_and_deployed": False,
        "observation_valid": True,
        "deployment_receipt_digest": str(observation.get("deployment_receipt_digest") or deployment_digest),
        "origin": CONTROLLED_DRILL_ORIGIN,
        "detector": CONTROLLED_DRILL_DETECTOR,
    }
    # Qualification facts sit at receipt top-level like organic sedimentation
    # so L5 readers do not depend on a nested payload envelope. Keep the
    # nested copy for older resume/tests that still unwrap payload.payload.
    receipt_body = {
        "outcome": "succeeded_sedimented",
        "incident_digest": incident_digest,
        "provider_digest": implementation_digest,
        "policy_digest": policy_digest,
        "authorization_digest": authorization_digest,
        "base_commit": base_commit,
        "candidate_commit": base_commit,
        "deployed_commit": base_commit,
        "observation_digest": observation_digest,
        "evidence_digest": digest_json(
            {
                "qualification_basis": "controlled_drill",
                "transaction_id": transaction_id,
                "observation_digest": observation_digest,
                "policy_digest": policy_digest,
            }
        ),
        **receipt_payload,
        "payload": receipt_payload,
        "created_at": utc_now(),
    }
    try:
        fresh = manager.store.get_transaction(transaction_id) or current
        terminal = manager.store.add_terminal_receipt(
            transaction_id,
            receipt_body,
            terminal_state="SUCCEEDED_SEDIMENTED",
            expected_state="OBSERVING",
            expected_state_version=int(fresh["state_version"]),
        )
    except Exception as exc:
        return _fail(
            f"controlled_drill_sediment_failed:{type(exc).__name__}",
            transaction_id=transaction_id,
            detail=str(exc)[:400],
        )
    return {
        "ok": True,
        "status": "succeeded_sedimented",
        "qualification_basis": "controlled_drill",
        "origin": CONTROLLED_DRILL_ORIGIN,
        "detector": CONTROLLED_DRILL_DETECTOR,
        "organic_incident": False,
        "bounded_verification": True,
        "current_release_bound": True,
        "resumed": True,
        "repair_complete": True,
        "terminal": True,
        "transaction_id": transaction_id,
        "incident_id": incident_id,
        "incident_digest": incident_digest,
        "terminal_receipt_digest": terminal.get("receipt_digest"),
        "observation_digest": observation_digest,
        "policy_digest": policy_digest,
        "authorization_digest": authorization_digest,
        "base_commit": base_commit,
        "candidate_commit": base_commit,
        "deployed_commit": base_commit,
        "deployment_receipt_digest": receipt_payload["deployment_receipt_digest"],
        "deployment_receipt_id": official_receipt.get("receipt_id") or "",
        "outcome": "succeeded_sedimented",
    }




__all__ = [
    "INCIDENT_CLASS",
    "OWNER_ID",
    "is_current_release_bound_drill",
    "complete_observing_controlled_drill",
    "official_current_release_deployment_digest",
    "run_controlled_verification_evolution",
]
