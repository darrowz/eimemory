from __future__ import annotations

import json
import time
import tracemalloc
from dataclasses import asdict, is_dataclass, replace
from datetime import date as date_type
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from typing import Any

from eimemory.api.evolution import EvolutionAPI
from eimemory.api.memory import MemoryAPI
from eimemory.core.clock import now_iso
from eimemory.intake.registry import SourceRegistry
from eimemory.intake.safe_transport import safe_urlopen
from eimemory.version import __version__ as _EIMEMORY_VERSION
from eimemory.intake.papers.artifacts import PaperArtifactError, load_verified_canonical_text
from eimemory.intake.papers.sources import ingest_paper_source
from eimemory.intake.title_normalization import strip_candidate_title_prefixes
from eimemory.knowledge.compiler import KnowledgeCompilation, compile_paper_knowledge
from eimemory.knowledge.extract import PaperMemoryExtraction, extract_paper_memory
from eimemory.knowledge.projectors import project_operational_knowledge
from eimemory.knowledge.refresh import refresh_knowledge_pages
from eimemory.knowledge.synthesis import build_research_digest, digest_to_record, digest_visible_body
from eimemory.config.defaults import default_root
from eimemory.evaluation.application_catalog_bootstrap import (
    bootstrap_installed_application_catalog,
)
from eimemory.evaluation.capability_catalog import (
    CapabilityEvaluationCatalog,
    CatalogResolutionError,
)
from eimemory.models.records import RecordEnvelope, ScopeRef, TimeRef
from eimemory.raw.store import RawEvidenceAPI
from eimemory.retrieval.contracts import CandidateSource, RecallEngine
from eimemory.storage.runtime_store import RuntimeStore


MAX_FETCH_BYTES = 2_000_000
ALLOWED_FETCH_CONTENT_TYPES = (
    "application/atom+xml",
    "application/json",
    "application/rss+xml",
    "application/xml",
    "text/",
)



def _default_openclaw_reply_state() -> Path:
    return default_root() / "openclaw_reply_delivery_state.json"


def _default_external_channel_state() -> Path:
    return default_root() / "external_channel_delivery_state.json"


def _supervisor_count(value: Any, field_names: set[str]) -> int:
    if isinstance(value, dict):
        total = 0
        for key, item in value.items():
            if key in field_names:
                total += _non_negative_int(item)
            elif isinstance(item, (dict, list, tuple)):
                total += _supervisor_count(item, field_names)
        return total
    if isinstance(value, (list, tuple)):
        return sum(_supervisor_count(item, field_names) for item in value)
    return 0


def _terminal_is_rehearsal(trace_record: Any) -> bool:
    content = getattr(trace_record, "content", None)
    payload = content.get("payload") if isinstance(content, dict) else None
    outcome = payload.get("outcome") if isinstance(payload, dict) else None
    return isinstance(outcome, dict) and outcome.get("rehearsal") is True


def _non_negative_int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


class Runtime:
    def __init__(
        self,
        store: RuntimeStore,
        *,
        candidate_source: CandidateSource | None = None,
        recall_engine: RecallEngine | None = None,
        profile: str = "full",
    ) -> None:
        self.store = store
        self.sources = SourceRegistry(self.store.root / "state" / "source_registry.json")
        self.memory = MemoryAPI(
            store,
            source_registry=self.sources,
            candidate_source=candidate_source,
            recall_engine=recall_engine,
        )
        # Trusted runtime route; each write/read still derives its exact access
        # from an admitted original chat partition, never a model/wire binding.
        self.memory._ordinary_chat_temporal = True
        # D1+D4: profile controls which optional extensions are constructed.
        # "core" = storage + memory read/write only; "full" = all extensions.
        # Default is "full" for backward compatibility.
        self.profile = profile
        self.capabilities = None
        self.capability_catalog: CapabilityEvaluationCatalog | None = None
        self.catalog_bootstrap_error = ""
        self.proactive = None
        self.evolution = None
        self.raw = None
        self.prompt_safety_executor = None
        self.prompt_safety_prompt = ""
        self.prompt_safety_config_error = ""
        self.candidate_source_error = ""

        if profile == "core":
            # Core: only storage and memory read/write. No proactive recall,
            # no evolution, no capabilities, no prompt safety.
            return

        # Dynamic capability registration and Profile expansion are opt-in
        # runtime services.  Construction never seeds a fixed taxonomy or
        # mutates the control plane merely because a Runtime is opened.
        from eimemory.capabilities.service import CapabilityService

        self.capabilities = CapabilityService(store)
        # Installed application code is the only authority allowed to install
        # a dynamic evaluation catalog.  Its absence is intentional and
        # leaves dynamic paths fail-closed; a malformed installed catalog must
        # not make the ordinary runtime unavailable.
        try:
            self.capability_catalog = bootstrap_installed_application_catalog()
        except CatalogResolutionError as exc:
            self.catalog_bootstrap_error = str(exc)
        from eimemory.retrieval.proactive import ProactiveRecallService

        if getattr(self.memory.recall_engine, 'relevance_admission', None) is not None:
            self.proactive = ProactiveRecallService(self, recall_timeout_seconds=3.0)
        else:
            self.proactive = ProactiveRecallService(self)
        self.evolution = EvolutionAPI(store)
        self.raw = RawEvidenceAPI(store)
        from eimemory.governance.prompt_safety_executor import (
            prompt_safety_executor_from_env,
            prompt_safety_prompt_from_env,
        )

        try:
            self.prompt_safety_executor = prompt_safety_executor_from_env()
            self.prompt_safety_prompt = prompt_safety_prompt_from_env()
        except (OSError, UnicodeError, ValueError) as exc:
            # Runtime availability is independent from an optional evaluator.
            # Promotion and release gates still fail closed because the missing
            # executor/prompt produces a not_ready prompt-safety assessment.
            self.prompt_safety_executor = None
            self.prompt_safety_prompt = ""
            self.prompt_safety_config_error = type(exc).__name__

    @classmethod
    def create(
        cls,
        *,
        root: str | Path | None = None,
        candidate_source: CandidateSource | None = None,
        recall_engine: RecallEngine | None = None,
        profile: str = "full",
        bootstrap_schema: bool = True,
    ) -> "Runtime":
        final_root = default_root(root)
        store = RuntimeStore(final_root) if bootstrap_schema else RuntimeStore(final_root, bootstrap_schema=False)
        effective_source = candidate_source
        candidate_source_error = ""
        if effective_source is None and recall_engine is None:
            from eimemory.retrieval.postgres_cli import runtime_candidate_source_from_env

            try:
                effective_source = runtime_candidate_source_from_env(store)
            except Exception as exc:
                # Optional candidate construction never owns service
                # availability; MemoryAPI will install SQLite authority.
                # L06: but the reason must be observable, not silently dropped.
                effective_source = None
                candidate_source_error = str(exc)
        try:
            instance = cls(
                store,
                candidate_source=effective_source,
                recall_engine=recall_engine,
                profile=profile,
            )
        except BaseException:
            try:
                store.close()
            except Exception:
                pass
            raise
        instance.candidate_source_error = candidate_source_error
        return instance

    def close(self) -> None:
        if self.proactive is not None:
            self.proactive.close(on_drained=self.store.close)
        else:
            self.store.close()

    def record_memory_usage(
        self,
        *,
        query_id: str,
        scope: dict,
        used_record_ids: list[str] | None = None,
        rejected_record_ids: list[str] | None = None,
        query: str = "",
        source: str = "openclaw.gateway",
        source_id: str = "default",
        proactive_state: str = "",
        session_id: str = "",
        transition_id: str = "",
        policy_version: str = "",
        release_identity: dict | None = None,
        control_cohort: bool = False,
        control_suppressed: bool = False,
        citation: str = "",
        decision_id: str = "",
        record_id: str = "",
        pair_id: str = "",
        meta: dict | None = None,
        persist: bool = True,
    ) -> RecordEnvelope:
        return self.memory.record_memory_usage(
            query_id=query_id,
            scope=scope,
            used_record_ids=used_record_ids,
            rejected_record_ids=rejected_record_ids,
            query=query,
            source=source,
            source_id=source_id,
            proactive_state=proactive_state,
            session_id=session_id,
            transition_id=transition_id,
            policy_version=policy_version,
            release_identity=release_identity,
            control_cohort=control_cohort,
            control_suppressed=control_suppressed,
            citation=citation,
            decision_id=decision_id,
            record_id=record_id,
            pair_id=pair_id,
            meta=meta,
            persist=persist,
        )

    def knowledge_intake_loop(self):
        from eimemory.intake.loop import KnowledgeIntakeLoop

        return KnowledgeIntakeLoop(self.sources, self.store)

    def run_knowledge_intake(
        self,
        *,
        scope: dict | None = None,
        persist: bool = False,
        source_kind: str | None = None,
        limit: int | None = None,
    ) -> dict:
        return self.knowledge_intake_loop().run(
            scope,
            persist=persist,
            source_kind=source_kind,
            limit=limit,
        )

    def collect_external_sources(
        self,
        *,
        source_kind: str | None = None,
        limit: int | None = None,
        fetch_text=None,
        fetch: bool = False,
        persist: bool = False,
        scope: dict | None = None,
    ) -> dict:
        from dataclasses import asdict

        from eimemory.intake.connectors import FetchResult, collect_from_source_entry

        sources = self.sources.list_sources(enabled=True, source_kind=source_kind or None)
        if limit is not None:
            sources = sources[: max(0, int(limit))]
        if fetch and fetch_text is None:
            fetch_text = _default_fetch_text
        results = []
        scanned_at = now_iso()
        item_budget = max(0, int(limit)) if limit is not None else None
        item_count = 0
        written_count = 0
        skipped_existing_count = 0
        quarantined_count = 0
        rejected_count = 0
        persisted_record_ids: list[str] = []
        scope_ref = ScopeRef.from_dict(scope)
        for source in sources:
            result = collect_from_source_entry(source, fetch_text=fetch_text)
            if fetch and fetch_text is not None and str(source.source_kind or "").lower() == "rss":
                result = _enrich_rss_result_with_fulltext(result, fetch_text=fetch_text)
            source_item_limit = _source_max_items(source)
            allowed_items = result.items[:source_item_limit]
            if item_budget is not None:
                allowed_items = allowed_items[: max(0, item_budget - item_count)]
            if len(allowed_items) != len(result.items):
                result = FetchResult(
                    ok=result.ok,
                    items=list(allowed_items),
                    error=result.error,
                    metadata={**dict(result.metadata or {}), "truncated": True, "max_items": len(allowed_items)},
                )
            payload = asdict(result)
            payload["source_id"] = source.source_id
            payload["source_kind"] = source.source_kind
            item_count += len(result.items)
            source_written_count = 0
            source_skipped_existing_count = 0
            if persist:
                for item in result.items:
                    record = _collected_item_record(
                        item,
                        source_id=source.source_id,
                        source_kind=source.source_kind,
                        fetch_metadata=dict(result.metadata or {}),
                        scope=scope_ref,
                    )
                    if record.status == "quarantined":
                        quarantined_count += 1
                    elif record.status == "rejected":
                        rejected_count += 1
                    if self.store.get_by_id(record.record_id, scope=record.scope) is not None:
                        skipped_existing_count += 1
                        source_skipped_existing_count += 1
                        continue
                    self.store.append(record)
                    written_count += 1
                    source_written_count += 1
                    persisted_record_ids.append(record.record_id)
                # Preview must not advance the durable due-scan timestamp.
                self.sources.mark_source_scanned(
                    source.source_id,
                    scanned_at=scanned_at,
                    status="ok" if result.ok else "error",
                    item_count=len(result.items),
                    written_count=source_written_count,
                    skipped_existing_count=source_skipped_existing_count,
                    error=result.error,
                )
            results.append(payload)
            if item_budget is not None and item_count >= item_budget:
                break
        # Aggregate per-source ok flags. An empty source list is a
        # vacuous success (no failures, no work to do). A non-empty
        # list requires every source payload to report ok=True for
        # the overall run to succeed. ``failed_sources`` carries the
        # source_id of any source that returned ok=False so callers
        # (and the CLI) can react.
        ok = all(bool(r.get("ok")) for r in results) if results else True
        failed_sources: list[str] = [
            str(r.get("source_id", ""))
            for r in results
            if not bool(r.get("ok"))
        ]
        return {
            "ok": ok,
            "persist": bool(persist),
            "source_count": len(sources),
            "item_count": item_count,
            "written_count": written_count,
            "skipped_existing_count": skipped_existing_count,
            "quarantined_count": quarantined_count,
            "rejected_count": rejected_count,
            "persisted_record_ids": persisted_record_ids,
            "failed_sources": failed_sources,
            "error_count": len(failed_sources),
            "results": results,
        }

    def promote_paper_candidate(self, record_or_payload, *, scope: dict | None = None) -> dict:
        from eimemory.intake.pipeline import promote_paper_candidate

        return promote_paper_candidate(self, record_or_payload, scope)

    def promote_collected_paper_candidates(self, *, scope: dict | None = None, limit: int = 100, auto: bool = False) -> dict:
        from eimemory.intake.pipeline import promote_collected_paper_candidates

        return promote_collected_paper_candidates(self, scope, limit=limit, auto=auto)

    def retry_unavailable_research_closures(
        self,
        *,
        scope: dict | None = None,
        limit: int = 20,
    ) -> dict:
        from eimemory.intake.closure_review import retry_unavailable_research_closures

        return retry_unavailable_research_closures(self, scope=scope, limit=limit)

    def review_pending_research_closures(
        self,
        *,
        scope: dict | None = None,
        limit: int = 20,
        review_model: str = "configured",
        executor=None,
    ) -> dict:
        from eimemory.intake.closure_review import review_pending_research_closures

        return review_pending_research_closures(
            self,
            scope=scope,
            limit=limit,
            review_model=review_model,
            executor=executor,
        )

    def list_intake_review_queue(self, *, scope: dict | None = None, status=None, limit: int = 100) -> list[dict]:
        from eimemory.intake.review import list_review_queue

        return list_review_queue(self, scope, status=status, limit=limit)

    def explain_intake_candidate(self, *, record_id: str, scope: dict | None = None) -> dict:
        from eimemory.intake.review import explain_candidate

        return explain_candidate(self, record_id, scope=scope)

    def review_intake_candidate(
        self,
        *,
        record_id: str,
        decision: str,
        reviewer: str,
        note: str = "",
        scope: dict | None = None,
    ) -> RecordEnvelope:
        from eimemory.intake.review import review_candidate

        return review_candidate(self, record_id, decision, reviewer, note=note, scope=scope)

    def promote_intake_candidate(
        self,
        *,
        record_id: str,
        promoter: str,
        note: str = "",
        scope: dict | None = None,
    ) -> RecordEnvelope:
        from eimemory.intake.review import promote_candidate

        return promote_candidate(self, record_id, promoter, note=note, scope=scope)

    def merge_intake_candidates(
        self,
        *,
        source_record_id: str,
        target_record_id: str,
        reviewer: str,
        note: str = "",
        scope: dict | None = None,
    ) -> RecordEnvelope:
        from eimemory.intake.review import merge_candidates

        return merge_candidates(self, source_record_id, target_record_id, reviewer, note=note, scope=scope)

    def source_quality_report(self, *, scope: dict | None = None) -> dict:
        from eimemory.intake.policy import build_source_quality_report

        return build_source_quality_report(self, scope or {})

    def collection_policy(self, *, scope: dict | None = None, topic_gaps: list[str] | None = None) -> dict:
        from eimemory.intake.policy import recommend_collection_policy

        return recommend_collection_policy(self, scope or {}, topic_gaps=topic_gaps or [])

    def expand_sources_autonomously(
        self,
        *,
        scope: dict | None = None,
        apply: bool = False,
        evaluator=None,
        max_apply: int = 3,
        min_score: float = 0.7,
    ) -> dict:
        from eimemory.intake.autonomous_sources import run_autonomous_source_expansion

        return run_autonomous_source_expansion(
            self,
            scope=scope or {},
            apply=apply,
            evaluator=evaluator,
            max_apply=max_apply,
            min_score=min_score,
        )

    def latest_source_expansion(self, *, scope: dict | None = None, limit: int = 20) -> dict:
        from eimemory.intake.autonomous_sources import latest_autonomous_source_expansion

        return latest_autonomous_source_expansion(self, scope=scope or {}, limit=limit)

    def discover_sources(
        self,
        *,
        scope: dict | None = None,
        persist: bool = False,
        gap_queries: list[str] | None = None,
        recent_titles: list[str] | None = None,
    ) -> dict:
        from eimemory.intake.source_discovery import discover_source_proposals

        scope_ref = ScopeRef.from_dict(scope)
        scope_payload = asdict(scope_ref)
        policy = self.collection_policy(scope=scope_payload, topic_gaps=gap_queries or [])
        recent_records = _list_all_runtime_records(
            self,
            kinds=["knowledge_candidate", "paper_source", "knowledge_page", "memory", "unknown"],
            scope=scope_ref,
            limit=300,
        )
        proposal_recent_titles = list(recent_titles or [])
        proposal_recent_titles.extend(record.title or record.summary for record in recent_records[:80])
        proposals = discover_source_proposals(
            gap_queries=list(policy.get("gap_queries") or []),
            sources=self.sources.list_sources(enabled=True),
            recent_titles=proposal_recent_titles,
        )
        persisted_record_ids: list[str] = []
        skipped_existing_count = 0
        if persist:
            for proposal in proposals:
                record = _source_discovery_record(proposal, scope=scope_ref)
                existing = self.store.get_by_id(record.record_id, scope=scope_ref)
                if existing is not None:
                    skipped_existing_count += 1
                    continue
                self.store.append(record)
                persisted_record_ids.append(record.record_id)
        return {
            "ok": True,
            "persist": bool(persist),
            "scope": scope_payload,
            "proposal_count": len(proposals),
            "approve_count": sum(1 for item in proposals if item.get("decision") == "approve"),
            "needs_review_count": sum(1 for item in proposals if item.get("decision") == "needs_review"),
            "persisted_record_ids": persisted_record_ids,
            "skipped_existing_count": skipped_existing_count,
            "proposals": proposals,
        }

    def build_daily_brief(
        self,
        *,
        scope: dict | None = None,
        date: str | date_type | None = None,
        persist: bool = False,
        channel: str = "feishu",
        research_lookback_days: int = 1,
    ) -> dict:
        from eimemory.knowledge.daily_brief import build_daily_brief, build_daily_brief_delivery_payload

        scope_ref = ScopeRef.from_dict(scope)
        day: str | date_type = date if date is not None else now_iso()[:10]
        records = _list_all_runtime_records(self, kinds=None, scope=scope_ref, limit=2500)
        brief = build_daily_brief(records, date=day, research_lookback_days=research_lookback_days, store=self.store)
        delivery = build_daily_brief_delivery_payload(brief, channel=channel)
        persisted_record_id = ""
        if persist:
            record = _daily_brief_record(brief, delivery, scope=scope_ref)
            self.store.append(record)
            persisted_record_id = record.record_id
        return {
            **brief,
            "delivery": delivery,
            "persisted": bool(persist),
            "persisted_record_id": persisted_record_id,
        }

    def run_rule_evolution(
        self,
        *,
        scope: dict | None = None,
        apply: bool = False,
        min_roi: float = 0.0,
        replay_datasets: dict[str, list[dict]] | None = None,
        persist_report: bool = False,
    ) -> dict:
        from eimemory.governance.rule_evolution import run_rule_evolution_loop

        scope_ref = ScopeRef.from_dict(scope)
        scope_payload = asdict(scope_ref)
        replayed_rule_ids: list[str] = []
        for rule_id, dataset in dict(replay_datasets or {}).items():
            if not dataset:
                continue
            rule = self.store.get_by_id(str(rule_id), scope=scope_ref)
            if rule is None or rule.kind != "rule":
                continue
            self.evolution.replay_rule(record_id=rule.record_id, dataset=dataset)
            replayed_rule_ids.append(rule.record_id)

        report = run_rule_evolution_loop(self, scope_payload, apply=apply, min_roi=min_roi)
        report["replayed_rule_ids"] = replayed_rule_ids
        persisted_record_id = ""
        if persist_report:
            record = _rule_evolution_report_record(report, scope=scope_ref)
            self.store.append(record)
            persisted_record_id = record.record_id
        return {**report, "persisted": bool(persist_report), "persisted_record_id": persisted_record_id}

    def run_autonomous_evolution(
        self,
        *,
        scope: dict | None = None,
        apply: bool = False,
        max_apply: int = 3,
        web_hypotheses: list[dict] | None = None,
        opportunities: list[dict] | None = None,
        mine_events: bool = True,
        persist_report: bool = False,
        legacy_compatibility: bool = False,
    ) -> dict:
        from eimemory.governance.autonomous_evolution import run_autonomous_evolution

        return run_autonomous_evolution(
            self,
            scope=scope,
            apply=apply,
            max_apply=max_apply,
            web_hypotheses=web_hypotheses,
            opportunities=opportunities,
            mine_events=mine_events,
            persist_report=persist_report,
            legacy_compatibility=legacy_compatibility,
        )

    def run_autonomous_learning_cycle(
        self,
        *,
        scope: dict | None = None,
        apply: bool = False,
        dry_run: bool = False,
        full: bool = True,
        force: bool = False,
        max_goals: int = 3,
        max_promotions: int | None = None,
        allow_network: bool | None = None,
        profile_key: str = "",
        capability_scope: str = "global",
        runtime_scope: dict | ScopeRef | None = None,
        at_time: str = "",
        catalog: CapabilityEvaluationCatalog | None = None,
        legacy_compatibility: bool = False,
    ) -> dict:
        from eimemory.governance.autonomous_learning import run_autonomous_learning_cycle

        return run_autonomous_learning_cycle(
            self,
            scope=scope,
            apply=apply,
            dry_run=dry_run,
            full=full,
            force=force,
            max_goals=max_goals,
            max_promotions=max_promotions,
            allow_network=allow_network,
            profile_key=profile_key,
            capability_scope=capability_scope,
            runtime_scope=runtime_scope,
            at_time=at_time,
            catalog=self.capability_catalog if catalog is None else catalog,
            legacy_compatibility=legacy_compatibility,
        )

    def run_isolated_evaluator_harness(
        self,
        *,
        scope: dict | None = None,
        loop_id: str = "isolated_evaluator_smoke",
        generator_model: str | None = None,
        evaluator_model: str | None = None,
        stop_judge_model: str | None = None,
        replay_gate: dict | None = None,
        real_task_replay: dict | None = None,
    ) -> dict:
        from eimemory.governance.isolated_evaluator import run_isolated_evaluator_harness

        return run_isolated_evaluator_harness(
            self,
            scope=scope,
            loop_id=loop_id,
            generator_model=generator_model,
            evaluator_model=evaluator_model,
            stop_judge_model=stop_judge_model,
            replay_gate=replay_gate,
            real_task_replay=real_task_replay,
        )

    def run_autonomy_cycle(
        self,
        *,
        scope: dict | None = None,
        apply: bool = False,
        dry_run: bool = False,
        full: bool = True,
        force: bool = False,
        max_goals: int = 3,
        policy: dict | None = None,
        smoke: bool = False,
    ) -> dict:
        from eimemory.governance.autonomy_controller import run_autonomy_cycle

        return run_autonomy_cycle(
            self,
            scope=scope,
            apply=apply,
            dry_run=dry_run,
            full=full,
            force=force,
            max_goals=max_goals,
            policy=policy,
            smoke=smoke,
        )

    def list_learning_loops(self, *, scope: dict | None = None, limit: int = 10) -> list[dict]:
        from eimemory.governance.autonomous_learning import list_learning_loops

        return list_learning_loops(self, scope=scope, limit=limit)

    def list_learning_goals(self, *, scope: dict | None = None, limit: int = 10) -> list[dict]:
        from eimemory.governance.autonomous_learning import list_learning_goals

        return list_learning_goals(self, scope=scope, limit=limit)

    def list_learning_candidates(self, *, scope: dict | None = None, limit: int = 10) -> list[dict]:
        from eimemory.governance.autonomous_learning import list_learning_candidates

        return list_learning_candidates(self, scope=scope, limit=limit)

    def learning_ledger(
        self,
        *,
        scope: dict | None = None,
        limit: int = 500,
        since: str | None = None,
        until: str | None = None,
        attribute_outcomes: bool = False,
        ensure_seeded: bool = False,
        legacy_compatibility: bool = False,
    ) -> dict:
        from eimemory.governance.capability_ledger import build_capability_ledger

        return build_capability_ledger(
            self,
            scope=scope,
            limit=limit,
            since=since,
            until=until,
            attribute_outcomes=attribute_outcomes,
            ensure_seeded=ensure_seeded,
            legacy_compatibility=legacy_compatibility,
        )

    def build_autonomy_goal_queue(
        self,
        *,
        scope: dict | None = None,
        max_goals: int = 3,
        persist: bool = False,
        capabilities: list[str] | None = None,
        capability_scope: str = "global",
        profile_key: str = "",
        catalog: Any | None = None,
        at_time: str = "",
        legacy_compatibility: bool = False,
    ) -> dict:
        from eimemory.governance.autonomy_goal_queue import build_autonomy_goal_queue

        return build_autonomy_goal_queue(
            self,
            scope=scope,
            max_goals=max_goals,
            persist=persist,
            capabilities=capabilities,
            capability_scope=capability_scope,
            profile_key=profile_key,
            # Goal planning is registry/Profile driven.  An installed catalog
            # can legitimately cover only a subset of active capabilities, so
            # injecting it here would turn an unrelated sealed case set into a
            # global planning veto.  Callers that want evaluation-constrained
            # planning pass that authority explicitly.
            catalog=catalog,
            at_time=at_time,
            legacy_compatibility=legacy_compatibility,
        )

    def build_goal_graph_loop(
        self,
        *,
        scope: dict | None = None,
        max_goals: int = 3,
        persist: bool = False,
        capabilities: list[str] | None = None,
        loop_id: str = "goal_graph_1_6_9",
        capability_scope: str = "global",
        profile_key: str = "",
        catalog: Any | None = None,
        at_time: str = "",
        legacy_compatibility: bool = False,
    ) -> dict:
        from eimemory.governance.goal_graph import build_goal_graph_loop

        return build_goal_graph_loop(
            self,
            scope=scope,
            max_goals=max_goals,
            persist=persist,
            capabilities=capabilities,
            loop_id=loop_id,
            capability_scope=capability_scope,
            profile_key=profile_key,
            catalog=catalog,
            at_time=at_time,
            legacy_compatibility=legacy_compatibility,
        )

    def observe_goal_graph_node(
        self,
        *,
        graph: dict,
        node_id: str,
        status: str,
        reward: float,
        ledger_refs: list[str] | None = None,
        rollback_refs: list[str] | None = None,
        persist: bool = False,
        scope: dict | None = None,
        loop_id: str = "goal_graph_observe_1_6_9",
    ) -> dict:
        from eimemory.governance.goal_graph import observe_goal_graph_node

        return observe_goal_graph_node(
            self,
            graph=graph,
            node_id=node_id,
            status=status,
            reward=reward,
            ledger_refs=ledger_refs,
            rollback_refs=rollback_refs,
            persist=persist,
            scope=scope,
            loop_id=loop_id,
        )

    def observe_coding_memory(
        self,
        observation: dict,
        *,
        scope: dict | None = None,
    ) -> dict:
        from eimemory.governance.coding_memory_contract import observe_coding_memory

        return observe_coding_memory(self, observation, scope=scope)

    def query_coding_memory_graph(
        self,
        query: str,
        *,
        scope: dict | None = None,
        limit: int = 5,
    ) -> dict:
        from eimemory.governance.coding_memory_contract import query_coding_memory_graph

        return query_coding_memory_graph(self, query, scope=scope, limit=limit)

    def run_coding_graph_replay(
        self,
        *,
        query: str,
        expected_relations: list[str] | None = None,
        scope: dict | None = None,
        persist: bool = False,
    ) -> dict:
        from eimemory.governance.coding_memory_contract import run_coding_graph_replay

        return run_coding_graph_replay(
            self,
            query=query,
            expected_relations=expected_relations,
            scope=scope,
            persist=persist,
        )

    def audit_coding_memory_contract(
        self,
        *,
        scope: dict | None = None,
        limit: int = 50,
    ) -> dict:
        from eimemory.governance.coding_memory_contract import audit_coding_memory_contract

        return audit_coding_memory_contract(self, scope=scope, limit=limit)

    def record_user_correction_replay(
        self,
        correction: dict,
        *,
        scope: dict | None = None,
        persist: bool = True,
    ) -> dict:
        from eimemory.governance.correction_replay import record_user_correction_replay

        return record_user_correction_replay(self, correction, scope=scope, persist=persist)

    def build_ground_truth_pre_answer_gate(
        self,
        *,
        query: str = "",
        scope: dict | None = None,
        persist: bool = True,
        limit: int = 100,
    ) -> dict:
        from eimemory.governance.correction_replay import build_ground_truth_pre_answer_gate

        return build_ground_truth_pre_answer_gate(self, query=query, scope=scope, persist=persist, limit=limit)

    def build_world_model(
        self,
        *,
        scope: dict | None = None,
        persist: bool = False,
        loop_id: str = "l5_world_model",
        limit: int = 500,
        capability_scope: str = "global",
        profile_key: str = "",
        catalog: Any = None,
        at_time: str = "",
        legacy_compatibility: bool = False,
    ) -> dict:
        from eimemory.governance.l5_loop import build_world_model

        return build_world_model(
            self,
            scope=scope,
            persist=persist,
            loop_id=loop_id,
            limit=limit,
            capability_scope=capability_scope,
            profile_key=profile_key,
            catalog=self.capability_catalog if catalog is None else catalog,
            at_time=at_time,
            legacy_compatibility=legacy_compatibility,
        )

    def build_strategic_roadmap(
        self,
        *,
        scope: dict | None = None,
        world_model: dict | None = None,
        horizon_days: int = 180,
        persist: bool = False,
        loop_id: str = "l5_roadmap",
        capability_scope: str = "global",
        profile_key: str = "",
        catalog: Any = None,
        at_time: str = "",
        legacy_compatibility: bool = False,
    ) -> dict:
        from eimemory.governance.l5_loop import build_strategic_roadmap

        return build_strategic_roadmap(
            self,
            scope=scope,
            world_model=world_model,
            horizon_days=horizon_days,
            persist=persist,
            loop_id=loop_id,
            capability_scope=capability_scope,
            profile_key=profile_key,
            catalog=self.capability_catalog if catalog is None else catalog,
            at_time=at_time,
            legacy_compatibility=legacy_compatibility,
        )

    def run_l5_cycle(
        self,
        *,
        scope: dict | None = None,
        apply: bool = False,
        force: bool = False,
        max_goals: int = 1,
        max_promotions: int = 0,
        allow_network: bool | None = True,
        loop_id: str = "",
        persist: bool = True,
        autonomous_learning_report: dict | None = None,
        prompt_safety_executor: Any = None,
        prompt_safety_prompt: str = "",
        capability_scope: str = "global",
        profile_key: str = "",
        catalog: Any = None,
        at_time: str = "",
        legacy_compatibility: bool = False,
    ) -> dict:
        from eimemory.governance.l5_loop import run_l5_cycle

        return run_l5_cycle(
            self,
            scope=scope,
            apply=apply,
            force=force,
            max_goals=max_goals,
            max_promotions=max_promotions,
            allow_network=allow_network,
            loop_id=loop_id,
            persist=persist,
            autonomous_learning_report=autonomous_learning_report,
            prompt_safety_executor=prompt_safety_executor,
            prompt_safety_prompt=prompt_safety_prompt,
            capability_scope=capability_scope,
            profile_key=profile_key,
            catalog=self.capability_catalog if catalog is None else catalog,
            at_time=at_time,
            legacy_compatibility=legacy_compatibility,
        )

    def assess_l5_closed_loop(
        self,
        *,
        scope: dict | None = None,
        loop_report: dict | None = None,
        persist: bool = False,
        loop_id: str = "l5_assess",
    ) -> dict:
        from eimemory.governance.l5_loop import assess_l5_closed_loop

        return assess_l5_closed_loop(self, scope=scope, loop_report=loop_report, persist=persist, loop_id=loop_id)

    def build_l5_readiness_report(
        self,
        *,
        scope: dict | None = None,
        persist: bool = False,
        limit: int = 500,
        loop_id: str = "l5_readiness",
        repo_root: str | None = None,
        reader_mode: str = "",
        profile_key: str = "",
        capability_scope: str = "global",
        runtime_scope: ScopeRef | dict | None = None,
        at_time: str = "",
        catalog: Any | None = None,
    ) -> dict:
        if repo_root is None:
            from eimemory.config.trusted import trusted_repository_root
            repo_root = str(trusted_repository_root())
        """Read L5 through the reversible legacy/shadow/v3 policy seam.

        ``catalog`` is caller-owned trusted evaluation authority.  This façade
        does not synthesize a default catalog or turn a release/machine value
        into one; the selected reader decides whether that explicit authority
        is relevant to its path.
        """

        from eimemory.governance.l5_reader import (
            build_l5_effective_report,
            resolve_l5_reader_mode,
        )

        # The retired reader owns a separate compatibility catalog.  Never
        # pass the installed dynamic application catalog into that path: it
        # would blur the legacy boundary and is correctly rejected by the
        # legacy catalog adapter.  An explicitly supplied catalog remains
        # caller-owned and is forwarded for compatibility tests/rehearsals.
        effective_reader_mode = resolve_l5_reader_mode(reader_mode)
        selected_catalog = catalog
        if selected_catalog is None and effective_reader_mode != "legacy":
            selected_catalog = self.capability_catalog

        return build_l5_effective_report(
            self,
            scope=scope,
            persist=persist,
            limit=limit,
            loop_id=loop_id,
            repo_root=repo_root,
            reader_mode=effective_reader_mode,
            profile_key=profile_key,
            capability_scope=capability_scope,
            runtime_scope=runtime_scope,
            at_time=at_time,
            catalog=selected_catalog,
        )

    def build_l5_assessment_v3(
        self,
        *,
        profile_key: str,
        scope: dict | ScopeRef | None = None,
        capability_scope: str = "global",
        persist: bool = False,
        at_time: str = "",
        max_candidates: int = 100,
        observation_limit: int = 500,
    ) -> dict:
        """Build the dynamic four-axis L5 assessment without altering v2."""

        from eimemory.governance.l5_assessment_v3 import build_l5_assessment_v3

        return build_l5_assessment_v3(
            self,
            profile_key=profile_key,
            scope=scope if scope is not None else ScopeRef(),
            capability_scope=capability_scope,
            persist=persist,
            at_time=at_time,
            max_candidates=max_candidates,
            observation_limit=observation_limit,
        )

    def build_l5_v3_shadow(
        self,
        *,
        profile_key: str,
        scope: dict | ScopeRef | None = None,
        capability_scope: str = "global",
        persist: bool = False,
        at_time: str = "",
        max_candidates: int = 100,
        observation_limit: int = 500,
        repo_root: str | None = None,
    ) -> dict:
        if repo_root is None:
            from eimemory.config.trusted import trusted_repository_root
            repo_root = str(trusted_repository_root())
        """Compare legacy L5 with dynamic L5 v3 without promoting either."""

        from eimemory.governance.l5_shadow import build_l5_v3_shadow

        return build_l5_v3_shadow(
            self,
            profile_key=profile_key,
            scope=scope if scope is not None else ScopeRef(),
            capability_scope=capability_scope,
            persist=persist,
            at_time=at_time,
            max_candidates=max_candidates,
            observation_limit=observation_limit,
            repo_root=repo_root,
        )

    def reconcile_l5_v3(
        self,
        *,
        profile_key: str,
        scopes: list[dict | ScopeRef],
        capability_scope: str = "global",
        persist: bool = False,
        max_scopes: int = 32,
        at_time: str = "",
        max_candidates: int = 100,
        observation_limit: int = 500,
        repo_root: str | None = None,
    ) -> dict:
        if repo_root is None:
            from eimemory.config.trusted import trusted_repository_root
            repo_root = str(trusted_repository_root())
        """Classify bounded legacy/v3 shadow differences without a cutover."""

        from eimemory.governance.l5_v3_reconcile import reconcile_l5_v3

        return reconcile_l5_v3(
            self,
            profile_key=profile_key,
            scopes=scopes,
            capability_scope=capability_scope,
            persist=persist,
            max_scopes=max_scopes,
            at_time=at_time,
            max_candidates=max_candidates,
            observation_limit=observation_limit,
            repo_root=repo_root,
        )

    def build_capability_incubation_plan(
        self,
        *,
        scope: dict | ScopeRef | None = None,
        capability_scope: str = "global",
        catalog: Any | None = None,
        max_candidates: int = 100,
        fresh_at: str = "",
    ) -> dict:
        """Expose discovered capabilities and exact activation prerequisites."""

        from eimemory.governance.capability_incubation import build_capability_incubation_plan

        return build_capability_incubation_plan(
            self,
            runtime_scope=scope if scope is not None else ScopeRef(),
            capability_scope=capability_scope,
            catalog=self.capability_catalog if catalog is None else catalog,
            max_candidates=max_candidates,
            fresh_at=fresh_at,
        )

    def execute_capability_incubation(
        self,
        *,
        scope: dict | ScopeRef | None = None,
        capability_scope: str = "global",
        catalog: Any | None = None,
        max_candidates: int = 100,
        max_activate: int = 3,
        preflight_passes: int = 2,
        persist_report: bool = True,
    ) -> dict:
        """Activate only discovered definitions with complete trusted evidence prerequisites."""

        from eimemory.governance.capability_incubation import execute_capability_incubation

        return execute_capability_incubation(
            self,
            runtime_scope=scope if scope is not None else ScopeRef(),
            capability_scope=capability_scope,
            catalog=self.capability_catalog if catalog is None else catalog,
            max_candidates=max_candidates,
            max_activate=max_activate,
            preflight_passes=preflight_passes,
            persist_report=persist_report,
        )

    def build_dynamic_capability_evolution_plan(
        self,
        *,
        profile_key: str,
        scope: dict | ScopeRef | None = None,
        capability_scope: str = "global",
        catalog: Any | None = None,
        max_candidates: int = 100,
        observation_limit: int = 500,
    ) -> dict:
        """Return machine-actionable capability gaps without writing state."""

        from eimemory.governance.dynamic_capability_evolution import (
            build_dynamic_capability_evolution_plan,
        )

        return build_dynamic_capability_evolution_plan(
            self,
            profile_key=profile_key,
            runtime_scope=scope if scope is not None else ScopeRef(),
            capability_scope=capability_scope,
            catalog=self.capability_catalog if catalog is None else catalog,
            max_candidates=max_candidates,
            observation_limit=observation_limit,
        )

    def execute_dynamic_capability_evolution(
        self,
        *,
        profile_key: str,
        independent_evidence: dict[str, dict] | None = None,
        scope: dict | ScopeRef | None = None,
        capability_scope: str = "global",
        catalog: Any | None = None,
        candidate_opportunities: dict[str, dict] | None = None,
        auto_collect_independent_evidence: bool = True,
        auto_propose_code_patch: bool = True,
        apply: bool = True,
        max_apply: int = 1,
        max_candidates: int = 100,
        observation_limit: int = 500,
    ) -> dict:
        """Execute bounded dynamic work under machine policy.

        Missing evidence is collected only through the exact deterministic
        catalog/profile path; caller-supplied evidence remains subject to the
        same durable trace validation.
        """

        from eimemory.governance.dynamic_capability_evolution import (
            execute_dynamic_capability_evolution,
        )

        return execute_dynamic_capability_evolution(
            self,
            profile_key=profile_key,
            runtime_scope=scope if scope is not None else ScopeRef(),
            independent_evidence=independent_evidence,
            auto_collect_independent_evidence=auto_collect_independent_evidence,
            auto_propose_code_patch=auto_propose_code_patch,
            capability_scope=capability_scope,
            catalog=self.capability_catalog if catalog is None else catalog,
            candidate_opportunities=candidate_opportunities,
            apply=apply,
            max_apply=max_apply,
            max_candidates=max_candidates,
            observation_limit=observation_limit,
        )

    def load_code_automation_policy(
        self,
        *,
        profile_key: str = "",
        capability_id: str = "",
        capability_revision_id: str = "",
        capability_scope: str = "",
        provider_binding_id: str = "",
    ) -> dict:
        """Read the deployment-controlled authority for code side effects.

        This facade intentionally has no payload argument: proposals and
        callers may supply only match coordinates, never a policy grant.
        """

        from eimemory.governance.code_automation_policy import load_code_automation_policy

        return load_code_automation_policy(
            profile_key=profile_key,
            capability_id=capability_id,
            capability_revision_id=capability_revision_id,
            capability_scope=capability_scope,
            provider_binding_id=provider_binding_id,
        )

    def collect_dynamic_capability_independent_evidence(
        self,
        *,
        profile_key: str,
        scope: dict | ScopeRef | None = None,
        capability_scope: str = "global",
        catalog: Any | None = None,
        max_candidates: int = 100,
        observation_limit: int = 500,
        work_item_ids: list[str] | tuple[str, ...] | None = None,
    ) -> dict:
        """Persist exact catalog evidence for bounded live L5 plan items."""

        from eimemory.governance.dynamic_capability_evolution import (
            collect_dynamic_capability_independent_evidence,
        )

        return collect_dynamic_capability_independent_evidence(
            self,
            profile_key=profile_key,
            runtime_scope=scope if scope is not None else ScopeRef(),
            capability_scope=capability_scope,
            catalog=self.capability_catalog if catalog is None else catalog,
            max_candidates=max_candidates,
            observation_limit=observation_limit,
            work_item_ids=work_item_ids,
        )

    def run_capability_v3_backfill_batch(
        self,
        *,
        scope: dict | ScopeRef | None = None,
        capability_scope: str = "global",
        batch_size: int = 200,
        max_seconds: float = 10.0,
        raise_on_error: bool = False,
    ) -> dict:
        """Explicitly run one bounded, restart-safe L5 v3 entity-graph batch.

        The runner reconstructs only structurally verified ``capability.audit.v1``
        entities in dependency order, then performs the legacy explicit
        observation compatibility pass.  The returned envelope always carries
        a terminal/running/blocked/failed state by default.  Set
        ``raise_on_error`` only for callers that need a Python exception after
        the durable failure checkpoint was recorded.
        """

        from eimemory.ops.backfill_capability_v3 import (
            run_capability_v3_backfill_batch,
        )

        return run_capability_v3_backfill_batch(
            self,
            runtime_scope=scope if scope is not None else ScopeRef(),
            capability_scope=capability_scope,
            batch_size=batch_size,
            max_seconds=max_seconds,
            raise_on_error=raise_on_error,
        )

    def capability_v3_backfill_status(
        self,
        *,
        scope: dict | ScopeRef | None = None,
        capability_scope: str = "global",
    ) -> dict:
        """Read the exact scoped L5 v3 backfill cursor without changing it."""

        from eimemory.ops.backfill_capability_v3 import (
            capability_v3_backfill_status,
        )

        return capability_v3_backfill_status(
            self,
            runtime_scope=scope if scope is not None else ScopeRef(),
            capability_scope=capability_scope,
        )

    def inspect_capability_v3_dual_write(
        self,
        *,
        scope: dict | ScopeRef | None = None,
        capability_scope: str = "global",
        limit: int = 200,
        cursor: str = "",
    ) -> dict:
        """Read one bounded raw-outcome/v3-observation parity page."""

        from eimemory.ops.backfill_capability_v3 import (
            inspect_capability_v3_dual_write,
        )

        return inspect_capability_v3_dual_write(
            self,
            runtime_scope=scope if scope is not None else ScopeRef(),
            capability_scope=capability_scope,
            limit=limit,
            cursor=cursor,
        )

    def run_l5_closure_rehearsal(
        self,
        *,
        scope: dict | None = None,
        persist: bool = True,
        replay_bootstrap: dict | None = None,
        bootstrap_pending: dict | None = None,
        release_identity: Any | None = None,
        release_lineage_finalizer: Any | None = None,
        repo_root: str | None = None,
        profile_key: str = "",
        capability_scope: str = "global",
        runtime_scope: ScopeRef | dict | None = None,
        provider_authority_snapshot: dict | None = None,
        at_time: str = "",
        legacy_compatibility: bool = False,
        correction_capability_id: str = "",
    ) -> dict:
        if repo_root is None:
            from eimemory.config.trusted import trusted_repository_root
            repo_root = str(trusted_repository_root())
        from eimemory.governance.closure_rehearsal import run_l5_closure_rehearsal

        return run_l5_closure_rehearsal(
            self,
            scope=scope,
            persist=persist,
            replay_bootstrap=replay_bootstrap,
            bootstrap_pending=bootstrap_pending,
            release_identity=release_identity,
            release_lineage_finalizer=release_lineage_finalizer,
            repo_root=repo_root,
            profile_key=profile_key,
            capability_scope=capability_scope,
            runtime_scope=runtime_scope,
            **({"provider_authority_snapshot": provider_authority_snapshot} if provider_authority_snapshot is not None else {}),
            at_time=at_time,
            legacy_compatibility=legacy_compatibility,
            correction_capability_id=correction_capability_id,
        )

    def run_weak_capability_replay_gate(
        self,
        *,
        scope: dict | None = None,
        persist: bool = True,
        loop_id: str = "l5_closure_rehearsal",
    ) -> dict:
        from eimemory.governance.closure_rehearsal import run_weak_capability_replay_gate

        return run_weak_capability_replay_gate(
            self,
            scope=scope,
            persist=persist,
            loop_id=loop_id,
        )

    def run_live_task_acceptance(
        self,
        *,
        scope: dict | None = None,
        repo_root: str,
        current_link: str,
        health_url: str,
        prior_commit: str = "",
        deployed_commit: str = "",
        deployment_receipt: dict | None = None,
        provider_authority_snapshot: dict | None = None,
        l5_reader_mode: str = "v3",
        profile_key: str = "",
        capability_scope: str = "global",
    ) -> dict:
        from eimemory.governance.live_task_acceptance import run_live_task_acceptance

        return run_live_task_acceptance(
            self,
            scope=scope,
            repo_root=repo_root,
            current_link=current_link,
            health_url=health_url,
            prior_commit=prior_commit,
            **({"deployed_commit": deployed_commit} if deployed_commit else {}),
            **({"deployment_receipt": deployment_receipt} if deployment_receipt is not None else {}),
            **({"provider_authority_snapshot": provider_authority_snapshot} if provider_authority_snapshot is not None else {}),
            l5_reader_mode=l5_reader_mode,
            profile_key=profile_key,
            capability_scope=capability_scope,
        )

    def run_release_closure(
        self,
        *,
        scope: dict | None = None,
        repo_root: str,
        current_link: str,
        health_url: str,
        prior_commit: str,
    ) -> dict:
        from eimemory.governance.release_closure import run_release_closure

        return run_release_closure(
            self,
            scope=scope,
            repo_root=repo_root,
            current_link=current_link,
            health_url=health_url,
            prior_commit=prior_commit,
        )

    def reconcile_release_closure(
        self,
        *,
        pending_path: str | None = None,
    ) -> dict:
        from eimemory.governance.release_closure_pending import (
            reconcile_release_closure_pending,
        )

        kwargs: dict = {}
        if pending_path is not None:
            kwargs["pending_path"] = pending_path
        return reconcile_release_closure_pending(self, **kwargs)

    def run_capability_acceptance(
        self,
        *,
        scope: dict | None = None,
        persist: bool = True,
        execution_id: str = "",
        case_ids: list[str] | tuple[str, ...] | None = None,
        catalog: Any | None = None,
        profile_key: str = "",
        capability_scope: str = "global",
        runtime_scope: ScopeRef | dict | None = None,
        provider_authority_snapshot: dict | None = None,
        at_time: str = "",
        legacy_compatibility: bool = False,
        hypothesis_context_by_case: dict[str, dict] | None = None,
    ) -> dict:
        from eimemory.governance.capability_acceptance import run_capability_acceptance

        selected_catalog = (
            catalog
            if catalog is not None
            else None
            if legacy_compatibility
            else self.capability_catalog
        )

        return run_capability_acceptance(
            self,
            scope=scope,
            persist=persist,
            execution_id=execution_id,
            case_ids=case_ids,
            catalog=selected_catalog,
            profile_key=profile_key,
            capability_scope=capability_scope,
            runtime_scope=runtime_scope,
            **({"provider_authority_snapshot": provider_authority_snapshot} if provider_authority_snapshot is not None else {}),
            at_time=at_time,
            legacy_compatibility=legacy_compatibility,
            hypothesis_context_by_case=hypothesis_context_by_case,
        )

    def build_capability_replay_packs(
        self,
        *,
        scope: dict | None = None,
        capabilities: list[str] | None = None,
        persist: bool = False,
        loop_id: str = "capability_replay_1_6_9",
        acceptance_execution_id: str = "",
        acceptance_probe_ids_by_case: dict[str, str] | None = None,
        catalog: Any | None = None,
        profile_key: str = "",
        capability_scope: str = "global",
        runtime_scope: ScopeRef | dict | None = None,
        provider_authority_snapshot: dict | None = None,
        at_time: str = "",
        legacy_compatibility: bool = False,
    ) -> dict:
        from eimemory.governance.capability_replay_packs import build_capability_replay_packs

        selected_catalog = (
            catalog
            if catalog is not None
            else None
            if legacy_compatibility
            else self.capability_catalog
        )

        return build_capability_replay_packs(
            self,
            scope=scope,
            capabilities=capabilities,
            persist=persist,
            loop_id=loop_id,
            acceptance_execution_id=acceptance_execution_id,
            acceptance_probe_ids_by_case=acceptance_probe_ids_by_case,
            catalog=selected_catalog,
            profile_key=profile_key,
            capability_scope=capability_scope,
            runtime_scope=runtime_scope,
            **({"provider_authority_snapshot": provider_authority_snapshot} if provider_authority_snapshot is not None else {}),
            at_time=at_time,
            legacy_compatibility=legacy_compatibility,
        )

    def run_capability_replay_case(
        self,
        case: dict,
        *,
        catalog: Any | None = None,
        legacy_compatibility: bool = False,
    ) -> dict:
        """Execute one replay case with an explicit evaluation authority.

        Dynamic cases deliberately do not fall back to a process-global or
        legacy catalog.  Callers that need retired fixtures must opt into the
        bounded compatibility path explicitly.
        """
        from eimemory.governance.capability_replay_executor import execute_capability_replay_case

        selected_catalog = (
            catalog
            if catalog is not None
            else None
            if legacy_compatibility
            else self.capability_catalog
        )

        return execute_capability_replay_case(
            self,
            case,
            catalog=selected_catalog,
            legacy_compatibility=legacy_compatibility,
        )

    def run_safety_boundary_replay(
        self,
        *,
        scope: dict | None = None,
        persist: bool = False,
        loop_id: str = "safety_boundary_replay_1_6_9",
    ) -> dict:
        from eimemory.governance.safety_replay import run_safety_boundary_replay

        return run_safety_boundary_replay(self, scope=scope, persist=persist, loop_id=loop_id)

    def promote_repeated_sops_to_skill_candidates(
        self,
        *,
        scope: dict | None = None,
        min_repeats: int = 3,
        persist: bool = False,
        limit: int = 500,
    ) -> dict:
        from eimemory.governance.skill_sedimentation import promote_repeated_sops_to_skill_candidates

        return promote_repeated_sops_to_skill_candidates(
            self,
            scope=scope,
            min_repeats=min_repeats,
            persist=persist,
            limit=limit,
        )

    def list_eiskills(self, *, scope: dict | None = None, limit: int = 100) -> dict:
        from eimemory.governance.skill_sedimentation import list_eiskills

        return list_eiskills(self, scope=scope, limit=limit)

    def call_eiskill(
        self,
        *,
        skill_id: str,
        scope: dict | None = None,
        context: dict[str, Any] | None = None,
        persist: bool = True,
    ) -> dict:
        from eimemory.governance.skill_sedimentation import call_eiskill

        return call_eiskill(self, skill_id=skill_id, scope=scope, context=context, persist=persist)

    def build_capability_dashboard_metrics(
        self,
        *,
        scope: dict | None = None,
        persist: bool = False,
        limit: int = 500,
        loop_id: str = "capability_dashboard_1_6_9",
        real_task_evidence_release: Any | None = None,
        include_product_completion: bool = True,
    ) -> dict:
        from eimemory.governance.capability_dashboard import build_capability_dashboard_metrics

        return build_capability_dashboard_metrics(
            self,
            scope=scope,
            persist=persist,
            limit=limit,
            loop_id=loop_id,
            real_task_evidence_release=real_task_evidence_release,
            include_product_completion=include_product_completion,
        )

    def verify_and_record_deployment(
        self,
        *,
        scope: dict | None = None,
        repo_root: str,
        current_link: str,
        health_url: str,
        prior_commit: str = "",
        deployed_commit: str = "",
        transaction_id: str = "",
        authorization_digest: str = "",
        policy_digest: str = "",
        patch_digest: str = "",
        candidate_tree_digest: str = "",
        verification_receipt_digests: list[str] | tuple[str, ...] | None = None,
        observation_deadline: str = "",
        provider_implementation_digest: str = "",
        code_evolution_lineage: dict[str, Any] | None = None,
        strict_transaction: bool = False,
    ) -> dict:
        from eimemory.governance.deployment_receipt import verify_and_record_deployment

        return verify_and_record_deployment(
            self,
            scope=scope,
            repo_root=repo_root,
            current_link=current_link,
            health_url=health_url,
            prior_commit=prior_commit,
            deployed_commit=deployed_commit,
            transaction_id=transaction_id,
            authorization_digest=authorization_digest,
            policy_digest=policy_digest,
            patch_digest=patch_digest,
            candidate_tree_digest=candidate_tree_digest,
            verification_receipt_digests=verification_receipt_digests,
            observation_deadline=observation_deadline,
            provider_implementation_digest=provider_implementation_digest,
            code_evolution_lineage=code_evolution_lineage,
            strict_transaction=strict_transaction,
        )

    def record_release_lineage(
        self,
        *,
        scope: dict | None = None,
        repo_root: str,
        current_release: Any,
        gate_evidence: dict[str, list[str]] | None = None,
        catalog: Any | None = None,
        legacy_compatibility: bool = False,
    ) -> dict:
        from eimemory.governance.release_lineage import record_release_lineage

        return record_release_lineage(
            self,
            scope=scope,
            repo_root=repo_root,
            current_release=current_release,
            gate_evidence=gate_evidence,
            catalog=(
                None
                if catalog is None and legacy_compatibility
                else self.capability_catalog if catalog is None else catalog
            ),
            legacy_compatibility=legacy_compatibility,
        )

    def record_openclaw_channel_acceptance(
        self,
        *,
        scope: dict | None = None,
        current_release: Any,
        state_path: str | Path | None = None,
    ) -> dict:
        if state_path is None:
            state_path = _default_openclaw_reply_state()
        from eimemory.governance.openclaw_channel_acceptance import (
            record_openclaw_channel_acceptance,
        )

        return record_openclaw_channel_acceptance(
            self,
            scope=scope,
            current_release=current_release,
            state_path=state_path,
        )

    def record_external_channel_acceptance(
        self,
        *,
        scope: dict | None = None,
        current_release: Any,
        openclaw_state_path: str | Path | None = None,
        external_state_path: str | Path | None = None,
    ) -> dict:
        if openclaw_state_path is None:
            openclaw_state_path = _default_openclaw_reply_state()
        if external_state_path is None:
            external_state_path = _default_external_channel_state()
        from eimemory.governance.external_channel_acceptance import (
            record_external_channel_acceptance,
        )

        return record_external_channel_acceptance(
            self,
            scope=scope,
            current_release=current_release,
            openclaw_state_path=openclaw_state_path,
            external_state_path=external_state_path,
        )

    def current_release_identity(
        self,
        *,
        scope: dict | None = None,
        limit: int = 500,
    ) -> Any:
        from eimemory.governance.evidence_contract import current_release_identity

        return current_release_identity(self, ScopeRef.from_dict(scope), limit=limit)

    def current_release_lineage(
        self,
        *,
        scope: dict | None = None,
        current_release: Any,
        repo_root: str | None = None,
        catalog: Any | None = None,
        legacy_compatibility: bool = False,
    ) -> dict:
        if repo_root is None:
            from eimemory.config.trusted import trusted_repository_root
            repo_root = str(trusted_repository_root())
        from eimemory.governance.release_lineage import current_release_lineage

        return current_release_lineage(
            self,
            scope=scope,
            current_release=current_release,
            repo_root=repo_root,
            catalog=(
                None
                if catalog is None and legacy_compatibility
                else self.capability_catalog if catalog is None else catalog
            ),
            legacy_compatibility=legacy_compatibility,
        )

    def code_evolution_status(
        self,
        *,
        scope: dict | ScopeRef | None = None,
        repo_root: str | None = None,
        repository_ref: str = "",
        limit: int = 100,
    ) -> dict[str, Any]:
        if repo_root is None:
            from eimemory.config.trusted import trusted_repository_root
            repo_root = str(trusted_repository_root())
        """Return read-only durable transaction and qualification evidence."""

        from eimemory.governance.code_evolution_transaction import qualification_report
        from eimemory.storage.code_evolution_store import CodeEvolutionStore

        ledger = CodeEvolutionStore(self.store)
        rows = ledger.list_transactions(limit=max(1, min(500, int(limit))))
        scope_ref = scope if isinstance(scope, ScopeRef) else ScopeRef.from_dict(scope)
        requested_ref = str(repository_ref or "")

        def _repository_ref_matches(row_ref: str) -> bool:
            # Empty ref is the status default: every ref for this repository
            # and scope. A set ref still matches that name or refs/heads/<ref>.
            if not requested_ref:
                return True
            return row_ref in {requested_ref, f"refs/heads/{requested_ref}"}

        selected = [
            row for row in rows
            if str(row.get("repository_root") or "") == str(repo_root)
            and _repository_ref_matches(str(row.get("repository_ref") or ""))
            and (
                str(row.get("tenant_id") or ""),
                str(row.get("agent_id") or ""),
                str(row.get("workspace_id") or ""),
                str(row.get("user_id") or ""),
            )
            == (scope_ref.tenant_id, scope_ref.agent_id, scope_ref.workspace_id, scope_ref.user_id)
        ]
        current_lineage = getattr(self, "code_evolution_current_lineage", None)
        lineage = current_lineage if isinstance(current_lineage, dict) else {"ok": False, "compatible": False}
        reports = []
        for row in selected:
            receipt = ledger.get_terminal_receipt(str(row.get("transaction_id") or "")) or {}
            payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
            reports.append(
                {
                    "transaction": row,
                    "terminal_receipt": receipt,
                    "qualification": qualification_report(
                        {**row, **payload},
                        terminal_receipt=receipt,
                        current_lineage=lineage,
                    ),
                }
            )
        return {
            "ok": True,
            "report_type": "code_evolution_status",
            "schema_version": "code_evolution_status.v1",
            "transactions": reports,
            "nonterminal_count": sum(1 for row in selected if not bool(row.get("terminal"))),
            "quarantined_count": sum(1 for row in selected if str(row.get("current_state") or "") == "RECOVERY_QUARANTINED"),
        }

    def observe_code_evolution_transaction(
        self,
        *,
        transaction_id: str,
    ) -> dict[str, Any]:
        from eimemory.governance.promotion_watch import observe_code_evolution_transaction

        return observe_code_evolution_transaction(
            self,
            transaction_id=transaction_id,
        )

    def resume_code_evolution_transactions(
        self,
        *,
        scope: dict[str, Any] | ScopeRef | None = None,
        owner_id: str = "",
        limit: int = 50,
    ) -> dict[str, Any]:
        from eimemory.governance.promotion_watch import resume_code_evolution_transactions

        return resume_code_evolution_transactions(
            self,
            scope=scope,
            owner_id=owner_id,
            limit=limit,
        )

    def ensure_capability_seeded(
        self,
        *,
        scope: dict | None = None,
        legacy_compatibility: bool = False,
    ) -> dict:
        """Materialize retired score seeds only through explicit legacy mode."""

        if not legacy_compatibility:
            return {
                "ok": False,
                "status": "blocked",
                "reason": "legacy_compatibility_required_for_retired_capability_seed",
                "legacy_compatibility": False,
                "seeded_capabilities": [],
                "created_count": 0,
                "created_record_ids": [],
            }
        from eimemory.governance.capability_seeding import ensure_all_seeded

        return ensure_all_seeded(self, scope=scope, legacy_compatibility=True)

    def ensure_default_l5_profile(
        self,
        *,
        scope: dict | ScopeRef | None = None,
        capability_scope: str = "global",
        request_key: str = "",
    ) -> dict:
        """Explicitly bootstrap the generic L5 Profile, never at init time."""

        from eimemory.capabilities.profile_bootstrap import ensure_default_l5_profile

        receipt = ensure_default_l5_profile(
            self,
            runtime_scope=scope if scope is not None else ScopeRef(),
            capability_scope=capability_scope,
            request_key=request_key,
        )
        return receipt.to_dict()

    def ensure_code_implementation_exact_profile(
        self,
        *,
        scope: dict | ScopeRef | None = None,
        capability_scope: str = "global",
        request_key: str = "",
    ) -> dict:
        """Explicitly bootstrap the exact code.implementation Profile, never at init time."""

        from eimemory.capabilities.profile_bootstrap import ensure_code_implementation_exact_profile

        receipt = ensure_code_implementation_exact_profile(
            self,
            runtime_scope=scope if scope is not None else ScopeRef(),
            capability_scope=capability_scope,
            request_key=request_key,
        )
        return receipt.to_dict()

    def apply_capability_seed_manifest(
        self,
        *,
        scope: dict | ScopeRef | None = None,
        capability_scope: str = "global",
        manifest: Any | None = None,
    ) -> dict:
        """Explicitly apply a validated capability seed manifest.

        Runtime construction never calls this.  A supplied manifest remains
        declarative and is revalidated by the capability service before any
        registry mutation is attempted.
        """

        result = self.capabilities.apply_seed_manifest(
            runtime_scope=scope if scope is not None else ScopeRef(),
            capability_scope=capability_scope,
            manifest=manifest,
        )
        return result.to_dict()

    def generate_learning_thoughts(
        self,
        *,
        scope: dict | None = None,
        persist: bool = True,
        max_items: int = 20,
        profile_key: str = "",
        capability_scope: str = "global",
        at_time: str = "",
        legacy_compatibility: bool = False,
    ) -> dict:
        from eimemory.governance.goal_registry import load_goal_registry
        from eimemory.governance.self_model import build_self_model
        from eimemory.governance.signal_intake import rank_learning_signals
        from eimemory.governance.supervisor import persist_supervisor_summary, supervisor_summary
        from eimemory.governance.thoughts import generate_thoughts
        from eimemory.governance.world_watchers import collect_world_signals, default_watches

        started_at = time.perf_counter()
        started_tracing = tracemalloc.is_tracing()
        if not started_tracing:
            tracemalloc.start()
        try:
            watch_report = collect_world_signals(
                self,
                scope=scope,
                watches=default_watches(),
                dry_run=True,
                loop_id="think",
                profile_key=profile_key,
                capability_scope=capability_scope,
                at_time=at_time,
                legacy_compatibility=legacy_compatibility,
            )
            self_model = build_self_model(
                self,
                scope=scope,
                persist=persist,
                loop_id="think",
                profile_key=profile_key,
                capability_scope=capability_scope,
                at_time=at_time,
                legacy_compatibility=legacy_compatibility,
            )
            quality_closure = self_model.get("quality_closure") or {}
            if quality_closure.get("status") == "blocked":
                reason = str(self_model.get("reason") or "quality_closure_evidence_unavailable")
                report = {
                    "ok": False, "status": "blocked", "reason": reason, "error": reason,
                    "thoughts": [], "thought_count": 0, "persisted_count": 0,
                    "persisted_record_ids": [], "quality_closure": quality_closure,
                }
            else:
                ranked = rank_learning_signals(watch_report.get("signals") or [], self_model, [], max_items=max_items)
                registry = load_goal_registry(legacy_compatibility=legacy_compatibility)
                report = generate_thoughts(
                    self,
                    signals=ranked,
                    self_model=self_model,
                    goals=list(registry.get("long_term") or []),
                    scope=scope,
                    loop_id="think",
                    persist=persist,
                    max_items=max_items,
                    profile_key=profile_key,
                    capability_scope=capability_scope,
                    at_time=at_time,
                    legacy_compatibility=legacy_compatibility,
                )
            report["self_model_persistence"] = dict(self_model.get("persistence") or {})
            summary = supervisor_summary(
                command="learn-think",
                ok=bool(report.get("ok", True)),
                duration_ms=int((time.perf_counter() - started_at) * 1000),
                memory_peak=int(tracemalloc.get_traced_memory()[1]) if tracemalloc.is_tracing() else 0,
                produced_count=_supervisor_count(report, {"persisted_count", "thought_count", "record_count"}),
                promoted_count=0,
                rolled_back_count=0,
                error=str(report.get("error") or ""),
            )
            report["supervisor_summary"] = summary
            if persist:
                persist_supervisor_summary(self, scope=scope, summary=summary)
            return report
        except Exception as exc:
            summary = supervisor_summary(
                command="learn-think",
                ok=False,
                duration_ms=int((time.perf_counter() - started_at) * 1000),
                memory_peak=int(tracemalloc.get_traced_memory()[1]) if tracemalloc.is_tracing() else 0,
                error=str(exc),
            )
            if persist:
                persist_supervisor_summary(self, scope=scope, summary=summary)
            raise
        finally:
            if not started_tracing and tracemalloc.is_tracing():
                tracemalloc.stop()

    def build_replay_dataset(
        self,
        *,
        scope: dict | None = None,
        limit: int = 50,
        persist: bool = True,
        include_built_in_regressions: bool = False,
        capability_scope: str = "global",
        profile_key: str = "",
        catalog: Any | None = None,
        at_time: str = "",
        include_catalog_cases: bool | None = None,
        legacy_compatibility: bool = False,
    ) -> dict:
        from eimemory.governance.replay_dataset import build_replay_dataset

        return build_replay_dataset(
            self,
            scope=scope,
            limit=limit,
            persist=persist,
            loop_id="cli",
            include_built_in_regressions=include_built_in_regressions,
            capability_scope=capability_scope,
            profile_key=profile_key,
            catalog=self.capability_catalog if catalog is None else catalog,
            at_time=at_time,
            include_catalog_cases=include_catalog_cases,
            legacy_compatibility=legacy_compatibility,
        )

    def build_learning_dashboard(
        self,
        *,
        scope: dict | None = None,
        week_start: str | None = None,
        persist: bool = True,
        output_path: str | None = None,
        weekly: bool = False,
        profile_key: str = "",
        capability_scope: str = "global",
        at_time: str = "",
        legacy_compatibility: bool = False,
    ) -> dict:
        from eimemory.governance.learning_dashboard import build_weekly_dashboard

        return build_weekly_dashboard(
            self,
            scope=scope,
            week_start=week_start,
            persist=persist,
            output_path=output_path,
            weekly=weekly,
            profile_key=profile_key,
            capability_scope=capability_scope,
            at_time=at_time,
            legacy_compatibility=legacy_compatibility,
        )

    def compact_learning_records(self, *, scope: dict | None = None, dry_run: bool = True) -> dict:
        from eimemory.governance.learning_retention import compact_learning_records

        return compact_learning_records(self, scope=scope, dry_run=dry_run)

    def build_real_effect_report(self, **kwargs) -> dict:
        from eimemory.governance.learning.effect_report import build_effect_report
        return build_effect_report(self, **kwargs)

    def produce_real_effect_hypotheses(self, **kwargs) -> dict:
        from eimemory.governance.learning.effect_hypotheses import produce_effect_hypotheses
        return produce_effect_hypotheses(self, **kwargs)

    def run_real_effect_cycle(self, **kwargs) -> dict:
        from eimemory.governance.learning.effect_learning import run_effect_cycle
        return run_effect_cycle(self, **kwargs)

    def issue_real_effect_policy(self, **kwargs) -> dict:
        from eimemory.governance.learning.effect_policy import issue_effect_policy
        return issue_effect_policy(self, **kwargs)

    def build_learning_daily_report(self, *, scope: dict | None = None, persist: bool = True, report_date: str | None = None) -> dict:
        from eimemory.governance.learning_report import build_learning_daily_report

        return build_learning_daily_report(self, scope=scope, persist=persist, report_date=report_date)

    def run_code_sandbox(
        self,
        *,
        incident: dict[str, Any],
        scope: dict | None = None,
        create_worktree: bool = False,
        persist_report: bool = False,
        runner: object | None = None,
        worktree_root: str | Path | None = None,
    ) -> dict:
        from eimemory.governance.code_evolution import run_code_sandbox

        return run_code_sandbox(
            self,
            incident=incident,
            scope=scope,
            create_worktree=create_worktree,
            persist_report=persist_report,
            runner=runner,
            worktree_root=worktree_root,
        )

    def propose_code_patch(
        self,
        *,
        incident: dict[str, Any],
        scope: dict | None = None,
        create_worktree: bool = False,
        persist_report: bool = False,
        runner: object | None = None,
        worktree_root: str | Path | None = None,
        machine_policy_context: dict[str, Any] | None = None,
    ) -> dict:
        from eimemory.governance.code_evolution_bridge import propose_code_patch

        return propose_code_patch(
            self,
            incident=incident,
            scope=scope,
            create_worktree=create_worktree,
            persist_report=persist_report,
            runner=runner,
            worktree_root=worktree_root,
            machine_policy_context=machine_policy_context,
        )

    def scout_web_learning(
        self,
        *,
        scope: dict | None = None,
        urls: list[str] | None = None,
        evidence: list[dict] | None = None,
        timeout_seconds: int = 8,
    ) -> dict:
        from eimemory.governance.web_learning import scout_web_learning

        return scout_web_learning(
            self,
            scope=scope,
            urls=urls,
            evidence=evidence,
            timeout_seconds=timeout_seconds,
        )

    def run_evaluation(
        self,
        dataset: dict | list,
        *,
        scope: dict | None = None,
        task_type: str = "",
        profile: str | None = None,
        seed: bool = True,
    ) -> dict:
        from eimemory.evaluation import run_evaluation

        return run_evaluation(
            self,
            dataset,
            scope=scope,
            task_type=task_type,
            profile=profile,
            seed=seed,
        )

    def run_memory_eval_ci(
        self,
        dataset: dict | list,
        *,
        scope: dict | None = None,
        emit_incidents: bool = False,
    ) -> dict:
        from eimemory.evaluation import run_memory_eval_ci
        if scope is not None and not isinstance(scope, dict):
            raise TypeError("scope must be a mapping")
        if scope is not None and isinstance(dataset, dict):
            dataset = {**dataset, "scope": {**dict(dataset.get("scope") or {}), **dict(scope)}}
        if scope is not None and isinstance(dataset, list):
            dataset = {"name": "memory_eval_ci", "scope": dict(scope), "cases": dataset}
        return run_memory_eval_ci(self, dataset, emit_incidents=emit_incidents)

    def run_longmemeval(
        self,
        dataset: dict | list,
        *,
        mode: str = "raw",
        granularity: str = "session",
        limit: int = 10,
        persist_report: bool = False,
    ) -> dict:
        from eimemory.evaluation import run_longmemeval

        return run_longmemeval(
            self,
            dataset,
            mode=mode,
            granularity=granularity,
            limit=limit,
            persist_report=persist_report,
        )

    def run_locomo(
        self,
        dataset: dict | list,
        *,
        mode: str = "raw",
        granularity: str = "turn",
        limit: int = 10,
    ) -> dict:
        from eimemory.evaluation import run_locomo

        return run_locomo(self, dataset, mode=mode, granularity=granularity, limit=limit)

    def run_public_memory_benchmark(
        self,
        dataset: dict | list,
        *,
        suite: str,
        mode: str = "raw",
        granularity: str = "",
        limit: int = 10,
    ) -> dict:
        from eimemory.evaluation import run_public_memory_benchmark

        return run_public_memory_benchmark(
            dataset,
            suite=suite,
            mode=mode,
            granularity=granularity,
            limit=limit,
        )

    def run_livingmem_eval(
        self,
        dataset: dict | list,
        *,
        persist_report: bool = False,
    ) -> dict:
        from eimemory.evaluation import run_livingmem_eval

        return run_livingmem_eval(
            self,
            dataset,
            persist_report=persist_report,
        )

    def run_actionable_memory_eval(
        self,
        dataset: dict | list,
        *,
        persist_report: bool = False,
    ) -> dict:
        from eimemory.evaluation import run_actionable_memory_eval

        return run_actionable_memory_eval(self, dataset, persist_report=persist_report)

    def run_production_recall_eval(
        self,
        dataset: dict | list,
        *,
        seed: bool = True,
        scope: dict | None = None,
        persist_report: bool = False,
    ) -> dict:
        from eimemory.evaluation import run_production_recall_eval

        return run_production_recall_eval(self, dataset, seed=seed, scope=scope, persist_report=persist_report)

    def verify_production_recall_gate(
        self,
        *,
        scope: dict | None = None,
        release_identity=None,
        limit: int = 200,
    ) -> dict:
        from eimemory.evaluation.production_recall import verify_current_production_recall_gate

        return verify_current_production_recall_gate(
            self,
            scope=scope,
            release=release_identity,
            limit=limit,
        )

    def activate_production_recall_strict_state(
        self,
        *,
        scope: dict | None = None,
        release_identity=None,
        gate_record_id: str,
    ) -> dict:
        from eimemory.evaluation.real_query_gate import activate_production_recall_strict_state

        return activate_production_recall_strict_state(
            self,
            scope=scope,
            release=release_identity,
            gate_record_id=gate_record_id,
        )

    def run_configured_production_recall_gate(self, *, scope: dict | None = None) -> dict:
        """Run only the configured production-redacted dataset for a release."""

        from eimemory.scheduler.jobs import _dataset_cases, _production_recall_dataset
        from eimemory.evaluation.production_query_dataset import resolve_bound_logical_scope
        from eimemory.scheduler.memory_benchmark_context import resolve_production_recall_evaluation_scope

        exact_scope = dict(scope or {})
        logical_scope, resolution = resolve_bound_logical_scope(exact_scope)
        if resolution.get("rewritten") is True:
            exact_scope = logical_scope
        dataset, configured, dataset_source, skipped_reason = _production_recall_dataset(
            self,
            scope=exact_scope,
        )
        if not configured or not _dataset_cases(dataset):
            incomplete = dataset_source == "agent_accepted_cases_incomplete"
            return {
                "ok": False,
                "accepted": False,
                "gate_status": "not_run",
                "blocked_reason": "production_dataset_not_ready" if incomplete else (
                    skipped_reason or "production_recall_dataset_unconfigured"),
                "dataset_source": dataset_source,
                **({"dataset_progress": dict(dataset["dataset_progress"])} if incomplete else {}),
            }
        exact_scope = resolve_production_recall_evaluation_scope(scope=exact_scope, dataset=dataset)
        preload_report = self.run_production_recall_eval(
            dataset,
            seed=False,
            scope=exact_scope,
            persist_report=False,
        )
        preload = {
            "ok": preload_report.get("ok") is True,
            "gate_ok": preload_report.get("gate_ok") is True,
            "sample_count": int(preload_report.get("sample_count") or 0),
            "latency_ms_p95": float(preload_report.get("latency_ms_p95") or 0.0),
        }
        report = self.run_production_recall_eval(
            dataset,
            seed=False,
            scope=exact_scope,
            persist_report=True,
        )
        return {**report, "dataset_source": dataset_source, "preload": preload}

    def run_real_task_replay(
        self,
        dataset: dict | list,
        *,
        seed: bool = True,
        persist_report: bool = False,
        catalog: Any | None = None,
        legacy_compatibility: bool = False,
    ) -> dict:
        from eimemory.evaluation import run_real_task_replay

        kwargs: dict[str, Any] = {
            "seed": seed,
            "persist_report": persist_report,
        }
        # Ordinary outcome traces have no capability contract and retain the
        # historical call shape.  A dynamic contract must carry an explicitly
        # selected catalog; the lower layer fails closed when it is absent.
        if catalog is not None:
            kwargs["catalog"] = catalog
        if legacy_compatibility:
            kwargs["legacy_compatibility"] = True
        return run_real_task_replay(self, dataset, **kwargs)

    def enrich_living_memory(self, *, scope: dict | None = None, limit: int = 100) -> dict:
        from eimemory.living.operations import enrich_memory_records

        return enrich_memory_records(self, scope=scope or {}, limit=limit)

    def build_living_timeline(self, *, scope: dict | None = None, limit: int = 100) -> dict:
        from eimemory.living.operations import build_living_timeline

        return build_living_timeline(self, scope=scope or {}, limit=limit)

    def recommend_action_posture(self, query: str, *, scope: dict | None = None, limit: int = 5) -> dict:
        from eimemory.living.operations import recommend_action_posture

        return recommend_action_posture(self, query, scope=scope or {}, limit=limit)

    def record_skill_trace(self, payload: dict, *, scope: dict | None = None) -> dict:
        from eimemory.experience import record_skill_trace

        return record_skill_trace(self, payload, scope=scope)

    def record_experience_item(self, payload: dict, *, scope: dict | None = None) -> dict:
        from eimemory.experience import record_experience_item

        return record_experience_item(self, payload, scope=scope)

    def record_outcome_trace(
        self,
        payload: dict,
        *,
        scope: dict | ScopeRef | None = None,
        catalog: Any | None = None,
        legacy_compatibility: bool = False,
    ) -> dict:
        """Persist one outcome trace against an explicitly trusted catalog.

        Dynamic contract validation is fail-closed when ``catalog`` is absent;
        callers needing the historical fixed case map must opt in with
        ``legacy_compatibility``.  The default call shape remains unchanged
        for ordinary uncontracted outcome traces.
        """

        from eimemory.experience import record_outcome_trace

        kwargs: dict[str, Any] = {"scope": scope}
        # Ordinary outcome traces carry no dynamic capability contract and
        # retain the historical call shape.  When a contract is present, the
        # runtime-owned sealed catalog is the trusted selector used by host
        # adapters that cannot safely accept executable catalog authority from
        # their event payloads.
        selected_catalog = catalog
        if selected_catalog is None and isinstance(payload.get("capability_contract"), dict):
            selected_catalog = self.capability_catalog
        if selected_catalog is not None:
            kwargs["catalog"] = selected_catalog
        if legacy_compatibility:
            kwargs["legacy_compatibility"] = True
        result = record_outcome_trace(self, payload, **kwargs)
        if isinstance(result, dict) and result.get("ok") is not False and "closed_loop" not in result:
            try:
                from eimemory.governance.closed_loop import post_experience_hook

                result["closed_loop"] = post_experience_hook(self, result, scope)
            except Exception as exc:  # fail-open for persistence path
                result["closed_loop"] = {
                    "ok": False,
                    "error": exc.__class__.__name__,
                    "detail": str(exc),
                }
        return result

    def record_event(self, payload: dict, *, scope: dict | None = None) -> dict:
        return self.store.record_event(payload, scope=scope)

    def record_outcome(self, event_id: str, payload: dict, *, scope: dict | None = None) -> dict:
        recorded = self.store.record_outcome(event_id, payload, scope=scope)
        from eimemory.governance.promotion_watch import record_outcome_observations

        # S7-2: observation failures must not explode the already-committed outcome.
        try:
            watch_reports = record_outcome_observations(
                self, event_id=event_id, outcome_payload=recorded, scope=scope
            )
        except Exception as exc:  # noqa: BLE001 - structured degrade
            if isinstance(recorded, dict):
                recorded["post_promotion_watch"] = [
                    {
                        "ok": False,
                        "watch_failed": True,
                        "error": exc.__class__.__name__,
                        "detail": str(exc),
                    }
                ]
            watch_reports = []
        if watch_reports:
            recorded["post_promotion_watch"] = watch_reports
        self._attach_outcome_learning(recorded, event_id=event_id, scope=scope)
        return recorded

    def _attach_outcome_learning(self, recorded: Any, *, event_id: str, scope: Any) -> None:
        if not isinstance(recorded, dict) or "closed_loop" in recorded:
            return
        try:
            from eimemory.governance.closed_loop import lightweight_outcome_learning_hook

            hook_input = dict(recorded)
            hook_input.setdefault("ok", True)
            hook_input.setdefault("record_id", str(recorded.get("id") or event_id or ""))
            recorded["closed_loop"] = lightweight_outcome_learning_hook(self, hook_input, scope)
        except Exception as exc:  # fail-open for persistence path
            recorded["closed_loop"] = {
                "ok": False,
                "error": exc.__class__.__name__,
                "detail": str(exc),
                "mode": "lightweight",
            }


    def record_terminal_bundle(self, **kwargs):
        """Public terminal persistence entry with the same post-commit feeds as
        ``record_outcome``: promotion observations and reward/RL learning.

        Adapters must call this instead of ``store.record_terminal_bundle`` so
        codex/hermes outcomes are visible to promotion watch and reward.
        Rehearsal terminals never feed reward.
        """
        terminal = self.store.record_terminal_bundle(**kwargs)
        recorded_outcome = terminal.get("outcome") if isinstance(terminal, dict) else None
        recorded_event = terminal.get("event") if isinstance(terminal, dict) else None
        if not isinstance(recorded_outcome, dict) or not isinstance(recorded_event, dict):
            return terminal
        event_id = str(recorded_event.get("id") or "")
        scope = kwargs.get("scope")
        from eimemory.governance.promotion_watch import record_outcome_observations

        try:
            watch_reports = record_outcome_observations(
                self, event_id=event_id, outcome_payload=recorded_outcome, scope=scope
            )
        except Exception as exc:  # noqa: BLE001 - structured degrade (mirrors record_outcome)
            recorded_outcome["post_promotion_watch"] = [
                {
                    "ok": False,
                    "watch_failed": True,
                    "error": exc.__class__.__name__,
                    "detail": str(exc),
                }
            ]
            watch_reports = []
        if watch_reports:
            recorded_outcome["post_promotion_watch"] = watch_reports
        if _terminal_is_rehearsal(kwargs.get("trace_record")):
            recorded_outcome["closed_loop"] = {"ok": True, "skipped": "rehearsal", "mode": "lightweight"}
        else:
            self._attach_outcome_learning(recorded_outcome, event_id=event_id, scope=scope)
        terminal["outcome"] = recorded_outcome
        return terminal

    def run_judgment_evaluation(
        self,
        scope: dict | None = None,
        *,
        since: str | None = None,
        limit: int | None = 200,
        persist_playbook: bool = False,
    ) -> dict:
        from eimemory.judgment import run_judgment_evaluation

        return run_judgment_evaluation(
            self,
            scope=scope,
            since=since,
            limit=limit,
            persist_playbook=persist_playbook,
        )

    def upsert_intent_pattern(self, payload: dict, *, scope: dict | None = None) -> dict:
        return self.store.upsert_intent_pattern(payload, scope=scope)

    def search_policy(
        self,
        user_phrase: str,
        *,
        scope: dict | None = None,
        context: dict | None = None,
        limit: int = 5,
        source_ids: list[str] | tuple[str, ...] | None = None,
    ) -> dict:
        return self.store.search_policy(
            user_phrase,
            scope=scope,
            context=context,
            limit=limit,
            source_ids=source_ids,
        )

    def get_policy_rollout_ledger(
        self,
        *,
        scope: dict | None = None,
        action: str | None = None,
        limit: int = 20,
    ) -> list[dict]:
        return self.store.get_policy_rollout_ledger(scope=scope, action=action, limit=limit)

    def rollback_intent_pattern(
        self,
        pattern_id: str,
        *,
        scope: dict | None = None,
        reason: str = "",
        auto: bool = False,
    ) -> dict:
        return self.store.rollback_intent_pattern(pattern_id, scope=scope, reason=reason, auto=auto)

    def export_knowledge_pack(self, path: str | Path, *, scope: dict | None = None, include_candidates: bool = False) -> dict:
        from eimemory.intake.packs import export_knowledge_pack

        return export_knowledge_pack(self, path, scope or {}, include_candidates=include_candidates)

    def import_knowledge_pack(self, path: str | Path, *, scope: dict | None = None, dry_run: bool = False) -> dict:
        from eimemory.intake.packs import import_knowledge_pack

        return import_knowledge_pack(self, path, scope or {}, dry_run=dry_run)

    def __enter__(self) -> "Runtime":
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def ingest_paper_source(self, paper_input: dict, *, scope: dict | None = None) -> RecordEnvelope:
        return ingest_paper_source(self.store, paper_input, scope=scope)

    def ingest_knowledge_source(
        self,
        payload: dict[str, Any],
        *,
        scope: dict[str, Any] | None = None,
        persist: bool = False,
        connector_id: str = "",
    ) -> dict[str, Any]:
        from eimemory.knowledge.ingest import ingest_knowledge_source

        return ingest_knowledge_source(
            self,
            payload,
            scope=scope,
            persist=persist,
            connector_id=connector_id,
        )

    def extract_paper_memory(self, paper_input: dict, *, scope: dict | None = None) -> PaperMemoryExtraction:
        result = extract_paper_memory(
            paper_source_id=str(paper_input["paper_source_id"]),
            title=str(paper_input.get("title", "")),
            abstract=str(paper_input.get("abstract", "")),
            body=str(paper_input.get("body", "")),
            metadata=dict(paper_input.get("metadata") or {}),
            provenance=dict(paper_input.get("provenance") or {}),
        )
        self._persist_paper_derivatives(result.to_records(scope=scope))
        return result

    def _persist_paper_derivatives(self, records: list[RecordEnvelope]) -> None:
        from eimemory.knowledge.evidence_gate import paper_source_evidence_reasons
        from eimemory.storage.runtime_store import _stamp_canonical_hongtu_identity

        def mutation(sqlite):
            reasons = paper_source_evidence_reasons(records, store=sqlite)
            if any(reasons):
                raise PaperArtifactError("paper_source_not_eligible", next(reason for reason in reasons if reason))
            for record in records:
                _stamp_canonical_hongtu_identity(record)
                sqlite.upsert(record, commit=False)
            return None, records, []

        self.store.mutate_records_atomically(mutation)

    def extract_paper_source_memory(
        self,
        *,
        paper_source_id: str,
        scope: dict | None = None,
        title: str = "",
        abstract: str = "",
    ) -> PaperMemoryExtraction:
        """Extract knowledge from a previously materialized canonical paper text."""
        scope_ref = ScopeRef.from_dict(scope)
        source_record = self.store.get_by_exact_ref(str(paper_source_id), scope=scope_ref, source_id="default")
        if source_record is None or source_record.kind != "paper_source":
            raise ValueError("paper_source_not_found")
        source_payload = dict(source_record.content or {})
        metadata = dict(source_payload.get("metadata") or {})
        artifact = dict(metadata.get("artifact") or {})
        if source_record.status != "active":
            raise PaperArtifactError("paper_source_not_eligible", str(source_record.status))
        body = load_verified_canonical_text(
            self.store.root,
            pdf_blob_ref=str(source_payload.get("pdf_blob_ref") or ""),
            normalized_text_ref=str(source_payload.get("normalized_text_ref") or ""),
            artifact=artifact,
        )
        extraction_metadata = {
            **metadata,
            "content_origin": "canonical_pdf_text",
            "artifact": artifact,
        }
        extraction_provenance = {
            **dict(source_record.provenance or {}),
            "paper_source_id": source_record.record_id,
            "normalized_text_ref": str(source_payload.get("normalized_text_ref") or ""),
            "pdf_blob_ref": str(source_payload.get("pdf_blob_ref") or ""),
            "source": "eimemory.paper_canonical_extract",
        }
        return self.extract_paper_memory(
            {
                "paper_source_id": source_record.record_id,
                "title": str(title or source_payload.get("title") or source_record.title),
                "abstract": str(abstract or source_payload.get("abstract") or source_record.summary),
                "body": body,
                "metadata": extraction_metadata,
                "provenance": extraction_provenance,
            },
            scope=scope_ref,
        )

    def compile_paper_knowledge(
        self,
        *,
        extraction: PaperMemoryExtraction,
        scope: dict | None = None,
    ) -> KnowledgeCompilation:
        scope_ref = ScopeRef.from_dict(scope)
        claims = [
            self.store.get_by_exact_ref(claim.claim_card_id, scope=scope_ref, source_id="default")
            for claim in extraction.claims
        ]
        result = compile_paper_knowledge(
            extraction=extraction,
            claim_records=claims if all(claim is not None for claim in claims) else None,
        )
        self._persist_paper_derivatives(result.to_records(scope=scope))
        return result

    def project_operational_knowledge(self, *, scope: dict | None = None, limit: int = 100) -> dict:
        return project_operational_knowledge(self.store, scope=scope, limit=limit)

    def refresh_knowledge_pages(self, *, scope: dict | None = None, limit: int = 100) -> dict:
        """Retire stale knowledge projections and recompile safe source pages."""
        return refresh_knowledge_pages(self.store, scope=scope, limit=limit)

    def extract_skill_candidates(
        self,
        *,
        knowledge_units: list[Any] | None = None,
        scope: dict | None = None,
        persist: bool = False,
        limit: int = 100,
    ) -> dict:
        from eimemory.governance.skill_candidate import extract_skill_candidates

        return extract_skill_candidates(
            self.store,
            knowledge_units=knowledge_units,
            scope=scope,
            persist=persist,
            limit=limit,
            source_registry=self.sources,
        )

    def validate_skill_candidate(
        self,
        *,
        candidate_id: str | None = None,
        scope: dict | None = None,
        candidate: dict[str, Any] | None = None,
        persist: bool = True,
    ) -> dict:
        from eimemory.governance.skill_validation import validate_skill_candidate

        return validate_skill_candidate(
            self.store,
            candidate_id=candidate_id,
            scope=scope,
            candidate=candidate,
            persist=persist,
            source_registry=self.sources,
        )

    def record_skill_candidate_observation(
        self,
        *,
        candidate_id: str,
        scope: dict | None = None,
        outcome: str,
        observation_id: str = "",
        observation_kind: str = "real",
        reason: str = "",
        details: dict[str, Any] | None = None,
    ) -> dict:
        from eimemory.governance.skill_validation import record_skill_candidate_observation

        return record_skill_candidate_observation(
            self.store,
            candidate_id=candidate_id,
            scope=scope,
            outcome=outcome,
            observation_id=observation_id,
            observation_kind=observation_kind,
            reason=reason,
            details=details,
        )

    def build_research_digest(
        self,
        *,
        scope: dict | None = None,
        persist: bool = False,
        limit: int = 5,
        digest_date: str | None = None,
    ) -> dict:
        paper_sources = self.store.list_records(kinds=["paper_source"], scope=scope, limit=1000)
        claim_cards = self.store.list_records(kinds=["claim_card"], scope=scope, limit=1000)
        knowledge_pages = self.store.list_records(kinds=["knowledge_page"], scope=scope, limit=1000)
        candidates = self.store.list_records(kinds=["knowledge_candidate"], scope=scope, limit=1000)
        digest = build_research_digest(
            paper_sources=paper_sources,
            claim_cards=claim_cards,
            knowledge_pages=knowledge_pages,
            candidates=candidates,
            limit=limit,
            digest_date=digest_date,
            store=self.store,
        )
        if persist and digest["ok"]:
            record = digest_to_record(digest, scope=scope)
            previous = _latest_prior_digest(knowledge_pages, exclude_record_id=record.record_id)
            if previous is not None and digest_visible_body(previous) == digest_visible_body(record):
                # Nothing new to say: a re-dated copy only adds an indistinguishable
                # page that competes with its predecessor in recall.
                return {
                    **digest,
                    "persisted": False,
                    "persist_skipped_reason": "unchanged_since_previous_digest",
                    "previous_digest_id": previous.record_id,
                }
            self.store.append(record)
            digest = {**digest, "persisted": True, "persisted_page_id": record.record_id}
        return digest

    def filter_answer_evidence(
        self,
        records: list[Any],
        *,
        task_type: str = "",
    ) -> dict:
        from eimemory.knowledge.evidence_gate import filter_answer_evidence

        return filter_answer_evidence(
            records,
            task_type=task_type,
            registry=self.sources,
            store=self.store,
        )


def _latest_prior_digest(knowledge_pages: list[RecordEnvelope], *, exclude_record_id: str) -> RecordEnvelope | None:
    digests = [
        record
        for record in knowledge_pages
        if record.kind == "knowledge_page"
        and record.status == "active"
        and record.record_id != exclude_record_id
        and str(record.content.get("page_type") or "") == "digest"
    ]
    if not digests:
        return None
    return max(digests, key=lambda record: (str(record.time.created_at or ""), record.record_id))


def _list_all_runtime_records(
    runtime: Runtime,
    *,
    kinds: list[str] | None,
    scope: ScopeRef,
    limit: int,
    page_size: int = 500,
) -> list[RecordEnvelope]:
    records: list[RecordEnvelope] = []
    offset = 0
    max_count = max(0, int(limit))
    while len(records) < max_count:
        page = runtime.store.list_records(
            kinds=kinds,
            scope=scope,
            limit=min(page_size, max_count - len(records)),
            offset=offset,
        )
        if not page:
            break
        records.extend(page)
        offset += len(page)
    return records


def _daily_brief_record(brief: dict[str, Any], delivery: dict[str, Any], *, scope: ScopeRef) -> RecordEnvelope:
    day = str(brief.get("date") or now_iso()[:10])
    source_lineage_schema = brief["source_lineage_schema"]
    source_record_refs = _json_safe(brief["source_record_refs"])
    record_id = f"daily_brief_{day.replace('-', '')}_{_scope_hash(scope)}"
    summary = (
        f"Daily brief for {day}: "
        f"{int((brief.get('conversation_summary') or {}).get('message_count') or 0)} conversation memories, "
        f"{len(brief.get('decisions') or [])} decisions, "
        f"{len(brief.get('followups') or [])} followups."
    )
    return RecordEnvelope(
        record_id=record_id,
        kind="reflection",
        status="active",
        title=f"Daily experience brief {day}",
        summary=summary,
        detail=summary,
        content={
            "brief": _json_safe(brief),
            "delivery": _json_safe(delivery),
            "source_lineage_schema": source_lineage_schema,
            "source_record_refs": source_record_refs,
        },
        tags=["daily-brief", "experience-brief", "delivery-prepared"],
        links=[],
        evidence=[],
        source="eimemory.daily_brief",
        scope=scope,
        time=TimeRef.now(),
        provenance={"report_type": "daily_brief", "date": day,
                    "channel": str(delivery.get("channel") or ""),
                    "source_lineage_schema": source_lineage_schema},
        meta={
            "report_type": "daily_brief",
            "date": day,
            "delivery_channel": str(delivery.get("channel") or ""),
            "delivery_status": str((delivery.get("outbox") or {}).get("status") or "prepared"),
        },
    )


def _source_discovery_record(proposal: dict[str, Any], *, scope: ScopeRef) -> RecordEnvelope:
    proposal_id = str(proposal.get("proposal_id") or sha256(json.dumps(proposal, sort_keys=True).encode("utf-8")).hexdigest()[:16])
    decision = str(proposal.get("decision") or "needs_review")
    record_id = f"{proposal_id}_{_scope_hash(scope)}"
    return RecordEnvelope(
        record_id=record_id,
        kind="source_candidate",
        status="candidate",
        title=str(proposal.get("title") or "Source discovery candidate"),
        summary=str(proposal.get("reason") or ""),
        detail=str(proposal.get("uri") or ""),
        content={"proposal": _json_safe(proposal)},
        tags=["source-discovery", decision, *[str(tag) for tag in (proposal.get("tags") or [])]],
        links=[],
        evidence=[str(item) for item in ((proposal.get("metadata") or {}).get("evidence") or [])][:10],
        source="eimemory.source_discovery",
        scope=scope,
        time=TimeRef.now(),
        provenance={
            "proposal_id": proposal_id,
            "scan_kind": "source_discovery",
            "source_uri": str(proposal.get("uri") or ""),
            "source_kind": str(proposal.get("source_kind") or ""),
        },
        meta={
            "proposal_id": proposal_id,
            "source_kind": str(proposal.get("source_kind") or ""),
            "source_uri": str(proposal.get("uri") or ""),
            "source_family": str((proposal.get("metadata") or {}).get("source_family") or ""),
            "decision": decision,
            "score": float(proposal.get("score") or 0.0),
        },
    )


def _rule_evolution_report_record(report: dict[str, Any], *, scope: ScopeRef) -> RecordEnvelope:
    generated_at = now_iso()
    record_id = f"rule_evolution_{generated_at[:10].replace('-', '')}_{_scope_hash(scope)}"
    state_prefix = "Rule evolution steady state" if bool(report.get("steady_state")) else "Rule evolution"
    summary = (
        f"{state_prefix}: {int(report.get('candidate_count') or 0)} candidates, "
        f"{int(report.get('promoted_count') or 0)} promotions, "
        f"{int(report.get('active_rule_count') or 0)} active rules, "
        f"{int(report.get('replay_count') or 0)} replay results."
    )
    return RecordEnvelope(
        record_id=record_id,
        kind="reflection",
        status="active",
        title="Rule evolution loop report",
        summary=summary,
        detail=summary,
        content={"report": _json_safe(report)},
        tags=["rule-evolution", "feedback-rule-replay-roi"],
        links=[],
        evidence=[],
        source="eimemory.rule_evolution_loop",
        scope=scope,
        time=TimeRef.now(),
        provenance={"report_type": "rule_evolution", "generated_at": generated_at},
        meta={
            "report_type": "rule_evolution",
            "candidate_count": int(report.get("candidate_count") or 0),
            "promoted_count": int(report.get("promoted_count") or 0),
            "active_rule_count": int(report.get("active_rule_count") or 0),
            "replay_count": int(report.get("replay_count") or 0),
            "steady_state": bool(report.get("steady_state")),
            "no_op_reason": str(report.get("no_op_reason") or ""),
        },
    )


def _json_safe(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return _json_safe(asdict(value))
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    if isinstance(value, tuple):
        return [_json_safe(item) for item in value]
    if isinstance(value, set):
        return sorted((_json_safe(item) for item in value), key=lambda item: repr(item))
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date_type):
        return value.isoformat()
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _default_fetch_text(url: str) -> str:
    with safe_urlopen(
        url,
        timeout=30,
        headers={
            "Accept": "application/json, application/atom+xml, application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
            "User-Agent": f"eimemory/{_EIMEMORY_VERSION} (+https://github.com/darrowz/eimemory)",
        },
    ) as response:
        content_type = str(response.headers.get_content_type() or "").lower()
        if content_type and not any(content_type.startswith(prefix) for prefix in ALLOWED_FETCH_CONTENT_TYPES):
            raise ValueError("unsupported content type")
        charset = response.headers.get_content_charset() or "utf-8"
        raw = response.read(MAX_FETCH_BYTES + 1)
        if len(raw) > MAX_FETCH_BYTES:
            raise ValueError("response too large")
        return raw.decode(charset, errors="replace")


def _enrich_rss_result_with_fulltext(result: Any, *, fetch_text) -> Any:
    from eimemory.intake.connectors import FetchResult
    from eimemory.intake.fulltext import parse_fulltext_document

    if not getattr(result, "ok", False) or not getattr(result, "items", None):
        return result

    enriched_items = []
    attempted_count = 0
    success_count = 0
    error_count = 0
    for item in result.items:
        enriched_item = item
        item_url = str(getattr(item, "url", "") or "").strip()
        if item_url:
            attempted_count += 1
            try:
                document = parse_fulltext_document(fetch_text(item_url), url=item_url, source_kind="web")
                original_content = str(getattr(item, "content", "") or "")
                if document.ok and len(document.text) > len(original_content):
                    metadata = dict(getattr(item, "metadata", {}) or {})
                    metadata["rss_summary"] = original_content
                    metadata["fulltext"] = {
                        "ok": True,
                        "quality_score": document.quality_score,
                        "byline": document.byline,
                        "date": document.date,
                        "canonical_url": document.canonical_url,
                        "image_count": len(document.images),
                    }
                    enriched_item = replace(
                        item,
                        title=document.title or item.title,
                        url=document.canonical_url or item.url,
                        content=document.text,
                        published_at=document.date or item.published_at,
                        metadata=metadata,
                    )
                    success_count += 1
            except Exception:
                error_count += 1
        enriched_items.append(enriched_item)

    return FetchResult(
        ok=result.ok,
        items=enriched_items,
        error=result.error,
        metadata={
            **dict(result.metadata or {}),
            "rss_fulltext": {
                "attempted_count": attempted_count,
                "success_count": success_count,
                "error_count": error_count,
            },
        },
    )


def _source_max_items(source: Any) -> int:
    metadata = dict(getattr(source, "metadata", {}) or {})
    try:
        return max(0, int(metadata.get("max_items", 10)))
    except (TypeError, ValueError):
        return 10


def _collected_item_record(
    item: Any,
    *,
    source_id: str,
    source_kind: str,
    fetch_metadata: dict[str, Any],
    scope: ScopeRef,
) -> RecordEnvelope:
    fingerprint = str(getattr(item, "fingerprint", "") or "")
    item_source_kind = str(getattr(item, "source_kind", "") or "")
    original_title = str(getattr(item, "title", "") or "")
    title = strip_candidate_title_prefixes(original_title, default="Fetched knowledge candidate")
    content = str(getattr(item, "content", "") or "")
    item_url = str(getattr(item, "url", "") or "")
    metadata = dict(getattr(item, "metadata", {}) or {})
    status = _collected_item_status(metadata)
    record_kind = _collected_item_record_kind(source_kind=source_kind, item_source_kind=item_source_kind, metadata=metadata)
    if record_kind == "news" and status == "candidate":
        status = "active"
    summary = _summary_from_content(content)
    content_excerpt = _content_excerpt(content)
    provenance = {
        "source_id": str(source_id or ""),
        "source_kind": str(source_kind or ""),
        "item_url": item_url,
        "fingerprint": fingerprint,
        "original_title": original_title,
        "fetch_source": item_source_kind,
        "fetch_metadata": dict(fetch_metadata or {}),
        "published_at": str(getattr(item, "published_at", "") or ""),
    }
    content_payload = {
        "source_id": str(source_id or ""),
        "source_kind": str(source_kind or ""),
        "fetch_source": item_source_kind,
        "item_url": item_url,
        "fingerprint": fingerprint,
        "original_title": original_title,
        "title": title,
        "summary": summary,
        "content_excerpt": content_excerpt,
        "metadata": metadata,
        "published_at": str(getattr(item, "published_at", "") or ""),
    }
    return RecordEnvelope(
        record_id=_collected_item_record_id(
            fingerprint,
            source_id=str(source_id or ""),
            scope=scope,
            record_kind=record_kind,
            item_url=item_url,
            title=title,
        ),
        kind=record_kind,
        status=status,
        title=f"{_collected_item_title_prefix(record_kind)}: {title}",
        summary=summary,
        detail=content_excerpt,
        content=content_payload,
        tags=_collected_item_tags(record_kind),
        links=[],
        evidence=[],
        source="eimemory.news.collect" if record_kind == "news" else "eimemory.intake.collect",
        scope=scope,
        time=TimeRef.now(),
        provenance=provenance,
        meta={
            "intake_decision": status,
            "source_id": str(source_id or ""),
            "source_kind": str(source_kind or ""),
            "item_url": item_url,
            "fingerprint": fingerprint,
            "original_title": original_title,
            "fetch_source": item_source_kind,
            "safety": dict(metadata.get("safety") or {}) if isinstance(metadata.get("safety"), dict) else {},
        },
    )


def _collected_item_record_kind(*, source_kind: str, item_source_kind: str, metadata: dict[str, Any]) -> str:
    source_markers = {str(source_kind or "").strip().lower(), str(item_source_kind or "").strip().lower()}
    if source_markers & {"news", "rss"}:
        return "news"
    if metadata.get("feed_url"):
        return "news"
    return "knowledge_candidate"


def _collected_item_title_prefix(record_kind: str) -> str:
    return "News item" if record_kind == "news" else "Knowledge candidate"


def _collected_item_tags(record_kind: str) -> list[str]:
    return ["news", "external"] if record_kind == "news" else []


def _collected_item_record_id(
    fingerprint: str,
    *,
    source_id: str,
    scope: ScopeRef,
    record_kind: str = "knowledge_candidate",
    item_url: str = "",
    title: str = "",
) -> str:
    fallback = "\x1f".join([source_id, item_url, title])
    stable = fingerprint or sha256(fallback.encode("utf-8", errors="ignore")).hexdigest()
    prefix = "news_fetch" if record_kind == "news" else "kc_fetch"
    return f"{prefix}_{stable[:12]}_{_scope_hash(scope)}"


def _scope_hash(scope: ScopeRef) -> str:
    payload = {
        "tenant_id": scope.tenant_id,
        "agent_id": scope.agent_id,
        "workspace_id": scope.workspace_id,
        "user_id": scope.user_id,
    }
    return sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()[:8]


def _collected_item_status(metadata: dict[str, Any]) -> str:
    safety = metadata.get("safety") if isinstance(metadata, dict) else None
    if not isinstance(safety, dict) or not safety:
        return "candidate"
    if safety.get("prompt_injection"):
        return "quarantined"
    return "rejected"


def _summary_from_content(content: str) -> str:
    return " ".join(str(content or "").split())[:240]


def _content_excerpt(content: str) -> str:
    return str(content or "").strip()[:1200]
