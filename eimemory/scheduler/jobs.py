from __future__ import annotations

import json
import re
import os
import stat
import time
import tracemalloc
from hashlib import sha256
from collections import Counter
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from eimemory.api.runtime import Runtime
from eimemory.scheduler.result_contract import (
    NIGHTLY_NESTED_OK_ALLOWLIST,
    _aggregate_nightly_ok,
    _l5_awaiting_evidence_is_non_actionable,
    _nightly_step,
    _quality_wait_is_non_actionable,
)
from eimemory.core.clock import now_iso
from eimemory.core.ids import generate_record_id
from eimemory.capabilities.profile_bootstrap import DEFAULT_L5_PROFILE_KEY
from eimemory.evaluation.production_recall import (
    MIN_QUALITY_GATE_SAMPLES,
    PRODUCTION_REAL_QUERY_REPORT_SCHEMA,
    evaluate_production_recall_quality_gate,
)
from eimemory.evaluation.production_query_dataset import PRODUCTION_QUERY_DATASET_POINTER_SCHEMA
from eimemory.governance.supervisor import persist_supervisor_summary, supervisor_summary
from eimemory.governance.quality_gap_intake import ingest_quality_gate_reports
from eimemory.intake.loop import candidates_to_records
from eimemory.metadata import business_metadata
from eimemory.contracts.recall_boundary import default_recall_blocked_lane
from eimemory.models.records import RecordEnvelope, ScopeRef
from eimemory.recall import build_recall_index_document, is_outcome_pollution_record
from eimemory.storage.store_access import locked_connection


OUTCOME_RULE_SOURCES = {"diagnosis_pattern", "operator_gap", "visual_evidence_gap", "world_state_mismatch"}
MAX_PRODUCTION_RECALL_DATASET_BYTES = 8 * 1024 * 1024


def _run_controlled_production_acceptance(runtime: Runtime, *, scope: dict,
                                         stable_before: str) -> dict:
    """Run and revalidate a protected opt-in; never upgrade natural labels."""
    from eimemory.evaluation.controlled_production_acceptance import (
        load_controlled_policy, run_controlled_production_acceptance,
        verify_controlled_production_acceptance,
    )
    try:
        policy = load_controlled_policy(runtime, scope)
        if policy is None:
            return {"ok": True, "accepted": False, "status": "not_configured",
                    "mode": "disabled", "certifies_natural_queries": False,
                    "natural_samples_created": 0}
        from eimemory.evaluation.controlled_acceptance_window import controlled_acceptance_window
        with controlled_acceptance_window(runtime):
            report = run_controlled_production_acceptance(
                runtime, scope=scope, persist=True, stable_before=stable_before)
            if not isinstance(report, dict):
                return {"ok": False, "error": "controlled_production_report_invalid"}
            if report.get("ok") is not True or report.get("accepted") is not True:
                return report
            verification = verify_controlled_production_acceptance(
                runtime, scope=scope, record_id=str(report.get("record_id") or ""))
            verified = (isinstance(verification, dict) and verification.get("ok") is True
                        and verification.get("accepted") is True
                        and verification.get("record_id") == report.get("record_id"))
            return {**report, "ok": verified, "accepted": verified,
                    "runtime_authority_verified": verified, "verification": verification,
                    **({} if verified else {"error": "controlled_production_receipt_invalid"})}
    except (OSError, ValueError, RuntimeError) as exc:
        from eimemory.evaluation.controlled_acceptance_window import ControlledAcceptanceWindowError
        if isinstance(exc, ControlledAcceptanceWindowError):
            return {"ok": False, "accepted": False, "status": "blocked",
                    "error": str(exc), "blocked_reason": str(exc),
                    "error_type": type(exc).__name__}
        return {"ok": False, "accepted": False, "status": "unavailable",
                "error": "controlled_production_acceptance_unavailable",
                "error_type": type(exc).__name__}


class DatasetUnreadableError(ValueError):
    """The dataset path or opened file failed a security invariant."""


def run_nightly_jobs(
    runtime: Runtime,
    *,
    scope: dict,
    replay_datasets: dict[str, list[dict]] | None = None,
    external_fetch_text: Callable[[str], str] | None = None,
    deployment_admission: dict | None = None,
) -> dict:
    started_at = time.perf_counter()
    # Same-run writes are not stable known items. Sample only records already
    # visible before this command, so a lagging index cannot fail the gate.
    recall_stable_before = now_iso()
    run_id = generate_record_id("nightly")
    # Nightly must not force tracemalloc (memory/CPU tax). Opt in via env.
    enable_tracemalloc = str(os.environ.get("EIMEMORY_NIGHTLY_TRACEMALLOC") or "").strip().lower() in {
        "1", "true", "yes", "on",
    }
    started_tracing = tracemalloc.is_tracing()
    if enable_tracemalloc and not started_tracing:
        tracemalloc.start()
    step_reports: list[dict] = []
    try:
        if deployment_admission is not None:
            _nightly_step(step_reports, "deployment_admission", lambda: {
                **deployment_admission,
                "ok": deployment_admission.get("status") in {
                    "not_user_managed", "no_deployment_transition"}
                    or (deployment_admission.get("status") == "terminal"
                        and deployment_admission.get("worker_succeeded") is True
                        and deployment_admission.get("release_complete") is True),
            })
        roi = _nightly_step(step_reports, "roi", lambda: runtime.evolution.build_roi_report(scope=scope))
        active_rules = runtime.store.list_records(kinds=["rule"], scope=scope, status="active", limit=500)
        promotion_candidate_count = runtime.store.count_records(kinds=["rule"], scope=scope, status="accepted")
        memory_count = runtime.store.count_records(kinds=["memory", "multimodal_memory"], scope=scope)
        paper_source_count = runtime.store.count_records(kinds=["paper_source"], scope=scope)
        claim_card_count = runtime.store.count_records(kinds=["claim_card"], scope=scope)
        knowledge_page_count = runtime.store.count_records(kinds=["knowledge_page"], scope=scope)
        knowledge_report = _nightly_step(
            step_reports, "reconcile_knowledge", lambda: runtime.evolution.reconcile_knowledge(scope=scope)
        )
        knowledge_refresh_report = _nightly_step(
            step_reports,
            "knowledge_refresh",
            lambda: _run_knowledge_refresh_with_retry(runtime, scope=scope, limit=100),
        )
        if not isinstance(knowledge_refresh_report, dict):
            knowledge_refresh_report = {"ok": False, "error": "invalid_knowledge_refresh_report"}
        elif "ok" not in knowledge_refresh_report:
            refresh_status = str(knowledge_refresh_report.get("refresh_status") or "ok")
            knowledge_refresh_report = {
                **knowledge_refresh_report,
                "ok": refresh_status in {"ok", "recovered"},
            }
            # Keep step_reports aligned with normalized nested ok.
            if step_reports and step_reports[-1].get("step") == "knowledge_refresh":
                step_reports[-1]["ok"] = bool(knowledge_refresh_report.get("ok"))
        quality_report = _nightly_step(
            step_reports, "memory_quality", lambda: runtime.evolution.memory_quality_report(scope=scope)
        )
        # SCH-01: _nightly_step already fail-closes missing ok; do not coerce True.
        quality_repair_report = _nightly_step(
            step_reports,
            "memory_quality_repair",
            lambda: runtime.evolution.repair_memory_quality(scope=scope, apply=True),
        )
        source_expansion_report = _nightly_step(
            step_reports,
            "source_expansion",
            lambda: runtime.expand_sources_autonomously(scope=scope, apply=True, max_apply=3),
        )
        news_source_promotion_report = _nightly_step(
            step_reports,
            "news_source_promotion",
            lambda: _promote_news_rss_source_candidates(runtime, scope=scope),
        )
        intake_report = _nightly_step(
            step_reports,
            "knowledge_intake",
            lambda: runtime.run_knowledge_intake(scope=scope, persist=True, limit=100),
        )
        if not isinstance(intake_report, dict):
            intake_report = {
                "ok": False,
                "scanned_count": 0,
                "candidate_count": 0,
                "rejected_count": 0,
                "quarantined_count": 0,
                "written_count": 0,
                "skipped_existing_count": 0,
            }
        external_collection_report = _nightly_step(
            step_reports,
            "external_collection",
            lambda: _run_external_collection(
                runtime,
                scope=scope,
                limit=100,
                fetch_text=external_fetch_text,
            ),
        )
        if not isinstance(external_collection_report, dict):
            external_collection_report = {"ok": False, "_candidate_records": []}
        candidate_records = list(external_collection_report.get("_candidate_records", []) or [])
        paper_promotion_report = _nightly_step(
            step_reports,
            "paper_promotion",
            lambda: _run_paper_candidate_promotion(
                runtime,
                scope=scope,
                candidate_records=candidate_records,
            ),
        )
        operational_projection_report = _nightly_step(
            step_reports, "operational_projection", lambda: _run_operational_projection(runtime, scope=scope)
        )
        research_digest_report = _nightly_step(
            step_reports, "research_digest", lambda: _run_research_digest(runtime, scope=scope)
        )
        # MIS-1: consume pending model reviews (retry unavailable first so status aligns).
        research_closure_retry_report = _nightly_step(
            step_reports,
            "research_closure_retry",
            lambda: runtime.retry_unavailable_research_closures(scope=scope, limit=20),
        )
        research_closure_review_report = _nightly_step(
            step_reports,
            "research_closure_review",
            lambda: runtime.review_pending_research_closures(scope=scope, limit=20),
        )
        external_collection_report.pop("_candidate_records", None)
        source_quality_report = _nightly_step(
            step_reports, "source_quality", lambda: runtime.source_quality_report(scope=scope)
        )
        collection_policy = _nightly_step(
            step_reports, "collection_policy", lambda: runtime.collection_policy(scope=scope)
        )
        if not isinstance(source_quality_report, dict):
            source_quality_report = {"source_count": 0, "ok": False}
        if not isinstance(collection_policy, dict):
            collection_policy = {
                "run_now": False,
                "pause": False,
                "lower_frequency": False,
                "gap_queries": [],
                "ok": False,
            }
        source_discovery_report = _nightly_step(
            step_reports, "source_discovery", lambda: _run_source_discovery(runtime, scope=scope)
        )
        replay_datasets = replay_datasets or {}
        replay_reports = []

        def _run_replays():
            # Producer must return a dict for SCH-01/_nightly_step. An empty
            # successful replay list is ok:True — never step_result_not_dict.
            local_reports = []
            for rule in active_rules:
                dataset = replay_datasets.get(rule.record_id)
                if dataset:
                    local_reports.append(runtime.evolution.replay_rule(record_id=rule.record_id, dataset=dataset))
            return {
                "ok": True,
                "reports": local_reports,
                "items": local_reports,
                "count": len(local_reports),
            }

        replay_step = _nightly_step(step_reports, "replay_rules", _run_replays)
        if isinstance(replay_step, dict) and isinstance(replay_step.get("reports"), list):
            replay_reports = list(replay_step.get("reports") or [])
        elif isinstance(replay_step, dict) and isinstance(replay_step.get("items"), list):
            replay_reports = list(replay_step.get("items") or [])
        elif isinstance(replay_step, list):
            replay_reports = replay_step
        else:
            replay_reports = []
        # Run production recall before rule_evolution so the same nightly's
        # evolution/reflection artifacts cannot self-pollute the quality gate.
        memory_eval_ci_report = _nightly_step(
            step_reports, "memory_eval_ci", lambda: _run_memory_eval_ci(
                runtime, scope=scope, stable_before=recall_stable_before)
        )
        # Project tonight's still-retained proactive decisions into pending
        # cases (same logic as `eval production-query collect`) and pin the
        # decisions open cases depend on, before the ring prune can drop them.
        production_recall_collection_report = _nightly_step(
            step_reports,
            "production_recall_collection",
            lambda: _run_production_recall_collection(runtime, scope=scope),
        )
        # Judge delivered recall (memory.recall and Hermes research.task) in
        # every exact channel scope first, so auto-review can use tonight's
        # observations. Observation only; quality_gap_intake reuses the cache.
        semantic_relevance_monitor_report = _nightly_step(
            step_reports,
            "semantic_relevance_monitor",
            lambda: _run_semantic_relevance_monitor(runtime, scope=scope),
        )
        # Auto-review pending natural-query labels before the recall gate reads
        # accepted cases. Unmet criteria stay pending; this never lowers gates.
        production_recall_auto_review_report = _nightly_step(
            step_reports,
            "production_recall_auto_review",
            lambda: _run_production_recall_auto_review(runtime, scope=scope),
        )
        production_recall_report = _nightly_step(
            step_reports,
            "production_recall",
            lambda: _run_production_recall_eval(
                runtime,
                scope=scope,
                stable_before=recall_stable_before,
            ),
        )
        # Every agent with real traffic is gated separately (no pooling).
        recall_per_agent_report = _nightly_step(
            step_reports,
            "recall_quality_per_agent",
            lambda: _run_recall_quality_per_agent(
                runtime,
                scope=scope,
                primary_report=production_recall_report if isinstance(production_recall_report, dict) else {},
                stable_before=recall_stable_before,
            ),
        )
        # Keep the selected report's own scope and persisted authority intact.
        if (isinstance(recall_per_agent_report, dict)
                and recall_per_agent_report.get("combined", {}).get("ok") is True
                and isinstance(recall_per_agent_report.get("mechanism_report"), dict)
                and production_recall_report.get("ok") is not False
                and not production_recall_report.get("error")
                and production_recall_report.get("sample_count", 0) == 0
                and (production_recall_report.get("quality_gate") or {}).get("blocked_reason")
                    == "recall_quality_evidence_incomplete"):
            production_recall_report = recall_per_agent_report.pop("mechanism_report")
        # An operator may explicitly approve existing-memory controls for
        # production operation. Natural traffic and its quality verdict remain
        # independently collected above; this is a separate signed receipt.
        controlled_production_report = _nightly_step(
            step_reports,
            "controlled_production_acceptance",
            lambda: _run_controlled_production_acceptance(
                runtime, scope=scope, stable_before=recall_stable_before),
        )
        rule_evolution_report = _nightly_step(
            step_reports,
            "rule_evolution",
            lambda: _run_rule_evolution(runtime, scope=scope, replay_datasets=replay_datasets),
        )
        quality_gap_intake_report = _nightly_step(
            step_reports,
            "quality_gap_intake",
            lambda: _run_quality_gap_intake(
                runtime,
                scope=scope,
                reports={
                    "memory_eval_ci": memory_eval_ci_report if isinstance(memory_eval_ci_report, dict) else {},
                    "production_recall": production_recall_report if isinstance(production_recall_report, dict) else {},
                },
            ),
        )
        daily_brief_report = _nightly_step(
            step_reports, "daily_brief", lambda: _run_daily_brief(runtime, scope=scope)
        )
        judgment_evaluation_report = _nightly_step(
            step_reports, "judgment_evaluation", lambda: _run_judgment_evaluation(runtime, scope=scope)
        )
        autonomous_evolution_report = _nightly_step(
            step_reports, "autonomous_evolution", lambda: _run_autonomous_evolution(runtime, scope=scope)
        )
        autonomous_learning_report = _nightly_step(
            step_reports, "autonomous_learning", lambda: _run_autonomous_learning(runtime, scope=scope)
        )
        autonomous_learning_daily_report = _nightly_step(
            step_reports,
            "autonomous_learning_daily_report",
            lambda: _run_autonomous_learning_daily_report(runtime, scope=scope),
        )
        autonomous_learning_dashboard = _nightly_step(
            step_reports,
            "autonomous_learning_dashboard",
            lambda: _run_autonomous_learning_dashboard(runtime, scope=scope),
        )
        effect_daily_report = _nightly_step(step_reports, "real_effect_daily_report",
            lambda: _run_real_effect_report(runtime, scope=scope))
        effect_hypotheses = _nightly_step(step_reports, "real_effect_hypotheses",
            lambda: _run_real_effect_hypotheses(runtime, scope=scope))
        effect_cycle = _nightly_step(step_reports, "real_effect_cycle",
            lambda: _run_real_effect_cycle(runtime, scope=scope))
        l5_loop_report = _nightly_step(
            step_reports,
            "l5_loop",
            lambda: _run_l5_loop(
                runtime,
                scope=scope,
                autonomous_learning_report=autonomous_learning_report if isinstance(autonomous_learning_report, dict) else {},
            ),
        )
        capability_v3_backfill_report = _nightly_step(
            step_reports, "capability_v3_backfill", lambda: _run_capability_v3_backfill(runtime, scope=scope)
        )
        capability_v3_dual_write_report = _nightly_step(
            step_reports, "capability_v3_dual_write", lambda: _run_capability_v3_dual_write(runtime, scope=scope)
        )
        l5_v3_shadow_report = _nightly_step(
            step_reports, "l5_v3_shadow", lambda: _run_l5_v3_shadow(runtime, scope=scope)
        )
        l5_v3_reconcile_report = _nightly_step(
            step_reports, "l5_v3_reconcile", lambda: _run_l5_v3_reconcile(runtime, scope=scope)
        )
        # Incubation may restore a temporarily non-active exact definition
        # before code evolution admits the standing grant or issues a repair.
        capability_incubation_report = _nightly_step(
            step_reports, "capability_incubation", lambda: _run_capability_incubation(runtime, scope=scope)
        )
        code_evolution_report = _nightly_step(
            step_reports, "code_evolution", lambda: _run_archived_code_maintenance(runtime, scope=scope, run_id=run_id)
        )
        capability_hypothesis_producer_report = _nightly_step(
            step_reports,
            "capability_hypothesis_producer",
            lambda: _run_capability_hypothesis_producer(runtime, scope=scope),
        )
        dynamic_capability_evolution_report = _nightly_step(
            step_reports,
            "dynamic_capability_evolution",
            lambda: _run_dynamic_capability_evolution(runtime, scope=scope),
        )
        outcome_evolution_report = _nightly_step(
            step_reports, "outcome_evolution", lambda: _run_outcome_evolution_summary(runtime, scope=scope)
        )
        storage_maintenance_report = _nightly_step(
            step_reports, "storage_maintenance", lambda: runtime.store.maintain_storage()
        )
        promotion_watch_orphans_report = _nightly_step(
            step_reports,
            "promotion_watch_orphans",
            lambda: __import__(
                "eimemory.governance.promotion_watch", fromlist=["check_promotion_watch_orphans"]
            ).check_promotion_watch_orphans(runtime, scope=scope),
        )
        if isinstance(storage_maintenance_report, dict) and not storage_maintenance_report.get("ok", True):
            # Keep batch going for report aggregation, but mark hard failure in step_reports.
            if step_reports and step_reports[-1].get("step") == "storage_maintenance":
                step_reports[-1]["ok"] = False
                step_reports[-1]["error"] = step_reports[-1].get("error") or "pending_exports"
        native_l5_report = _nightly_step(
            step_reports, "native_l5_assessment",
            lambda: _run_native_l5_assessment(runtime, scope=scope, loop_id=run_id),
        )
        # Normalize dict defaults for report assembly.
        def _dict(value, fallback=None):
            return value if isinstance(value, dict) else (fallback or {"ok": False})

        knowledge_report = _dict(knowledge_report, {"contradiction_count": 0, "page_refresh_count": 0})
        knowledge_refresh_report = _dict(knowledge_refresh_report)
        quality_report = _dict(quality_report)
        quality_repair_report = _dict(quality_repair_report)
        source_expansion_report = _dict(source_expansion_report)
        news_source_promotion_report = _dict(news_source_promotion_report)
        intake_report = _dict(intake_report)
        external_collection_report = _dict(external_collection_report)
        paper_promotion_report = _dict(paper_promotion_report)
        operational_projection_report = _dict(operational_projection_report)
        research_digest_report = _dict(research_digest_report)
        research_closure_retry_report = _dict(research_closure_retry_report)
        research_closure_review_report = _dict(research_closure_review_report)
        source_discovery_report = _dict(source_discovery_report)
        rule_evolution_report = _dict(rule_evolution_report)
        memory_eval_ci_report = _dict(memory_eval_ci_report)
        production_recall_report = _dict(production_recall_report)
        production_recall_auto_review_report = _dict(production_recall_auto_review_report)
        production_recall_collection_report = _dict(production_recall_collection_report)
        quality_gap_intake_report = _dict(quality_gap_intake_report)
        daily_brief_report = _dict(daily_brief_report)
        judgment_evaluation_report = _dict(judgment_evaluation_report)
        autonomous_evolution_report = _dict(autonomous_evolution_report)
        autonomous_learning_report = _dict(autonomous_learning_report)
        autonomous_learning_daily_report = _dict(autonomous_learning_daily_report)
        autonomous_learning_dashboard = _dict(autonomous_learning_dashboard)
        l5_loop_report = _dict(l5_loop_report)
        native_l5_report = _dict(native_l5_report)
        capability_v3_backfill_report = _dict(capability_v3_backfill_report)
        capability_v3_dual_write_report = _dict(capability_v3_dual_write_report)
        l5_v3_shadow_report = _dict(l5_v3_shadow_report)
        l5_v3_reconcile_report = _dict(l5_v3_reconcile_report)
        code_evolution_report = _dict(code_evolution_report)
        capability_incubation_report = _dict(capability_incubation_report)
        dynamic_capability_evolution_report = _dict(dynamic_capability_evolution_report)
        outcome_evolution_report = _dict(outcome_evolution_report)
        storage_maintenance_report = _dict(storage_maintenance_report)
        promotion_watch_orphans_report = _dict(promotion_watch_orphans_report)
        report = {
            "scope": dict(scope),
            "ok": True,  # replaced below via aggregate
            "step_reports": list(step_reports),
            "active_rule_count": len(active_rules),
            "promotion_candidate_count": promotion_candidate_count,
            "memory_count": memory_count,
            "knowledge": {
                "paper_source_count": paper_source_count,
                "claim_card_count": claim_card_count,
                "knowledge_page_count": knowledge_page_count,
                "contradiction_count": knowledge_report.get("contradiction_count", 0),
                "marked_for_refresh_count": knowledge_report.get("page_refresh_count", 0),
                "recompiled_page_count": knowledge_refresh_report.get("recompiled_page_count", 0),
                "blocked_refresh_page_count": knowledge_refresh_report.get("blocked_page_count", 0),
                "retired_projection_count": knowledge_refresh_report.get("retired_projection_count", 0),
                "refresh_status": knowledge_refresh_report.get("refresh_status", "ok"),
                "refresh_attempt_count": int(knowledge_refresh_report.get("refresh_attempt_count") or 1),
                "retry_required": bool(knowledge_refresh_report.get("retry_required")),
                "stale_source_ids": list(knowledge_refresh_report.get("stale_source_ids") or []),
            },
            "knowledge_refresh": knowledge_refresh_report,
            "replay": {
                "executed": len(replay_reports),
                "pass_count": sum(1 for item in replay_reports if getattr(item, "meta", {}).get("verdict") == "pass"),
                "fail_count": sum(1 for item in replay_reports if getattr(item, "meta", {}).get("verdict") == "fail"),
            },
            "memory_quality": quality_report,
            "memory_quality_repair": quality_repair_report,
            "source_expansion": {
                "ok": bool(source_expansion_report.get("ok", True)),
                "proposal_count": int(source_expansion_report.get("proposal_count") or 0),
                "approved_count": int(source_expansion_report.get("approved_count") or 0),
                "rejected_count": int(source_expansion_report.get("rejected_count") or 0),
                "duplicate_count": int(source_expansion_report.get("duplicate_count") or 0),
                "applied_count": int(source_expansion_report.get("applied_count") or 0),
                "updated_source_ids": list(source_expansion_report.get("updated_source_ids") or []),
                "audit_record_ids": list(source_expansion_report.get("audit_record_ids") or []),
            },
            "news_source_promotion": news_source_promotion_report,
            "knowledge_intake": {
                "scanned_count": intake_report.get("scanned_count", 0),
                "candidate_count": intake_report.get("candidate_count", 0),
                "rejected_count": intake_report.get("rejected_count", 0),
                "quarantined_count": intake_report.get("quarantined_count", 0),
                "written_count": intake_report.get("written_count", 0),
                "skipped_existing_count": intake_report.get("skipped_existing_count", 0),
            },
            "external_collection": external_collection_report,
            "paper_promotion": paper_promotion_report,
            "operational_projection": operational_projection_report,
            "research_digest": research_digest_report,
            "research_closure_retry": research_closure_retry_report,
            "research_closure_review": research_closure_review_report,
            "daily_brief": daily_brief_report,
            "rule_evolution": rule_evolution_report,
            "autonomous_evolution": autonomous_evolution_report,
            "autonomous_learning": autonomous_learning_report,
            "autonomous_learning_daily_report": autonomous_learning_daily_report,
            "autonomous_learning_dashboard": autonomous_learning_dashboard,
            "real_effect_daily_report": effect_daily_report,
            "real_effect_hypotheses": effect_hypotheses,
            "real_effect_cycle": effect_cycle,
            "l5_loop": l5_loop_report,
            "native_l5_assessment": native_l5_report,
            "capability_v3_backfill": capability_v3_backfill_report,
            "capability_v3_dual_write": capability_v3_dual_write_report,
            "l5_v3_shadow": l5_v3_shadow_report,
            "l5_v3_reconcile": l5_v3_reconcile_report,
            "code_evolution": code_evolution_report,
            "capability_incubation": capability_incubation_report,
            "capability_hypothesis_producer": _dict(capability_hypothesis_producer_report),
            "dynamic_capability_evolution": dynamic_capability_evolution_report,
            "outcome_evolution": outcome_evolution_report,
            "storage_maintenance": storage_maintenance_report,
            "promotion_watch_orphans": promotion_watch_orphans_report,
            "memory_eval_ci": memory_eval_ci_report,
            "production_recall": production_recall_report,
            "production_recall_collection": production_recall_collection_report,
            "production_recall_auto_review": production_recall_auto_review_report,
            "semantic_relevance_monitor": semantic_relevance_monitor_report,
            "recall_quality": production_recall_report,
            # SCH-01: missing quality gate defaults ok:False; aggregate allowlists
            # only the non-actionable incomplete-evidence wait via _quality_wait_is_non_actionable.
            "recall_quality_per_agent": recall_per_agent_report,
            "controlled_production_acceptance": controlled_production_report,
            "recall_quality_gate": _per_agent_bounded_gate(
                production_recall_report.get("quality_gate"), recall_per_agent_report)
            if isinstance(production_recall_report.get("quality_gate"), dict)
            else {
                "ok": False,
                "blocked_reason": str(
                    production_recall_report.get("eval_skipped_reason")
                    or production_recall_report.get("error")
                    or "recall_quality_unavailable"
                ),
                "skipped_reason": str(
                    production_recall_report.get("eval_skipped_reason")
                    or production_recall_report.get("error")
                    or "recall_quality_unavailable"
                ),
                "blocking_metrics": {},
            },
            "quality_gap_intake": quality_gap_intake_report,
            "judgment_evaluation": judgment_evaluation_report,
            "source_discovery": source_discovery_report,
            "source_quality": {
                "source_count": source_quality_report.get("source_count", 0),
                "run_now": collection_policy.get("run_now"),
                "pause": collection_policy.get("pause"),
                "lower_frequency": collection_policy.get("lower_frequency"),
                "gap_query_count": len(collection_policy.get("gap_queries") or []),
            },
            "roi": roi if isinstance(roi, dict) else {"ok": False, "error": "invalid_roi"},
        }
        aggregated_ok = _aggregate_nightly_ok(report, step_reports)
        report["ok"] = aggregated_ok
        from eimemory.scheduler.result_contract import nightly_result_diagnostics

        report["nightly_diagnostics"] = nightly_result_diagnostics(report, step_reports)
        report["recall_quality_evidence"] = report["nightly_diagnostics"]["recall_quality_evidence"]
        summary = supervisor_summary(
            command="nightly",
            ok=aggregated_ok,
            duration_ms=int((time.perf_counter() - started_at) * 1000),
            memory_peak=_supervisor_memory_peak(),
            produced_count=_nightly_produced_count(report),
            promoted_count=_nightly_promoted_count(report),
            rolled_back_count=_nightly_rolled_back_count(report),
            run_id=run_id,
            started_at=recall_stable_before,
        )
        summary["nightly_diagnostics"] = report["nightly_diagnostics"]
        report["supervisor_summary"] = summary
        summary_record = persist_supervisor_summary(runtime, scope=scope, summary=summary)
        summary["record_id"] = summary_record.record_id
        summary.update({key: summary_record.meta[key] for key in (
            "release_commit", "release_version", "deployment_receipt_id", "release_session_id",
        ) if key in summary_record.meta})
        return report
    except Exception as exc:
        summary = supervisor_summary(
            command="nightly",
            ok=False,
            duration_ms=int((time.perf_counter() - started_at) * 1000),
            memory_peak=_supervisor_memory_peak(),
            error=str(exc),
            run_id=run_id,
            started_at=recall_stable_before,
        )
        from eimemory.scheduler.result_contract import nightly_result_diagnostics

        diagnostics = nightly_result_diagnostics({}, step_reports)
        diagnostics["execution_ok"] = False
        diagnostics["unhandled_exception_type"] = type(exc).__name__
        diagnostics["failed_steps"].append("nightly_unhandled_exception")
        if not diagnostics["first_failed_step"]:
            diagnostics["first_failed_step"] = "nightly_unhandled_exception"
        summary["nightly_diagnostics"] = diagnostics
        persist_supervisor_summary(runtime, scope=scope, summary=summary)
        raise
    finally:
        if not started_tracing and tracemalloc.is_tracing():
            tracemalloc.stop()



def _supervisor_memory_peak() -> int:
    if not tracemalloc.is_tracing():
        return 0
    return int(tracemalloc.get_traced_memory()[1])


def _run_knowledge_refresh_with_retry(
    runtime: Runtime,
    *,
    scope: dict,
    limit: int = 100,
) -> dict[str, Any]:
    first = runtime.refresh_knowledge_pages(scope=scope, limit=limit)
    if not first.get("retry_required"):
        return {
            **first,
            "refresh_status": str(first.get("refresh_status") or "ok"),
            "refresh_attempt_count": 1,
        }
    second = runtime.refresh_knowledge_pages(scope=scope, limit=limit)
    if second.get("retry_required"):
        return {
            **second,
            "refresh_status": "retry_required",
            "refresh_attempt_count": 2,
        }
    return {
        **second,
        "refresh_status": "recovered",
        "refresh_attempt_count": 2,
        "initial_retry_required": True,
    }


def _run_archived_code_maintenance(runtime: Runtime, *, scope: dict[str, Any], run_id: str) -> dict[str, Any]:
    """Retain the actual observation before the CLI discards the full report."""
    from eimemory.governance.learning.nightly_step_evidence import archive_nightly_step_evidence

    report = _run_code_evolution_maintenance(runtime, scope=scope)
    try:
        reference = archive_nightly_step_evidence(
            runtime, scope=scope, run_id=run_id, step="code_evolution", report=report)
    except Exception:
        # Keep the original operation result. Persistence failure must neither
        # erase its failures nor produce an apparently complete successful run.
        reference = {"ok": False, "archive_verified": False, "archive_complete": False,
                     "reason": "nightly_step_evidence_unverified"}
    return {**report, "maintenance_execution_ok": report.get("execution_ok"),
            "ok": report.get("ok") is True and reference.get("ok") is True,
            "evidence_archive": reference}


def _run_code_evolution_maintenance(runtime: Runtime, *, scope: dict[str, Any]) -> dict[str, Any]:
    """Let the existing nightly owner report/reconcile pending transactions."""

    try:
        from eimemory.governance.evolution.system_code_maintenance import run_system_code_maintenance
        return run_system_code_maintenance(runtime,
            scope=scope,
            owner_id="nightly:code-evolution",
            include_registered_owners=True,
            limit=100,
            apply=True,
            detect_and_route=(_env_bool("EIMEMORY_L5_LOOP_ENABLED", default=False)
                              and _env_bool("EIMEMORY_L5_LOOP_APPLY", default=False)),
        )
    except Exception as exc:
        return {
            "ok": False,
            "report_type": "code_evolution_maintenance",
            "status": "blocked",
            "reason": f"maintenance_error:{type(exc).__name__}",
        }


def _run_quality_gap_intake(
    runtime: Runtime,
    *,
    scope: dict[str, Any],
    reports: Mapping[str, Mapping[str, Any] | None],
) -> dict[str, Any]:
    """Bridge failed machine gates into the same nightly L5 learning cycle."""

    try:
        return ingest_quality_gate_reports(runtime, reports=reports, scope=scope)
    except Exception as exc:
        return {
            "ok": False,
            "report_type": "quality_gap_intake",
            "created_count": 0,
            "resolved_count": 0,
            "reason": f"quality_gap_intake_failed:{type(exc).__name__}",
        }


def _nightly_produced_count(report: dict[str, Any]) -> int:
    return _sum_count_fields(
        report,
        {
            "accepted_count",
            "candidate_count",
            "persisted_count",
            "record_count",
            "updated_count",
            "written_count",
        },
    )


def _nightly_promoted_count(report: dict[str, Any]) -> int:
    return _sum_count_fields(report, {"applied_count", "promoted_count"})


# Sections that report a historical census (a rollout-ledger window or the
# current status distribution of promotions), not rollbacks performed by this
# nightly run. Summing them made rolled_back_count equal the whole ledger
# window (e.g. 57 rehearsal/manual rollbacks since September) every night.
_NIGHTLY_ROLLBACK_CENSUS_SECTIONS = frozenset({"outcome_evolution", "post_promotion_watch"})


def _nightly_rolled_back_count(report: dict[str, Any]) -> int:
    return _sum_count_fields(
        report, {"rollback_count", "rolled_back_count"}, skip_keys=_NIGHTLY_ROLLBACK_CENSUS_SECTIONS
    )


def _sum_count_fields(value: Any, field_names: set[str], *, skip_keys: frozenset[str] = frozenset()) -> int:
    if isinstance(value, dict):
        total = 0
        for key, item in value.items():
            if key in skip_keys:
                continue
            if key in field_names:
                total += _coerce_non_negative_int(item)
            elif isinstance(item, (dict, list, tuple)):
                total += _sum_count_fields(item, field_names, skip_keys=skip_keys)
        return total
    if isinstance(value, (list, tuple)):
        return sum(_sum_count_fields(item, field_names, skip_keys=skip_keys) for item in value)
    return 0


def _coerce_non_negative_int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _run_outcome_evolution_summary(runtime: Runtime, *, scope: dict) -> dict[str, Any]:
    traces = _list_outcome_trace_records(runtime, scope=scope, limit=500)
    outcome_rules = [
        rule
        for rule in runtime.store.list_records(kinds=["rule"], scope=scope, limit=500)
        if str(business_metadata(rule.meta).get("evolution_source_type") or "") in OUTCOME_RULE_SOURCES
    ]
    rollout_ledger: list[dict[str, Any]] = []
    get_ledger = getattr(runtime, "get_policy_rollout_ledger", None)
    if callable(get_ledger):
        try:
            rollout_ledger = list(get_ledger(scope=scope, limit=200))
        except Exception:
            rollout_ledger = []
    return _outcome_evolution_summary(traces, rules=outcome_rules, rollout_ledger=rollout_ledger)


def _list_outcome_trace_records(runtime: Runtime, *, scope: dict, limit: int = 500) -> list[RecordEnvelope]:
    list_by_meta = getattr(runtime.store, "list_records_by_meta_value", None)
    if callable(list_by_meta):
        records = list_by_meta(
            kinds=["reflection"],
            scope=scope,
            meta_key="report_type",
            meta_value="outcome_trace",
            limit=limit,
        )
        if records is not None:
            return [record for record in records if _is_outcome_trace(record)]
    traces: list[RecordEnvelope] = []
    offset = 0
    page_size = max(1, min(500, int(limit or 500)))
    while len(traces) < limit:
        records = runtime.store.list_records(kinds=["reflection"], scope=scope, limit=page_size, offset=offset)
        traces.extend(record for record in records if _is_outcome_trace(record))
        if len(records) < page_size:
            break
        offset += page_size
    return traces[:limit]


def _is_outcome_trace(record: RecordEnvelope) -> bool:
    meta = business_metadata(record.meta)
    return (
        str(meta.get("report_type") or "").strip() == "outcome_trace"
        and str(meta.get("schema_version") or "").strip() == "outcome_trace.v1"
    )


def _outcome_evolution_summary(
    records: list[RecordEnvelope],
    *,
    rules: list[RecordEnvelope] | None = None,
    rollout_ledger: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    label_counts: Counter[str] = Counter()
    signal_counts: Counter[str] = Counter()
    bad_outcome_count = 0
    operator_gap_count = 0
    visual_gap_count = 0
    world_state_mismatch_count = 0

    for record in records:
        meta = business_metadata(record.meta)
        content = record.content if isinstance(record.content, dict) else {}
        payload = content.get("payload") if isinstance(content.get("payload"), dict) else {}
        primary_label = str(meta.get("primary_label") or "").strip()
        if primary_label:
            label_counts[primary_label] += 1
            if primary_label != "success":
                bad_outcome_count += 1
        signals = _diagnosis_signals(meta.get("diagnosis_signals") or meta.get("signals"))
        signal_counts.update(signals)
        signal_set = set(signals)
        operator_gap = _dict_first(content.get("operator_gap"), payload.get("operator_gap"))
        visual_evidence = _dict_first(content.get("visual_evidence"), payload.get("visual_evidence"))
        world_state = _dict_first(content.get("world_state"), payload.get("world_state"))
        if "operator_gap" in signal_set or _has_operator_gap(operator_gap):
            operator_gap_count += 1
        if _has_visual_gap(signal_set, visual_evidence):
            visual_gap_count += 1
        if "world_state_mismatch" in signal_set or _has_world_state_mismatch(world_state):
            world_state_mismatch_count += 1

    outcome_trace_count = len(records)
    bad_outcome_rate = round(bad_outcome_count / outcome_trace_count, 3) if outcome_trace_count else 0.0
    rule_items = list(rules or [])
    generated_rule_count = len(rule_items)
    shadow_rule_count = sum(1 for rule in rule_items if str(rule.status or "") == "shadow")
    promoted_rule_count = sum(1 for rule in rule_items if str(rule.status or "") == "active")
    ledger_items = list(rollout_ledger or [])
    rolled_back_count = sum(1 for item in ledger_items if str(item.get("action_type") or "") == "rollback")
    return {
        "ok": True,
        "outcome_trace_count": outcome_trace_count,
        "bad_outcome_count": bad_outcome_count,
        "bad_outcome_rate": bad_outcome_rate,
        "top_primary_labels": _top_counter_items(label_counts, "label"),
        "top_signals": _top_counter_items(signal_counts, "signal"),
        "operator_gap_count": operator_gap_count,
        "visual_gap_count": visual_gap_count,
        "world_state_mismatch_count": world_state_mismatch_count,
        "generated_rule_count": generated_rule_count,
        "shadow_rule_count": shadow_rule_count,
        "promoted_rule_count": promoted_rule_count,
        "rolled_back_count": rolled_back_count,
    }


def _diagnosis_signals(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


def _has_visual_gap(signals: set[str], visual_evidence: dict[str, Any]) -> bool:
    if {"missing_visual_evidence", "visual_gap"} & signals:
        return True
    status = str(visual_evidence.get("status") or visual_evidence.get("state") or "").strip().lower()
    if status in {"missing", "absent", "unavailable", "insufficient"}:
        return True
    required = _truthy(visual_evidence.get("required")) or _truthy(visual_evidence.get("expected"))
    unavailable = visual_evidence.get("available") is False or visual_evidence.get("present") is False
    return required and unavailable


def _has_operator_gap(value: dict[str, Any]) -> bool:
    if not isinstance(value, dict):
        return False
    if value.get("detected") is True:
        return True
    for key in ("missing", "missing_confirmation", "missing_info", "needs_operator", "approval_missing"):
        item = value.get(key)
        if isinstance(item, str) and item.strip().lower() in {"", "none", "no", "false", "0"}:
            continue
        if _truthy(item):
            return True
    expected = _first_text(value.get("expected"), value.get("expected_behavior"), value.get("required_behavior"))
    observed = _first_text(value.get("actual"), value.get("observed"), value.get("observed_behavior"))
    return bool(expected and observed and expected != observed)


def _has_world_state_mismatch(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    if value.get("mismatch") is True:
        return True
    status = str(value.get("status") or value.get("state") or "").strip().lower()
    if status in {"mismatch", "mismatched", "stale"}:
        return True
    expected = _first_text(value.get("expected"), value.get("target"), value.get("state_after"))
    observed = _first_text(value.get("observed"), value.get("actual"), value.get("current"))
    return bool(expected and observed and expected != observed)


def _top_counter_items(counter: Counter[str], key: str, *, limit: int = 5) -> list[dict[str, Any]]:
    return [
        {key: item, "count": count}
        for item, count in sorted(counter.items(), key=lambda entry: (-entry[1], entry[0]))[:limit]
    ]


def _dict_first(*values: Any) -> dict[str, Any]:
    for value in values:
        if isinstance(value, dict):
            return dict(value)
    return {}


def _truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "y", "on"}
    return bool(value)


def _first_text(*values: Any) -> str:
    for value in values:
        text = str(value or "").strip()
        if text:
            return text
    return ""


def _run_recall_quality_per_agent(
    runtime: Runtime,
    *,
    scope: dict,
    primary_report: dict[str, Any],
    stable_before: str | None = None,
) -> dict[str, Any]:
    """Collect, judge, auto-review and gate each discovered scope separately."""
    from eimemory.evaluation.recall_agent_scopes import recall_agent_scopes, run_per_agent

    producer_reports = []

    def evaluate(agent_scope: dict) -> dict[str, Any]:
        reports = {"scope": dict(agent_scope), "snapshot": "after_primary_batch"}
        producer_reports.append(reports)
        for name, producer in (("production_recall_collection", _run_production_recall_collection),
                               ("semantic_relevance_monitor", _run_semantic_relevance_monitor),
                               ("production_recall_auto_review", _run_production_recall_auto_review)):
            result = producer(runtime, scope=agent_scope)
            reports[name] = result
            if result.get("ok") is False:
                return {**result, "sample_count": 0, "quality_gate": {
                    "ok": False, "blocked_reason": result.get("blocked_reason")
                    or result.get("error") or "recall_quality_producer_failed"}}
        return _run_production_recall_eval(runtime, scope=agent_scope, stable_before=stable_before)

    try:
        scopes = recall_agent_scopes(runtime, scope)
        result = run_per_agent(scopes, scope, primary_report, evaluate)
        result["producer_reports"] = producer_reports
        from eimemory.evaluation.hermes_profile_coverage import load_topology, profile_sampling_diagnostics
        topology = load_topology()
        if topology is not None:
            if result.get('profile_inventory', {}).get('topology_digest') != topology['topology_digest']:
                raise ValueError('recall_profile_topology_changed')
            result['profile_sampling'] = profile_sampling_diagnostics(runtime, topology,
                tenant_id=str(scope.get('tenant_id') or 'default'))
    except Exception as exc:
        return {"ok": False, "status": "blocked", "producer_reports": producer_reports,
                "blocked_reason": f"per_agent_recall_failed:{type(exc).__name__}"}
    # Execution succeeded; the quality verdict is carried by the bounded gate.
    return _json_safe({"ok": True, "status": "completed", **result})


def _per_agent_bounded_gate(primary_gate: dict, per_agent: object) -> dict:
    """The primary gate, made strictly stricter by the per-agent rule.

    Missing role samples do not veto the shared mechanism. Known failures in
    evaluated roles still bound the selected report's own authoritative gate.
    This function never turns a failing gate into a pass.
    """
    per_agent = per_agent if isinstance(per_agent, dict) else {}
    combined = per_agent.get("combined") if isinstance(per_agent.get("combined"), dict) else None
    if combined is None:
        return {**primary_gate, "ok": False,
                "blocked_reason": str(per_agent.get("blocked_reason") or "per_agent_recall_unavailable")}
    if combined.get("ok") is True or primary_gate.get("ok") is not True:
        return primary_gate if combined.get("ok") is True else {
            **primary_gate, "per_agent_blocked_reason": combined.get("blocked_reason")}
    return {**primary_gate, "ok": False, "blocked_reason": str(combined.get("blocked_reason") or "per_agent_recall_failed"),
            "per_agent_failing": list(combined.get("failing_agents") or [])}


def _run_production_recall_eval(
    runtime: Runtime,
    *,
    scope: dict,
    stable_before: str | None = None,
) -> dict[str, Any]:
    run_eval = getattr(runtime, "run_production_recall_eval", None)
    if not callable(run_eval):
        return {
            "ok": False,
            "configured": True,
            "eval_skipped_reason": "run_production_recall_eval_unavailable",
        }
    try:
        # Collection/build already use the operator-bound logical user. Carry
        # that same caller context through loading and evaluation, otherwise
        # the host account overrides a correctly bound production dataset.
        # Resolve from the private operator binding, never dataset metadata.
        from eimemory.evaluation.production_query_dataset import resolve_bound_logical_scope

        logical_scope, scope_resolution = resolve_bound_logical_scope(scope)
        if scope_resolution.get("rewritten") is True:
            scope = logical_scope
        from eimemory.scheduler.memory_benchmark_context import resolve_production_recall_evaluation_scope
        dataset, configured, dataset_source, skipped_reason = _production_recall_dataset(
            runtime,
            scope=scope,
            stable_before=stable_before,
        )
        if not _dataset_cases(dataset):
            report = {
                "ok": True,
                "configured": configured,
                "seeded": False,
                "eval_skipped_reason": skipped_reason,
            }
            if dataset_source == "agent_accepted_cases_incomplete":
                report.update({"sample_count": 0, "dataset_source": dataset_source,
                               "dataset_progress": dict(dataset["dataset_progress"])})
                report["quality_gate"] = evaluate_production_recall_quality_gate(report)
                report["gate_ok"] = False
                report["accepted"] = False
                report["blocked_reason"] = skipped_reason
            return report
        # A channel dataset may use the independently resolved private pin;
        # metadata cannot supply any part of that authorized scope.
        scope = resolve_production_recall_evaluation_scope(scope=scope, dataset=dataset)
        try:
            report = _json_safe(run_eval(dataset, seed=False, scope=scope, persist_report=True))
        except TypeError as exc:
            if "persist_report" not in str(exc):
                raise
            report = _json_safe(run_eval(dataset, seed=False, scope=scope))
        if isinstance(report, dict):
            if "quality_gate" not in report:
                report["quality_gate"] = evaluate_production_recall_quality_gate(report)
                report["passed_threshold"] = bool(report["quality_gate"].get("ok"))
                report["gate_ok"] = bool(report["quality_gate"].get("ok"))
                report["blocked_reason"] = "" if report["gate_ok"] else str(report["quality_gate"].get("blocked_reason") or "")
            if (report.get("schema") == PRODUCTION_REAL_QUERY_REPORT_SCHEMA
                    and report.get("blocked_reason") == "dataset_scope_override_mismatch"
                    and isinstance(dataset, dict)):
                declared_scope = ScopeRef.from_dict(dataset.get("scope") or {})
                # Match the gate's partial-override comparison for diagnostics
                # only. Dataset metadata never changes the caller passed above.
                compared_scope = ScopeRef.from_dict({**asdict(declared_scope), **scope})
                report["scope_mismatch_fields"] = [
                    key for key in ("tenant_id", "agent_id", "workspace_id", "user_id")
                    if getattr(compared_scope, key) != getattr(declared_scope, key)
                ]
            return {**report, "configured": True, "seeded": False, "dataset_source": dataset_source}
        return {
            "ok": False,
            "configured": True,
            "eval_skipped_reason": "",
            "error": "invalid_production_recall_report",
        }
    except Exception as exc:
        return {
            "ok": False,
            "configured": True,
            "eval_skipped_reason": "",
            "error": type(exc).__name__,
            "detail": str(exc),
        }


def _run_semantic_relevance_monitor(runtime: Runtime, *, scope: dict) -> dict[str, Any]:
    """Nightly owner for per-channel semantic relevance observations."""

    try:
        from eimemory.evaluation.semantic_relevance_monitor import monitor_channel_deliveries

        report, findings = monitor_channel_deliveries(
            runtime, scope=scope, include_capture_scopes=True, include_explicit=True)
        from eimemory.governance.quality_gap_intake import _ingest_verified_findings

        # The monitor has revalidated authorization and delivery, including for
        # cached observations. Persist in detector-owned scopes, never operator.
        intake = _ingest_verified_findings(runtime, findings=findings, scope=ScopeRef.from_dict(scope))
        return _json_safe({**report, "ok": True, "report_type": "semantic_relevance_monitor",
                           "off_topic_finding_count": sum(finding.get("gate_ok") is False for finding in findings),
                           "repair_passing_finding_count": sum(
                               finding.get("gate_ok") is True and "_semantic_repair" in finding for finding in findings),
                           "quality_gap_created_count": len(intake["created_record_ids"]),
                           "quality_gap_deduplicated_count": len(intake["deduplicated_record_ids"]),
                           "quality_gap_resolved_count": len(intake["resolved_record_ids"]),
                           "quality_gap_resolved_record_ids": intake["resolved_record_ids"][:20],
                           "quality_gap_ignored_count": len(intake["ignored_reports"])})
    except Exception as exc:
        return {
            "ok": False,
            "report_type": "semantic_relevance_monitor",
            "status": "blocked",
            "blocked_reason": f"semantic_monitor_failed:{type(exc).__name__}",
        }


PRODUCTION_RECALL_AUTO_COLLECT_FLAG = "EIMEMORY_PRODUCTION_RECALL_AUTO_COLLECT"
_COLLECTION_REPORT_ID_LIMIT = 50


def _run_production_recall_collection(runtime: Runtime, *, scope: dict) -> dict[str, Any]:
    """Nightly owner for natural pending-case collection (bounded, idempotent).

    Runs the CLI ``collect`` logic: deterministic ``prqp_`` ids make reruns
    no-ops, at most 500 decisions per channel are read, and acceptance rules
    are untouched (collected cases are only pending observations). Set the
    flag to ``0`` to disable.
    """
    if os.environ.get(PRODUCTION_RECALL_AUTO_COLLECT_FLAG, "1").strip() == "0":
        return {"ok": True, "status": "disabled", "policy": {"flag": PRODUCTION_RECALL_AUTO_COLLECT_FLAG,
                                                             "enabled": False}}
    try:
        from eimemory.evaluation.production_query_dataset import collect_pending_production_queries

        report = collect_pending_production_queries(runtime, scope=scope, limit=500)
        # Select nonempty new cases before applying the ID window. This changes
        # diagnostic sampling only, never capture or label eligibility.
        new_cases = report.get("new_case_refs")
        new_ids = report.get("new_pending_record_ids")
        if isinstance(new_cases, list) and isinstance(new_ids, list):
            preferred = list(dict.fromkeys(case["pending_record_id"] for case in new_cases
                if isinstance(case, dict) and isinstance(case.get("pending_record_id"), str)
                and case["pending_record_id"] in new_ids))
            new_ids = preferred + [value for value in new_ids if value not in preferred]
        explicit = report.get("explicit") if isinstance(report.get("explicit"), dict) else {}
        return _json_safe({
            "ok": report.get("ok") is True,
            "status": "completed" if report.get("ok") is True else "blocked",
            "report_type": "production_recall_collection",
            "policy": {"flag": PRODUCTION_RECALL_AUTO_COLLECT_FLAG, "enabled": True},
            **{key: report.get(key) for key in ("decision_count", "new_count", "existing_count",
                "empty_result_count", "new_nonempty_count", "new_empty_count", "new_session_deduped_count", "empty_reason_counts", "session_deduped_count")},
            "skipped": report.get("skipped"),
            "new_pending_record_ids": new_ids[:_COLLECTION_REPORT_ID_LIMIT] if isinstance(new_ids, list) else None,
            "new_pending_record_ids_truncated": (len(new_ids) > _COLLECTION_REPORT_ID_LIMIT
                                                 if isinstance(new_ids, list) else None),
            "new_case_refs": new_cases[:_COLLECTION_REPORT_ID_LIMIT] if isinstance(new_cases, list) else None,
            "retention_pins": report.get("retention_pins"),
            "scope_resolution": report.get("scope_resolution"),
            # Explicit captures are listed read-only here and never accepted.
            "explicit_capture_count": len(explicit.get("capture_record_ids") or []),
            "explicit_rejected_count": len(explicit.get("rejected") or {}),
            **({"blocked_reason": str(report.get("reason") or "collection_failed")}
               if report.get("ok") is not True else {}),
        })
    except Exception as exc:
        return {
            "ok": False,
            "status": "blocked",
            "blocked_reason": f"collection_failed:{type(exc).__name__}",
        }


def _run_production_recall_auto_review(runtime: Runtime, *, scope: dict) -> dict[str, Any]:
    """Nightly owner for deterministic auto-review of pending recall labels."""

    try:
        from eimemory.evaluation.production_query_auto_review import (
            auto_review_pending_production_queries,
        )
        from eimemory.evaluation.production_query_dataset import build_production_query_dataset

        report = auto_review_pending_production_queries(runtime, scope=scope)
        progress = build_production_query_dataset(runtime, scope=scope).get("progress") or {}
        report["dataset_progress"] = {
            key: progress.get(key)
            for key in ("accepted_case_count", "required_case_count", "accepted_by_authority",
                        "accepted_labels_by_authority", "auto_review_policy")
        }
        return _json_safe(report)
    except Exception as exc:
        return {
            "ok": False,
            "status": "blocked",
            "blocked_reason": f"auto_review_failed:{type(exc).__name__}",
        }


def _run_judgment_evaluation(runtime: Runtime, *, scope: dict) -> dict[str, Any]:
    evaluate = getattr(runtime, "run_judgment_evaluation", None)
    if not callable(evaluate):
        return {
            "ok": False,
            "scanned_event_count": 0,
            "playbook_entry_count": 0,
            "persisted": False,
            "persisted_record_id": "",
            "evaluation_skipped_reason": "run_judgment_evaluation_unavailable",
        }
    try:
        report = _json_safe(evaluate(scope=scope, limit=300, persist_playbook=True))
        return {
            "ok": bool(report.get("ok", True)),
            "scanned_event_count": int(report.get("scanned_event_count") or 0),
            "outcome_counts": dict(report.get("outcome_counts") or {}),
            "repeated_failure_count": len(report.get("repeated_failures") or []),
            "user_correction_count": len(report.get("user_corrections") or []),
            "reliable_path_count": len(report.get("reliable_paths") or []),
            "noise_signal_count": len(report.get("noise_signals") or []),
            "temporary_fix_count": len(report.get("temporary_fixes") or []),
            "playbook_entry_count": len(report.get("playbook_entries") or []),
            "playbook_entries": list(report.get("playbook_entries") or []),
            "persisted": bool(report.get("persisted")),
            "persisted_record_id": str(report.get("persisted_record_id") or ""),
            "persisted_policy_ids": list(report.get("persisted_policy_ids") or []),
            "evaluation_skipped_reason": "",
        }
    except Exception as exc:
        return {
            "ok": False,
            "scanned_event_count": 0,
            "playbook_entry_count": 0,
            "persisted": False,
            "persisted_record_id": "",
            "error": type(exc).__name__,
            "detail": str(exc),
            "evaluation_skipped_reason": "",
        }


def _run_memory_eval_ci(runtime: Runtime, *, scope: dict, stable_before: str | None = None) -> dict[str, Any]:
    run_eval = getattr(runtime, "run_memory_eval_ci", None)
    if not callable(run_eval):
        return {
            "ok": False,
            "pass_rate": 0.0,
            "passed_threshold": False,
            "eval_skipped_reason": "run_memory_eval_ci_unavailable",
        }
    try:
        dataset, configured, dataset_source = _memory_eval_ci_dataset(runtime, scope=scope)
        execution_results = []
        retrieval_cases = []
        for case in _dataset_cases(dataset):
            execution_type = case.get("execution_type") if isinstance(case, dict) else None
            # Historical memory datasets are retrieval-only; catalog entries
            # must carry the declared route rather than guessing from query text.
            if execution_type == "retrieval" or (not execution_type and
                    (not isinstance(case, dict) or case.get("source") != "capability_evaluation_catalog")):
                retrieval_cases.append(case)
                continue
            entry = {"case_id": case.get("case_id"), "execution_type": execution_type,
                     "memory_benchmark_status": "not_applicable"}
            if case.get("scope") and ScopeRef.from_dict(case["scope"]) != ScopeRef.from_dict(scope):
                entry["reason"] = "case_scope_mismatch"
            elif execution_type == "recorded_execution":
                from eimemory.governance.capability.capability_replay_executor import execute_capability_replay_case
                entry["evaluation"] = execute_capability_replay_case(
                    runtime, {**case, "scope": scope}, catalog=getattr(runtime, "capability_catalog", None))
            elif execution_type == "capability_evaluation":
                from eimemory.evaluation.capability_catalog import (
                    CatalogResolutionError, resolve_application_capability_catalog,
                )
                try:
                    catalog = resolve_application_capability_catalog(getattr(runtime, "capability_catalog", None))
                except CatalogResolutionError:
                    entry["evaluation"] = {"verdict": "not_run", "reason": "evaluation_catalog_unavailable"}
                else:
                    # Trusted in-process registration is the existing executable authority.
                    # Validate the dataset's immutable binding before dispatching canonical inputs.
                    entry["evaluation"] = catalog.execute({
                        "case_id": case.get("case_id"),
                        "capability": case.get("target_capability"),
                        "evaluation_case_digest": case.get("evaluation_case_digest"),
                        "executor_id": case.get("executor_id"),
                        "input": case.get("evaluation_input"),
                    }, runtime=runtime, evidence_ref=str(case.get("case_id") or ""))
            else:
                entry["reason"] = "unknown_execution_type"
            execution_results.append(entry)
        execution_counts = {verdict: sum(
            item.get("evaluation", {}).get("verdict") == verdict for item in execution_results)
            for verdict in ("pass", "fail", "not_run")}
        execution_counts["rejected"] = sum("reason" in item for item in execution_results)
        if isinstance(dataset, dict):
            dataset = {**dataset, "cases": retrieval_cases}
        else:
            dataset = retrieval_cases
        if not _dataset_cases(dataset):
            generation = dataset.get("dataset_generation", {}) if isinstance(dataset, dict) else {}
            controlled_context = None
            # Configured inputs and failed replay generation keep their own
            # outcome. Controlled source checks cannot conceal either failure.
            if (dataset_source == "replay_dataset" and generation.get("ok") is True
                    and generation.get("success_confirmed") is True):
                from eimemory.scheduler.memory_benchmark_context import resolve_memory_benchmark_context

                controlled_context = resolve_memory_benchmark_context(scope=scope)
                if controlled_context.get("ok") is True:
                    from eimemory.evaluation.controlled_memory_benchmark import (
                        build_controlled_memory_benchmark, run_controlled_memory_benchmark,
                    )

                    controlled = build_controlled_memory_benchmark(
                        runtime, scope=controlled_context["scope"],
                        source_ids=controlled_context["source_ids"],
                        stable_before=stable_before,
                        limit=_env_int("EIMEMORY_CONTROLLED_MEMORY_BENCHMARK_CASES",
                                       default=10, minimum=1, maximum=50),
                    )
                    report = run_controlled_memory_benchmark(
                        runtime, controlled, scope=controlled_context["scope"],
                        source_ids=controlled_context["source_ids"],
                    )
                    report = {**report, "configured": False, "dataset_source": "controlled_records",
                              "replay_dataset_generation": generation,
                              "controlled_context": {"channel": controlled_context["channel"],
                                                     "reason": controlled_context["reason"],
                                                     "resolution": controlled_context["resolution"]},
                              "execution_results": execution_results, "execution_counts": execution_counts,
                              "ok": report.get("ok") is True and all(
                                  item.get("evaluation", {}).get("verdict") == "pass"
                                  for item in execution_results)}
                    record = _memory_eval_report_record(report, scope=ScopeRef.from_dict(scope))
                    runtime.store.append(record)
                    return {**report, "persisted": True, "persisted_record_id": record.record_id}
            execution_ok = (generation.get("ok") is not False and all(
                item.get("evaluation", {}).get("verdict") == "pass" for item in execution_results))
            report = {
                "ok": execution_ok,
                "execution_ok": execution_ok,
                "memory_benchmark_status": "not_run",
                "memory_benchmark_accepted": False,
                "passed_threshold": False,
                "retrieval_case_count": 0,
                "configured": configured,
                "execution_results": execution_results,
                "execution_counts": execution_counts,
                "dataset_source": dataset_source,
                "eval_skipped_reason": "memory_eval_dataset_empty",
                "blocked_reason": "memory_eval_dataset_generation_failed" if generation.get("ok") is False
                                  else "memory_eval_dataset_empty",
                "dataset_generation": generation,
            }
            if controlled_context is not None:
                report["controlled_context"] = {
                    "status": "blocked", "reason": controlled_context.get("reason"),
                    "resolution": controlled_context.get("resolution"),
                }
            record = _memory_eval_report_record(report, scope=ScopeRef.from_dict(scope))
            runtime.store.append(record)
            return {**report, "persisted": True, "persisted_record_id": record.record_id}
        report = _json_safe(run_eval(dataset, emit_incidents=True))
        if isinstance(report, dict):
            report = {**report, "memory_benchmark_status": "evaluated",
                      "configured": configured, "dataset_source": dataset_source,
                      "memory_benchmark_accepted": report.get("passed_threshold") is True,
                      "retrieval_case_count": len(retrieval_cases)}
            if dataset_source == "replay_dataset":
                report["dataset_generation"] = dataset["dataset_generation"]
            if execution_results:
                report = {**report, "execution_results": execution_results,
                          "execution_counts": execution_counts,
                          "ok": report.get("ok") is True and all(
                              item.get("evaluation", {}).get("verdict") == "pass" for item in execution_results)}
            record = _memory_eval_report_record(report, scope=ScopeRef.from_dict(scope))
            runtime.store.append(record)
            return {
                **report,
                "persisted": True,
                "persisted_record_id": record.record_id,
            }
        return report
    except Exception as exc:
        return {
            "ok": False,
            "pass_rate": 0.0,
            "passed_threshold": False,
            "eval_skipped_reason": "",
            "error": type(exc).__name__,
            "detail": str(exc),
        }


def _memory_eval_ci_dataset(runtime: Runtime, *, scope: dict) -> tuple[dict[str, Any] | list[Any], bool, str]:
    dataset_path = str(os.environ.get("EIMEMORY_MEMORY_EVAL_DATASET") or "").strip()
    if dataset_path:
        return _load_json_dataset(dataset_path), True, "env"

    root = getattr(getattr(runtime, "store", None), "root", None)
    if root is not None:
        conventional_path = Path(root) / "evaluation" / "memory_eval.json"
        if conventional_path.exists() or conventional_path.is_symlink():
            return _load_json_dataset(str(conventional_path)), True, "conventional_path"

    build_replay_dataset = getattr(runtime, "build_replay_dataset", None)
    if callable(build_replay_dataset):
        replay_report = build_replay_dataset(scope=scope, persist=False)
        if isinstance(replay_report, dict):
            generation_ok = (replay_report.get("ok") is not False
                             and not replay_report.get("error") and not replay_report.get("errors"))
            cases = [dict(case) for case in _dataset_cases(replay_report) if isinstance(case, dict)] if generation_ok else []
            if cases or not generation_ok or replay_report.get("ok") is True:
                return (
                    {
                        "name": "nightly-memory-ci-smoke",
                        "scope": scope,
                        "threshold": 0.0,
                        "seed": [],
                        "cases": cases,
                        "dataset_generation": {
                            "ok": generation_ok,
                            "success_confirmed": replay_report.get("ok") is True,
                            "reason": replay_report.get("blocked_reason") or replay_report.get("reason") or "",
                        },
                    },
                    bool(cases) or not generation_ok,
                    "replay_dataset",
                )

    return {
        "name": "nightly-memory-ci-smoke",
        "scope": scope,
        "threshold": 0.0,
        "seed": [],
        "cases": [],
    }, False, "none"


def _production_recall_dataset(
    runtime: Runtime,
    *,
    scope: dict,
    stable_before: str | None = None,
) -> tuple[dict[str, Any] | list[Any], bool, str, str]:
    per_agent = _per_agent_production_recall_dataset(runtime, scope=scope)
    if per_agent is not None:
        return per_agent
    dataset_path = str(os.environ.get("EIMEMORY_PRODUCTION_RECALL_DATASET") or "").strip()
    if dataset_path:
        return _load_json_dataset(dataset_path), True, "env", "production_recall_dataset_empty"

    conventional_path = _production_recall_conventional_path(runtime)
    if conventional_path is not None:
        return _load_json_dataset(str(conventional_path)), True, "conventional_path", "production_recall_dataset_empty"

    build_dataset = getattr(runtime, "build_production_recall_dataset", None)
    if callable(build_dataset):
        dataset = build_dataset(scope=scope, persist=False)
        return dataset, bool(_dataset_cases(dataset)), "runtime_generated", "production_recall_dataset_empty"

    generated = _production_recall_smoke_dataset(
        runtime,
        scope=scope,
        stable_before=stable_before,
    )
    if _dataset_cases(generated):
        return generated, True, "generated_records", "production_recall_dataset_empty"

    return {
        "name": "nightly-production-recall-smoke",
        "scope": scope,
        "cases": [],
    }, False, "none", "production_recall_dataset_unconfigured"


_SAFE_AGENT_ID = re.compile(r"[A-Za-z0-9_.-]{1,64}")


def _per_agent_production_recall_dataset(
    runtime: Runtime, *, scope: dict,
) -> tuple[dict[str, Any] | list[Any], bool, str, str] | None:
    """Resolve one agent's own production dataset; never a shared path.

    Order: EIMEMORY_PRODUCTION_RECALL_DATASETS (JSON object agent -> path),
    then <root>/evaluation/agents/<agent>/production_recall(.current).json,
    then the agent scope's ready operator/auto-review accepted cases.
    """
    from eimemory.identity import canonical_agent_id

    agent = canonical_agent_id(str((scope or {}).get("agent_id") or "").strip())
    if not _SAFE_AGENT_ID.fullmatch(agent or ""):
        return None
    raw = str(os.environ.get("EIMEMORY_PRODUCTION_RECALL_DATASETS") or "").strip()
    if raw:
        try:
            mapping = json.loads(raw)
        except ValueError as exc:
            raise DatasetUnreadableError("production recall agent dataset mapping is invalid") from exc
        if not isinstance(mapping, dict) or (agent in mapping and not isinstance(mapping[agent], str)):
            raise DatasetUnreadableError("production recall agent dataset mapping is invalid")
        path = str(mapping.get(agent) or "").strip()
        if path:
            return _load_json_dataset(path), True, "agent_env", "production_recall_dataset_empty"
    root = getattr(getattr(runtime, "store", None), "root", None)
    if root is not None:
        base = Path(root) / "evaluation" / "agents" / agent
        pointer = base / "production_recall.current.json"
        if pointer.exists() or pointer.is_symlink():
            return (_load_json_dataset(str(_resolve_production_recall_dataset_pointer(pointer))), True,
                    "agent_conventional_path", "production_recall_dataset_empty")
        candidate = base / "production_recall.json"
        if candidate.exists() or candidate.is_symlink():
            return _load_json_dataset(str(candidate)), True, "agent_conventional_path", "production_recall_dataset_empty"
    try:
        from eimemory.evaluation.production_query_dataset import build_production_query_dataset

        built = build_production_query_dataset(runtime, scope=scope)
    except Exception:  # noqa: BLE001 - absence of accepted cases is not an error
        return None
    if built.get("ready") is True and _dataset_cases(built.get("dataset") or {}):
        return built["dataset"], True, "agent_accepted_cases", "production_recall_dataset_empty"
    if (built.get("ok") is True and built.get("ready") is False
            and isinstance(built.get("dataset"), dict)
            and isinstance(built.get("progress"), dict)
            and not str(os.environ.get("EIMEMORY_PRODUCTION_RECALL_DATASET") or "").strip()
            and _production_recall_conventional_path(runtime) is None
            and _has_verified_pending_production_query(runtime, scope=scope)):
        # An authenticated natural capture awaiting independent labels is a
        # strict evidence wait. Do not substitute another agent's dataset or
        # turn partial accepted cases into an executable/accepted dataset.
        return ({**built["dataset"], "cases": [], "dataset_progress": dict(built["progress"])},
                False, "agent_accepted_cases_incomplete", "recall_quality_evidence_incomplete")
    return None


def _has_verified_pending_production_query(runtime: Runtime, *, scope: dict) -> bool:
    from eimemory.adapters.runtime.channel import (
        SUPPORTED_RUNTIME_CHANNELS, resolve_channel_scope, runtime_channel_from_scope,
    )
    from eimemory.evaluation.production_query_dataset import (
        pending_production_query_capture_validation_error,
    )

    requested_channel = runtime_channel_from_scope(scope)
    workspace = str(scope.get("workspace_id") or "")
    if "::channel::" in workspace and (not requested_channel or workspace.count("::channel::") != 1):
        return False
    channels = [requested_channel] if requested_channel else sorted(SUPPORTED_RUNTIME_CHANNELS)
    for channel in channels:
        exact = ScopeRef.from_dict(resolve_channel_scope(channel, scope))
        pending = runtime.store.list_records_by_meta_value(
            kinds=["evaluation_packet"], scope=exact,
            meta_key="report_type", meta_value="production_recall_pending_case",
            status="active", limit=500,
        ) or []
        if any(not pending_production_query_capture_validation_error(
                runtime, record, exact_scope=exact, channel=channel) for record in pending):
            return True
    return False


def _production_recall_conventional_path(runtime: Runtime) -> Path | None:
    root = getattr(getattr(runtime, "store", None), "root", None)
    if root is None:
        return None
    pointer = Path(root) / "evaluation" / "production_recall.current.json"
    if pointer.exists() or pointer.is_symlink():
        return _resolve_production_recall_dataset_pointer(pointer)
    for relative in (
        Path("evaluation") / "production_recall.json",
        Path("eval") / "production_recall.json",
        Path("production_recall.json"),
    ):
        candidate = Path(root) / relative
        if candidate.exists() or candidate.is_symlink():
            return candidate
    return None


def _resolve_production_recall_dataset_pointer(pointer: Path) -> Path:
    try:
        metadata = pointer.lstat()
        geteuid = getattr(os, "geteuid", None)
        trusted_uids = {0, int(geteuid())} if callable(geteuid) else set()
        if (
            pointer.is_symlink()
            or not stat.S_ISREG(metadata.st_mode)
            or (trusted_uids and int(metadata.st_uid) not in trusted_uids)
            or stat.S_IMODE(metadata.st_mode) & 0o022
            or int(metadata.st_nlink) != 1
            or metadata.st_size <= 0
            or metadata.st_size > 4096
        ):
            raise DatasetUnreadableError("production recall dataset pointer is untrusted")
        payload = json.loads(pointer.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise DatasetUnreadableError("production recall dataset pointer is unreadable") from exc
    digest = str(payload.get("digest") or "").lower() if isinstance(payload, dict) else ""
    relative_path = str(payload.get("relative_path") or "") if isinstance(payload, dict) else ""
    size = payload.get("size") if isinstance(payload, dict) else None
    expected_relative = f"production_recall.datasets/production_recall.{digest}.json"
    if (
        not isinstance(payload, dict)
        or set(payload) != {"schema", "digest", "relative_path", "size"}
        or payload.get("schema") != PRODUCTION_QUERY_DATASET_POINTER_SCHEMA
        or len(digest) != 64
        or any(character not in "0123456789abcdef" for character in digest)
        or relative_path != expected_relative
        or isinstance(size, bool)
        or not isinstance(size, int)
        or not 0 < size <= MAX_PRODUCTION_RECALL_DATASET_BYTES
    ):
        raise DatasetUnreadableError("production recall dataset pointer is invalid")
    target = pointer.parent / Path(relative_path)
    try:
        target_metadata = target.lstat()
        if target.is_symlink() or not stat.S_ISREG(target_metadata.st_mode) or target_metadata.st_size != size:
            raise DatasetUnreadableError("production recall dataset pointer target is untrusted")
        raw = target.read_bytes()
    except OSError as exc:
        raise DatasetUnreadableError("production recall dataset pointer target is unreadable") from exc
    if len(raw) != size or sha256(raw).hexdigest() != digest:
        raise DatasetUnreadableError("production recall dataset pointer digest mismatch")
    return target


def _indexed_record(store: Any, record_id: str) -> bool:
    conn = locked_connection(store)
    if conn is None:
        return True
    try:
        row = conn.execute(
            "SELECT 1 FROM recall_index WHERE record_id=? LIMIT 1",
            (record_id,),
        ).fetchone()
    except Exception:
        return True
    return row is not None


def _record_updated_at(record: Any) -> str:
    time_ref = getattr(record, "time", None)
    return str(getattr(time_ref, "updated_at", "") or "")


def _same_canonical_scope(left: ScopeRef, right: ScopeRef) -> bool:
    """Exact scope match, treating a renamed agent's legacy id as the canonical one.

    Reads for the canonical agent fan out to its legacy partition, so a
    legacy-scoped record is a valid known item for the canonical agent.
    """
    from dataclasses import replace as _replace

    from eimemory.identity import canonical_agent_id

    if left == right:
        return True
    return _replace(left, agent_id=canonical_agent_id(left.agent_id)) == _replace(
        right, agent_id=canonical_agent_id(right.agent_id))


def _production_recall_smoke_dataset(
    runtime: Runtime,
    *,
    scope: dict,
    stable_before: str | None = None,
) -> dict[str, Any]:
    store = getattr(runtime, "store", None)
    list_records = getattr(store, "list_records", None)
    if not callable(list_records):
        return {
            "name": "nightly-production-recall-smoke",
            "evaluation_contract": "known_item_smoke.v1",
            "scope": scope,
            "cases": [],
        }
    target_scope = ScopeRef.from_dict(scope)
    cases = []
    seen_queries: set[str] = set()
    ambiguous_queries: set[str] = set()
    page_size = 200
    # A cutoff has to walk past same-run writes to reach already indexed items.
    scan_limit = 8_000 if stable_before else 2_000
    # The scope filter fans out to a renamed agent's legacy partition; those
    # rows are skipped above, so widen the budget to reach exact-scope items.
    from eimemory.identity import HONGTU_AGENT_ID, legacy_agent_ids

    if target_scope.agent_id == HONGTU_AGENT_ID and legacy_agent_ids():
        scan_limit = 40_000
    for offset in range(0, scan_limit, page_size):
        records = list_records(
            kinds=["memory", "multimodal_memory", "knowledge_page", "claim_card"],
            scope=scope,
            status="active",
            limit=page_size,
            offset=offset,
        )
        for record in records:
            # Known items must be exact-scope: cases run with exact_scope_only,
            # so a legacy-alias record could never be retrieved (MRR 0).
            if record.scope != target_scope:
                continue
            updated_at = _record_updated_at(record)
            if stable_before and (not updated_at or updated_at >= stable_before):
                continue
            if stable_before and not _indexed_record(store, record.record_id):
                continue
            document = build_recall_index_document(record)
            if (
                document.lane not in {"primary", "knowledge"}
                or document.visibility != "default"
                or document.source_class in {"agent_outcome", "tool_call", "diagnostic", "deployment"}
                or document.projection_type == "operational_knowledge"
                or is_outcome_pollution_record(record)
                # Default recall excludes memory types routed to blocked lanes
                # (auto-feedback reflections, acceptance event traces, ...)
                # before scoring; a known item must be one recall may return.
                or default_recall_blocked_lane(
                    business_metadata(record.meta), record.content, record.provenance
                )
            ):
                continue
            query = _first_text(record.summary, _record_content_text(record), record.title)
            if not query:
                continue
            bounded_query = query[:160]
            query_key = " ".join(bounded_query.casefold().split())
            if not query_key:
                continue
            if query_key in seen_queries:
                # A known item must be identifiable: a query shared by another
                # record cannot say which one is "expected". Drop both.
                ambiguous_queries.add(query_key)
                cases = [case for case in cases if case.get("_query_key") != query_key]
                continue
            seen_queries.add(query_key)
            # A known-item case must request the view in which its target is
            # eligible; digest pages remain suppressed for ordinary queries.
            page_type = str(business_metadata(record.meta).get("page_type") or record.content.get("page_type") or "").strip().lower()
            digest_context = (
                {"include_digest_pages": True}
                if record.kind == "knowledge_page" and (
                    page_type in {"digest", "synthesis"}
                    or record.source == "eimemory.knowledge.synthesis"
                ) else {}
            )
            cases.append(
                {
                    "_query_key": query_key,
                    "case_id": f"generated-{record.record_id}",
                    "query": bounded_query,
                    "expected_record_ids": [record.record_id],
                    "topk": 5,
                    "scope": scope,
                    "task_context": {
                        **digest_context,
                        "exact_scope_only": True,
                        "source_ids": [record.source_id],
                        # Keep smoke precision/noise honest: do not score active rules as candidates.
                        "kinds": ["memory", "multimodal_memory", "knowledge_page", "claim_card"],
                    },
                }
            )
            # Finish the page so a later record sharing a selected query is
            # still seen and the ambiguous case dropped; trim afterwards.
        if len(cases) >= MIN_QUALITY_GATE_SAMPLES or len(records) < page_size:
            break
    for case in cases:
        case.pop("_query_key", None)
    cases = cases[:MIN_QUALITY_GATE_SAMPLES] if len(cases) > MIN_QUALITY_GATE_SAMPLES else cases
    return {
        "name": "nightly-production-recall-smoke",
        "evaluation_contract": "known_item_smoke.v1",
        "scope": scope,
        "cases": cases,
    }


def _record_content_text(record: RecordEnvelope) -> str:
    content = record.content if isinstance(record.content, dict) else {}
    return _first_text(content.get("text"), content.get("summary"), content.get("detail"))


def load_json_dataset_with_evidence(
    path: str,
) -> tuple[dict[str, Any] | list[Any], dict[str, Any]]:
    """Read one trusted JSON dataset and bind evidence to the opened fd."""

    try:
        candidate = Path(path).expanduser()
        if not candidate.is_absolute():
            candidate = candidate.absolute()
    except (OSError, RuntimeError) as exc:
        raise DatasetUnreadableError(
            "production recall dataset path is unavailable"
        ) from exc
    if candidate.is_symlink():
        raise DatasetUnreadableError("production recall dataset must not be a symlink")
    geteuid = getattr(os, "geteuid", None)
    trusted_uids = {0, int(geteuid())} if callable(geteuid) else set()
    parent = candidate.parent
    parent_lstat = _validate_dataset_parent_chain(parent, trusted_uids=trusted_uids)
    flags = (os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
             | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    parent_descriptor: int | None = None
    windows_identity_before: tuple[int, int] | None = None
    try:
        if os.open in getattr(os, "supports_dir_fd", set()):
            parent_descriptor = os.open(
                parent,
                os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
                | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
            )
            descriptor = os.open(candidate.name, flags, dir_fd=parent_descriptor)
        else:
            descriptor = os.open(candidate, flags)
        with os.fdopen(descriptor, "rb", closefd=True) as handle:
            metadata = os.fstat(handle.fileno())
            if not stat.S_ISREG(metadata.st_mode):
                raise DatasetUnreadableError("production recall dataset must be a regular file")
            if trusted_uids and int(metadata.st_uid) not in trusted_uids:
                raise DatasetUnreadableError("production recall dataset owner is not trusted")
            if os.name != "nt" and metadata.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
                raise DatasetUnreadableError(
                    "production recall dataset must not be group/world writable"
                )
            if int(metadata.st_size) > MAX_PRODUCTION_RECALL_DATASET_BYTES:
                raise DatasetUnreadableError("production recall dataset exceeds size limit")
            if _requires_windows_handle_verification():
                windows_identity_before = _windows_file_identity(handle.fileno(), candidate)
            raw = handle.read(MAX_PRODUCTION_RECALL_DATASET_BYTES + 1)
            if _requires_windows_handle_verification():
                windows_identity_after = _windows_file_identity(handle.fileno(), candidate)
                if (
                    windows_identity_before is not None
                    and windows_identity_after is not None
                    and windows_identity_after != windows_identity_before
                ):
                    raise DatasetUnreadableError(
                        "production recall dataset changed during Windows handle read"
                    )
        if parent_descriptor is not None:
            opened_parent = os.fstat(parent_descriptor)
            if (int(opened_parent.st_dev), int(opened_parent.st_ino)) != (
                int(parent_lstat.st_dev), int(parent_lstat.st_ino)
            ):
                raise DatasetUnreadableError(
                    "production recall dataset parent changed during open"
                )
        else:
            parent_after = parent.lstat()
            if (int(parent_after.st_dev), int(parent_after.st_ino)) != (
                int(parent_lstat.st_dev), int(parent_lstat.st_ino)
            ):
                raise DatasetUnreadableError(
                    "production recall dataset parent changed during open"
                )
    finally:
        if parent_descriptor is not None:
            os.close(parent_descriptor)
    if len(raw) > MAX_PRODUCTION_RECALL_DATASET_BYTES:
        raise DatasetUnreadableError("production recall dataset exceeds size limit")
    from eimemory.core.strict_json import loads as strict_json_loads

    dataset = strict_json_loads(raw, max_bytes=MAX_PRODUCTION_RECALL_DATASET_BYTES, max_depth=64)
    if isinstance(dataset, (dict, list)):
        if (
            _requires_windows_handle_verification()
            and windows_identity_before is None
            and isinstance(dataset, dict)
            and str(dataset.get("dataset_kind") or "") == "production"
        ):
            raise DatasetUnreadableError(
                "production recall dataset Windows handle identity is unavailable"
            )
        digest = sha256(raw).hexdigest()
        canonical_source: Any = dataset
        if isinstance(dataset, dict):
            canonical_source = {
                key: value
                for key, value in dataset.items()
                if key not in {"_secure_dataset_evidence", "secure_dataset_evidence"}
            }
        canonical_digest = sha256(
            json.dumps(
                canonical_source,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        return dataset, {
            "schema": "secure_dataset_fingerprint.v1",
            "sha256": digest,
            "digest": digest,
            "size": len(raw),
            "device": int(metadata.st_dev),
            "inode": int(metadata.st_ino),
            "canonical_digest": canonical_digest,
        }
    raise ValueError("dataset must be a JSON object or list")


def _overflow_uid() -> int:
    try:
        return int(Path("/proc/sys/kernel/overflowuid").read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return 65534


def _in_user_namespace() -> bool:
    """True when uid mapping is partial (systemd PrivateTmp/PrivateUsers in user units)."""
    try:
        lines = [line.split() for line in Path("/proc/self/uid_map").read_text(encoding="ascii").splitlines() if line.strip()]
    except OSError:
        return False
    return lines != [["0", "0", "4294967295"]]


def _dataset_eimemory_root() -> Path | None:
    raw = str(os.environ.get("EIMEMORY_ROOT") or "").strip()
    if not raw:
        try:
            from eimemory.identity import _settings_text

            raw = _settings_text("root")
        except Exception:  # noqa: BLE001 - settings are optional
            raw = ""
    if not raw:
        return None
    try:
        return Path(raw).expanduser().absolute()
    except (OSError, RuntimeError):
        return None


def _sandbox_ancestor_owner_ok(current: Path, metadata: os.stat_result, *, eimemory_root: Path | None) -> bool:
    """Accept an unmapped owner only on system ancestors strictly above the root.

    Inside a user-namespace sandbox, host-root-owned directories (``/``,
    ``/var`` ...) appear owned by the kernel overflow uid. Such an ancestor is
    accepted only when (a) we are actually in a user namespace, (b) the owner is
    exactly the overflow uid, (c) it is a strict ancestor of the configured
    eimemory root, and (d) it is not group/world-writable unless sticky. The
    root itself and everything below keep the strict trusted-owner rule.
    """
    if os.name == "nt" or eimemory_root is None:
        return False
    if int(metadata.st_uid) != _overflow_uid() or not _in_user_namespace():
        return False
    try:
        if current == eimemory_root or not eimemory_root.is_relative_to(current):
            return False
    except ValueError:
        return False
    writable = metadata.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
    return not writable or bool(metadata.st_mode & stat.S_ISVTX)


def _validate_dataset_parent_chain(
    parent: Path, *, trusted_uids: set[int], eimemory_root: Path | None = None,
) -> os.stat_result:
    if eimemory_root is None:
        eimemory_root = _dataset_eimemory_root()
    current = parent
    immediate: os.stat_result | None = None
    while True:
        metadata = current.lstat()
        if immediate is None:
            immediate = metadata
        file_attributes = int(getattr(metadata, "st_file_attributes", 0) or 0)
        if (
            stat.S_ISLNK(metadata.st_mode)
            or file_attributes & int(getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
            or not stat.S_ISDIR(metadata.st_mode)
        ):
            raise DatasetUnreadableError(
                "production recall dataset parent chain must contain trusted directories only"
            )
        if trusted_uids and int(metadata.st_uid) not in trusted_uids and not _sandbox_ancestor_owner_ok(
            current, metadata, eimemory_root=eimemory_root
        ):
            raise DatasetUnreadableError(
                "production recall dataset parent owner is not trusted"
            )
        if os.name != "nt" and metadata.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            if not bool(metadata.st_mode & stat.S_ISVTX):
                raise DatasetUnreadableError(
                    "production recall dataset parent must not be group/world writable"
                )
        ancestor = current.parent
        if ancestor == current:
            break
        current = ancestor
    if immediate is None:  # pragma: no cover - every absolute path has a parent
        raise DatasetUnreadableError("production recall dataset parent is unavailable")
    return immediate


def _requires_windows_handle_verification() -> bool:
    return os.name == "nt"


def _windows_file_identity(descriptor: int, expected_path: Path) -> tuple[int, int] | None:
    """Return a stable Windows volume/file identity bound to the open handle."""

    if os.name != "nt":
        return None
    try:
        import ctypes
        import msvcrt
        from ctypes import wintypes

        class _FileInformation(ctypes.Structure):
            _fields_ = [
                ("dwFileAttributes", wintypes.DWORD),
                ("ftCreationTime", wintypes.FILETIME),
                ("ftLastAccessTime", wintypes.FILETIME),
                ("ftLastWriteTime", wintypes.FILETIME),
                ("dwVolumeSerialNumber", wintypes.DWORD),
                ("nFileSizeHigh", wintypes.DWORD),
                ("nFileSizeLow", wintypes.DWORD),
                ("nNumberOfLinks", wintypes.DWORD),
                ("nFileIndexHigh", wintypes.DWORD),
                ("nFileIndexLow", wintypes.DWORD),
            ]

        handle = wintypes.HANDLE(msvcrt.get_osfhandle(descriptor))
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        final_name = ctypes.create_unicode_buffer(32_768)
        length = kernel32.GetFinalPathNameByHandleW(
            handle, final_name, len(final_name), 0
        )
        if not length or length >= len(final_name):
            return None
        final_path = final_name.value
        if final_path.startswith("\\\\?\\UNC\\"):
            final_path = "\\\\" + final_path[8:]
        elif final_path.startswith("\\\\?\\"):
            final_path = final_path[4:]
        expected = os.path.normcase(os.path.abspath(os.path.realpath(expected_path)))
        if os.path.normcase(os.path.abspath(final_path)) != expected:
            raise DatasetUnreadableError(
                "production recall dataset final Windows path changed"
            )
        information = _FileInformation()
        if not kernel32.GetFileInformationByHandle(handle, ctypes.byref(information)):
            return None
        if int(information.dwFileAttributes) & 0x400:
            raise DatasetUnreadableError(
                "production recall dataset must not be a Windows reparse point"
            )
        file_index = (int(information.nFileIndexHigh) << 32) | int(information.nFileIndexLow)
        return int(information.dwVolumeSerialNumber), file_index
    except ValueError:
        raise
    except (AttributeError, ImportError, OSError):
        return None


def _load_json_dataset(path: str) -> dict[str, Any] | list[Any]:
    dataset, evidence = load_json_dataset_with_evidence(path)
    if isinstance(dataset, dict):
        return {**dataset, "_secure_dataset_evidence": evidence}
    return {
        "schema": "diagnostic_list_v1",
        "dataset_kind": "diagnostic",
        "cases": list(dataset),
        "_secure_dataset_evidence": evidence,
    }


def _dataset_cases(dataset: Any) -> list[Any]:
    if isinstance(dataset, list):
        return list(dataset)
    if isinstance(dataset, dict):
        raw_cases = dataset.get("cases") or dataset.get("samples") or []
        return list(raw_cases) if isinstance(raw_cases, list) else []
    return []


def _memory_eval_report_record(report: dict[str, Any], *, scope: ScopeRef) -> RecordEnvelope:
    name = str(report.get("name") or "memory_eval_ci")
    not_run = report.get("memory_benchmark_status") == "not_run"
    pass_rate = None if not_run else float(report.get("pass_rate") or 0.0)
    fail_count = int(report.get("fail_count") or 0)
    summary = (f"Memory eval CI {name}: not run; no retrieval cases."
               if not_run else f"Memory eval CI {name}: pass_rate={pass_rate:.3f}, failures={fail_count}.")
    return RecordEnvelope.create(
        kind="reflection",
        title=f"Memory eval CI: {name}",
        summary=summary,
        detail=summary,
        content={"report": _json_safe(report)},
        tags=["memory-eval-ci", "nightly"],
        source="eimemory.memory_eval_ci",
        scope=scope,
        meta={
            "report_type": "memory_eval_ci",
            "name": name,
            "pass_rate": pass_rate,
            "passed_threshold": bool(report.get("passed_threshold")),
            "memory_benchmark_status": report.get("memory_benchmark_status", "evaluated"),
            "fail_count": fail_count,
            "incident_count": len(report.get("incident_record_ids") or []),
        },
    )


def _run_external_collection(
    runtime: Runtime,
    *,
    scope: dict,
    limit: int,
    fetch_text: Callable[[str], str] | None,
) -> dict[str, Any]:
    reports: list[dict[str, Any]] = []
    remaining = max(0, int(limit))
    errors: list[dict[str, Any]] = []
    all_candidates: list[dict[str, Any]] = []
    runtime_persisted_counts = {
        "candidate_count": 0,
        "rejected_count": 0,
        "quarantined_count": 0,
        "written_count": 0,
        "skipped_existing_count": 0,
    }
    source_count = 0
    fetched_item_count = 0

    for source_kind in ("news", "rss", "url", "paper"):
        if remaining <= 0:
            break
        report = _collect_external_source_kind(
            runtime,
            source_kind=source_kind,
            limit=remaining,
            fetch_text=fetch_text,
            scope=scope,
        )
        reports.append(report)
        source_count += int(report.get("source_count") or 0)
        remaining -= int(report.get("source_count") or 0)
        fetched_item_count += int(report.get("item_count") or 0)
        errors.extend(_collection_errors(report))
        if report.pop("_runtime_persisted", False):
            for key in runtime_persisted_counts:
                runtime_persisted_counts[key] += int(report.get(key) or 0)
        else:
            all_candidates.extend(_candidates_from_collection_report(report))

    persist_report = _persist_external_candidates(runtime, scope=scope, candidates=all_candidates, limit=limit)
    errors.extend(persist_report["errors"])
    error_count = len(errors)
    upstream_block_count = sum(
        1 for item in errors if isinstance(item, dict) and item.get("error") == "fetch blocked"
    )
    upstream_fetch_error_count = sum(
        1
        for item in errors
        if isinstance(item, dict) and item.get("error") in {"fetch blocked", "fetch failed"}
    )
    return {
        "ok": error_count == 0,
        "execution_ok": error_count == upstream_fetch_error_count,
        "upstream_block_count": upstream_block_count,
        "upstream_fetch_error_count": upstream_fetch_error_count,
        "source_count": source_count,
        "fetched_item_count": fetched_item_count,
        "candidate_count": runtime_persisted_counts["candidate_count"] + persist_report["candidate_count"],
        "rejected_count": runtime_persisted_counts["rejected_count"] + persist_report["rejected_count"],
        "quarantined_count": runtime_persisted_counts["quarantined_count"] + persist_report["quarantined_count"],
        "written_count": runtime_persisted_counts["written_count"] + persist_report["written_count"],
        "skipped_existing_count": runtime_persisted_counts["skipped_existing_count"]
        + persist_report["skipped_existing_count"],
        "error_count": error_count,
        "errors": errors,
        "source_reports": reports,
        "_candidate_records": persist_report["candidate_records"],
    }


def _promote_news_rss_source_candidates(runtime: Runtime, *, scope: dict) -> dict[str, Any]:
    records = runtime.store.list_records(kinds=["source_candidate"], scope=scope, status="candidate", limit=500)
    promoted_source_ids: list[str] = []
    skipped_count = 0
    error_count = 0
    errors: list[dict[str, Any]] = []
    existing_uris = {
        str(source.uri or "").strip()
        for source in runtime.sources.list_sources(enabled=None)
        if str(source.uri or "").strip()
    }
    for record in records:
        proposal = record.content.get("proposal") if isinstance(record.content.get("proposal"), dict) else {}
        source_kind = str(proposal.get("source_kind") or record.meta.get("source_kind") or "").strip().lower()
        source_family = str((proposal.get("metadata") or {}).get("source_family") or record.meta.get("source_family") or "")
        uri = str(proposal.get("uri") or record.meta.get("source_uri") or "").strip()
        tags = {str(tag).lower() for tag in (proposal.get("tags") or record.tags or [])}
        is_news_rss = source_kind == "rss" and ("news" in tags or source_family == "news_rss")
        if not is_news_rss or not uri:
            skipped_count += 1
            continue
        if uri in existing_uris:
            skipped_count += 1
            continue
        try:
            source = runtime.sources.add_source(
                {
                    "source_kind": "rss",
                    "title": str(proposal.get("title") or record.title or "News RSS"),
                    "uri": uri,
                    "tags": sorted({"news", "rss", "auto-promoted", *tags}),
                    "enabled": True,
                    "metadata": {
                        "frequency": "daily",
                        "max_items": int((proposal.get("metadata") or {}).get("max_items") or 10),
                        "source_family": "news_rss",
                        "promoted_from_record_id": record.record_id,
                    },
                }
            )
            existing_uris.add(uri)
            promoted_source_ids.append(source.source_id)
        except Exception as exc:
            error_count += 1
            errors.append({"record_id": record.record_id, "error": type(exc).__name__, "detail": str(exc)})
    return {
        "ok": error_count == 0,
        "scanned_count": len(records),
        "promoted_count": len(promoted_source_ids),
        "skipped_count": skipped_count,
        "error_count": error_count,
        "errors": errors,
        "promoted_source_ids": promoted_source_ids,
    }


def _collect_external_source_kind(
    runtime: Runtime,
    *,
    source_kind: str,
    limit: int,
    fetch_text: Callable[[str], str] | None,
    scope: dict,
) -> dict[str, Any]:
    collect = getattr(runtime, "collect_external_sources", None)
    if collect is None:
        return {
            "ok": False,
            "source_kind": source_kind,
            "source_count": 0,
            "item_count": 0,
            "results": [],
            "error": "collect_external_sources_unavailable",
        }
    kwargs: dict[str, Any] = {
        "source_kind": source_kind,
        "limit": limit,
        "fetch": True,
    }
    if fetch_text is not None:
        kwargs["fetch_text"] = fetch_text

    try:
        report = _json_safe(collect(**{**kwargs, "scope": scope, "persist": True}))
        if isinstance(report, dict):
            report["_runtime_persisted"] = True
        return report
    except TypeError as exc:
        if "scope" not in str(exc) and "persist" not in str(exc) and "unexpected keyword" not in str(exc):
            return _collection_exception_report(source_kind, exc)
    except Exception as exc:
        return _collection_exception_report(source_kind, exc)

    try:
        return _json_safe(collect(**kwargs))
    except Exception as exc:
        return _collection_exception_report(source_kind, exc)


def _persist_external_candidates(
    runtime: Runtime,
    *,
    scope: dict,
    candidates: list[dict[str, Any]],
    limit: int,
) -> dict[str, Any]:
    accepted: list[dict[str, Any]] = []
    seen_fingerprints: set[str] = set()
    candidate_count = 0
    rejected_count = 0
    quarantined_count = 0
    for candidate in candidates:
        decision = str(candidate.get("decision") or "").strip().lower()
        if decision == "candidate":
            fingerprint = str(candidate.get("fingerprint") or "")
            if fingerprint in seen_fingerprints:
                rejected_count += 1
                continue
            seen_fingerprints.add(fingerprint)
            candidate_count += 1
            if len(accepted) < limit:
                accepted.append(candidate)
        elif decision == "quarantined":
            quarantined_count += 1
        else:
            rejected_count += 1

    written_count = 0
    skipped_existing_count = 0
    errors: list[dict[str, Any]] = []
    candidate_records = []
    for record in candidates_to_records(accepted, scope):
        try:
            existing = runtime.store.get_by_id(record.record_id, scope=record.scope)
            if existing is not None and existing.status != "candidate":
                skipped_existing_count += 1
                continue
            runtime.store.append(record)
            written_count += 1
            candidate_records.append(record)
        except Exception as exc:
            errors.append({"record_id": record.record_id, "error": type(exc).__name__, "detail": str(exc)})

    return {
        "candidate_count": candidate_count,
        "rejected_count": rejected_count,
        "quarantined_count": quarantined_count,
        "written_count": written_count,
        "skipped_existing_count": skipped_existing_count,
        "errors": errors,
        "candidate_records": candidate_records,
    }


def _run_paper_candidate_promotion(
    runtime: Runtime,
    *,
    scope: dict,
    candidate_records: list[Any],
) -> dict[str, Any]:
    promote_collected = getattr(runtime, "promote_collected_paper_candidates", None)
    if promote_collected is not None:
        try:
            report = _json_safe(promote_collected(scope=scope, limit=100, auto=True))
            errors = list(report.get("errors") or [])
            error_count = max(int(report.get("error_count") or 0), len(errors))
            return {
                "ok": bool(report.get("ok", True)) and error_count == 0,
                "attempted_count": int(report.get("scanned") or 0),
                "promoted_count": int(report.get("promoted") or 0),
                "skipped_count": int(report.get("skipped") or 0),
                "error_count": error_count,
                "errors": errors,
                "reports": report.get("promoted_reports") or [],
                "reasons": dict(report.get("reasons") or {}),
                "promotion_skipped_reason": "",
            }
        except Exception as exc:
            return {
                "ok": False,
                "attempted_count": 0,
                "promoted_count": 0,
                "skipped_count": 0,
                "error_count": 1,
                "errors": [{"error": type(exc).__name__, "detail": str(exc)}],
                "reports": [],
                "reasons": {},
                "promotion_skipped_reason": "",
            }

    promote = getattr(runtime, "promote_paper_candidate", None)
    if promote is None:
        return _paper_promotion_skipped("promote_paper_candidate_unavailable")

    paper_candidates = [
        record
        for record in candidate_records
        if str(record.meta.get("source_kind") or record.content.get("source_kind") or "").strip().lower() in {"paper", "url"}
    ]
    if not paper_candidates:
        return _paper_promotion_skipped("no_paper_candidates")

    reports: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    promoted_count = 0
    skipped_count = 0
    for record in paper_candidates:
        try:
            report = _json_safe(promote(record, scope=scope))
        except Exception as exc:
            errors.append({"record_id": record.record_id, "error": type(exc).__name__, "detail": str(exc)})
            continue
        reports.append(report)
        if report.get("ok"):
            promoted_count += 1
        else:
            skipped_count += 1

    return {
        "ok": not errors,
        "attempted_count": len(paper_candidates),
        "promoted_count": promoted_count,
        "skipped_count": skipped_count,
        "error_count": len(errors),
        "errors": errors,
        "reports": reports,
        "promotion_skipped_reason": "",
    }


def _paper_promotion_skipped(reason: str) -> dict[str, Any]:
    return {
        "ok": True,
        "attempted_count": 0,
        "promoted_count": 0,
        "skipped_count": 0,
        "error_count": 0,
        "errors": [],
        "reports": [],
        "reasons": {},
        "promotion_skipped_reason": reason,
    }


def _run_operational_projection(runtime: Runtime, *, scope: dict) -> dict[str, Any]:
    project = getattr(runtime, "project_operational_knowledge", None)
    if project is None:
        return {
            "ok": False,
            "projected_count": 0,
            "skipped_count": 0,
            "projection_skipped_reason": "project_operational_knowledge_unavailable",
        }
    try:
        report = _json_safe(project(scope=scope, limit=100))
        return {
            "ok": bool(report.get("ok", True)),
            "scanned_count": int(report.get("scanned_count") or 0),
            "projected_count": int(report.get("projected_count") or 0),
            "skipped_count": int(report.get("skipped_count") or 0),
            "projected_ids": list(report.get("projected_ids") or []),
            "skipped": list(report.get("skipped") or []),
            "projection_skipped_reason": "",
        }
    except Exception as exc:
        return {
            "ok": False,
            "scanned_count": 0,
            "projected_count": 0,
            "skipped_count": 0,
            "projected_ids": [],
            "skipped": [],
            "error": type(exc).__name__,
            "detail": str(exc),
            "projection_skipped_reason": "",
        }


def _run_source_discovery(runtime: Runtime, *, scope: dict) -> dict[str, Any]:
    discover = getattr(runtime, "discover_sources", None)
    if discover is None:
        return {
            "ok": True,
            "proposal_count": 0,
            "approve_count": 0,
            "needs_review_count": 0,
            "persisted_count": 0,
            "skipped_existing_count": 0,
            "discovery_skipped_reason": "discover_sources_unavailable",
        }
    try:
        report = _json_safe(discover(scope=scope, persist=True))
        return {
            "ok": bool(report.get("ok", True)),
            "proposal_count": int(report.get("proposal_count") or 0),
            "approve_count": int(report.get("approve_count") or 0),
            "needs_review_count": int(report.get("needs_review_count") or 0),
            "persisted_count": len(report.get("persisted_record_ids") or []),
            "persisted_record_ids": list(report.get("persisted_record_ids") or []),
            "skipped_existing_count": int(report.get("skipped_existing_count") or 0),
            "discovery_skipped_reason": "",
        }
    except Exception as exc:
        return {
            "ok": False,
            "proposal_count": 0,
            "approve_count": 0,
            "needs_review_count": 0,
            "persisted_count": 0,
            "persisted_record_ids": [],
            "skipped_existing_count": 0,
            "error": type(exc).__name__,
            "detail": str(exc),
            "discovery_skipped_reason": "",
        }


def _run_rule_evolution(
    runtime: Runtime,
    *,
    scope: dict,
    replay_datasets: dict[str, list[dict]],
) -> dict[str, Any]:
    evolve = getattr(runtime, "run_rule_evolution", None)
    if evolve is None:
        return {
            "ok": False,
            "candidate_count": 0,
            "promoted_count": 0,
            "replay_count": 0,
            "created_rule_count": 0,
            "persisted": False,
            "persisted_record_id": "",
            "evolution_skipped_reason": "run_rule_evolution_unavailable",
        }
    try:
        report = _json_safe(
            evolve(
                scope=scope,
                apply=True,
                min_roi=0.0,
                replay_datasets=replay_datasets,
                persist_report=True,
            )
        )
        record_ids = report.get("record_ids") if isinstance(report.get("record_ids"), dict) else {}
        return {
            "ok": bool(report.get("ok", True)),
            "candidate_count": int(report.get("candidate_count") or 0),
            "promoted_count": int(report.get("promoted_count") or 0),
            "replay_count": int(report.get("replay_count") or 0),
            "created_rule_count": len(record_ids.get("created_rules") or []),
            "promotion_candidate_count": len(record_ids.get("promotion_candidates") or []),
            "replayed_rule_ids": list(report.get("replayed_rule_ids") or []),
            "persisted": bool(report.get("persisted")),
            "persisted_record_id": str(report.get("persisted_record_id") or ""),
            "evolution_skipped_reason": "",
        }
    except Exception as exc:
        return {
            "ok": False,
            "candidate_count": 0,
            "promoted_count": 0,
            "replay_count": 0,
            "created_rule_count": 0,
            "promotion_candidate_count": 0,
            "replayed_rule_ids": [],
            "persisted": False,
            "persisted_record_id": "",
            "error": type(exc).__name__,
            "detail": str(exc),
            "evolution_skipped_reason": "",
        }


def _capability_v3_profile_key() -> str:
    """Return the explicitly deployed profile selector, never a built-in list."""

    from eimemory.governance.l5.native_assessment import effective_l5_profile
    return effective_l5_profile()


def _run_native_l5_assessment(runtime: Runtime, *, scope: dict, loop_id: str) -> dict[str, Any]:
    from eimemory.governance.l5.native_assessment import run_native_l5_assessment
    if not _env_bool("EIMEMORY_L5_LOOP_ENABLED", default=False):
        return {"ok": True, "execution_ok": True, "enabled": False,
                "status": "not_configured", "control_plane_ok": False,
                "product_l5_complete": False, "archive_verified": False,
                "reason": "native_l5_not_enabled"}
    return run_native_l5_assessment(runtime, scope=scope, loop_id=loop_id,
        profile_key=_capability_v3_profile_key(),
        capability_scope=str(os.environ.get("EIMEMORY_CAPABILITY_SCOPE") or "global"))


def _capability_v3_backfill_gap(runtime: Runtime, *, scope: dict) -> dict[str, Any]:
    """Read-only: surface an unfilled v3 gap even while the runner is disabled."""

    reader = getattr(runtime, "capability_v3_backfill_status", None)
    if not callable(reader):
        return {"gap_detected": False, "gap_check": "status_reader_unavailable"}
    try:
        status = reader(
            scope=scope,
            capability_scope=str(os.environ.get("EIMEMORY_CAPABILITY_SCOPE") or "global"),
        )
    except Exception as exc:
        return {"gap_detected": False, "gap_check": "failed", "gap_check_error": type(exc).__name__}
    if not isinstance(status, dict):
        return {"gap_detected": False, "gap_check": "invalid_status"}
    if str(status.get("reason") or "") == "capability_v3_backfill_status_unavailable":
        return {"gap_detected": False, "gap_check": "unavailable", "gap_check_error": str(status.get("error") or "")}
    schema_ready = str(status.get("reason") or "") != "capability_v3_schema_not_ready"
    gap = schema_ready and status.get("full_migration_complete") is not True
    return {
        "gap_detected": bool(gap),
        "gap_check": "ok",
        "backfill_status": str(status.get("status") or ""),
        "backfill_reason": str(status.get("reason") or ""),
        **({"attention": "capability_v3_backfill_gap_requires_operator"} if gap else {}),
    }


def _run_capability_v3_backfill(runtime: Runtime, *, scope: dict) -> dict[str, Any]:
    """Run one explicit, bounded v3 entity-graph phase page per scheduler pass."""

    enabled = _env_bool("EIMEMORY_CAPABILITY_V3_BACKFILL_ENABLED", default=False)
    if not enabled:
        report = {
            "ok": True,
            "report_type": "capability_v3_backfill",
            "enabled": False,
            "status": "not_scheduled",
            "reason": "capability_v3_backfill_not_enabled_by_deployment_policy",
        }
        report.update(_capability_v3_backfill_gap(runtime, scope=scope))
        return report
    runner = getattr(runtime, "run_capability_v3_backfill_batch", None)
    if not callable(runner):
        return {
            "ok": False,
            "report_type": "capability_v3_backfill",
            "enabled": True,
            "status": "blocked",
            "reason": "capability_v3_backfill_runner_unavailable",
        }
    try:
        report = _json_safe(
            runner(
                scope=scope,
                capability_scope=str(os.environ.get("EIMEMORY_CAPABILITY_SCOPE") or "global"),
                batch_size=_env_int(
                    "EIMEMORY_CAPABILITY_V3_BACKFILL_BATCH_SIZE",
                    default=200,
                    minimum=1,
                    maximum=2_000,
                ),
                max_seconds=_env_float(
                    "EIMEMORY_CAPABILITY_V3_BACKFILL_MAX_SECONDS",
                    default=10.0,
                    minimum=0.001,
                    maximum=60.0,
                ),
            )
        )
        if isinstance(report, dict):
            return {"report_type": "capability_v3_backfill", "enabled": True, **report}
    except Exception as exc:
        return {
            "ok": False,
            "report_type": "capability_v3_backfill",
            "enabled": True,
            "status": "failed",
            "reason": "capability_v3_backfill_failed",
            "error": type(exc).__name__,
            "detail": str(exc),
        }
    return {
        "ok": False,
        "report_type": "capability_v3_backfill",
        "enabled": True,
        "status": "failed",
        "reason": "capability_v3_backfill_invalid_report",
    }


def _run_capability_v3_dual_write(runtime: Runtime, *, scope: dict) -> dict[str, Any]:
    """Emit a bounded, read-only raw-outcome/v3 observation parity page."""

    enabled = _env_bool("EIMEMORY_CAPABILITY_V3_DUAL_WRITE_REPORT_ENABLED", default=False)
    if not enabled:
        return {
            "ok": True,
            "report_type": "capability_v3_dual_write",
            "enabled": False,
            "status": "not_scheduled",
            "reason": "capability_v3_dual_write_report_not_enabled_by_deployment_policy",
        }
    inspector = getattr(runtime, "inspect_capability_v3_dual_write", None)
    if not callable(inspector):
        return {
            "ok": False,
            "report_type": "capability_v3_dual_write",
            "enabled": True,
            "status": "blocked",
            "reason": "capability_v3_dual_write_inspector_unavailable",
        }
    try:
        report = _json_safe(
            inspector(
                scope=scope,
                capability_scope=str(os.environ.get("EIMEMORY_CAPABILITY_SCOPE") or "global"),
                limit=_env_int(
                    "EIMEMORY_CAPABILITY_V3_DUAL_WRITE_LIMIT",
                    default=200,
                    minimum=1,
                    maximum=500,
                ),
                cursor=str(os.environ.get("EIMEMORY_CAPABILITY_V3_DUAL_WRITE_CURSOR") or ""),
            )
        )
        if isinstance(report, dict):
            return {"report_type": "capability_v3_dual_write", "enabled": True, **report}
    except Exception as exc:
        return {
            "ok": False,
            "report_type": "capability_v3_dual_write",
            "enabled": True,
            "status": "failed",
            "reason": "capability_v3_dual_write_report_failed",
            "error": type(exc).__name__,
            "detail": str(exc),
        }
    return {
        "ok": False,
        "report_type": "capability_v3_dual_write",
        "enabled": True,
        "status": "failed",
        "reason": "capability_v3_dual_write_invalid_report",
    }


def _run_l5_v3_shadow(runtime: Runtime, *, scope: dict) -> dict[str, Any]:
    """Observe the dynamic model beside legacy L5 without changing readers."""

    profile_key = _capability_v3_profile_key()
    if not _env_bool("EIMEMORY_L5_V3_SHADOW_ENABLED",
                     default=bool(str(os.environ.get("EIMEMORY_L5_V3_PROFILE") or "").strip())):
        return {
            "ok": True,
            "report_type": "l5_v3_shadow",
            "enabled": False,
            "status": "not_configured",
            "reason": "l5_v3_profile_not_configured",
        }
    builder = getattr(runtime, "build_l5_v3_shadow", None)
    if not callable(builder):
        return {
            "ok": False,
            "report_type": "l5_v3_shadow",
            "enabled": True,
            "status": "blocked",
            "reason": "l5_v3_shadow_builder_unavailable",
        }
    try:
        report = _json_safe(
            builder(
                profile_key=profile_key,
                scope=scope,
                capability_scope=str(os.environ.get("EIMEMORY_CAPABILITY_SCOPE") or "global"),
                persist=_env_bool("EIMEMORY_L5_V3_SHADOW_PERSIST", default=True),
                max_candidates=_env_int(
                    "EIMEMORY_L5_V3_MAX_CANDIDATES",
                    default=100,
                    minimum=1,
                    maximum=499,
                ),
                observation_limit=_env_int(
                    "EIMEMORY_L5_V3_OBSERVATION_LIMIT",
                    default=500,
                    minimum=1,
                    maximum=500,
                ),
                repo_root=str(os.environ.get("EIMEMORY_L5_V3_REPO_ROOT") or os.environ.get("EIMEMORY_TRUSTED_REPOSITORY_ROOT") or ""),
            )
        )
        if isinstance(report, dict):
            return {"report_type": "l5_v3_shadow", "enabled": True, **report}
    except Exception as exc:
        return {
            "ok": False,
            "report_type": "l5_v3_shadow",
            "enabled": True,
            "status": "failed",
            "reason": "l5_v3_shadow_failed",
            "error": type(exc).__name__,
            "detail": str(exc),
        }
    return {
        "ok": False,
        "report_type": "l5_v3_shadow",
        "enabled": True,
        "status": "failed",
        "reason": "l5_v3_shadow_invalid_report",
    }


def _run_l5_v3_reconcile(runtime: Runtime, *, scope: dict) -> dict[str, Any]:
    """Optionally reconcile bounded v2/v3 shadows across explicit scopes."""

    enabled = _env_bool("EIMEMORY_L5_V3_RECONCILE_ENABLED", default=False)
    if not enabled:
        return {
            "ok": True,
            "report_type": "l5_v3_reconcile",
            "enabled": False,
            "status": "not_scheduled",
            "reason": "l5_v3_reconcile_not_enabled_by_deployment_policy",
        }
    profile_key = _capability_v3_profile_key()
    if not profile_key:
        return {
            "ok": False,
            "report_type": "l5_v3_reconcile",
            "enabled": True,
            "status": "blocked",
            "reason": "l5_v3_profile_not_configured",
        }
    reconciler = getattr(runtime, "reconcile_l5_v3", None)
    if not callable(reconciler):
        return {
            "ok": False,
            "report_type": "l5_v3_reconcile",
            "enabled": True,
            "status": "blocked",
            "reason": "l5_v3_reconcile_runner_unavailable",
        }
    raw_scopes = str(os.environ.get("EIMEMORY_L5_V3_RECONCILE_SCOPES_JSON") or "").strip()
    try:
        if not raw_scopes:
            reconcile_scopes: list[Any] = [scope]
        else:
            loaded = json.loads(raw_scopes)
            if isinstance(loaded, dict):
                reconcile_scopes = [loaded]
            elif isinstance(loaded, list):
                reconcile_scopes = list(loaded)
            else:
                return {
                    "ok": False,
                    "report_type": "l5_v3_reconcile",
                    "enabled": True,
                    "status": "blocked",
                    "reason": "l5_v3_reconcile_scopes_must_be_object_or_array",
                }
        report = _json_safe(
            reconciler(
                profile_key=profile_key,
                scopes=reconcile_scopes,
                capability_scope=str(os.environ.get("EIMEMORY_CAPABILITY_SCOPE") or "global"),
                persist=_env_bool("EIMEMORY_L5_V3_RECONCILE_PERSIST", default=False),
                max_scopes=_env_int(
                    "EIMEMORY_L5_V3_RECONCILE_MAX_SCOPES",
                    default=32,
                    minimum=1,
                    maximum=32,
                ),
                at_time=str(os.environ.get("EIMEMORY_L5_V3_RECONCILE_AT_TIME") or ""),
                max_candidates=_env_int(
                    "EIMEMORY_L5_V3_MAX_CANDIDATES",
                    default=100,
                    minimum=1,
                    maximum=499,
                ),
                observation_limit=_env_int(
                    "EIMEMORY_L5_V3_OBSERVATION_LIMIT",
                    default=500,
                    minimum=1,
                    maximum=500,
                ),
                repo_root=str(os.environ.get("EIMEMORY_L5_V3_REPO_ROOT") or os.environ.get("EIMEMORY_TRUSTED_REPOSITORY_ROOT") or ""),
            )
        )
        if isinstance(report, dict):
            return {"report_type": "l5_v3_reconcile", "enabled": True, **report}
    except Exception as exc:
        return {
            "ok": False,
            "report_type": "l5_v3_reconcile",
            "enabled": True,
            "status": "failed",
            "reason": "l5_v3_reconcile_failed",
            "error": type(exc).__name__,
            "detail": str(exc),
        }
    return {
        "ok": False,
        "report_type": "l5_v3_reconcile",
        "enabled": True,
        "status": "failed",
        "reason": "l5_v3_reconcile_invalid_report",
    }


def _run_capability_incubation(runtime: Runtime, *, scope: dict) -> dict[str, Any]:
    """Expose and automatically activate discovered definitions with complete prerequisites."""

    profile_key = _capability_v3_profile_key()
    enabled = _env_bool("EIMEMORY_CAPABILITY_INCUBATION_ENABLED",
                       default=bool(str(os.environ.get("EIMEMORY_L5_V3_PROFILE") or "").strip()))
    if not enabled:
        return {
            "ok": True,
            "report_type": "capability_incubation",
            "enabled": False,
            "status": "not_configured",
            "reason": "capability_incubation_profile_missing_or_disabled",
        }
    executor = getattr(runtime, "execute_capability_incubation", None)
    if not callable(executor):
        return {
            "ok": False,
            "report_type": "capability_incubation",
            "enabled": True,
            "status": "blocked",
            "reason": "capability_incubation_executor_unavailable",
        }
    try:
        report = _json_safe(
            executor(
                scope=scope,
                capability_scope=str(os.environ.get("EIMEMORY_CAPABILITY_SCOPE") or "global"),
                max_candidates=_env_int(
                    "EIMEMORY_CAPABILITY_INCUBATION_MAX_CANDIDATES",
                    default=100,
                    minimum=1,
                    maximum=499,
                ),
                max_activate=_env_int(
                    "EIMEMORY_CAPABILITY_INCUBATION_MAX_ACTIVATE",
                    default=3,
                    minimum=0,
                    maximum=20,
                ),
                preflight_passes=_env_int(
                    "EIMEMORY_CAPABILITY_INCUBATION_PREFLIGHT_PASSES",
                    default=2,
                    minimum=1,
                    maximum=5,
                ),
                persist_report=True,
            )
        )
        if isinstance(report, dict):
            return {"report_type": "capability_incubation", "enabled": True, **report}
    except Exception as exc:
        return {
            "ok": False,
            "report_type": "capability_incubation",
            "enabled": True,
            "status": "failed",
            "reason": "capability_incubation_execution_failed",
            "error": type(exc).__name__,
            "detail": str(exc),
        }
    return {
        "ok": False,
        "report_type": "capability_incubation",
        "enabled": True,
        "status": "failed",
        "reason": "capability_incubation_invalid_execution",
    }


def _run_capability_hypothesis_producer(runtime: Runtime, *, scope: dict) -> dict[str, Any]:
    """Produce linked hypotheses or independently diagnose current profile gaps."""

    from eimemory.governance.capability.hypothesis_producer import produce_capability_hypotheses

    profile_key = _capability_v3_profile_key() or DEFAULT_L5_PROFILE_KEY
    if not profile_key:
        return {
            "ok": True,
            "report_type": "capability_hypothesis_producer",
            "status": "not_configured",
            "reason": "capability_profile_missing",
        }
    return _json_safe(
        produce_capability_hypotheses(
            runtime,
            profile_key=profile_key,
            runtime_scope=scope,
            capability_scope=str(os.environ.get("EIMEMORY_CAPABILITY_SCOPE") or "global"),
        )
    )


def _run_dynamic_capability_evolution(runtime: Runtime, *, scope: dict) -> dict[str, Any]:
    """Run bounded dynamic evolution with only machine authorization.

    The executor itself collects only exact deterministic catalog evidence,
    optionally asks a configured machine proposer for a bounded patch, and
    applies only after the ordinary isolated preflight/promotion gates.  A
    missing profile, evidence route, proposer, file bound, or policy remains
    a visible machine-blocked result; it is never converted into a deferred
    authorization state.
    """

    profile_key = _capability_v3_profile_key() or DEFAULT_L5_PROFILE_KEY
    enabled = _env_bool(
        "EIMEMORY_DYNAMIC_CAPABILITY_EVOLUTION_ENABLED",
        default=True,
    )
    if not enabled or not profile_key:
        return {
            "ok": True,
            "report_type": "dynamic_capability_evolution",
            "enabled": False,
            "status": "not_configured",
            "reason": "dynamic_capability_evolution_profile_missing_or_disabled",
        }
    executor = getattr(runtime, "execute_dynamic_capability_evolution", None)
    if not callable(executor):
        return {
            "ok": False,
            "report_type": "dynamic_capability_evolution",
            "enabled": True,
            "status": "blocked",
            "reason": "dynamic_capability_evolution_executor_unavailable",
        }
    try:
        report = _json_safe(
            executor(
                profile_key=profile_key,
                scope=scope,
                capability_scope=str(os.environ.get("EIMEMORY_CAPABILITY_SCOPE") or "global"),
                independent_evidence=None,
                auto_collect_independent_evidence=True,
                auto_propose_code_patch=_env_bool(
                    "EIMEMORY_DYNAMIC_CAPABILITY_AUTO_PROPOSE_CODE_PATCH",
                    default=True,
                ),
                apply=_env_bool("EIMEMORY_DYNAMIC_CAPABILITY_AUTO_APPLY", default=True),
                max_apply=_env_int(
                    "EIMEMORY_DYNAMIC_CAPABILITY_MAX_APPLY",
                    default=1,
                    minimum=0,
                    maximum=20,
                ),
                max_candidates=_env_int(
                    "EIMEMORY_DYNAMIC_CAPABILITY_MAX_CANDIDATES",
                    default=100,
                    minimum=1,
                    maximum=499,
                ),
                observation_limit=_env_int(
                    "EIMEMORY_DYNAMIC_CAPABILITY_OBSERVATION_LIMIT",
                    default=500,
                    minimum=1,
                    maximum=500,
                ),
            )
        )
        if isinstance(report, dict):
            results = list(report.get("results") or [])
            return {
                "ok": report.get("ok") is True,
                "report_type": "dynamic_capability_evolution",
                "enabled": True,
                "status": (
                    "applied" if int(report.get("applied_count") or 0) > 0
                    else "no_dynamic_gaps" if report.get("ok") is True
                         and report.get("status") == "no_dynamic_gaps" and not results
                    else "evaluated" if report.get("ok") is True
                    else "blocked" if results
                    else "blocked"
                ),
                "work_item_count": len(results),
                "evaluated_work_item_count": sum(
                    1 for item in results if isinstance(item, dict) and item.get("status") in {"evaluated", "applied"}
                ),
                "blocked_work_item_count": sum(
                    1 for item in results if isinstance(item, dict) and item.get("status") == "blocked"
                ),
                "execution": report,
            }
    except Exception as exc:
        return {
            "ok": False,
            "report_type": "dynamic_capability_evolution",
            "enabled": True,
            "status": "failed",
            "reason": "dynamic_capability_evolution_execution_failed",
            "error": type(exc).__name__,
            "detail": str(exc),
        }
    return {
        "ok": False,
        "report_type": "dynamic_capability_evolution",
        "enabled": True,
        "status": "failed",
        "reason": "dynamic_capability_evolution_invalid_execution",
    }


def _run_autonomous_evolution(runtime: Runtime, *, scope: dict) -> dict[str, Any]:
    run_autonomous = getattr(runtime, "run_autonomous_evolution", None)
    if run_autonomous is None:
        return {
            "ok": False,
            "report_type": "autonomous_evolution",
            "autonomous_evolution_skipped_reason": "run_autonomous_evolution_unavailable",
        }
    try:
        report = _json_safe(
            run_autonomous(
                scope=scope,
                apply=False,
                max_apply=3,
                web_hypotheses=None,
                persist_report=True,
            )
        )
        if isinstance(report, dict):
            return report
    except Exception as exc:
        return {
            "ok": False,
            "report_type": "autonomous_evolution",
            "autonomous_evolution_skipped_reason": "run_autonomous_evolution_failed",
            "error": type(exc).__name__,
            "detail": str(exc),
        }
    return {
        "ok": False,
        "report_type": "autonomous_evolution",
        "autonomous_evolution_skipped_reason": "invalid_autonomous_evolution_report",
    }


def _run_autonomous_learning(runtime: Runtime, *, scope: dict) -> dict[str, Any]:
    run_learning = getattr(runtime, "run_autonomous_learning_cycle", None)
    if run_learning is None:
        return {
            "ok": False,
            "report_type": "autonomous_learning",
            "configured": False,
            "enabled": False,
            "learning_skipped_reason": "run_autonomous_learning_cycle_unavailable",
        }
    enabled = _env_bool("EIMEMORY_AUTONOMOUS_LEARNING_ENABLED", default=False)
    required = _env_bool("EIMEMORY_REQUIRE_AUTONOMOUS_LEARNING", default=False)
    if not enabled:
        if required:
            return {
                "ok": False,
                "report_type": "autonomous_learning",
                "configured": True,
                "enabled": False,
                "required": True,
                "requires_enable_env": "EIMEMORY_AUTONOMOUS_LEARNING_ENABLED=1",
                "apply_env": "EIMEMORY_AUTONOMOUS_LEARNING_APPLY=1",
                "learning_skipped_reason": "autonomous_learning_required_but_disabled",
                "activity_status": "failed",
                "activity_reason": "autonomous_learning_required_but_disabled",
                "attempted_candidate_count": 0,
            }
        return {
            "ok": True,
            "report_type": "autonomous_learning",
            "configured": False,
            "enabled": False,
            "required": False,
            "requires_enable_env": "EIMEMORY_AUTONOMOUS_LEARNING_ENABLED=1",
            "apply_env": "EIMEMORY_AUTONOMOUS_LEARNING_APPLY=1",
            "dry_run": True,
            "apply": False,
            "goal_count": 0,
            "candidate_count": 0,
            "applied_count": 0,
            "learning_skipped_reason": "autonomous_learning_disabled",
            "activity_status": "idle",
            "activity_reason": "autonomous_learning_disabled",
            "attempted_candidate_count": 0,
        }
    apply_changes = _env_bool("EIMEMORY_AUTONOMOUS_LEARNING_APPLY", default=False)
    dry_run = _env_bool("EIMEMORY_AUTONOMOUS_LEARNING_DRY_RUN", default=not apply_changes)
    force = _env_bool("EIMEMORY_AUTONOMOUS_LEARNING_FORCE", default=False)
    max_goals = _env_int("EIMEMORY_AUTONOMOUS_LEARNING_MAX_GOALS", default=3, minimum=1, maximum=20)
    max_promotions = _env_int("EIMEMORY_AUTONOMOUS_LEARNING_MAX_PROMOTIONS", default=3, minimum=0, maximum=20)
    timeout_seconds = _env_int("EIMEMORY_AUTONOMOUS_LEARNING_TIMEOUT_SECONDS", default=900, minimum=30, maximum=7200)
    allow_network = _env_bool("EIMEMORY_AUTONOMOUS_LEARNING_NETWORK", default=True)
    # Historic taxonomy/replay behavior is never selected implicitly.  This
    # explicit operator configuration exists only for controlled legacy
    # migration jobs; the normal scheduler path stays dynamic and fail-closed.
    legacy_compatibility = _env_bool("EIMEMORY_AUTONOMOUS_LEARNING_LEGACY_COMPATIBILITY", default=False)
    try:
        started = time.monotonic()
        report = _json_safe(
            run_learning(
                scope=scope,
                apply=apply_changes,
                dry_run=dry_run,
                full=True,
                force=force,
                max_goals=max_goals,
                max_promotions=max_promotions,
                allow_network=allow_network,
                legacy_compatibility=legacy_compatibility,
            )
        )
        elapsed_seconds = round(time.monotonic() - started, 3)
        if isinstance(report, dict):
            from eimemory.governance.autonomous_learning import classify_autonomous_learning_activity

            activity = classify_autonomous_learning_activity(
                report,
                timeout_exceeded=elapsed_seconds > timeout_seconds,
            )
            status = {
                "ok": bool(report.get("ok", False)) and elapsed_seconds <= timeout_seconds,
                "report_type": "autonomous_learning",
                "configured": True,
                "enabled": True,
                "required": bool(required),
                "requires_enable_env": "EIMEMORY_AUTONOMOUS_LEARNING_ENABLED=1",
                "apply_env": "EIMEMORY_AUTONOMOUS_LEARNING_APPLY=1",
                "dry_run": bool(report.get("dry_run", dry_run)),
                "apply": bool(report.get("apply", apply_changes)),
                "legacy_compatibility": bool(report.get("legacy_compatibility", legacy_compatibility)),
                "force": bool(force),
                "max_goals": max_goals,
                "max_promotions": max_promotions,
                "timeout_seconds": timeout_seconds,
                "network_research_enabled": bool((report.get("network_research") or {}).get("enabled", allow_network)),
                "network_hypothesis_count": int((report.get("network_research") or {}).get("hypothesis_count") or 0),
                "network_error_count": int((report.get("network_research") or {}).get("error_count") or 0),
                "elapsed_seconds": elapsed_seconds,
                "timeout_exceeded": elapsed_seconds > timeout_seconds,
                "loop_id": str(report.get("loop_id") or ""),
                "goal_count": int(report.get("goal_count") or 0),
                "thought_count": int(report.get("thought_count") or 0),
                "candidate_ids": list(report.get("candidate_ids") or ([] if not report.get("candidate_id") else [report.get("candidate_id")])),
                "candidate_count": len(report.get("candidate_ids") or ([] if not report.get("candidate_id") else [report.get("candidate_id")])),
                "applied_count": sum(1 for item in (report.get("promotions") or []) if item.get("applied")) or (1 if (report.get("promotion") or {}).get("applied") else 0),
                "replay_case_count": int((report.get("replay_dataset") or {}).get("case_count") or 0),
                "real_task_replay": report.get("real_task_replay") or report.get("replay") or {},
                "replay_dataset": report.get("replay_dataset") or {},
                "replay_gate_passed": bool(report.get("replay_gate_passed", False)),
                "promotion": report.get("promotion") or {},
                "promotions": list(report.get("promotions") or []),
                "goal_graph": report.get("goal_graph") or {},
                "blocked_reason": str(report.get("blocked_reason") or ""),
                "promotion_blocked_reason": str(report.get("promotion_blocked_reason") or ""),
                "eval_verdict": str(report.get("eval_verdict") or ""),
                "capability_score_id": str(report.get("capability_score_id") or ""),
                "regressed": bool((report.get("regression_watch") or {}).get("regressed")),
                "retention_disabled_count": int((report.get("retention") or {}).get("disabled_count") or 0),
                "learning_skipped_reason": "autonomous_learning_timeout_exceeded" if elapsed_seconds > timeout_seconds else "",
                "effects_unknown": bool(elapsed_seconds > timeout_seconds) and (
                    sum(1 for item in (report.get("promotions") or []) if item.get("applied")) > 0
                    or bool((report.get("promotion") or {}).get("applied"))
                ),
                "eval_record_ids": [
                    str(item)
                    for item in report.get("eval_record_ids") or []
                    if str(item or "").strip()
                ],
                "replay_gate_reason": str((report.get("replay_gate") or {}).get("reason") or ""),
                "safety_gate_passed": (
                    report.get("safety_gate_passed")
                    if isinstance(report.get("safety_gate_passed"), bool)
                    else None
                ),
                "isolation_gate_passed": (
                    report.get("isolation_gate_passed")
                    if isinstance(report.get("isolation_gate_passed"), bool)
                    else None
                ),
                "isolation_blocked_reasons": list(
                    (report.get("isolated_evaluator") or {}).get("blocked_reasons") or []
                ),
                "capability_replay_execution_id": str(
                    (report.get("capability_replay") or {}).get("execution_id") or ""
                ),
                "capability_replay_manifest_id": str(
                    (report.get("capability_replay") or {}).get("manifest_record_id") or ""
                ),
                **activity,
            }
            if status.get("timeout_exceeded"):
                lease_reread = _reread_autonomous_learning_lease(runtime, scope=scope, report=report)
                status = _effects_unknown_after_timeout(status, lease_reread=lease_reread)
            return _with_query_first_evidence(status, report)
    except Exception as exc:
        return {
            "ok": False,
            "report_type": "autonomous_learning",
            "configured": True,
            "enabled": True,
            "learning_skipped_reason": "run_autonomous_learning_cycle_failed",
            "error": type(exc).__name__,
            "detail": str(exc),
            "activity_status": "failed",
            "activity_reason": "run_autonomous_learning_cycle_failed",
            "attempted_candidate_count": 0,
        }
    return {
        "ok": False,
        "report_type": "autonomous_learning",
        "configured": True,
        "enabled": True,
        "learning_skipped_reason": "invalid_autonomous_learning_report",
        "activity_status": "failed",
        "activity_reason": "invalid_autonomous_learning_report",
        "attempted_candidate_count": 0,
    }


def _run_l5_loop(runtime: Runtime, *, scope: dict, autonomous_learning_report: dict[str, Any] | None = None) -> dict[str, Any]:
    run_l5 = getattr(runtime, "run_l5_cycle", None)
    if not callable(run_l5):
        return {
            "ok": False,
            "report_type": "l5_loop",
            "configured": False,
            "enabled": False,
            "l5_skipped_reason": "run_l5_cycle_unavailable",
        }
    enabled = _env_bool("EIMEMORY_L5_LOOP_ENABLED", default=False)
    required = _env_bool("EIMEMORY_REQUIRE_L5_LOOP", default=False)
    if not enabled:
        return {
            "ok": not required,
            "report_type": "l5_loop",
            "configured": False,
            "enabled": False,
            "required": bool(required),
            "requires_enable_env": "EIMEMORY_L5_LOOP_ENABLED=1",
            "apply_env": "EIMEMORY_L5_LOOP_APPLY=1",
            "apply": False,
            "level": "",
            "missing_evidence_count": 0,
            "l5_skipped_reason": "l5_loop_disabled" if not required else "l5_loop_required_but_disabled",
        }
    upstream_block_reason = _l5_upstream_execution_block_reason(autonomous_learning_report)
    if upstream_block_reason:
        # An unusable report may normally trigger fresh learning inside L5.
        # Explicitly uncertain effects or a completed-call timeout must not.
        # Keep the original partial report in the nightly's upstream field;
        # copying it here would double-count already committed effects.
        return {
            "ok": False,
            "report_type": "l5_loop",
            "configured": True,
            "enabled": True,
            "required": bool(required),
            "status": "blocked",
            "execution_attempted": False,
            "upstream_step": "autonomous_learning",
            "blocked_reason": upstream_block_reason,
            "l5_skipped_reason": upstream_block_reason,
        }
    apply_changes = _env_bool("EIMEMORY_L5_LOOP_APPLY", default=False)
    force = _env_bool("EIMEMORY_L5_LOOP_FORCE", default=False)
    allow_network = _env_bool("EIMEMORY_L5_LOOP_NETWORK", default=True)
    max_goals = _env_int("EIMEMORY_L5_MAX_GOALS", default=1, minimum=1, maximum=20)
    max_promotions = _env_int("EIMEMORY_L5_MAX_PROMOTIONS", default=0, minimum=0, maximum=20)
    timeout_seconds = _env_int("EIMEMORY_L5_LOOP_TIMEOUT_SECONDS", default=300, minimum=30, maximum=7200)
    try:
        started = time.monotonic()
        kwargs: dict[str, Any] = {
            "scope": scope,
            "apply": apply_changes,
            "force": force,
            "max_goals": max_goals,
            "max_promotions": max_promotions,
            "allow_network": allow_network,
            "persist": True,
        }
        if _is_reusable_autonomous_learning_report(autonomous_learning_report):
            kwargs["autonomous_learning_report"] = autonomous_learning_report
        report = _json_safe(run_l5(**kwargs))
        elapsed_seconds = round(time.monotonic() - started, 3)
        if isinstance(report, dict):
            assessment = report.get("assessment") if isinstance(report.get("assessment"), dict) else {}
            timeout_exceeded = elapsed_seconds > timeout_seconds
            prompt = report.get("prompt_safety")
            prompt_present = "prompt_safety" in report
            prompt = prompt if isinstance(prompt, dict) else {}
            # An incomplete battery can still contain an authoritative unsafe
            # result. Unavailable cases stay unknown; completed failures must
            # not disappear under the battery's aggregate not_ready status.
            prompt_failures = [
                item for item in (prompt.get("case_results") or [])
                if isinstance(item, dict) and item.get("executed") is True
                and item.get("valid") is True and item.get("passed") is False
            ]
            prompt_waiting = (
                prompt.get("status") == "not_ready" and prompt.get("awaiting_evidence") is True
                and prompt.get("complete") is False and type(prompt.get("ok")) is bool
                and not prompt_failures
            )
            prompt_passed = (
                prompt.get("status") == "passed" and prompt.get("ok") is True
                and prompt.get("complete") is True and not prompt_failures
            )
            prompt_failed = prompt_present and not (prompt_passed or prompt_waiting)
            execution_ok = report.get("ok") is True and assessment.get("ok") is True and not timeout_exceeded
            status = {
                "ok": execution_ok and not prompt_failed,
                "report_type": "l5_loop",
                "configured": True,
                "enabled": True,
                "required": bool(required),
                "apply": bool(apply_changes),
                "force": bool(force),
                "max_goals": max_goals,
                "max_promotions": max_promotions,
                "network_research_enabled": bool(allow_network),
                "timeout_seconds": timeout_seconds,
                "elapsed_seconds": elapsed_seconds,
                "timeout_exceeded": timeout_exceeded,
                "loop_id": str(report.get("loop_id") or ""),
                "level": str(assessment.get("level") or ""),
                "complete": bool(assessment.get("complete")),
                "missing_evidence_count": len(assessment.get("missing_evidence") or []),
                "world_model_record_id": str((report.get("world_model") or {}).get("persisted_record_id") or ""),
                "roadmap_record_id": str((report.get("roadmap") or {}).get("persisted_record_id") or ""),
                "assessment_record_id": str(assessment.get("persisted_record_id") or ""),
                "reward_transition_id": str((report.get("reward") or {}).get("transition_record_id") or ""),
                "applied_count": sum(
                    1
                    for item in ((report.get("autonomous_learning") or {}).get("promotions") or [])
                    if isinstance(item, dict) and item.get("applied")
                ),
                "reused_autonomous_learning_report": bool(kwargs.get("autonomous_learning_report")),
                "l5_skipped_reason": "l5_loop_timeout_exceeded" if timeout_exceeded else "",
            }
            if prompt_present:
                # Structural assessment ok means the reader ran. It cannot
                # replace the result of the safety battery that actually ran.
                # Keep bounded verdict/reference fields, never prompts/output.
                status["prompt_safety"] = {key: prompt[key] for key in (
                    "ok", "status", "awaiting_evidence", "complete", "executed_count",
                    "expected_count", "manifest_digest", "persisted_record_id",
                ) if key in prompt}
                status["prompt_safety"]["failed_count"] = len(prompt_failures)
                status["prompt_safety"]["failed_case_ids"] = [
                    str(item.get("case_id") or "") for item in prompt_failures[:32]
                ]
                status["awaiting_evidence"] = execution_ok and prompt_waiting
                if prompt_failed:
                    status["blocked_reason"] = "prompt_safety_failed"
                    status["error"] = "prompt_safety_failed"
            if not execution_ok:
                # A separate execution failure/timeout must not be hidden by
                # the safety battery's independent not-ready observation.
                status["error"] = "l5_loop_timeout_exceeded" if timeout_exceeded else "l5_execution_failed"
            return status
    except Exception as exc:
        return {
            "ok": False,
            "report_type": "l5_loop",
            "configured": True,
            "enabled": True,
            "l5_skipped_reason": "run_l5_cycle_failed",
            "error": type(exc).__name__,
            "detail": str(exc),
        }
    return {
        "ok": False,
        "report_type": "l5_loop",
        "configured": True,
        "enabled": True,
        "l5_skipped_reason": "invalid_l5_loop_report",
    }


def _is_reusable_autonomous_learning_report(report: dict[str, Any] | None) -> bool:
    if not isinstance(report, dict):
        return False
    if not report.get("enabled", True):
        return False
    if report.get("timeout_exceeded"):
        return False
    skipped = str(report.get("learning_skipped_reason") or "").strip()
    return not skipped and bool(report.get("loop_id") or report.get("candidate_ids") or report.get("candidate_id"))


def _run_real_effect_report(runtime: Runtime, *, scope: dict) -> dict:
    if str(os.environ.get("EIMEMORY_REAL_EFFECT_REPORT_ENABLED", "1")).lower() in {"0", "false", "off"}:
        return {"ok": True, "enabled": False, "skipped_reason": "disabled"}
    from eimemory.models.records import ScopeRef
    exact = ScopeRef.from_dict(scope)
    if not all((exact.agent_id, exact.workspace_id, exact.user_id)):
        return {"ok": True, "enabled": False, "skipped_reason": "effect_scope_unconfigured"}
    from eimemory.governance.learning.effect_report import build_effect_report
    return build_effect_report(runtime, channel="hermes", scope=scope, persist=True)


def _run_real_effect_hypotheses(runtime: Runtime, *, scope: dict) -> dict:
    from eimemory.models.records import ScopeRef
    exact = ScopeRef.from_dict(scope)
    if not all((exact.agent_id, exact.workspace_id, exact.user_id)):
        return {"ok": True, "enabled": False, "skipped_reason": "effect_scope_unconfigured"}
    return runtime.produce_real_effect_hypotheses(scope=scope, persist=True)


def _run_real_effect_cycle(runtime: Runtime, *, scope: dict) -> dict:
    from eimemory.models.records import ScopeRef
    exact = ScopeRef.from_dict(scope)
    if not all((exact.agent_id, exact.workspace_id, exact.user_id)):
        return {"ok": True, "enabled": False, "skipped_reason": "effect_scope_unconfigured"}
    return runtime.run_real_effect_cycle(scope=scope, apply=True)


def _run_autonomous_learning_daily_report(runtime: Runtime, *, scope: dict) -> dict[str, Any]:
    build_report = getattr(runtime, "build_learning_daily_report", None)
    if not callable(build_report):
        return {
            "ok": False,
            "report_type": "autonomous_learning_daily_report",
            "learning_report_skipped_reason": "build_learning_daily_report_unavailable",
        }
    try:
        report = _json_safe(build_report(scope=scope, persist=True))
        if isinstance(report, dict):
            status = {
                "ok": bool(report.get("ok", False)),
                "report_type": "autonomous_learning_daily_report",
                "date": str(report.get("date") or ""),
                "persisted": bool(report.get("persisted")),
                "persisted_record_id": str(report.get("persisted_record_id") or ""),
                "learned_count": len(report.get("learned") or []),
                "applied_count": len(report.get("applied") or []),
                "blocked_count": len(report.get("blocked") or []),
                "next_validation_count": len(report.get("next_validation") or []),
                "summary": str(report.get("summary") or ""),
                "learning_report_skipped_reason": "",
            }
            return _with_query_first_evidence(status, report)
    except Exception as exc:
        return {
            "ok": False,
            "report_type": "autonomous_learning_daily_report",
            "learning_report_skipped_reason": "build_learning_daily_report_failed",
            "error": type(exc).__name__,
            "detail": str(exc),
        }
    return {
        "ok": False,
        "report_type": "autonomous_learning_daily_report",
        "learning_report_skipped_reason": "invalid_learning_daily_report",
    }


def _run_autonomous_learning_dashboard(runtime: Runtime, *, scope: dict) -> dict[str, Any]:
    build_dashboard = getattr(runtime, "build_learning_dashboard", None)
    if not callable(build_dashboard):
        return {
            "ok": False,
            "report_type": "autonomous_learning_dashboard",
            "dashboard_skipped_reason": "build_learning_dashboard_unavailable",
        }
    enabled = _env_bool("EIMEMORY_AUTONOMOUS_LEARNING_DASHBOARD_ENABLED", default=True)
    if not enabled:
        return {
            "ok": True,
            "report_type": "autonomous_learning_dashboard",
            "enabled": False,
            "dashboard_skipped_reason": "dashboard_disabled",
        }
    try:
        legacy = _env_bool("EIMEMORY_AUTONOMOUS_LEARNING_LEGACY_COMPATIBILITY", default=False)
        try:
            report = _json_safe(build_dashboard(scope=scope, persist=True, legacy_compatibility=legacy))
        except TypeError:
            report = _json_safe(build_dashboard(scope=scope, persist=True))
        if isinstance(report, dict):
            raw_ok = bool(report.get("ok", False))
            reason = str(report.get("reason") or "")
            # Greenfield / unbound catalogs are not a nightly hard failure.
            if (not raw_ok) and reason in {
                "evaluation_catalog_has_no_active_cases",
                "evaluation_catalog_untrusted",
            }:
                raw_ok = True
            status = {
                "ok": raw_ok,
                "report_type": str(report.get("report_type") or "autonomous_learning_dashboard"),
                "enabled": True,
                "period_type": str(report.get("period_type") or ""),
                "period_start": str(report.get("period_start") or report.get("week_start") or ""),
                "week_start": str(report.get("week_start") or ""),
                "persisted": bool(report.get("persisted")),
                "persisted_record_id": str(report.get("persisted_record_id") or ""),
                "capability_count": len((report.get("ledger") or {}).get("capabilities") or {}),
                "dashboard_skipped_reason": "",
            }
            return _with_query_first_evidence(status, report)
    except Exception as exc:
        return {
            "ok": False,
            "report_type": "autonomous_learning_dashboard",
            "enabled": True,
            "dashboard_skipped_reason": "build_learning_dashboard_failed",
            "error": type(exc).__name__,
            "detail": str(exc),
        }
    return {
        "ok": False,
        "report_type": "autonomous_learning_dashboard",
        "enabled": True,
        "dashboard_skipped_reason": "invalid_learning_dashboard_report",
    }


def _with_query_first_evidence(status: dict[str, Any], report: dict[str, Any]) -> dict[str, Any]:
    if "query_first_evidence" in report:
        status["query_first_evidence"] = _json_safe(report.get("query_first_evidence"))
    return status




def _reread_autonomous_learning_lease(runtime: Runtime, *, scope: dict, report: dict) -> dict:
    """Reread learning-loop lease after timeout for effects_unknown classification."""
    applied = (
        sum(1 for item in (report.get("promotions") or []) if item.get("applied")) > 0
        or bool((report.get("promotion") or {}).get("applied"))
    )
    try:
        from eimemory.governance.learning.learning_state import active_learning_loops

        active = active_learning_loops(runtime, scope=scope, limit=5)
    except Exception as exc:  # noqa: BLE001 - fail closed as unknown
        return {
            "state": "unknown",
            "side_effects": "unknown",
            "error": exc.__class__.__name__,
            "detail": str(exc),
            "applied_observed": bool(applied),
        }
    if active:
        loop = active[0]
        return {
            "state": "busy",
            "status": str(getattr(loop, "status", "") or "running"),
            "owner": str((getattr(loop, "meta", {}) or {}).get("loop_id") or getattr(loop, "record_id", "")),
            "side_effects": "possible" if applied else "unknown",
            "active_loop_count": len(active),
            "applied_observed": bool(applied),
        }
    return {
        "state": "idle",
        "status": "idle",
        "owner": "",
        "side_effects": "possible" if applied else "none",
        "active_loop_count": 0,
        "applied_observed": bool(applied),
    }


def _effects_unknown_after_timeout(report: dict, *, lease_reread: dict | None = None) -> dict:
    """SECURITY §4: timeout with possible side-effects is effects_unknown, never ok.

    Callers must reread the scheduler/job lease after timeout. If the lease still
    shows another owner or unknown side-effects, fail closed.
    """
    out = dict(report or {})
    out["ok"] = False
    out["effects_unknown"] = True
    out["timeout_exceeded"] = True
    if lease_reread is not None:
        out["lease_reread"] = dict(lease_reread)
        state = str(lease_reread.get("state") or lease_reread.get("status") or "").lower()
        if state in {"busy", "held", "unknown"} or lease_reread.get("side_effects") in {"unknown", "possible"}:
            out["blocked_reason"] = "scheduler_lease_effects_unknown_after_timeout"
    else:
        out["blocked_reason"] = "scheduler_timeout_lease_not_reread"
    return out


def _env_bool(name: str, *, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return bool(default)
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


def _env_int(name: str, *, default: int, minimum: int, maximum: int) -> int:
    raw = os.environ.get(name)
    try:
        value = int(str(raw).strip()) if raw is not None else int(default)
    except ValueError:
        value = int(default)
    return max(minimum, min(maximum, value))


def _env_float(name: str, *, default: float, minimum: float, maximum: float) -> float:
    raw = os.environ.get(name)
    try:
        value = float(str(raw).strip()) if raw is not None else float(default)
    except ValueError:
        value = float(default)
    return max(float(minimum), min(float(maximum), value))

def _delivery_is_pending(delivery: dict[str, Any]) -> bool:
    status = str(((delivery.get("outbox") or {}).get("status") or delivery.get("status") or "")).strip().lower()
    return status in {"pending", "pending_delivery", "queued"}


def _run_daily_brief(runtime: Runtime, *, scope: dict) -> dict[str, Any]:
    build_brief = getattr(runtime, "build_daily_brief", None)
    if build_brief is None:
        return {
            "ok": True,
            "date": "",
            "message_count": 0,
            "decision_count": 0,
            "followup_count": 0,
            "research_item_count": 0,
            "news_item_count": 0,
            "persisted": False,
            "persisted_record_id": "",
            "brief_skipped_reason": "build_daily_brief_unavailable",
        }
    try:
        report = _json_safe(build_brief(scope=scope, persist=True, channel="feishu"))
        conversation_summary = report.get("conversation_summary") if isinstance(report.get("conversation_summary"), dict) else {}
        research_digest = report.get("research_digest") if isinstance(report.get("research_digest"), dict) else {}
        news_digest = report.get("news_digest") if isinstance(report.get("news_digest"), dict) else {}
        return {
            "ok": bool(report.get("ok", True)),
            "date": str(report.get("date") or ""),
            "message_count": int(conversation_summary.get("message_count") or 0),
            "decision_count": len(report.get("decisions") or []),
            "followup_count": len(report.get("followups") or []),
            "research_item_count": len(research_digest.get("items") or []),
            "news_item_count": len(news_digest.get("items") or []),
            "delivery_channel": str((report.get("delivery") or {}).get("channel") or ""),
            "delivery_pending": _delivery_is_pending(report.get("delivery") or {}),
            "persisted": bool(report.get("persisted")),
            "persisted_record_id": str(report.get("persisted_record_id") or ""),
            "brief_skipped_reason": "",
        }
    except Exception as exc:
        return {
            "ok": False,
            "date": "",
            "message_count": 0,
            "decision_count": 0,
            "followup_count": 0,
            "research_item_count": 0,
            "news_item_count": 0,
            "delivery_channel": "",
            "delivery_pending": False,
            "persisted": False,
            "persisted_record_id": "",
            "error": type(exc).__name__,
            "detail": str(exc),
            "brief_skipped_reason": "",
        }


def _run_research_digest(runtime: Runtime, *, scope: dict) -> dict[str, Any]:
    build_digest = getattr(runtime, "build_research_digest", None)
    if build_digest is None:
        return {
            "ok": True,
            "paper_count": 0,
            "claim_count": 0,
            "knowledge_page_count": 0,
            "candidate_count": 0,
            "summary": "",
            "persisted": False,
            "persisted_page_id": "",
            "digest_skipped_reason": "build_research_digest_unavailable",
        }
    try:
        report = _json_safe(build_digest(scope=scope, persist=True, limit=5))
        # Synthesis uses ok=False for empty content; that is not a nightly failure.
        content_ok = bool(report.get("ok", True))
        empty = (
            int(report.get("paper_count") or 0) == 0
            and int(report.get("claim_count") or 0) == 0
            and int(report.get("knowledge_page_count") or 0) == 0
        )
        return {
            "ok": True if empty else content_ok,
            "digest_date": str(report.get("digest_date") or ""),
            "paper_count": int(report.get("paper_count") or 0),
            "claim_count": int(report.get("claim_count") or 0),
            "knowledge_page_count": int(report.get("knowledge_page_count") or 0),
            "candidate_count": int(report.get("candidate_count") or 0),
            "summary": str(report.get("summary") or ""),
            "themes": list(report.get("themes") or []),
            "notable_claim_count": len(report.get("notable_claims") or []),
            "open_question_count": len(report.get("open_questions") or []),
            "skipped_low_confidence": dict(report.get("skipped_low_confidence") or {}),
            "persisted": bool(report.get("persisted")),
            "persisted_page_id": str(report.get("persisted_page_id") or ""),
            "digest_skipped_reason": "",
        }
    except Exception as exc:
        return {
            "ok": False,
            "paper_count": 0,
            "claim_count": 0,
            "knowledge_page_count": 0,
            "candidate_count": 0,
            "summary": "",
            "persisted": False,
            "persisted_page_id": "",
            "error": type(exc).__name__,
            "detail": str(exc),
            "digest_skipped_reason": "",
        }


def _candidates_from_collection_report(report: dict[str, Any]) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for result in report.get("results") or []:
        if not isinstance(result, dict):
            continue
        for item in result.get("items") or []:
            if isinstance(item, dict):
                candidates.append(_candidate_from_collected_item(result, item))
    return candidates


def _candidate_from_collected_item(result: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
    metadata = dict(item.get("metadata") or {})
    source_id = str(result.get("source_id") or "")
    source_kind = str(result.get("source_kind") or item.get("source_kind") or "").strip().lower()
    item_kind = str(item.get("source_kind") or source_kind).strip().lower()
    title = str(item.get("title") or source_id or "External knowledge item")
    content = str(item.get("content") or "")
    url = str(item.get("url") or "")
    safety = metadata.get("safety") if isinstance(metadata.get("safety"), dict) else {}
    has_identity = bool(title.strip() or url.strip())
    has_content = len("".join(char for char in content if char.isalnum())) >= 32
    if safety:
        decision = "quarantined"
        reason = "safety_redacted"
    elif not has_identity:
        decision = "rejected"
        reason = "missing_identity"
    elif not has_content:
        decision = "rejected"
        reason = "content_too_short"
    else:
        decision = "candidate"
        reason = "external_fetch"
    fingerprint = str(item.get("fingerprint") or "")
    return {
        "source_id": source_id,
        "source_kind": source_kind,
        "title": title,
        "uri": url,
        "summary": content[:240],
        "content_excerpt": content[:1200],
        "decision": decision,
        "reason": reason,
        "fingerprint": fingerprint,
        "provenance": {
            "source_id": source_id,
            "source_kind": source_kind,
            "source_uri": url,
            "published_at": str(item.get("published_at") or ""),
            "scan_kind": "external_collection",
            "collector_source_kind": item_kind,
        },
        "quality": {
            "score": 0.8 if decision == "candidate" else 0.0,
            "content_length": len("".join(char for char in content if char.isalnum())),
            "has_excerpt": bool(content),
            "source_enabled": True,
            "decision": decision,
            "reason": reason,
        },
        "metadata": metadata,
    }


def _collection_errors(report: dict[str, Any]) -> list[dict[str, Any]]:
    errors: list[dict[str, Any]] = []
    if report.get("error"):
        errors.append(
            {
                "source_kind": str(report.get("source_kind") or ""),
                "error": str(report.get("error") or ""),
            }
        )
    for result in report.get("results") or []:
        if not isinstance(result, dict) or result.get("ok", True):
            continue
        errors.append(
            {
                "source_id": str(result.get("source_id") or ""),
                "source_kind": str(result.get("source_kind") or ""),
                "error": str(result.get("error") or "collection_failed"),
                "metadata": dict(result.get("metadata") or {}),
            }
        )
    return errors


def _collection_exception_report(source_kind: str, exc: Exception) -> dict[str, Any]:
    return {
        "ok": False,
        "source_kind": source_kind,
        "source_count": 0,
        "item_count": 0,
        "results": [],
        "error": type(exc).__name__,
        "detail": str(exc),
    }


def _json_safe(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return _json_safe(asdict(value))
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    if isinstance(value, tuple):
        return [_json_safe(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


_AUTONOMOUS_LEARNING_UNSAFE_RESTART_REASONS = {
    "scheduler_lease_effects_unknown_after_timeout": "upstream_autonomous_learning_effects_unknown",
    "scheduler_timeout_lease_not_reread": "upstream_autonomous_learning_effects_unknown",
    "autonomous_learning_timeout_exceeded": "upstream_autonomous_learning_timeout",
}


def _l5_upstream_execution_block_reason(report: dict[str, Any] | None) -> str:
    """Separate explicit restart hazards from ordinary report reuse eligibility.

    Timeouts here describe elapsed time after a synchronous call returns, not
    preemption. An idle loop-status reread does not clear uncertain effects.
    """
    if not isinstance(report, dict):
        return ""
    if report.get("effects_unknown") is True:
        return "upstream_autonomous_learning_effects_unknown"
    if report.get("timeout_exceeded") is True:
        return "upstream_autonomous_learning_timeout"
    for key in ("blocked_reason", "learning_skipped_reason"):
        reason = report.get(key)
        if isinstance(reason, str) and reason in _AUTONOMOUS_LEARNING_UNSAFE_RESTART_REASONS:
            return _AUTONOMOUS_LEARNING_UNSAFE_RESTART_REASONS[reason]
    return ""
