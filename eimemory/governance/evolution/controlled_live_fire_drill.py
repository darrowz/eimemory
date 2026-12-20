"""Controlled live-fire drill of the production code-evolution effect path.

The existing controlled verification drill is identity-only: it verifies the
already deployed release and never commits, pushes, deploys or rolls back
(``candidate_pushed_and_deployed`` stays false). This drill exercises the REAL
production machinery end to end:

1. ``propose``: ask the exact live Hermes code-implementation provider for a
   proposal against an explicitly tagged controlled live-fire incident. The
   proposal is accepted only when it is a comment-only canary change (every
   changed line is a comment or blank), so the candidate is behavior-neutral.
2. ``apply``: install a one-transaction machine policy with full effects at the
   machine policy path, submit the provider proposal as a controlled-drill
   transaction, and let ``execute_code_evolution_effects`` materialize, run the
   protected focused/regression/full-suite plans, consume the policy, commit,
   push under the isolated git environment and hand the deploy to the managed
   Runtime Manager job.
3. ``observe``: take one genuine post-deploy observation sample through the
   production observation sampler.
4. ``rollback``: record a durable controlled rollback intent and execute the
   production rollback (managed redeploy of the prior release).

The drill never rewrites git history. Restoring ``master`` afterwards is an
ordinary revert commit deployed through the official deploy worker.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import time
from typing import Any

from eimemory.models.records import ScopeRef

INCIDENT_CLASS = "l5.control_plane_wiring"
TEST_PLAN_ID = "l5.control-plane-wiring.v1"
DEFAULT_TARGET = "eimemory/governance/l5/l5_shadow.py"
OWNER_ID = "controlled-live-fire-drill"
STATE_RELATIVE = Path("state") / "controlled-live-fire"


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _digest(value: Any) -> str:
    return sha256(_canonical(value).encode()).hexdigest()


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def _fail(reason: str, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "reason": reason, **extra}


def _state_dir(runtime: Any) -> Path:
    path = Path(runtime.store.root) / STATE_RELATIVE
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def _root(repo_root: str | Path | None) -> Path:
    from eimemory.governance.evolution.code_evolution_effects import _trusted_root
    return Path(repo_root or _trusted_root()).expanduser().resolve()


def comment_only_diff(before: str, after: str) -> tuple[bool, list[str]]:
    import difflib
    changed = []
    for line in difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm="", n=0):
        if line.startswith(("---", "+++")) or line.startswith("@@"):
            continue
        if line[:1] in {"+", "-"}:
            changed.append(line)
    ok = bool(changed) and all(
        (body := line[1:].strip()) == "" or body.startswith("#") for line in changed
    )
    return ok, changed


def propose_live_fire(
    runtime: Any,
    *,
    scope: ScopeRef | Mapping[str, Any],
    repo_root: str | Path | None = None,
    target: str = DEFAULT_TARGET,
    profile_key: str = "l5.default",
) -> dict[str, Any]:
    from eimemory.contracts.code_incident_provenance import controlled_drill_provenance
    from eimemory.governance.evolution.code_evolution_bridge import propose_code_patch_v2
    from eimemory.governance.evolution.code_evolution_repository import protected_paths_digest
    from eimemory.governance.evolution.code_evolution_test_plans import protected_test_plan_digest

    scope_ref = scope if isinstance(scope, ScopeRef) else ScopeRef.from_dict(dict(scope))
    root = _root(repo_root)
    if _git(root, "status", "--porcelain"):
        return _fail("repository_not_clean")
    base = _git(root, "rev-parse", "HEAD")
    material = {
        "schema": "eimemory.controlled_live_fire_drill.v1",
        "origin": "controlled_drill",
        "base_commit": base,
        "scope": asdict(scope_ref),
        "target": target,
    }
    incident_digest = _digest(material)
    incident = {
        "incident_id": f"controlled-live-fire:{base[:12]}:{incident_digest[:12]}",
        "incident_digest": incident_digest,
        "incident_class": INCIDENT_CLASS,
        "title": "Controlled live-fire drill: record a reversible canary marker",
        "summary": (
            "Explicitly tagged controlled live-fire drill of the production code-evolution effect path "
            "(commit, push, managed deploy, observation, rollback). Append exactly one new comment line "
            f'"# controlled-live-fire-drill: {base[:12]}" at the end of {target}. Do not change any other '
            "line, do not change behavior, imports, or public functions. This is not an organic incident."
        ),
        "diagnostic_codes": ["controlled_live_fire_canary"],
        "acceptance_requirements": ["comment_only_change", "protected_test_plan_passes"],
    }
    facts = controlled_drill_provenance()["facts"]
    transaction_id = _digest({"kind": "controlled-live-fire", "incident_digest": incident_digest})
    proposal = propose_code_patch_v2(
        runtime,
        transaction_id=transaction_id,
        request_id=_digest({"request": transaction_id})[:32],
        nonce=_digest({"nonce": transaction_id})[:32],
        incident=incident,
        scope=asdict(scope_ref),
        profile_key=profile_key,
        repo_root=root,
        base_commit=base,
        base_tree_digest=protected_paths_digest(root, (target,)),
        allowed_files=(target,),
        test_plan_id=TEST_PLAN_ID,
        test_plan_digest=protected_test_plan_digest(TEST_PLAN_ID),
        bounds={"maximum_files": 1, "maximum_bytes_per_file": 48 * 1024,
                "maximum_total_bytes": 96 * 1024, "maximum_changed_lines": 400},
        origin=facts["origin"],
        detector=facts["detector"],
        known_before_detection=facts["known_before_detection"],
        prior_user_reported=facts["prior_user_reported"],
        manual_bootstrap=facts["manual_bootstrap"],
    )
    if not isinstance(proposal, Mapping) or proposal.get("ok") is not True:
        return _fail(str((proposal or {}).get("reason") or "proposal_unavailable"), proposal=proposal)
    updates = list(proposal.get("file_updates") or [])
    if len(updates) != 1 or updates[0].get("path") != target:
        return _fail("proposal_not_single_target_file", file_updates=[u.get("path") for u in updates])
    ok, changed = comment_only_diff((root / target).read_text(encoding="utf-8"), updates[0]["content"])
    record = {"proposal": dict(proposal), "incident": incident, "base_commit": base,
              "target": target, "transaction_id": transaction_id, "comment_only": ok,
              "changed_lines": changed, "scope": asdict(scope_ref)}
    path = _state_dir(runtime) / f"proposal-{transaction_id}.json"
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(path, 0o600)
    return {"ok": ok, "status": "proposal_ready" if ok else "proposal_not_comment_only",
            "transaction_id": transaction_id, "base_commit": base, "target": target,
            "proposal_digest": proposal.get("proposal_digest"), "changed_lines": changed,
            "record": str(path)}


def _machine_policy_path() -> Path:
    from eimemory.governance.evolution.code_automation_policy import (
        CODE_AUTOMATION_POLICY_DEFAULT_PATH, CODE_AUTOMATION_POLICY_PATH_ENV,
    )
    return Path(os.environ.get(CODE_AUTOMATION_POLICY_PATH_ENV) or CODE_AUTOMATION_POLICY_DEFAULT_PATH)


def apply_live_fire(
    runtime: Any,
    *,
    transaction_id: str,
    repo_root: str | Path | None = None,
) -> dict[str, Any]:
    from eimemory.contracts.code_incident_provenance import CONTROLLED_DRILL_DETECTOR
    from eimemory.governance.evolution.code_automation_policy import load_code_automation_policy
    from eimemory.governance.evolution.code_automation_policy_issue import issue_code_automation_policy
    from eimemory.governance.evolution.code_evolution_repository import protected_paths_digest
    from eimemory.governance.evolution.code_evolution_transaction import CodeEvolutionTransactionManager

    record_path = _state_dir(runtime) / f"proposal-{transaction_id}.json"
    if not record_path.is_file():
        return _fail("proposal_record_missing")
    record = json.loads(record_path.read_text(encoding="utf-8"))
    if record.get("comment_only") is not True:
        return _fail("proposal_not_comment_only")
    root = _root(repo_root)
    if _git(root, "status", "--porcelain"):
        return _fail("repository_not_clean")
    if _git(root, "rev-parse", "HEAD") != record["base_commit"]:
        return _fail("repository_head_changed")
    target = record["target"]
    policy_path = _machine_policy_path()
    if policy_path.exists():
        return _fail("machine_policy_already_present", policy_path=str(policy_path))
    issued = issue_code_automation_policy(
        repo_root=root,
        incident_class=INCIDENT_CLASS,
        detector_id=CONTROLLED_DRILL_DETECTOR,
        test_plan_id=TEST_PLAN_ID,
        allowed_files=(target,),
        effects_mode="full",
        max_transactions=1,
        incident_digest=record["incident"]["incident_digest"],
        policy_id=f"controlled-live-fire-{record['base_commit'][:12]}",
    )
    if issued.get("ok") is not True:
        return _fail(str(issued.get("reason") or "policy_issue_failed"), policy=issued)
    policy = dict(issued["policy"])
    # Pin the policy to the exact canary file so its base tree digest equals the
    # provider proposal's base tree digest over the same single file.
    policy["patch"] = {**policy["patch"], "allowed_files": [target], "max_files": 1}
    policy["repository"] = {**policy["repository"], "base_tree_digest": protected_paths_digest(root, (target,))}
    from eimemory.governance.evolution.code_automation_policy_issue import _install_policy_atomically
    error = _install_policy_atomically(policy_path, policy)
    if error:
        return _fail(f"policy_install_failed:{error}")
    loaded = load_code_automation_policy(path=policy_path)
    if loaded.get("ok") is not True:
        return _fail(str(loaded.get("reason") or "installed_policy_unreadable"), loaded=loaded)
    manager = CodeEvolutionTransactionManager(runtime, owner_id=OWNER_ID)
    result = manager.submit_proposal(record["proposal"], scope=record["scope"], effects_enabled=True, apply=True)
    return {"ok": bool(result.get("ok")), "policy_path": str(policy_path),
            "policy_digest": loaded.get("policy_digest"), "effects": policy.get("effects"),
            "result": result}


def resume_live_fire(runtime: Any, *, scope: ScopeRef | Mapping[str, Any]) -> dict[str, Any]:
    from eimemory.governance.promotion.promotion_watch import resume_code_evolution_transactions
    return resume_code_evolution_transactions(runtime, scope=scope, owner_id=OWNER_ID)


def observe_live_fire(runtime: Any, *, transaction_id: str) -> dict[str, Any]:
    from eimemory.governance.evolution.code_evolution_effects import sample_code_evolution_observation
    from eimemory.governance.evolution.code_evolution_transaction import CodeEvolutionTransactionManager
    from eimemory.governance.promotion.promotion_watch import _record_code_evolution_observation_sample

    manager = CodeEvolutionTransactionManager(runtime, owner_id=OWNER_ID)
    tx = manager.store.get_transaction(transaction_id)
    if tx is None:
        return _fail("transaction_not_found")
    if tx.get("current_state") != "OBSERVING":
        return _fail("transaction_not_observing", state=tx.get("current_state"))
    sample = sample_code_evolution_observation(runtime, transaction=tx)
    if sample.get("ok") is False:
        return _fail(str(sample.get("reason") or "observation_sample_unavailable"), sample=sample)
    recorded = _record_code_evolution_observation_sample(
        runtime, transaction_id=transaction_id, sample=sample, owner_id=OWNER_ID)
    return {"ok": True, "sample": sample, "recorded": recorded}


def rollback_live_fire(runtime: Any, *, transaction_id: str) -> dict[str, Any]:
    from eimemory.governance.evolution.code_evolution_effects import execute_code_evolution_rollback
    from eimemory.governance.evolution.code_evolution_transaction import CodeEvolutionTransactionManager

    manager = CodeEvolutionTransactionManager(runtime, owner_id=OWNER_ID)
    tx = manager.store.get_transaction(transaction_id)
    if tx is None:
        return _fail("transaction_not_found")
    state = str(tx.get("current_state") or "")
    if state not in {"OBSERVING", "HEALTHY", "DEPLOYED_VERIFIED", "ROLLBACK_INTENT"}:
        return _fail("transaction_not_rollback_eligible", state=state)
    payload = tx.get("payload") if isinstance(tx.get("payload"), Mapping) else {}
    if payload.get("candidate_pushed_and_deployed") is not True:
        return _fail("candidate_not_pushed_and_deployed", state=state)
    if state != "ROLLBACK_INTENT":
        manager.acquire_lease(transaction_id)
        try:
            manager.begin_intent(
                transaction_id, step="controlled_live_fire_rollback", intent_state="ROLLBACK_INTENT",
                input_data={"reason": "controlled_live_fire_drill_rollback_exercise",
                            "candidate_commit": tx.get("candidate_commit"),
                            "prior_commit": tx.get("prior_commit") or tx.get("base_commit")},
            )
        finally:
            manager.release_lease(transaction_id)
    return execute_code_evolution_rollback(runtime, transaction_id=transaction_id, owner_id=OWNER_ID)


def status_live_fire(runtime: Any, *, transaction_id: str) -> dict[str, Any]:
    from eimemory.governance.evolution.code_evolution_transaction import CodeEvolutionTransactionManager
    manager = CodeEvolutionTransactionManager(runtime, owner_id=OWNER_ID)
    tx = manager.store.get_transaction(transaction_id)
    if tx is None:
        return _fail("transaction_not_found")
    receipt = manager.store.get_terminal_receipt(transaction_id) or {}
    events = manager.store.list_step_events(transaction_id, limit=2_000)
    payload = tx.get("payload") if isinstance(tx.get("payload"), Mapping) else {}
    return {
        "ok": True,
        "transaction_id": transaction_id,
        "state": tx.get("current_state"),
        "terminal": bool(tx.get("terminal")),
        "base_commit": tx.get("base_commit"),
        "candidate_commit": tx.get("candidate_commit"),
        "prior_commit": tx.get("prior_commit"),
        "deployed_commit": tx.get("deployed_commit"),
        "candidate_pushed_and_deployed": payload.get("candidate_pushed_and_deployed"),
        "managed_deployment_jobs": payload.get("managed_deployment_jobs"),
        "deployment_receipt_digest": payload.get("deployment_receipt_digest"),
        "terminal_receipt": receipt,
        "events": [{k: e.get(k) for k in ("sequence", "step", "phase", "from_state", "to_state", "created_at")}
                   for e in events],
    }
