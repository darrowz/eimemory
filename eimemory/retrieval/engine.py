from __future__ import annotations
# RET-27 FIXED: admission uses lightweight scope tuples, not asdict
# RET-25 FIXED: bypass_reason read only from request-local source_reports/postgres dict
# RET-18 FIXED: weights/record-key helpers hoisted outside group loop
# RET-09 FIXED: dense_vector_score uses key-in (missing vs zero)
# RET-07 FIXED: batch hydrate via get_by_exact_refs when present

from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
import json
import re
from time import perf_counter
from typing import Any, Mapping, Protocol

from eimemory.contracts.recall_boundary import (
    finite_float, bounded_deadline, normalize_retrieval_state,
    source_collection_incomplete, may_capture_recall_gap, intersect_requested_kinds,
)
from eimemory.raw.boundary import guarded_raw_search
from .authority_gate import (enforce_selection_authority, authoritative_identity_exists,
                             revalidate_auxiliary_outputs)

from eimemory.governance.learning.memory_graph import build_evidence_refs, build_timeline, graph_route_for_query
from eimemory.identity import (
    extract_user_aliases,
    hongtu_query_scopes,
    hongtu_query_scopes_with_aliases,
    hongtu_scope,
    is_hongtuish_scope,
)
from eimemory.knowledge.views import build_recall_view, choose_view_type, records_from_view
from eimemory.metadata import business_metadata
from eimemory.models.records import RecallBundle, RecordEnvelope, ScopeRef
from eimemory.models.source_partitions import DEFAULT_SOURCE_ID
from eimemory.models.identity_aliases import normalize_identity_text
from eimemory.raw.retrieval import authoritative_raw_payload, search_raw_chunks
from eimemory.recall import RecallIntent, analyze_lexical_signal, classify_recall_intent, is_episode_evidence_record
from eimemory.recall.lexical import _DOTTED_VERSION_RE, question_focus_terms
from eimemory.recall.preference import (PreferenceRecallRequest, PREFERENCE_MEMORY_TYPES, RESPONSE_TOPIC_TERMS,
    preference_recall_request, supports_preference_request)
from eimemory.storage.runtime_store import RuntimeStore
from eimemory.storage.recall_deadline import RecallReadDeadlineExceeded, recall_read_scope
from .verification_budget import final_authority_deadline

from .contracts import (
    CandidateHit,
    CandidateRef,
    CandidateRequest,
    CandidateSource,
    ExactScope,
    RecallPipelineSnapshot,
    freeze_value,
)
from .sqlite_source import SQLiteCandidateSource
from .diagnostics import summarize_sources
from .preference_diagnostics import PREFERENCE_ROUTE_SCHEMA, safe_preference_route
from .relevance import RelevanceAdmission, RelevanceConfig, record_digest
from .fusion import FUSION_POLICY_VERSION, fuse_ranked_components, page_pool_key
from .postgres_vector import (
    PostgresVectorCandidateSource,
    _canonical_timestamp,
    candidate_record_projection_digest,
)


# Uncalibrated heuristic confidence constants (NOT probabilities).  Kept for
# output-shape compatibility; explanation["confidence_semantics"] marks them
# as heuristic_not_calibrated_probability.  Calibration against real-query
# replay metrics is part of the recall PERF backlog.
_TASK_CONTEXT_FIRST_CONFIDENCE = 0.92
_BASELINE_CONFIDENCE = 0.81


def _native_preference_bool(memory, predicate, implementation: str) -> bool:
    """Optional diagnostics cannot bypass an overridden historical bool hook."""
    from eimemory.api.memory import MemoryAPI
    try:
        return (getattr(predicate, "__self__", None) is memory
                and getattr(predicate, "__func__", None) is getattr(MemoryAPI, implementation))
    except Exception:
        return False


def _bounded_keyword_field_text(value: object) -> str:
    """Keep the field cap without turning a cut identifier into exact evidence."""
    text = str(value or "")
    prefix = text[:2048]
    if len(text) <= 2048:
        return prefix
    # Two lookahead characters distinguish a version continuation from a
    # sentence period. They are inspected only, never added to the projection.
    normalized = prefix.lower()
    window = normalized + text[2048:2050].lower()
    end = len(normalized)
    version_spans = {match.span() for match in _DOTTED_VERSION_RE.finditer(window)}
    for start, stop in version_spans:
        if start < end < stop:
            end = start
            break
    if end == len(normalized) and re.match(r"[A-Za-z\d_]", window[end], re.IGNORECASE):
        tail = re.match(r"[A-Za-z\d_]+", normalized[::-1], re.IGNORECASE)
        if tail:
            end -= tail.end()
    # Removing the tail of v1.2.alpha must not newly expose v1.2 as a version.
    for match in _DOTTED_VERSION_RE.finditer(normalized[:end]):
        if match.span() not in version_spans:
            end = match.start()
            break
    if end == len(normalized):
        return prefix
    # Lowercasing can expand a character (e.g. İ); retain original field text.
    raw_end = normalized_end = 0
    for char in prefix:
        normalized_end += len(char.lower())
        if normalized_end > end:
            break
        raw_end += 1
    return prefix[:raw_end]


def admission_deadlines(deadline_at: float, *, started: float) -> tuple[float, float]:
    """Return the hard retrieval deadline and its legacy selector alias."""
    from eimemory.core.budgets import recall_budget_seconds

    bounded = bounded_deadline(deadline_at, started=started, seconds=recall_budget_seconds())
    return bounded, bounded


class RecallCallbacks(Protocol):
    """Frozen callback surface required by the governed recall orchestrator.

    D2: The 35 methods below are grouped by responsibility to guide a future
    extraction into 4 narrow interfaces without changing runtime behaviour:

    Group 1 — RecallProfileConfig: profile resolution, weights, filters.
    Group 2 — RecallFiltering: query classification, suppression, gates.
    Group 3 — GraphExpansion: memory-edge traversal.
    Group 4 — UsageFeedbackAndSummary: dedupe, scoring, pipeline reporting.
    """

    # ── Group 1: RecallProfileConfig ──────────────────────────────────

    def _positive_int(self, value: object) -> int: ...
    def _prioritize_fast_query_scopes(
        self, scopes: list[ScopeRef], *, primary_scope: ScopeRef
    ) -> list[ScopeRef]: ...
    def _resolve_recall_profile(
        self, *, task_context: dict, retrieval_policy: dict
    ) -> tuple[str, str]: ...
    def _recall_profile_config(self, recall_profile: str) -> dict[str, object]: ...
    def _source_weights(self, value: object) -> dict[str, float]: ...
    def _recall_filters_from_task_context(self, task_context: dict) -> dict[str, object]: ...
    def _merge_recall_intent_filters(
        self, recall_filters: dict, recall_intent: RecallIntent
    ) -> None: ...
    def _is_report_query(self, query: str, task_context: dict) -> bool: ...
    def _allows_operational_recall(self, query: str, task_context: dict) -> bool: ...
    def _string_list(self, value: object) -> list[str]: ...
    def _default_blocked_recall_lanes(self) -> tuple[str, ...]: ...
    def _pipeline_snapshot(
        self,
        *,
        search_limit: int,
        raw_hybrid: bool,
        recall_profile: str,
        recall_profile_source: str,
        recall_intent_name: str,
        graph_depth: int,
        query_scope_count: int,
        report_query: bool,
        operational_recall_allowed: bool,
    ) -> RecallPipelineSnapshot: ...
    def _search_kinds_for_recall_intent(
        self,
        *,
        recall_intent: RecallIntent,
        report_query: bool,
        operational_recall_allowed: bool = False,
        allowed_recall_lanes: list[str] | tuple[str, ...] | None = None,
    ) -> list[str]: ...

    # ── Group 2: RecallFiltering ──────────────────────────────────────

    def _diagnostic_blocked_operational_counts(
        self,
        *,
        query: str,
        query_scope_refs: list[ScopeRef],
        recall_filters: dict,
        operational_recall_allowed: bool,
        source_ids: tuple[str, ...] | None = None,
    ) -> Counter[str]: ...
    def _filter_default_suppressed_items(
        self,
        items: list[RecordEnvelope],
        task_context: dict,
        *,
        allow_operational_recall: bool,
    ) -> tuple[list[RecordEnvelope], Counter[str]]: ...
    def _is_recallable_report_record(self, item: RecordEnvelope) -> bool: ...
    def _is_preference_query(
        self,
        query: str,
        task_context: dict,
        *,
        recall_intent: RecallIntent | None = None,
    ) -> bool: ...
    def _is_preference_recall_candidate(self, item: RecordEnvelope, query: str) -> bool: ...
    def _expand_graph_items(
        self,
        *,
        base_items: list[RecordEnvelope],
        scopes: list[ScopeRef],
        graph_depth: int,
        source_ids: tuple[str, ...] | None = None,
    ) -> list[RecordEnvelope]: ...
    def _expand_memory_edge_items(
        self,
        *,
        base_items: list[RecordEnvelope],
        scopes: list[ScopeRef],
        edge_types: list[str],
        limit: int,
        source_ids: tuple[str, ...] | None = None,
    ) -> tuple[list[RecordEnvelope], list[object]]: ...

    # ── Group 4: UsageFeedbackAndSummary ─────────────────────────────

    def _apply_hard_recall_filters_with_counts(
        self, items: list[RecordEnvelope], recall_filters: dict
    ) -> tuple[list[RecordEnvelope], Counter[str]]: ...
    def _apply_online_recall_pollution_gate(
        self, items: list[RecordEnvelope], *, allow_operational_recall: bool,
        task_recall_mode: str = "",
        explicit_evidence_boundary: bool = False,
    ) -> tuple[list[RecordEnvelope], Counter[str]]: ...
    def _final_current_evidence_admission(self, bundle: RecallBundle, *, deadline_at: float) -> RecallBundle: ...
    def _memory_usage_adjustments(
        self, scope: ScopeRef, *, source_ids: tuple[str, ...] | None = None
    ) -> dict[tuple[str, str, str, str, str, str], dict[str, object]]: ...
    def _apply_memory_usage_feedback(
        self,
        items: list[RecordEnvelope],
        adjustments: dict[tuple[str, str, str, str, str, str], dict[str, object]],
    ) -> list[RecordEnvelope]: ...
    def _dedupe_records(self, items: list[RecordEnvelope]) -> list[RecordEnvelope]: ...
    def _matching_active_rule_recall_items(
        self,
        *,
        active_rules: list[RecordEnvelope],
        query: str,
        recall_intent: RecallIntent,
        limit: int,
    ) -> list[RecordEnvelope]: ...
    def _quality_summary(self, items: list[RecordEnvelope]) -> dict[str, object]: ...
    def _recall_pipeline_summary(
        self,
        snapshot: RecallPipelineSnapshot,
        *,
        retrieved_count: int,
        candidate_count: int,
        selected_count: int,
        blocked_counts: Counter[str],
    ) -> dict[str, object]: ...
    def _recall_intent_summary(self, recall_intent: RecallIntent) -> dict[str, object]: ...
    def _scope_dict(self, scope: ScopeRef) -> dict[str, str]: ...
    def _scoring_for_items(
        self,
        items: list[RecordEnvelope],
        search_report: dict,
        *,
        memory_usage_adjustments: dict[tuple[str, str, str, str, str, str], dict[str, object]] | None = None,
    ) -> list[dict[str, object]]: ...
    def _selected_record_summaries(self, items: list[RecordEnvelope]) -> list[dict[str, object]]: ...
    def _source_composition(self, items: list[RecordEnvelope]) -> dict[str, object]: ...
    def _memory_usage_summary(
        self,
        items: list[RecordEnvelope],
        adjustments: dict[tuple[str, str, str, str, str, str], dict[str, object]],
    ) -> dict[str, object]: ...
    def _event_graph_summary(
        self, items: list[RecordEnvelope], edges: list[object]
    ) -> dict[str, object]: ...


class GovernedRecallEngine:
    """Single owner of recall hydration, governance, ordering, and packaging."""

    name = "governed"
    policy_version = "governed-recall.v6"
    _minimum_candidate_budget = 48
    _candidate_budget_multiplier = 3
    _max_query_scope_refs = 64
    _max_legacy_fallback_scope_refs = 8
    _relevance_selector_policy_version = "post-fusion-relevance.v4"
    _relevance_selector_thresholds = {
        "non_exact_min_grounding": 0.08,
        "non_exact_min_score": 0.18,
        "top_score_margin": 0.15,
        "graph_relation_min_confidence": 0.5,
        "vector_grounding_min_score": 0.12,
    }
    _safe_raw_boosts = frozenset(
        {
            "keyword_overlap",
            "quoted_phrase",
            "proper_noun",
            "benchmark_session_match",
            "benchmark_turn_match",
            "entity_overlap",
            "temporal_hint",
            "speaker_role",
            "preference_pattern",
            "current_fact",
            "conflict_marker",
            "correction_marker",
            "temporal_currentness",
            "turn_context_neighbor",
        }
    )

    def __init__(
        self,
        *,
        store: RuntimeStore,
        candidate_source: CandidateSource,
        callbacks: RecallCallbacks | None = None,
    ) -> None:
        self.store = store
        self.candidate_source = candidate_source
        self._callbacks = callbacks
        relevance_config = RelevanceConfig.from_env()
        self.relevance_admission = RelevanceAdmission(relevance_config) if relevance_config.enabled else None
        from .lightweight_admission import LightweightAdmission, LightweightConfig
        lightweight = LightweightConfig.from_env()
        if lightweight.enabled:
            if relevance_config.enabled:
                raise ValueError("choose_one_relevance_admission_policy")
            self.relevance_admission = LightweightAdmission(lightweight)

    def bind(self, callbacks: RecallCallbacks) -> None:
        if self._callbacks is not None and self._callbacks is not callbacks:
            raise ValueError("recall engine is already bound to another MemoryAPI instance")
        self._callbacks = callbacks

    def effective_identity(self) -> dict[str, object]:
        """Return the effective secret-free retrieval contract used by gates."""
        identity_fn = getattr(self.candidate_source, "effective_identity", None)
        raw_source: object = {}
        if callable(identity_fn):
            try:
                raw_source = identity_fn()
            except Exception:
                raw_source = {}
        payload: dict[str, object] = {
            "engine_type": type(self).__name__,
            "name": self.name,
            "policy_version": self.policy_version,
            "fusion_version": FUSION_POLICY_VERSION,
            "quality_evaluation": "post_delivery",
            "candidate_budget_policy": {
                "minimum": self._minimum_candidate_budget,
                "multiplier": self._candidate_budget_multiplier,
                "max_query_scope_refs": self._max_query_scope_refs,
            },
            "candidate_source": _sanitize_candidate_identity(
                raw_source,
                source=self.candidate_source,
            ),
        }
        if self.relevance_admission is not None:
            payload["relevance_admission"] = self.relevance_admission.config.identity()
        from .caller_assistance import required, identity as verifier_identity
        if required():
            payload["required_verification"] = {**verifier_identity(), "required": True}
        from .independent_evidence import active as independent_active, identity as independent_identity
        if independent_active():
            payload["independent_evidence"] = independent_identity()
        payload["identity_digest"] = sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        return payload

    def recall(self, request: CandidateRequest) -> RecallBundle:
        from .independent_evidence import evidence_scope
        from .target_trace import current_target_trace, native_target_trace_scope
        from .verification_budget import verification_budget_scope
        # Quality evaluation belongs to the bounded post-delivery monitor.
        with native_target_trace_scope(self, request), verification_budget_scope(), evidence_scope(self.store, request):
            bundle = self._recall(request)
            citation_lane = bundle.raw_citation
            from eimemory.identity_governance import filter_current_records

            delivered = [*bundle.items, *bundle.rules, *bundle.reflections]
            _, identity_drops = filter_current_records(self.store, delivered, scope=request.scope.to_scope_ref(),
                references=bundle.explanation,
                deadline_at=final_authority_deadline(self._safe_float(
                    request.task_context_dict().get("_recall_deadline_monotonic"))))
            if identity_drops:
                # Final consumption rechecks revocation/version races. Do not
                # return stale bodies through any prebuilt explanation lane.
                bundle = RecallBundle(items=[], rules=[], reflections=[], confidence=0.0,
                    next_action_hint="", explanation={
                        "retrieval_state": {"schema": "retrieval_state.v1", "status": "unavailable",
                            "selected_count": 0, "dropped_reasons": {"identity_current_view_unresolved": identity_drops}},
                        "relevance_selector": {"status": "unavailable", "selected_count": 0,
                            "dropped_reasons": {"identity_current_view_unresolved": identity_drops}},
                        "retrieval_status": "unavailable",
                        "identity_current_view": {"ok": False, "blocked_count": identity_drops},
                    })
            bundle = self._callbacks._final_current_evidence_admission(bundle,
                deadline_at=final_authority_deadline(self._safe_float(
                    request.task_context_dict().get("_recall_deadline_monotonic"))))
            if citation_lane is not None and bundle.raw_citation is None:
                bundle.raw_citation = citation_lane.withhold("final_authority_revalidation")
            target_trace = current_target_trace(self)
            if target_trace is not None:
                target_trace.observe("final_items", bundle.items)
            return bundle

    def _recall(self, request: CandidateRequest) -> RecallBundle:
        started = perf_counter()
        from .target_trace import MAX_INSPECTED_REFS, current_target_trace
        target_trace = current_target_trace(self)
        memory = self._callbacks
        if memory is None:
            raise RuntimeError("GovernedRecallEngine must be bound to MemoryAPI before recall")
        normalized_query = request.query
        request_started_at = started
        limit = request.limit
        task_context = request.task_context_dict()
        source_ids = request.source_ids
        constrained_kinds = intersect_requested_kinds(request.kinds, task_context.get("kinds"))
        if constrained_kinds is not None:
            task_context["kinds"] = list(constrained_kinds)
            if not constrained_kinds:
                return RecallBundle(items=[], rules=[], reflections=[], confidence=0.0,
                    next_action_hint="", explanation={"invalid_request": "conflicting_kind_filters"})
        recall_mode = str(task_context.get("recall_mode") or "").strip().lower()
        deadline_at = self._safe_float(task_context.pop("_recall_deadline_monotonic", 0.0))
        from .lightweight_admission import LightweightAdmission
        # Retrieval and final authority reads retain the configured hard budget.
        deadline_at, assistance_deadline_at = admission_deadlines(
            deadline_at, started=request_started_at,
        )
        budget_seconds = max(0.0, deadline_at - request_started_at) if deadline_at else 0.0
        # Every selector, including the legacy policy, hydrates candidates and
        # performs fresh authority reads before delivery within the hard budget.
        validation_reserve = min(0.75, budget_seconds * 0.25)
        collection_deadline_at = deadline_at - validation_reserve if deadline_at else 0.0
        hydration_deadline_at = deadline_at - validation_reserve / 3 if deadline_at else 0.0
        precomputed_policy_search = task_context.pop("_precomputed_policy_search", None)

        def recall_deadline_exceeded() -> bool:
            return collection_deadline_at > 0.0 and perf_counter() >= collection_deadline_at

        raw_hybrid = recall_mode == "raw_hybrid"
        fact_citation = raw_hybrid and task_context.get("evidence_intent") == "fact_citation"
        scope_ref = request.scope.to_scope_ref()
        recall_scope_aliases = extract_user_aliases(task_context)
        requested_scope_strategy = str(task_context.get("scope_strategy") or "").strip().lower()
        if requested_scope_strategy in {"exact", "canonical_first", "legacy_union"}:
            scope_strategy = requested_scope_strategy
        elif task_context.get("exact_scope_only") is True:
            scope_strategy = "exact"
        else:
            scope_strategy = "legacy_union"
        exact_scope_only = task_context.get("exact_scope_only") is True or scope_strategy == "exact"
        fallback_query_scope_refs: list[ScopeRef] = []
        if scope_strategy == "exact":
            query_scope_refs = [scope_ref]
        elif scope_strategy == "canonical_first" and is_hongtuish_scope(scope_ref, aliases=recall_scope_aliases):
            canonical_scope = ScopeRef.from_dict(
                hongtu_scope(
                    {
                        "tenant_id": scope_ref.tenant_id,
                        "agent_id": scope_ref.agent_id,
                        "workspace_id": scope_ref.workspace_id,
                        "user_id": scope_ref.user_id,
                    },
                    aliases=recall_scope_aliases,
                )
            )
            union_scope_refs = hongtu_query_scopes_with_aliases(scope_ref, aliases=recall_scope_aliases)
            query_scope_refs = [canonical_scope]
            fallback_query_scope_refs = [
                item
                for item in union_scope_refs
                if ExactScope.from_scope(item) != ExactScope.from_scope(canonical_scope)
            ][: self._max_legacy_fallback_scope_refs]
        else:
            query_scope_refs = (
                [scope_ref]
                if exact_scope_only
                else hongtu_query_scopes_with_aliases(scope_ref, aliases=recall_scope_aliases)
            )
        query_scope_limit = memory._positive_int(task_context.get("query_scope_limit"))
        if recall_mode == "fast" and query_scope_limit:
            query_scope_refs = memory._prioritize_fast_query_scopes(
                query_scope_refs,
                primary_scope=scope_ref,
            )[:query_scope_limit]
        query_scope_refs_truncated = len(query_scope_refs) > self._max_query_scope_refs
        query_scope_refs = query_scope_refs[: self._max_query_scope_refs]
        policy_scope_ref = query_scope_refs[0] if query_scope_refs else scope_ref
        candidate_scope_groups: list[list[ScopeRef]] = []
        fallback_scope_groups: list[list[ScopeRef]] = []
        authorized_exact_scopes: set[ExactScope] = set()
        scope_group_by_exact: dict[ExactScope, int] = {}

        def add_scope_groups(
            logical_scopes: list[ScopeRef],
            *,
            exact_only: bool,
            destination: list[list[ScopeRef]],
        ) -> None:
            for logical_scope in logical_scopes:
                group: list[ScopeRef] = []
                physical_scopes = [logical_scope] if exact_only else hongtu_query_scopes(logical_scope)
                for physical_scope in physical_scopes:
                    visible_scopes = [physical_scope] if exact_only else self._visible_exact_scopes([physical_scope])
                    for exact_scope_ref in visible_scopes:
                        exact_scope = ExactScope.from_scope(exact_scope_ref)
                        if exact_scope in authorized_exact_scopes:
                            continue
                        authorized_exact_scopes.add(exact_scope)
                        scope_group_by_exact[exact_scope] = len(candidate_scope_groups) + len(fallback_scope_groups)
                        group.append(exact_scope_ref)
                if group:
                    destination.append(group)

        add_scope_groups(
            query_scope_refs,
            exact_only=exact_scope_only or scope_strategy == "canonical_first",
            destination=candidate_scope_groups,
        )
        if fallback_query_scope_refs:
            add_scope_groups(fallback_query_scope_refs, exact_only=True, destination=fallback_scope_groups)
        task_type = str(task_context.get("task_type") or "")
        if not normalized_query:
            return RecallBundle(
                items=[],
                rules=[],
                reflections=[],
                confidence=0.0,
                next_action_hint="",
                explanation={
                    "query": normalized_query,
                    "task_context": task_context,
                    "invalid_request": "empty_query",
                },
            )
        if limit <= 0:
            return RecallBundle(
                items=[],
                rules=[],
                reflections=[],
                confidence=0.0,
                next_action_hint="",
                explanation={
                    "query": normalized_query,
                    "task_context": task_context,
                    "invalid_request": "non_positive_limit",
                },
            )
        if source_ids == ():
            return RecallBundle(
                items=[],
                rules=[],
                reflections=[],
                confidence=0.0,
                next_action_hint="",
                explanation={
                    "query": normalized_query,
                    "task_context": task_context,
                    "selected_count": 0,
                    "recall_mode": "raw_hybrid" if raw_hybrid else (recall_mode or "structured"),
                    "engine_diagnostics": {
                        "engine_name": self.name,
                        "source_names": [],
                        "candidate_count": 0,
                        "candidate_limit": limit,
                        "elapsed_ms": round(max(0.0, (perf_counter() - started) * 1000.0), 3),
                        "drops": {},
                        "fallback": False,
                        "fallback_reason": "empty_source_allowlist",
                        "policy_version": self.policy_version,
                    },
                },
            )
        active_policy = {"retrieval_policy": {}, "response_policy": {}}
        policy_search = dict(precomputed_policy_search) if isinstance(precomputed_policy_search, dict) else {}
        try:
            if task_type:
                with self._local_read_scope(collection_deadline_at):
                    active_policy = self.store.get_active_policy(
                        task_type=task_type,
                        scope=policy_scope_ref,
                        source_ids=source_ids,
                    )
            if not isinstance(precomputed_policy_search, dict):
                with self._local_read_scope(collection_deadline_at):
                    policy_search = self.store.search_policy(
                        normalized_query,
                        scope=policy_scope_ref,
                        context=task_context,
                        limit=5,
                        source_ids=source_ids,
                    )
        except RecallReadDeadlineExceeded:
            # A failed preflight cannot certify absence or create a recall gap.
            # Only local reads are inside this lock/deadline scope; providers
            # and selectors continue to own their separate bounded calls.
            state = normalize_retrieval_state(
                {"status": "unavailable", "dropped_reasons": {"recall_budget_exhausted": 1}},
                selected_count=0, incomplete=True,
            )
            return RecallBundle(items=[], rules=[], reflections=[], confidence=0.0,
                next_action_hint="", explanation={
                    "query": normalized_query, "task_context": task_context,
                    "selected_count": 0, "scope_strategy": scope_strategy,
                    "retrieval_mode": "deadline_exhausted", "retrieval_status": "unavailable",
                    "relevance_selector": state,
                    "engine_diagnostics": self._engine_diagnostics(
                        source_reports=[], drops=Counter({"recall_budget_exhausted": 1}),
                        limit=limit, elapsed_ms=(perf_counter() - started) * 1000.0),
                })
        retrieval_policy = dict(active_policy.get("retrieval_policy") or {})
        recall_profile, recall_profile_source = memory._resolve_recall_profile(
            task_context=task_context,
            retrieval_policy=retrieval_policy,
        )
        profile_config = memory._recall_profile_config(recall_profile)
        search_limit = max(limit * profile_config["search_multiplier"], limit)
        recall_intent = classify_recall_intent(normalized_query, task_context)
        preference_request = preference_recall_request(normalized_query, task_context)
        from eimemory.recall.task_queries import task_recall_mode, is_task_evidence
        task_mode = task_recall_mode(normalized_query)
        task_context["_task_recall_mode"] = task_mode
        if task_mode:
            from eimemory.recall.task_queries import task_project_scope
            task_scope, project = task_project_scope(normalized_query, task_context)
            task_context['_task_project_scope'] = task_scope
            if task_scope == 'ambiguous':
                return RecallBundle(items=[], rules=[], reflections=[], confidence=0.0,
                    next_action_hint='请明确项目，或指定全部/全局任务；当前执行状态请核对宿主任务台账。',
                    explanation={'recall_intent': {'name': 'task_recall'},
                        'relevance_selector': {'status': 'ambiguous'}, 'task_context': task_context})
            if task_scope == 'project':
                normalized_query = f'项目 {project} {normalized_query}'

        graph_route = graph_route_for_query(
            normalized_query,
            intent_name=recall_intent.name,
            task_context=task_context,
        )
        report_query = memory._is_report_query(normalized_query, task_context)
        recall_filters = memory._recall_filters_from_task_context(task_context)
        recall_filters["_result_limit"] = limit
        # Only the admission-policy owner chooses the mandatory fragment path;
        # a caller-supplied filter must not change legacy hybrid behavior.
        recall_filters["_require_fragment_evidence"] = isinstance(self.relevance_admission, LightweightAdmission)
        if collection_deadline_at:
            recall_filters["_recall_collection_deadline_monotonic"] = collection_deadline_at
        recall_filters["scope_strategy"] = scope_strategy
        policy_source_weights = memory._source_weights(retrieval_policy.get("source_weights"))
        if policy_source_weights:
            recall_filters["source_weights"] = {
                **policy_source_weights,
                **dict(recall_filters.get("source_weights") or {}),
            }
        memory._merge_recall_intent_filters(recall_filters, recall_intent)
        if memory._is_episodic_query(normalized_query, task_context):
            recall_filters["include_evidence_only"] = True
            recall_filters["episode_backref_limit"] = 2
        recall_filters["scoring_profile"] = recall_profile
        operational_recall_allowed = report_query or memory._allows_operational_recall(normalized_query, task_context)
        explicit_evidence_boundary = report_query or any(
            task_context.get(key) is True
            for key in ("include_report_records", "include_evidence_only")
        )
        # Task history permits eligible memory evidence only, not audit/log
        # records even when a task name happens to contain "deployment".
        if task_mode:
            operational_recall_allowed = False
            recall_filters["include_evidence_only"] = True
        if operational_recall_allowed:
            recall_filters["include_evidence_only"] = True
            recall_filters["include_report_records"] = True
        else:
            recall_filters["blocked_recall_lanes"] = list(
                dict.fromkeys(
                    [
                        *memory._string_list(recall_filters.get("blocked_recall_lanes")),
                        *(lane for lane in memory._default_blocked_recall_lanes()
                          if not (task_mode and lane == "task_context")),
                    ]
                )
            )
        pipeline_snapshot = memory._pipeline_snapshot(
            search_limit=search_limit,
            raw_hybrid=raw_hybrid,
            recall_profile=recall_profile,
            recall_profile_source=recall_profile_source,
            recall_intent_name=recall_intent.name,
            graph_depth=int(profile_config["graph_depth"]),
            query_scope_count=len(query_scope_refs),
            report_query=report_query,
            operational_recall_allowed=operational_recall_allowed,
        )
        engine_drops: Counter[str] = Counter()
        if query_scope_refs_truncated:
            engine_drops["query_scope_limit"] += 1
        raw_evidence: list[dict] = []
        raw_authority_records = {}
        raw_authority_digests = {}
        if raw_hybrid and not fact_citation and source_ids != ():
            seen_raw_refs: set[tuple[str, ExactScope, str]] = set()
            for query_scope_ref in query_scope_refs:
                for evidence in guarded_raw_search(
                    self.store,
                    diagnostics=engine_drops,
                    query=normalized_query,
                    scope=query_scope_ref,
                    task_context={**task_context, "exact_scope_only": exact_scope_only or scope_strategy == "canonical_first",
                                  "_recall_deadline_monotonic": deadline_at},
                    source_ids=source_ids,
                    limit=max(limit, 1),
                ):
                    record_payload = evidence.get("record") if isinstance(evidence, dict) else {}
                    record_id = str(record_payload.get("record_id") or "") if isinstance(record_payload, dict) else ""
                    raw_source_id = str(record_payload.get("source_id") or "") if isinstance(record_payload, dict) else ""
                    raw_scope_payload = record_payload.get("scope") if isinstance(record_payload, dict) else None
                    if source_ids is not None and raw_source_id not in source_ids:
                        engine_drops["raw_source_not_allowed"] += 1
                        continue
                    if not record_id or not raw_source_id or not isinstance(raw_scope_payload, dict):
                        engine_drops["raw_ref_missing"] += 1
                        continue
                    raw_scope = ExactScope.from_scope(raw_scope_payload)
                    if raw_scope not in authorized_exact_scopes:
                        engine_drops["raw_scope_not_allowed"] += 1
                        continue
                    raw_record = self.store.get_by_exact_ref(
                        record_id,
                        scope=raw_scope.to_scope_ref(),
                        source_id=raw_source_id,
                    )
                    if (
                        raw_record is None
                        or raw_record.status != "active"
                        or ExactScope.from_scope(raw_record.scope) != raw_scope
                        or raw_record.source_id != raw_source_id
                    ):
                        engine_drops["raw_not_authoritative"] += 1
                        continue
                    raw_ref_key = (record_id, raw_scope, raw_source_id)
                    if raw_ref_key in seen_raw_refs:
                        continue
                    seen_raw_refs.add(raw_ref_key)
                    safe_evidence = {
                        "record": authoritative_raw_payload(raw_record),
                        "base_score": self._safe_float(evidence.get("base_score")),
                        "final_score": self._safe_float(evidence.get("final_score")),
                    }
                    boosts = evidence.get("boosts") if isinstance(evidence, dict) else {}
                    if isinstance(boosts, dict):
                        safe_evidence["boosts"] = {
                            str(key): self._safe_float(value)
                            for key, value in boosts.items()
                            if str(key) in self._safe_raw_boosts
                        }
                    raw_authority_records[raw_ref_key] = raw_record
                    raw_authority_digests[raw_ref_key] = record_digest(raw_record)
                    raw_evidence.append(safe_evidence)
            raw_evidence = raw_evidence[:limit]
        items: list[RecordEnvelope] = []
        seen_item_refs: set[tuple[str, ExactScope, str]] = set()
        seen_candidate_refs: set[tuple[str, ExactScope, str]] = set()
        report_items_direct = self._report_records_from_query(
            normalized_query,
            query_scope_refs,
            source_ids=source_ids,
        )
        for item in report_items_direct:
            seen_item_refs.add(self._record_key(item))
            items.append(item)
        explicit_kinds = task_context.get("kinds")
        if isinstance(explicit_kinds, (list, tuple)) and explicit_kinds:
            search_kinds = list(dict.fromkeys(str(kind).strip() for kind in explicit_kinds if str(kind).strip()))
        else:
            search_kinds = memory._search_kinds_for_recall_intent(
                recall_intent=recall_intent,
                report_query=report_query,
                operational_recall_allowed=operational_recall_allowed,
                allowed_recall_lanes=list(recall_filters.get("allowed_recall_lanes") or ()),
            )
        source_reports: list[dict[str, Any]] = []
        scored_items: list[dict[str, Any]] = []
        component_hints_by_ref: dict[tuple[str, ExactScope, str], dict[str, Any]] = {}
        identity_evidence_by_ref: dict[tuple[str, ExactScope, str], set[str]] = {}
        pending_hits: list[tuple[CandidateRequest, int, int, int, CandidateHit]] = []
        recall_budget_exhausted = False
        scope_fallback = "not_needed"

        def search_scope_groups(scope_groups: list[list[ScopeRef]], *, group_offset: int = 0) -> None:
            nonlocal recall_budget_exhausted
            for local_group_index, scope_group in enumerate(scope_groups):
                group_index = group_offset + local_group_index
                for scope_index, query_scope_ref in enumerate(scope_group):
                    if recall_deadline_exceeded():
                        recall_budget_exhausted = True
                        break
                    candidate_budget = max(
                        search_limit,
                        memory._positive_int(recall_filters.get("candidate_limit"))
                        or max(self._minimum_candidate_budget, search_limit * self._candidate_budget_multiplier),
                    )
                    provider_limit = search_limit
                    if isinstance(self.candidate_source, SQLiteCandidateSource) or (
                        getattr(self.candidate_source, "sqlite_authority", False) is True
                    ):
                        provider_limit = min(candidate_budget, max(search_limit, self._minimum_candidate_budget))
                    # Reserve part of the SAME local candidate budget for typed
                    # personal preferences. Generic facts and remote mandatory-
                    # fragment policies retain their existing candidate path.
                    preference_reserve = 0
                    if (preference_request is not None and self.relevance_admission is None
                            and isinstance(self.candidate_source, SQLiteCandidateSource)
                            and "memory" in search_kinds):
                        preference_reserve = min(12, max(1, provider_limit // 3))
                        provider_limit = max(0, provider_limit - preference_reserve)
                    source_request = replace(
                        request,
                        query=normalized_query,
                        task_context=freeze_value(task_context),
                        scope=ExactScope.from_scope(query_scope_ref),
                        kinds=tuple(search_kinds),
                        limit=provider_limit,
                        budget=max(provider_limit, candidate_budget - preference_reserve),
                        recall_filters=freeze_value(recall_filters),
                    )
                    batch = self.candidate_source.search(source_request)
                    if target_trace is not None:
                        target_trace.observe("provider_returned", batch.hits, append=True)
                    source_reports.append(batch.diagnostic_dict())
                    indexed_hits = list(enumerate(batch.hits))
                    indexed_hits.sort(key=lambda pair: (pair[1].source_rank, -pair[1].source_score, pair[0]))
                    bounded_hits = indexed_hits[: source_request.limit]
                    if target_trace is not None:
                        target_trace.observe("provider_bounded", [hit for _, hit in bounded_hits], append=True,
                                             truncated=len(indexed_hits) > len(bounded_hits))
                    if len(indexed_hits) > len(bounded_hits):
                        engine_drops["provider_over_limit"] += len(indexed_hits) - len(bounded_hits)
                        if target_trace is not None:
                            for _, capped_hit in indexed_hits[len(bounded_hits):len(bounded_hits) + MAX_INSPECTED_REFS]:
                                target_trace.drop("provider_bounded", capped_hit, "provider_over_limit")
                    pending_hits.extend(
                        (source_request, group_index, scope_index, provider_index, hit)
                        for provider_index, hit in bounded_hits
                    )
                    if preference_reserve and not recall_deadline_exceeded():
                        try:
                            preference_hits, preference_truncated = self._preference_candidate_hits(
                                source_request, preference_request, limit=preference_reserve,
                                deadline_at=collection_deadline_at,
                            )
                            pending_hits.extend(
                                (source_request, group_index, scope_index, len(bounded_hits) + index, hit)
                                for index, hit in enumerate(preference_hits)
                            )
                            if preference_truncated:
                                engine_drops["preference_candidate_limit"] += 1
                        except RecallReadDeadlineExceeded:
                            recall_budget_exhausted = True
                            engine_drops["preference_collection_timeout"] += 1
                        except Exception:
                            # A failed typed arm cannot certify absence.
                            recall_budget_exhausted = True
                            engine_drops["preference_collection_unavailable"] += 1
                    if recall_deadline_exceeded():
                        recall_budget_exhausted = True
                        break
                if recall_budget_exhausted:
                    break

        search_scope_groups(candidate_scope_groups)
        canonical_identity_hit = False
        # This probe only decides canonical-to-legacy fallback. Other scope
        # strategies already searched their full scope set; rehydrating every
        # candidate here wastes admission time before the authority checks below.
        if scope_strategy == "canonical_first" and fallback_scope_groups:
            try:
                with self._local_read_scope(collection_deadline_at):
                    from eimemory.recall.indexing import is_inactive_or_superseded_record
                    identity_query = normalize_identity_text(normalized_query)
                    stale = getattr(memory, "_is_temporally_stale_memory", None)
                    for source_request, _group_index, _scope_index, _provider_index, hit in pending_hits:
                        if (hit.ref.scope not in authorized_exact_scopes
                                or (source_ids is not None and hit.ref.source_id not in source_ids)):
                            continue
                        candidate = self.store.get_by_exact_ref(
                            hit.ref.record_id, scope=hit.ref.scope.to_scope_ref(),
                            source_id=hit.ref.source_id,
                        )
                        if (candidate is None or not self._record_matches_ref(candidate, hit.ref)
                                or candidate.status != "active" or is_inactive_or_superseded_record(candidate)
                                or (source_request.kinds and candidate.kind not in source_request.kinds)
                                or (callable(stale) and stale(candidate))):
                            continue
                        quality = business_metadata(candidate.meta).get("quality")
                        if isinstance(quality, dict) and quality.get("capture_decision") == "reject":
                            continue
                        hints = hit.component_dict()
                        digest = str(hints.get("_candidate_projection_digest") or "")
                        if digest and (
                            str(hints.get("_candidate_authoritative_updated_at") or "")
                            != _canonical_timestamp(candidate.time.updated_at)
                            or digest != candidate_record_projection_digest(candidate,
                                max_text_chars=self._safe_int(hints.get("_candidate_projection_text_chars"), default=16_000))
                        ):
                            continue
                        evidence = set(hit.evidence_hints)
                        canonical_identity_hit = (
                            ("exact_title" in evidence and normalize_identity_text(candidate.title) == identity_query)
                            or ("alias_hit" in evidence and identity_query in candidate.aliases)
                            or self._is_strongly_lexical_durable_event(normalized_query, candidate)
                        )
                        if canonical_identity_hit:
                            break
            except RecallReadDeadlineExceeded:
                recall_budget_exhausted = True
        if (
            scope_strategy == "canonical_first"
            and fallback_scope_groups
            and not canonical_identity_hit
            and not items
            and not recall_deadline_exceeded()
        ):
            scope_fallback = "legacy_union"
            query_scope_refs.extend(fallback_query_scope_refs)
            search_scope_groups(fallback_scope_groups, group_offset=len(candidate_scope_groups))
        if recall_budget_exhausted:
            engine_drops["recall_budget_exhausted"] += 1
        if target_trace is not None:
            for stage in ("provider_returned", "provider_bounded"):
                target_trace.finish(stage, complete=not recall_budget_exhausted
                                    and not source_collection_incomplete(source_reports))
        pending_hits.sort(
            key=lambda entry: (
                entry[1],
                -self._safe_float(entry[4].source_score),
                entry[4].source_rank,
                entry[2],
                entry[3],
            )
        )
        for source_request, _group_index, _scope_index, _provider_index, hit in pending_hits:
            if hydration_deadline_at and perf_counter() >= hydration_deadline_at:
                engine_drops["candidate_hydration_timeout"] += 1
                break
            candidate_key = (hit.ref.record_id, hit.ref.scope, hit.ref.source_id)
            component_hints = component_hints_by_ref.setdefault(candidate_key, {})
            component_hints.update(hit.component_dict())
            prior_provider_rank = self._safe_int(component_hints.get("_provider_rank"), default=hit.source_rank)
            component_hints["_provider_rank"] = min(prior_provider_rank, hit.source_rank)
            identity_evidence_by_ref.setdefault(candidate_key, set()).update(
                evidence
                for evidence in hit.evidence_hints
                if evidence in {"alias_hit", "exact_title"}
            )
            if candidate_key in seen_candidate_refs:
                continue
            seen_candidate_refs.add(candidate_key)
            if hit.ref.scope not in authorized_exact_scopes:
                engine_drops["scope_not_allowed"] += 1
                if target_trace is not None:
                    target_trace.drop("hydrated", hit, "scope_not_allowed")
                continue
            if source_ids is not None and hit.ref.source_id not in source_ids:
                engine_drops["source_not_allowed"] += 1
                if target_trace is not None:
                    target_trace.drop("hydrated", hit, "source_not_allowed")
                continue
            try:
                with self._local_read_scope(hydration_deadline_at):
                    record = self.store.get_by_exact_ref(
                        hit.ref.record_id,
                        scope=hit.ref.scope.to_scope_ref(),
                        source_id=hit.ref.source_id,
                    )
            except RecallReadDeadlineExceeded:
                engine_drops["candidate_hydration_timeout"] += 1
                break
            if record is None:
                engine_drops["missing_or_corrupt_record"] += 1
                if target_trace is not None:
                    target_trace.drop("hydrated", hit, "missing_or_corrupt_record")
                continue
            if not self._record_matches_ref(record, hit.ref):
                engine_drops["ref_mismatch"] += 1
                if target_trace is not None:
                    target_trace.drop("hydrated", hit, "ref_mismatch")
                continue
            candidate_digest = str(component_hints.get("_candidate_projection_digest") or "")
            candidate_updated_at = str(component_hints.get("_candidate_authoritative_updated_at") or "")
            candidate_text_chars = self._safe_int(
                component_hints.get("_candidate_projection_text_chars"), default=16_000
            )
            projection_mismatch = candidate_digest and (
                candidate_updated_at != _canonical_timestamp(record.time.updated_at)
                or candidate_digest
                != candidate_record_projection_digest(
                    record,
                    max_text_chars=candidate_text_chars,
                )
            )
            if projection_mismatch:
                engine_drops["candidate_projection_digest_mismatch"] += 1
                if component_hints.get("_candidate_sqlite_authority_duplicate") is True:
                    component_hints.pop("vector_score", None)
                    component_hints.pop("dense_vector_score", None)
                    for private_key in tuple(component_hints):
                        if str(private_key).startswith("_candidate_"):
                            component_hints.pop(private_key, None)
                else:
                    if target_trace is not None:
                        target_trace.drop("hydrated", hit, "candidate_projection_digest_mismatch")
                    continue
            if record.status != "active":
                engine_drops["inactive_record"] += 1
                if target_trace is not None:
                    target_trace.drop("hydrated", hit, "inactive_record")
                continue
            quality = business_metadata(record.meta).get("quality") if isinstance(record.meta, dict) else {}
            if isinstance(quality, dict) and quality.get("capture_decision") == "reject":
                engine_drops["quality_rejected"] += 1
                if target_trace is not None:
                    target_trace.drop("hydrated", hit, "quality_rejected")
                continue
            if source_request.kinds and record.kind not in source_request.kinds:
                engine_drops["kind_not_allowed"] += 1
                if target_trace is not None:
                    target_trace.drop("hydrated", hit, "kind_not_allowed")
                continue
            record_key = self._record_key(record)
            if record_key in seen_item_refs:
                continue
            seen_item_refs.add(record_key)
            items.append(record)
            scored_items.append(
                {
                    "record_id": record.record_id,
                    "scope": {
                        "tenant_id": record.scope.tenant_id,
                        "agent_id": record.scope.agent_id,
                        "workspace_id": record.scope.workspace_id,
                        "user_id": record.scope.user_id,
                    },
                    "source_id": record.source_id,
                    **{
                        key: value
                        for key, value in component_hints.items()
                        if not str(key).startswith("_")
                        and key not in {"record_id", "scope", "source_id", "kind", "title"}
                    },
                }
            )
        if target_trace is not None:
            target_trace.observe("hydrated", items, complete=not bool(engine_drops.get("candidate_hydration_timeout")))
        search_report = self._merge_source_reports(source_reports, scored_items=scored_items)
        blocked_counts: Counter[str] = Counter(dict(search_report.get("blocked_counts") or {}))
        if task_context.get("recall_diagnostics") is True and not recall_deadline_exceeded():
            diagnostic_blocked_counts = memory._diagnostic_blocked_operational_counts(
                query=normalized_query,
                query_scope_refs=query_scope_refs,
                recall_filters=recall_filters,
                operational_recall_allowed=operational_recall_allowed,
                source_ids=source_ids,
            )
            blocked_counts.update(diagnostic_blocked_counts)
        # Expand/certify scoped business-time families before ordinary identity,
        # lane, relevance and evidence admission. Canonical journal envelopes
        # never enter this candidate list, and no active filter is relaxed.
        temporal_candidates = getattr(memory, "_ordinary_temporal_candidates", None)
        temporal_support = None
        if callable(temporal_candidates):
            resolution = temporal_candidates(request, items)
            items = list(resolution.items)
            # A local closure binds the exact immutable request. No proof goes
            # into candidate hints, task_context or shared engine/API state.
            def temporal_support(query, item, text):
                return resolution.supports(request, query=query, record=item, text=text)
        before_filter_items = items
        from eimemory.identity_governance import filter_current_records

        items, identity_current_drops = filter_current_records(self.store, items, scope=scope_ref, deadline_at=deadline_at)
        if identity_current_drops:
            blocked_counts["identity_current_view"] += identity_current_drops
            if target_trace is not None:
                target_trace.filter_transition(before_filter_items, items, "identity_current_view")
        before_filter_items = items
        items, suppressed_counts = memory._filter_default_suppressed_items(
            items,
            task_context,
            allow_operational_recall=operational_recall_allowed,
        )
        if target_trace is not None:
            target_trace.filter_transition(before_filter_items, items, "default_suppression")
        blocked_counts.update(suppressed_counts)
        if task_mode:
            task_items = [item for item in items if is_task_evidence(item, task_mode)]
            if target_trace is not None:
                target_trace.filter_transition(items, task_items, "task_evidence")
            blocked_counts["task_evidence_missing"] += len(items) - len(task_items)
            items = task_items
        report_items = [item for item in items if report_query and memory._is_recallable_report_record(item)]
        preference_predicate = memory._is_preference_query
        if _native_preference_bool(memory, preference_predicate, "_preference_query_bool_implementation"):
            preference_selected, preference_route = memory._preference_query_decision(
                normalized_query, task_context, recall_intent=recall_intent)
        else:
            preference_selected = preference_predicate(
                normalized_query, task_context, recall_intent=recall_intent)
            preference_route = {"schema": PREFERENCE_ROUTE_SCHEMA, "entry": "unobserved"}
        preference_query = preference_selected and not report_query
        preference_route = safe_preference_route({**preference_route, "selected": preference_selected,
            "filter_applied": preference_query, "report_bypassed": bool(report_query)})
        if target_trace is not None:
            target_trace.observe_preference_route(preference_route)
        raw_requested = recall_filters.get("requested_kinds") or []
        requested_kinds = {
            str(kind)
            for kind in raw_requested
            if isinstance(raw_requested, (list, tuple, set)) and str(kind)
        }
        def preference_candidate_allowed(item):
            if item.kind in requested_kinds:
                return True
            predicate = memory._is_preference_recall_candidate
            if _native_preference_bool(memory, predicate, "_preference_candidate_bool_implementation"):
                selected, reason = memory._preference_candidate_decision(item, normalized_query)
            else:
                selected = predicate(item, normalized_query)
                reason = "unobserved"
            # The original comprehension tested the hook's truth value once.
            # Keep that contract for custom bool-like return objects too.
            selected = bool(selected)
            if not selected and target_trace is not None:
                target_trace.observe_preference_rejection(item, "preference_query", reason)
            return selected

        if preference_query:
            before_filter_items = items
            items = [item for item in items if preference_candidate_allowed(item)]
            if target_trace is not None:
                target_trace.filter_transition(before_filter_items, items, "preference_query")
        graph_expanded = 0
        graph_edge_refs = []
        related_ids: list[str] = []
        base_items = list(items)
        base_ids = {self._record_key(item) for item in base_items}
        for item in base_items:
            for link in item.links:
                if link.target_kind in {"memory", "multimodal_memory"}:
                    related_ids.append(link.target_id)
        if related_ids and profile_config["graph_depth"] > 0 and not recall_deadline_exceeded():
            before_filter_items = items
            items = memory._expand_graph_items(
                base_items=base_items,
                scopes=query_scope_refs,
                graph_depth=profile_config["graph_depth"],
                source_ids=source_ids,
            )
            if target_trace is not None:
                target_trace.filter_transition(before_filter_items, items, "graph_expansion")
            before_filter_items = items
            items, graph_suppressed_counts = memory._filter_default_suppressed_items(
                items,
                task_context,
                allow_operational_recall=operational_recall_allowed,
            )
            if target_trace is not None:
                target_trace.filter_transition(before_filter_items, items, "default_suppression")
            blocked_counts.update(graph_suppressed_counts)
            if preference_query:
                before_filter_items = items
                items = [item for item in items if preference_candidate_allowed(item)]
                if target_trace is not None:
                    target_trace.filter_transition(before_filter_items, items, "preference_query")
        if base_items and profile_config["graph_depth"] > 0 and not recall_deadline_exceeded():
            edge_items, graph_edge_refs = memory._expand_memory_edge_items(
                base_items=base_items,
                scopes=query_scope_refs,
                edge_types=list(graph_route.get("edge_types") or []),
                limit=max(limit * 2, limit),
                source_ids=source_ids,
            )
            if edge_items:
                edge_candidates = [*items, *edge_items]
                items = memory._dedupe_records(edge_candidates)
                if target_trace is not None:
                    target_trace.filter_transition(edge_candidates, items, "content_dedupe")
                before_filter_items = items
                items, edge_suppressed_counts = memory._filter_default_suppressed_items(
                    items,
                    task_context,
                    allow_operational_recall=operational_recall_allowed,
                )
                if target_trace is not None:
                    target_trace.filter_transition(before_filter_items, items, "default_suppression")
                blocked_counts.update(edge_suppressed_counts)
                if preference_query:
                    before_filter_items = items
                    items = [item for item in items if preference_candidate_allowed(item)]
                    if target_trace is not None:
                        target_trace.filter_transition(before_filter_items, items, "preference_query")
        # PERF: skip the always-on active-rule fan-out when the caller already
        # constrained kinds away from rules (smoke eval / identity lookups).
        active_rules = []
        explicit_rule_exclusion = (
            isinstance(explicit_kinds, (list, tuple)) and bool(explicit_kinds)
            and "rule" not in search_kinds
        )
        if not recall_deadline_exceeded() and not explicit_rule_exclusion:
            active_rules = self.store.list_records(
                kinds=["rule"],
                scope=scope_ref,
                status="active",
                limit=100,
                source_ids=source_ids,
            )
        active_rules = [item for item in active_rules if self._record_is_exact_and_active(item)]
        active_rules, identity_rule_drops = filter_current_records(self.store, active_rules, scope=scope_ref, deadline_at=deadline_at)
        blocked_counts["identity_current_view"] += identity_rule_drops
        active_rules = [
            item for item in active_rules if ExactScope.from_scope(item.scope) in authorized_exact_scopes
        ]
        active_rules, rule_hard_filter_counts = memory._apply_hard_recall_filters_with_counts(
            active_rules,
            recall_filters,
        )
        blocked_counts.update(rule_hard_filter_counts)
        active_rules, rule_online_gate_counts = memory._apply_online_recall_pollution_gate(
            active_rules,
            allow_operational_recall=operational_recall_allowed,
            task_recall_mode=task_mode,
            explicit_evidence_boundary=explicit_evidence_boundary,
        )
        blocked_counts.update(rule_online_gate_counts)
        rules = [
            rule
            for rule in active_rules
            if not task_type or str(business_metadata(rule.meta).get("task_type") or "") == task_type
        ]
        # bundle.rules feeds gate/label matching paths that read the head of the
        # list, so it must be query-relevant first.  Stable-sort by lexical query
        # overlap; zero-overlap rules keep their recency order.  The relevance
        # sort MUST run before the [:50] cut — a recency cut would drop
        # relevant older rules before they ever get scored.
        if normalized_query:
            _query_terms = {
                token
        for token in re.findall(r"[A-Za-z0-9]+|[\u4e00-\u9fff]+", normalized_query.casefold())  # RET-06 CJK
                if len(token) >= 2
            }

            def _rule_query_overlap(rule: RecordEnvelope) -> int:
                text = f"{rule.title or ''} {rule.summary or ''}".casefold()
                return sum(1 for term in _query_terms if term in text)

            rules.sort(key=_rule_query_overlap, reverse=True)
        # Collapse ground-truth clone families before the cut: dozens of
        # duplicates of one T0 rule would otherwise fill all 50 slots and
        # starve distinct rules (including labeled ones).  Identity mirrors
        # the gate's ground_truth semantic ranking ref: GT behavior rules
        # collapse to their behavior digest, everything else stays exact.
        _seen_rule_identities: set[str] = set()
        _deduped_rules: list[RecordEnvelope] = []
        for rule in rules:
            identity = self._rule_identity(rule)
            if identity in _seen_rule_identities:
                continue
            _seen_rule_identities.add(identity)
            _deduped_rules.append(rule)
        rules = _deduped_rules[:50]
        rule_recall_items = memory._matching_active_rule_recall_items(
            active_rules=active_rules,
            query=normalized_query,
            recall_intent=recall_intent,
            limit=limit,
        )

        claims = [item for item in items if item.kind == "claim_card"]
        pages = [item for item in items if item.kind == "knowledge_page"]
        memories = [item for item in items if item.kind in {"memory", "rule"}]
        view = build_recall_view(
            view_type=choose_view_type(task_context),
            claims=claims,
            pages=pages,
            memories=memories,
            query=normalized_query,
        )
        view_items = records_from_view(view, items, limit=min(5000, max(search_limit, len(items))))
        if target_trace is not None:
            target_trace.filter_transition(items, view_items, "recall_view")
        if operational_recall_allowed:
            view_candidates = [*view_items, *items]
            view_items = memory._dedupe_records(view_candidates)
            if target_trace is not None:
                target_trace.filter_transition(view_candidates, view_items, "content_dedupe")
        view_candidates = [*report_items, *rule_recall_items, *view_items]
        view_items = memory._dedupe_records(view_candidates)
        if target_trace is not None:
            target_trace.filter_transition(view_candidates, view_items, "content_dedupe")
        items, hard_filter_counts = memory._apply_hard_recall_filters_with_counts(
            view_items,
            recall_filters,
        )
        if target_trace is not None:
            target_trace.filter_transition(view_items, items, "hard_filter")
        blocked_counts.update(hard_filter_counts)
        before_filter_items = items
        items, online_gate_counts = memory._apply_online_recall_pollution_gate(
            items,
            allow_operational_recall=operational_recall_allowed,
            task_recall_mode=task_mode,
            explicit_evidence_boundary=explicit_evidence_boundary,
        )
        if target_trace is not None:
            target_trace.filter_transition(before_filter_items, items, "online_gate")
        blocked_counts.update(online_gate_counts)
        if task_mode:
            before_filter_items = items
            items = [item for item in items if is_task_evidence(item, task_mode)]
            if target_trace is not None:
                target_trace.filter_transition(before_filter_items, items, "task_evidence")
        if preference_request is not None and self.relevance_admission is None:
            def preference_attribute_supported(item):
                if item.kind != "memory":
                    return True
                selected = supports_preference_request(preference_request, item)
                if not selected and target_trace is not None:
                    target_trace.observe_preference_rejection(
                        item, "preference_attribute", "requested_assertion_not_proven")
                return selected
            supported = [item for item in items if preference_attribute_supported(item)]
            if target_trace is not None:
                target_trace.filter_transition(items, supported, "preference_attribute")
            blocked_counts["preference_attribute_missing"] += len(items) - len(supported)
            items = supported
        if target_trace is not None:
            target_trace.observe("filtered", items)
        memory_usage_adjustments = (
            {}
            if recall_deadline_exceeded()
            else memory._memory_usage_adjustments(scope_ref, source_ids=source_ids)
        )
        if not memory_usage_adjustments and recall_deadline_exceeded():
            engine_drops["recall_budget_exhausted"] += 1
        items = memory._apply_memory_usage_feedback(items, memory_usage_adjustments)
        before_fusion_count = len(items)
        items = [item for item in items
                 if item.status == "active" and ExactScope.from_scope(item.scope) in authorized_exact_scopes
                 and (source_ids is None or item.source_id in source_ids)
                 and (constrained_kinds is None or item.kind in constrained_kinds)]
        if len(items) < before_fusion_count:
            engine_drops["pre_fusion_scope_source_rejected"] += before_fusion_count - len(items)
        if target_trace is not None:
            target_trace.observe("fusion_input", items)
        items, fusion_state = self._fuse_and_pool_items(
            items=items,
            query=normalized_query,
            request=request,
            task_context=task_context,
            scope_group_by_exact=scope_group_by_exact,
            component_hints_by_ref=component_hints_by_ref,
            identity_evidence_by_ref=identity_evidence_by_ref,
            base_ids=base_ids,
            memory_usage_adjustments=memory_usage_adjustments,
            graph_edge_refs=graph_edge_refs,
            explicit_recall_boundary=explicit_evidence_boundary,
            preference_request=preference_request,
            deadline_at=deadline_at,
            temporal_support=temporal_support,
        )
        auxiliary_snapshots = {self._record_key(rule): record_digest(rule) for rule in rules}
        auxiliary_snapshots.update(raw_authority_digests)
        # RET-01: one batch hydrate for post-fusion authority checks.
        _hydrated_for_validate = self._hydrate_records_batch(list(items or []), deadline_at=deadline_at)

        def _batch_unchanged(item, _hydrated=_hydrated_for_validate):
            if ExactScope.from_scope(item.scope) not in authorized_exact_scopes:
                return False
            if source_ids is not None and item.source_id not in source_ids:
                return False
            if getattr(item, "status", None) != "active":
                return False
            found = _hydrated.get(self._record_key(item))
            if found is None or found.status != "active":
                return False
            return record_digest(found) == record_digest(item)

        if target_trace is not None:
            target_trace.observe("selector_input", items)
        items, relevance_selector_state = self._select_post_fusion_items(
            items,
            # Keep the explicit project resolved from task context through
            # admission, not only through candidate search and rank fusion.
            query=normalized_query,
            limit=limit,
            fusion_state=fusion_state,
            component_hints_by_ref=component_hints_by_ref,
            graph_edge_refs=graph_edge_refs,
            source_reports=source_reports,
            explicit_recall_boundary=explicit_evidence_boundary,
            preference_request=preference_request,
            research_multi_hit=recall_intent.name in {"research", "news"},
            exact_scope_strategy=scope_strategy == "exact",
            canonical_first_strategy=scope_strategy == "canonical_first",
            validate=_batch_unchanged,
            deadline_at=deadline_at,
            assistance_deadline_at=assistance_deadline_at,
            temporal_support=temporal_support,
        )
        if target_trace is not None:
            target_trace.observe("selector_output", items)
        relevance_selector_state = normalize_retrieval_state(
            relevance_selector_state, selected_count=len(items),
            incomplete=(recall_budget_exhausted
                        or bool(engine_drops.get("candidate_hydration_timeout"))
                        or bool(engine_drops.get("raw_collection_unavailable"))
                        or bool(engine_drops.get("preference_candidate_limit"))
                        or source_collection_incomplete(source_reports)),
        )
        if (limit > 0 and not items and relevance_selector_state.get('status') == 'no_evidence'
                and (recall_budget_exhausted or engine_drops.get('candidate_hydration_timeout'))):
            # An incomplete search cannot certify absence. Keep successful
            # admitted results, but distinguish budget-limited emptiness.
            relevance_selector_state = {**relevance_selector_state, 'status': 'unavailable',
                'dropped_reasons': {**relevance_selector_state.get('dropped_reasons', {}),
                                    'candidate_collection_incomplete': 1}}
        if self.relevance_admission is not None or 'caller_assistance' in relevance_selector_state:
            # Auxiliary rules are not a back door around item admission.
            admitted_refs = {self._record_key(item) for item in items}
            rules = [rule for rule in rules if self._record_key(rule) in admitted_refs]
            raw_evidence = [entry for entry in raw_evidence if (
                str(entry['record'].get('record_id') or ''),
                ExactScope.from_scope(entry['record'].get('scope') or {}),
                str(entry['record'].get('source_id') or ''),
            ) in admitted_refs]
        if relevance_selector_state.get("anchor_reserve_swap"):
            engine_drops["anchor_reserve_swap"] += 1
        for reason, count in dict(relevance_selector_state.get("dropped_reasons") or {}).items():
            if count:
                engine_drops[f"relevance_selector:{reason}"] += int(count)
        cascade_limit = memory._positive_int(recall_filters.get("episode_backref_limit")) or 2
        # Task recall returns the admitted original evidence already. Do not
        # append unadmitted transcripts/audits through a provenance backref.
        from .caller_assistance import required as verification_required
        cascade_evidence = [] if task_mode or verification_required() or recall_deadline_exceeded() else memory._cascade_episode_evidence(
            items, limit=max(1, min(2, cascade_limit)), source_ids=source_ids,
            recall_filters=recall_filters)
        cascade_evidence = [record for record in cascade_evidence
            if ExactScope.from_scope(record.scope) in authorized_exact_scopes
            and (source_ids is None or record.source_id in source_ids)
            and self._record_is_unchanged(record, deadline_at=deadline_at)]
        current_candidates = [*items, *rules, *cascade_evidence, *raw_authority_records.values()]
        current_candidates, identity_final_drops = filter_current_records(self.store, current_candidates,
            scope=scope_ref, deadline_at=final_authority_deadline(deadline_at))
        if identity_final_drops:
            blocked_counts["identity_current_view"] += identity_final_drops
            current_refs = {self._record_key(record) for record in current_candidates}
            items = [record for record in items if self._record_key(record) in current_refs]
            rules = [record for record in rules if self._record_key(record) in current_refs]
            cascade_evidence = [record for record in cascade_evidence if self._record_key(record) in current_refs]
            raw_evidence = [entry for entry in raw_evidence if (
                str(entry["record"].get("record_id") or ""),
                ExactScope.from_scope(entry["record"].get("scope") or {}),
                str(entry["record"].get("source_id") or ""),
            ) in current_refs]
        graph_expanded = sum(1 for item in items if self._record_key(item) not in base_ids)
        selected_refs = {self._record_key(item) for item in items}
        rule_recall_promoted_count = sum(
            1 for item in rule_recall_items if self._record_key(item) in selected_refs
        )
        memory_telemetry_summary = memory._memory_usage_summary(items, memory_usage_adjustments)
        final_view = build_recall_view(
            view_type=view.view_type,
            claims=[item for item in items if item.kind == "claim_card"],
            pages=[item for item in items if item.kind == "knowledge_page"],
            memories=[item for item in items if item.kind in {"memory", "rule"}],
            query=normalized_query,
        )

        checked_auxiliary, auxiliary_drops = revalidate_auxiliary_outputs(
            self, [*rules, *raw_authority_records.values()], snapshots=auxiliary_snapshots,
            authorized=lambda record: (ExactScope.from_scope(record.scope) in authorized_exact_scopes
                                       and (source_ids is None or record.source_id in source_ids)),
            deadline_at=final_authority_deadline(deadline_at),
        )
        checked_auxiliary_refs = {self._record_key(record) for record in checked_auxiliary}
        rules = [rule for rule in rules if self._record_key(rule) in checked_auxiliary_refs]
        raw_evidence = [entry for entry in raw_evidence if (
            str(entry["record"].get("record_id") or ""),
            ExactScope.from_scope(entry["record"].get("scope") or {}),
            str(entry["record"].get("source_id") or ""),
        ) in checked_auxiliary_refs]
        if auxiliary_drops:
            engine_drops["auxiliary_authority_changed"] += auxiliary_drops
            relevance_selector_state = normalize_retrieval_state(
                relevance_selector_state, selected_count=len(items), incomplete=True)
        reflections = [item for item in items if item.kind == "reflection"][:3]
        confidence = 0.0
        confidence_band = "no_evidence"
        if items:
            # Uncalibrated heuristic constants, NOT probabilities.  They are
            # kept for output-shape compatibility; consumers should treat
            # confidence as an ordinal band, not as a calibrated likelihood
            # (see explanation["confidence_semantics"]).  Replacing these with
            # replay-calibrated values is tracked in the recall PERF backlog.
            confidence = (
                _TASK_CONTEXT_FIRST_CONFIDENCE
                if active_policy.get("retrieval_policy", {}).get("route_hint") == "task_context_first"
                else _BASELINE_CONFIDENCE
            )
            confidence_band = (
                "task_context_first"
                if active_policy.get("retrieval_policy", {}).get("route_hint") == "task_context_first"
                else "baseline_evidence"
            )
        next_hint = ""
        response_policy = dict(active_policy.get("response_policy") or {})
        if response_policy.get("next_action_hint"):
            next_hint = str(response_policy["next_action_hint"])
        elif items:
            next_hint = items[0].title.lower()
        gap = None
        retrieval_policy = dict(active_policy.get("retrieval_policy") or {})
        gap_source_allowed = source_ids is None or DEFAULT_SOURCE_ID in source_ids
        if (gap_source_allowed and retrieval_policy.get("open_unknown_on_low_confidence")
                and may_capture_recall_gap(relevance_selector_state, selected_count=len(items) + len(raw_evidence),
                                           now=perf_counter(), deadline_at=deadline_at)):
            from eimemory.api.evolution import EvolutionAPI

            gap = EvolutionAPI(self.store).capture_recall_gap(
                query=normalized_query,
                task_context=task_context,
                scope=memory._scope_dict(scope_ref),
                policy=retrieval_policy,
            )
            reflections = [gap["reflection"], *reflections][:3]
        reflections, reflection_hard_filter_counts = memory._apply_hard_recall_filters_with_counts(
            reflections,
            recall_filters,
        )
        blocked_counts.update(reflection_hard_filter_counts)
        reflections, reflection_online_gate_counts = memory._apply_online_recall_pollution_gate(
            reflections,
            allow_operational_recall=operational_recall_allowed,
            explicit_evidence_boundary=explicit_evidence_boundary,
        )
        blocked_counts.update(reflection_online_gate_counts)
        reported_online_gate_counts = Counter()
        reported_online_gate_counts.update(rule_online_gate_counts)
        reported_online_gate_counts.update(online_gate_counts)
        reported_online_gate_counts.update(reflection_online_gate_counts)
        if blocked_counts.get("identity_current_view") and not items:
            relevance_selector_state = {**relevance_selector_state, "status": "unavailable",
                "dropped_reasons": {**relevance_selector_state.get("dropped_reasons", {}),
                                    "identity_current_view": blocked_counts["identity_current_view"]}}
        if blocked_counts:
            recall_filters["blocked_counts"] = dict(sorted(blocked_counts.items()))
        event_graph_summary = memory._event_graph_summary(items, graph_edge_refs)
        engine_diagnostics = self._engine_diagnostics(
            source_reports=source_reports,
            drops=engine_drops,
            limit=limit,
            elapsed_ms=(perf_counter() - started) * 1000.0,
        )
        citation_lane = None
        if fact_citation:
            from eimemory.recall.raw_citation import collect_citation
            citation_lane = collect_citation(memory, query=normalized_query, scope=scope_ref,
                context={**task_context, "source_ids": source_ids, "_recall_deadline_monotonic": deadline_at},
                limit=limit, authorized_scopes={
                    (owner.tenant_id, owner.agent_id, owner.workspace_id, owner.user_id)
                    for owner in authorized_exact_scopes})
        return RecallBundle(
            items=items,
            rules=rules,
            reflections=reflections,
            confidence=confidence,
            next_action_hint=next_hint,
            raw_citation=citation_lane,
            explanation={
                "query": normalized_query,
                "task_context": task_context,
                "scope_strategy": scope_strategy,
                "scope_fallback": scope_fallback,
                "recall_profile": recall_profile,
                "recall_profile_source": recall_profile_source,
                "recall_profile_params": profile_config,
                "selected_count": len(items),
                "cascade_evidence": memory._selected_record_summaries(cascade_evidence),
                "hierarchy": {
                    "semantic_items": sum(1 for item in items if not is_episode_evidence_record(item)),
                    "episode_backrefs": len(cascade_evidence),
                },
                "active_policy": dict(active_policy.get("retrieval_policy") or {}),
                "policy_first": bool(policy_search.get("policy_suggestions")),
                "policy_suggestions": list(policy_search.get("policy_suggestions") or []),
                "matched_event_type": str(policy_search.get("matched_event_type") or ""),
                "rule_count": len(rules),
                "rule_recall_promoted_count": rule_recall_promoted_count,
                "unknown_record_id": gap["unknown"].record_id if gap else "",
                "graph_expanded": graph_expanded,
                "graph_route": graph_route,
                "event_graph": event_graph_summary,
                "retrieval_mode": str(search_report.get("retrieval_mode") or "hybrid"),
                "vector_hits": int(search_report.get("vector_hits") or 0),
                "quality_summary": memory._quality_summary(items),
                "source_composition": memory._source_composition(items),
                "selected_records": memory._selected_record_summaries(items),
                "evidence_refs": build_evidence_refs(items, graph_edge_refs),
                "timeline": build_timeline(items),
                "pipeline": memory._recall_pipeline_summary(
                    pipeline_snapshot,
                    retrieved_count=len(search_report.get("scored_items") or []),
                    candidate_count=len(base_items),
                    selected_count=len(items),
                    blocked_counts=blocked_counts,
                ),
                "memory_telemetry": memory_telemetry_summary,
                "online_recall_gate": {
                    "ok": True,
                    "mode": "bypassed" if operational_recall_allowed else "enforced",
                    "blocked_counts": dict(sorted(reported_online_gate_counts.items())),
                },
                "scoring": memory._scoring_for_items(
                    items,
                    search_report,
                    memory_usage_adjustments=memory_usage_adjustments,
                ),
                "fusion": self._fusion_explanation(items, fusion_state),
                "relevance_selector": relevance_selector_state,
                "retrieval_status": (
                    "degraded"
                    if fusion_state.get("missing_required_components")
                    and relevance_selector_state.get("status") not in {"unavailable"}
                    else relevance_selector_state.get(
                        "status", "evidence_found" if items else "no_evidence"
                    )
                ),
                "missing_required_components": list(
                    fusion_state.get("missing_required_components") or []
                ),
                "recall_intent": memory._recall_intent_summary(recall_intent),
                "query_scopes": [memory._scope_dict(item) for item in query_scope_refs],
                "recall_scope_aliases": recall_scope_aliases,
                "recall_filters": recall_filters,
                "recall_mode": "raw_hybrid" if raw_hybrid else (recall_mode or "structured"),
                "confidence_semantics": "heuristic_not_calibrated_probability",
                "confidence_band": confidence_band,
                **({"raw_evidence": raw_evidence} if raw_hybrid else {}),
                "preference_query": preference_query,
                "preference_route": preference_route,
                "report_query": report_query,
                "recall_view": final_view.to_dict(),
                "engine_diagnostics": engine_diagnostics,
            },
        )

    def _preference_candidate_hits(
        self, request: CandidateRequest, preference: PreferenceRecallRequest,
        *, limit: int, deadline_at: float,
    ) -> tuple[list[CandidateHit], bool]:
        """Projection refs only; normal hydration/gates must prove support."""
        if limit <= 0 or request.source_ids == ():
            return [], False
        if deadline_at and perf_counter() >= deadline_at:
            raise RecallReadDeadlineExceeded("preference_collection_timeout")
        with self._local_read_scope(deadline_at):
            refs, truncated = self.store.preference_candidate_refs(
                scope=request.scope.to_scope_ref(), source_ids=request.source_ids,
                memory_types=PREFERENCE_MEMORY_TYPES,
                body_terms=RESPONSE_TOPIC_TERMS if preference.mode == "response_style" else (),
                limit=limit, recall_filters=request.recall_filter_dict(),
            )
        hits = []
        for ref in refs:
            exact_scope = ExactScope.from_scope(ref["scope"])
            if (exact_scope != request.scope
                    or (request.source_ids is not None and ref["source_id"] not in request.source_ids)):
                raise RuntimeError("preference_candidate_partition_mismatch")
            hits.append(CandidateHit(
                ref=CandidateRef(record_id=ref["record_id"], scope=exact_scope, source_id=ref["source_id"]),
                source_rank=len(hits) + 1, source_score=0.0,
                component_hints={"preference_candidate": True},
            ))
        return hits[:limit], truncated

    def _fuse_and_pool_items(
        self,
        *,
        items: list[RecordEnvelope],
        query: str,
        request: CandidateRequest,
        task_context: dict[str, Any],
        scope_group_by_exact: dict[ExactScope, int],
        component_hints_by_ref: dict[tuple[str, ExactScope, str], dict[str, Any]],
        identity_evidence_by_ref: dict[tuple[str, ExactScope, str], set[str]],
        base_ids: set[tuple[str, ExactScope, str]],
        memory_usage_adjustments: dict[tuple[str, str, str, str, str, str], dict[str, object]],
        graph_edge_refs: list[object] | None = None,
        explicit_recall_boundary: bool = False,
        preference_request: PreferenceRecallRequest | None = None,
        deadline_at: float = 0.0,
        temporal_support=None,
    ) -> tuple[list[RecordEnvelope], dict[str, Any]]:
        pre_pool_items = list(items)[:5000]
        normalized_query = normalize_identity_text(query)
        keyword_required_terms = self._keyword_required_terms(query)
        by_token = {self._fusion_record_token(item): item for item in pre_pool_items}
        # Record type is not negative relevance evidence. Preserve the source's
        # vector signal for facts and events; answer and authority gates still
        # decide whether an individual record can support this request.
        evidence_by_ref: dict[tuple[str, ExactScope, str], set[str]] = {}
        strong_evidence_by_ref: dict[tuple[str, ExactScope, str], set[str]] = {}
        group_items: dict[int, list[RecordEnvelope]] = {}
        for item in pre_pool_items:
            exact_scope = ExactScope.from_scope(item.scope)
            group = scope_group_by_exact.get(exact_scope, 10_000)
            group_items.setdefault(group, []).append(item)
            ref = self._record_key(item)
            identity_evidence = set(identity_evidence_by_ref.get(ref) or ())
            evidence: set[str] = set()
            if "exact_title" in identity_evidence and normalize_identity_text(item.title) == normalized_query:
                evidence.add("exact_title")
            if "alias_hit" in identity_evidence and normalized_query in item.aliases:
                evidence.add("alias_hit")
            hints = component_hints_by_ref.get(ref) or {}
            if self._keyword_exact_match(query, item, required_terms=keyword_required_terms):
                evidence.add("keyword_exact")
            vector_score = self._safe_float(hints.get("vector_score"))
            if vector_score >= 0.12:
                evidence.add("vector_match")
            if ref not in base_ids:
                evidence.add("graph_path")
            evidence_by_ref[ref] = evidence
            strong_evidence = evidence & {"keyword_exact", "graph_path"}
            if vector_score >= 0.7:
                strong_evidence.add("vector_match")
            strong_evidence_by_ref[ref] = strong_evidence

        fused: list[RecordEnvelope] = []
        detail_by_ref: dict[tuple[str, ExactScope, str], dict[str, Any]] = {}
        configured_weights = task_context.get("recall_rrf_weights")
        if not isinstance(configured_weights, dict):
            configured_weights = None
        fusion_k = task_context.get("recall_rrf_k", 60)
        empty_components = [
            (name, [])
            for name in ("exact_title", "exact_alias", "keyword", "vector", "graph", "living", "usage")
        ]
        policy = fuse_ranked_components(
            empty_components,
            weights=configured_weights,
            rrf_k=fusion_k,
            limit=0,
        )
        effective_weights: dict[str, float] = dict(policy.weights)
        effective_rrf_k = policy.rrf_k
        # RET-18: precompute record keys once for all pooled items.
        missing_required_components: set[str] = set()
        required_arm_names = ("keyword", "vector")
        for group in sorted(group_items):
            group_records = group_items[group]
            alias_counts = Counter(
                item.source_id
                for item in group_records
                if "alias_hit" in evidence_by_ref.get(self._record_key(item), set())
            )
            exact_title = [
                self._fusion_record_token(item)
                for item in group_records
                if "exact_title" in evidence_by_ref.get(self._record_key(item), set())
            ]
            exact_alias = [
                self._fusion_record_token(item)
                for item in group_records
                if "alias_hit" in evidence_by_ref.get(self._record_key(item), set())
                and alias_counts[item.source_id] == 1
            ]
            keyword = self._rank_component(
                group_records,
                score=lambda item: self._keyword_component_score(
                    component_hints_by_ref.get(self._record_key(item)) or {}
                ),
                eligible=lambda item: self._keyword_component_eligible(
                    component_hints_by_ref.get(self._record_key(item)) or {}
                ),
                tie_break=lambda item: self._keyword_component_tie_key(
                    component_hints_by_ref.get(self._record_key(item)) or {}
                ),
            )
            # RRF gives even tiny positive noise a full rank contribution;
            # use the same minimum evidence threshold as vector grounding.
            vector = self._rank_component(
                group_records,
                score=lambda item: self._safe_float(
                    (component_hints_by_ref.get(self._record_key(item)) or {}).get("vector_score")
                ),
                eligible=lambda item: self._safe_float(
                    (component_hints_by_ref.get(self._record_key(item)) or {}).get("vector_score")
                ) >= float(self._relevance_selector_thresholds["vector_grounding_min_score"]),
            )
            graph = [
                self._fusion_record_token(item)
                for item in group_records
                if self._record_key(item) not in base_ids
            ]
            living = sorted(
                (self._fusion_record_token(item) for item in group_records
                 if self._living_component_eligible(component_hints_by_ref.get(self._record_key(item)) or {})),
                key=lambda token: self._living_component_key(
                    by_token[token], component_hints_by_ref.get(self._record_key(by_token[token])) or {}
                ),
            )
            usage = self._rank_component(
                group_records,
                score=lambda item: self._safe_float(
                    (memory_usage_adjustments.get(self._memory_usage_key(item)) or {}).get("adjustment")
                ),
                # RRF turns every participating rank into a positive vote.
                # A rejection (or net-zero feedback) is not positive evidence
                # and must not promote a record over an unadjusted candidate.
                eligible=lambda item: self._safe_float(
                    (memory_usage_adjustments.get(self._memory_usage_key(item)) or {}).get("adjustment")
                ) > 0.0,
            )
            result = fuse_ranked_components(
                [
                    ("exact_title", exact_title),
                    ("exact_alias", exact_alias),
                    ("keyword", keyword),
                    ("vector", vector),
                    ("graph", graph),
                    ("living", living),
                    ("usage", usage),
                ],
                weights=configured_weights,
                rrf_k=fusion_k,
                limit=len(group_records),
            )
            effective_weights.update(result.weights)
            effective_rrf_k = result.rrf_k
            # BC-09: "missing arm" means the arm never ran (no instrumented scores),
            # not "no items ranked above threshold".
            if group_records:
                vector_weight = float(result.weights.get("vector") or effective_weights.get("vector") or 0.0)
                keyword_weight = float(result.weights.get("keyword") or effective_weights.get("keyword") or 0.0)
                any_vector_instrumented = any(
                    "vector_score" in (component_hints_by_ref.get(self._record_key(item)) or {})
                    for item in group_records
                )
                any_keyword_instrumented = any(
                    self._keyword_component_eligible(
                        component_hints_by_ref.get(self._record_key(item)) or {}
                    )
                    or "lexical_score" in (component_hints_by_ref.get(self._record_key(item)) or {})
                    for item in group_records
                )
                if vector_weight > 0 and not any_vector_instrumented:
                    missing_required_components.add("vector")
                if keyword_weight > 0 and not any_keyword_instrumented and not keyword:
                    # Keyword arm absent only when nothing is eligible AND rank list empty.
                    # Prefer source_reports signal when available via task_context.
                    if bool((task_context or {}).get("require_keyword_arm")):
                        missing_required_components.add("keyword")
            for fused_item in result.items:
                record = by_token.get(fused_item.record_id)
                if record is None:
                    continue
                fused.append(record)
                detail_by_ref[self._record_key(record)] = {
                    "score": round(fused_item.score, 12),
                    "ranks": dict(fused_item.ranks),
                    "contributions": {
                        name: round(value, 12)
                        for name, value in fused_item.contributions.items()
                    },
                }
            # Identity collisions may intentionally have no exact-alias vote.
            # Keep their candidates for ambiguity reporting and page pooling
            # without inventing lifecycle evidence to make them survive fusion.
            for record in group_records:
                key = self._record_key(record)
                if key not in detail_by_ref:
                    fused.append(record)
                    detail_by_ref[key] = {"score": 0.0, "ranks": {}, "contributions": {}}

        pooled: list[RecordEnvelope] = []
        pool_members: dict[tuple[str, ExactScope, str], list[RecordEnvelope]] = {}
        representative_by_page: dict[str, tuple[str, ExactScope, str]] = {}
        page_candidate_counts: Counter[str] = Counter()
        page_candidate_limit = 1
        from .lightweight_admission import LightweightAdmission
        if isinstance(self.relevance_admission, LightweightAdmission):
            # Keep bounded independent alternatives until answer admission.
            # A dense leader cannot discard a sibling that has the requested
            # fact. Each retained record keeps only its own evidence and refs.
            page_candidate_limit = max(1, min(8, int(getattr(
                self.relevance_admission.config, "per_page_candidate_limit", 3))))
            def _dense_rank(item: RecordEnvelope) -> float:
                hints = component_hints_by_ref.get(self._record_key(item)) or {}
                # RET-09: missing dense_vector_score must sort below an explicit 0.0.
                if "dense_vector_score" not in hints:
                    return float("-inf")
                return self._safe_float(hints.get("dense_vector_score"))
            fused.sort(key=lambda item: (
                not bool(evidence_by_ref.get(self._record_key(item), set()) & {'exact_title', 'alias_hit'}),
                -_dense_rank(item)))
        for item in fused:
            page_key = page_pool_key(item)
            page_candidate_counts[page_key] += 1
            if isinstance(self.relevance_admission, LightweightAdmission):
                if page_candidate_counts[page_key] <= page_candidate_limit:
                    pooled.append(item)
                    pool_members[self._record_key(item)] = [item]
                continue
            representative_ref = representative_by_page.get(page_key)
            if representative_ref is None:
                representative_ref = self._record_key(item)
                representative_by_page[page_key] = representative_ref
                pooled.append(item)
                pool_members[representative_ref] = []
            pool_members[representative_ref].append(item)

        if self.relevance_admission is None:
            # A high RRF score cannot establish relevance. Pooling first used
            # to discard a grounded sibling when a vector/lifecycle-only hit
            # became the page representative and then failed local admission.
            # Select a representative using that same local gate and its OWN
            # evidence; final admission/authority checks still run afterwards.
            graph_grounded_ids = self._trusted_graph_grounded_ids(
                graph_edge_refs or (),
                minimum_confidence=float(self._relevance_selector_thresholds["graph_relation_min_confidence"]),
            )

            def locally_grounded(item: RecordEnvelope) -> bool:
                evidence = evidence_by_ref.get(self._record_key(item), set())
                if evidence & {"exact_title", "alias_hit"}:
                    return True
                if self._is_strongly_lexical_durable_event(query, item):
                    return True
                score, _reason = self._non_exact_grounding_score(
                    query=query, item=item, evidence=evidence,
                    component_hints_by_ref=component_hints_by_ref,
                    graph_grounded_ids=graph_grounded_ids,
                    vector_min_score=float(self._relevance_selector_thresholds["vector_grounding_min_score"]),
                    explicit_recall_boundary=explicit_recall_boundary,
                    preference_request=preference_request,
                    temporal_support=temporal_support,
                )
                return score >= float(self._relevance_selector_thresholds["non_exact_min_grounding"])

            replaced_representative = False
            for index, representative in enumerate(pooled):
                members = pool_members[self._record_key(representative)]
                if len(members) < 2 or (deadline_at and perf_counter() >= deadline_at):
                    continue
                # Preserve an exact identity on its own record, even if another
                # chunk accumulated more independent non-identity RRF votes.
                replacement = next((member for member in members
                    if evidence_by_ref.get(self._record_key(member), set()) & {"exact_title", "alias_hit"}), None)
                if replacement is None and not locally_grounded(representative):
                    replacement = next((member for member in members[1:]
                        if (not deadline_at or perf_counter() < deadline_at) and locally_grounded(member)), None)
                if replacement is not None and self._record_key(replacement) != self._record_key(representative):
                    pool_members.pop(self._record_key(representative))
                    pool_members[self._record_key(replacement)] = members
                    pooled[index] = replacement
                    replaced_representative = True
            if replaced_representative:
                # The surviving record keeps its own fused position, not the
                # stronger score or position of the rejected sibling.
                fused_positions = {self._record_key(item): index for index, item in enumerate(fused)}
                pooled.sort(key=lambda item: fused_positions[self._record_key(item)])

        target_source_id = request.target_source_id
        ambiguity_reasons: list[str] = []
        target_records = [item for item in pre_pool_items if item.source_id == target_source_id]
        target_identity = [
            item
            for item in target_records
            if evidence_by_ref.get(self._record_key(item), set()) & {"exact_title", "alias_hit"}
        ]
        target_identity_refs = {self._record_key(item) for item in target_identity}
        # Pool-only identity is at most probable (ambiguity), never authorization to create.
        # exists must come from an authoritative store lookup independent of this recall's top-5000 pool.
        authoritative_exists: bool | None = False
        if target_source_id is not None and (
            request.source_ids is None or target_source_id in request.source_ids
        ):
            authoritative_exists = self._authoritative_identity_exists(
                query=query,
                request=request,
                target_source_id=target_source_id,
                deadline_at=deadline_at,
            )
        if target_source_id is None:
            create_safety = "unknown"
            ambiguity_reasons.append("target_source_omitted")
        elif request.source_ids is not None and target_source_id not in request.source_ids:
            create_safety = "unknown"
            ambiguity_reasons.append("target_source_not_searched")
        elif authoritative_exists is None:
            create_safety = "unavailable"
            ambiguity_reasons.append("identity_lookup_unavailable")
        elif authoritative_exists:
            create_safety = "exists"
            if len(target_identity_refs) > 1:
                ambiguity_reasons.append("ambiguous_identity_in_pool")
        elif len(target_identity_refs) == 1:
            create_safety = "probable"
            ambiguity_reasons.append("pool_only_identity")
        elif len(target_identity_refs) > 1:
            create_safety = "probable"
            ambiguity_reasons.append("ambiguous_identity")
        elif any(
            strong_evidence_by_ref.get(self._record_key(item), set())
            for item in target_records
        ):
            create_safety = "probable"
            ambiguity_reasons.append("strong_non_identity_evidence")
        else:
            create_safety = "unknown"
            ambiguity_reasons.append("no_identity_evidence")

        return pooled, {
            "policy_version": FUSION_POLICY_VERSION,
            "rrf_k": effective_rrf_k,
            "weights": effective_weights,
            "pre_pool_count": len(pre_pool_items),
            "post_pool_count": len(pooled),
            "page_candidate_limit": page_candidate_limit,
            "page_candidate_input_count": len(fused),
            "page_candidate_retained_count": len(pooled),
            "page_candidate_budget_dropped_count": max(0, len(fused) - len(pooled)),
            "page_count": len(page_candidate_counts),
            "detail_by_ref": detail_by_ref,
            "evidence_by_ref": evidence_by_ref,
            "pool_members": pool_members,
            "graph_expanded_refs": {
                self._record_key(item)
                for item in pre_pool_items
                if self._record_key(item) not in base_ids
            },
            "authorized_exact_refs": {self._record_key(item) for item in pre_pool_items},
            "create_safety": create_safety,
            "target_source_id": target_source_id,
            "target_identity_refs": target_identity_refs,
            "ambiguity_reasons": ambiguity_reasons,
            "missing_required_components": sorted(missing_required_components),
            "retrieval_status_hint": (
                "degraded" if missing_required_components else ""
            ),
        }

    @enforce_selection_authority
    def _select_post_fusion_items(
        self,
        items: list[RecordEnvelope],
        *,
        query: str,
        limit: int,
        fusion_state: dict[str, Any],
        component_hints_by_ref: dict[tuple[str, ExactScope, str], dict[str, Any]],
        graph_edge_refs: list[object] | None = None,
        source_reports: list[dict[str, Any]] | None = None,
        explicit_recall_boundary: bool = False,
        preference_request: PreferenceRecallRequest | None = None,
        research_multi_hit: bool = False,
        exact_scope_strategy: bool = False,
        canonical_first_strategy: bool = False,
        validate=None,
        deadline_at: float = 0.0,
        assistance_deadline_at: float = 0.0,
        temporal_support=None,
        _grounding_only: bool = False,
    ) -> tuple[list[RecordEnvelope], dict[str, Any]]:
        """Apply one bounded relevance gate after fusion and page pooling.

        Fusion owns order; this selector only removes items that are not
        sufficiently grounded. Exact identity hits are already hydrated from
        authorized exact references and may dominate weaker distractors.
        """

        from .target_trace import current_target_trace
        target_trace = current_target_trace(self)
        if self.relevance_admission is not None and not _grounding_only:
            from .lightweight_admission import LightweightAdmission
            from .relevance import RelevanceAdmission
            extra = {}
            grounding_report: dict[str, Any] | None = None
            # RelevanceAdmission previously short-circuited past local grounding,
            # which unlocked rewrite empties but dropped production gold out of
            # top-5 (mrr 0.67→0). Prefer grounding when it finds evidence; only
            # fall back to fused-order Admission when grounding is empty.
            if isinstance(self.relevance_admission, RelevanceAdmission):
                # Recursion selects the native policy for this call only;
                # concurrent requests must never observe a changed engine.
                grounded, grounding_report = self._select_post_fusion_items(
                    items,
                    query=query,
                    limit=limit,
                    fusion_state=fusion_state,
                    component_hints_by_ref=component_hints_by_ref,
                    graph_edge_refs=graph_edge_refs,
                    source_reports=source_reports,
                    explicit_recall_boundary=explicit_recall_boundary,
                    preference_request=preference_request,
                    research_multi_hit=research_multi_hit,
                    exact_scope_strategy=exact_scope_strategy,
                    canonical_first_strategy=canonical_first_strategy,
                    validate=validate,
                    deadline_at=deadline_at,
                    assistance_deadline_at=assistance_deadline_at,
                    temporal_support=temporal_support,
                    _grounding_only=True,
                )
                if grounded:
                    return grounded, {
                        **grounding_report,
                        "hybrid_policy": "grounded_backoff_kept_grounded",
                        "admission_used": False,
                    }
            if isinstance(self.relevance_admission, LightweightAdmission):
                try:
                    with self._local_read_scope(deadline_at):
                        source_identity = self.effective_identity().get('candidate_source') or {}
                except RecallReadDeadlineExceeded:
                    source_identity = {}
                postgres = source_identity.get('postgres') or {}
                backend_available = (postgres.get('state') == 'available'
                    and postgres.get('query_valid') is True and postgres.get('index_verified') is True)
                if source_reports is not None:
                    # A later scope's budget cancellation is not evidence that
                    # an earlier, fully verified batch has become invalid.
                    # Require a successful batch from THIS recall, with the
                    # current index and authority revision. Other backend or
                    # identity failures still close the mandatory fragment gate.
                    backend_available = (
                        postgres.get('index_verified') is True
                        and postgres.get('index_revision') == source_identity.get('authority_revision')
                        and (backend_available or (postgres.get('bypass_reason') == 'recall_budget_exhausted'))  # RET-25 request-local only
                        and any(
                            report.get('postgres', {}).get('state') == 'available'
                            and report['postgres'].get('watermark') == postgres.get('committed_watermark')
                            and report['postgres'].get('authority_revision') == postgres.get('index_revision')
                            for report in source_reports
                        )
                    )
                extra = {'hints_for': lambda item: component_hints_by_ref.get(self._record_key(item)) or {},
                         'assistance_deadline_at':assistance_deadline_at,
                         'backend_available': backend_available}
            # RET-01: batch-hydrate once instead of N+1 get_by_exact_ref in admission.
            check = validate
            if check is None:
                hydrated = self._hydrate_records_batch(list(items or []), deadline_at=deadline_at)

                def check(item, _hydrated=hydrated):
                    if getattr(item, "status", None) != "active":
                        return False
                    found = _hydrated.get(self._record_key(item))
                    if found is None or found.status != "active":
                        return False
                    return record_digest(found) == record_digest(item)

            selected, report = self.relevance_admission.select(
                items, query=query, limit=max(0, int(limit)),
                validate=check,
                deadline_at=deadline_at,
                **extra,
            )
            if isinstance(self.relevance_admission, LightweightAdmission):
                report = {**report, **{key: fusion_state[key] for key in (
                    "page_candidate_limit", "page_candidate_input_count", "page_candidate_retained_count",
                    "page_candidate_budget_dropped_count", "page_count") if key in fusion_state}}
            if grounding_report is not None:
                report = {
                    **grounding_report,
                    **report,
                    "hybrid_policy": "grounded_backoff_admission_fill",
                    "admission_used": True,
                }
            return selected, report
        thresholds = dict(self._relevance_selector_thresholds)
        bounded_limit = max(0, int(limit or 0))
        detail_by_ref = fusion_state.get("detail_by_ref") or {}
        evidence_by_ref = fusion_state.get("evidence_by_ref") or {}
        pool_members = fusion_state.get("pool_members") or {}
        authorized_exact_refs = set(fusion_state.get("authorized_exact_refs") or ())
        if not authorized_exact_refs:
            authorized_exact_refs = set(evidence_by_ref)
        graph_grounded_ids = self._trusted_graph_grounded_ids(
            graph_edge_refs or (),
            minimum_confidence=float(thresholds["graph_relation_min_confidence"]),
        )

        def members_for(item: RecordEnvelope) -> list[RecordEnvelope]:
            return list(pool_members.get(self._record_key(item)) or [item])

        def evidence_for(item: RecordEnvelope) -> set[str]:
            members = members_for(item)
            return {
                evidence
                for member in members
                for evidence in evidence_by_ref.get(self._record_key(member), set())
            }

        def score_for(item: RecordEnvelope) -> float:
            member_refs = [self._record_key(member) for member in members_for(item)]
            scores = [self._safe_float((detail_by_ref.get(ref) or {}).get("score")) for ref in member_refs]
            return max(scores or [self._safe_float((detail_by_ref.get(self._record_key(item)) or {}).get("score"))])

        def is_exact_identity(item: RecordEnvelope) -> bool:
            return self._record_key(item) in authorized_exact_refs and bool(
                evidence_for(item) & {"exact_title", "alias_hit"}
            )

        exact_identity_items = [item for item in items if is_exact_identity(item)]
        dropped_reasons: Counter[str] = Counter()
        exact_top_score = max((score_for(item) for item in exact_identity_items), default=0.0)
        non_exact_top_score = max(
            (score_for(item) for item in items if not is_exact_identity(item)),
            default=0.0,
        )
        safe_exact_dominance = bool(exact_identity_items) and (
            not non_exact_top_score
            or non_exact_top_score < float(thresholds["non_exact_min_score"])
            or exact_top_score - non_exact_top_score >= float(thresholds["top_score_margin"])
        )
        if exact_identity_items and not research_multi_hit and (
            exact_scope_strategy or (canonical_first_strategy and safe_exact_dominance)
        ):
            selected = exact_identity_items[:bounded_limit]
            dropped_reasons["exact_dominance"] = max(0, len(items) - len(selected))
            return selected, {
                "policy_version": self._relevance_selector_policy_version,
                "thresholds": thresholds,
                "input_count": len(items),
                "selected_count": len(selected),
                "dropped_count": max(0, len(items) - len(selected)),
                "dropped_reasons": dict(sorted(dropped_reasons.items())),
                "exact_identity_count": len(exact_identity_items),
                "authorized_exact_duplicates": len(exact_identity_items),
                "safe_exact_dominance": True,
                "early_stop": True,
                "research_multi_hit": False,
                "preserved_fused_order": True,
                "padding": False,
            }
        durable_event_items = [
            item for item in items if self._is_strongly_lexical_durable_event(query, item)
        ]
        if durable_event_items and not research_multi_hit:
            selected = durable_event_items[:bounded_limit]
            dropped_reasons["durable_event_dominance"] = max(0, len(items) - len(selected))
            return selected, {
                "policy_version": self._relevance_selector_policy_version,
                "thresholds": thresholds,
                "input_count": len(items),
                "selected_count": len(selected),
                "dropped_count": max(0, len(items) - len(selected)),
                "dropped_reasons": dict(sorted(dropped_reasons.items())),
                "exact_identity_count": len(exact_identity_items),
                "authorized_exact_duplicates": len(exact_identity_items),
                "safe_exact_dominance": False,
                "early_stop": True,
                "research_multi_hit": False,
                "preserved_fused_order": True,
                "padding": False,
            }
        # Legacy union still returns other independently grounded results. Only
        # prioritize its authorized identity matches; do not turn it into an
        # exact-only query or widen any scope.
        identity_priority_applied = False
        if safe_exact_dominance and not research_multi_hit:
            prioritized = sorted(items, key=lambda item: not is_exact_identity(item))
            identity_priority_applied = [self._record_key(item) for item in prioritized] != [
                self._record_key(item) for item in items]
            items = prioritized
        ordered_scores = [score_for(item) for item in items if not is_exact_identity(item)]
        top_score = max(ordered_scores or [0.0])
        eligibility: dict[tuple[str, ExactScope, str], bool] = {}

        def eligible(item: RecordEnvelope) -> bool:
            # The anchor reserve is a ranking exception, never an admission
            # exception. Share the exact gate with ordinary delivered slots;
            # cache decisions so rejected anchors are not counted twice.
            key = self._record_key(item)
            if key in eligibility:
                return eligibility[key]
            if is_exact_identity(item) or self._is_strongly_lexical_durable_event(query, item):
                eligibility[key] = True
                return True
            eligibility[key] = False
            score = score_for(item)
            if (
                canonical_first_strategy
                and exact_identity_items
                and not research_multi_hit
                and score < float(thresholds["non_exact_min_score"])
            ):
                dropped_reasons["score"] += 1
                if target_trace is not None:
                    target_trace.drop("selector_input", item, "score")
                return False
            if (
                not research_multi_hit
                and canonical_first_strategy
                and exact_identity_items
                and top_score > 0
                and top_score - score > float(thresholds["top_score_margin"]) + 1e-12
            ):
                dropped_reasons["top_score_margin"] += 1
                if target_trace is not None:
                    target_trace.drop("selector_input", item, "top_score_margin")
                return False
            grounding_score, grounding_reason = self._non_exact_grounding_score(
                query=query,
                item=item,
                evidence=evidence_for(item),
                component_hints_by_ref=component_hints_by_ref,
                graph_grounded_ids=graph_grounded_ids,
                vector_min_score=float(thresholds["vector_grounding_min_score"]),
                explicit_recall_boundary=explicit_recall_boundary,
                preference_request=preference_request,
                temporal_support=temporal_support,
            )
            if target_trace is not None:
                target_trace.grounding(item, grounding_score, float(thresholds["non_exact_min_grounding"]))
            if grounding_score < float(thresholds["non_exact_min_grounding"]):
                dropped_reasons[grounding_reason or "grounding"] += 1
                if target_trace is not None:
                    target_trace.drop("selector_input", item, grounding_reason or "grounding")
                return False
            eligibility[key] = True
            return True

        selected: list[RecordEnvelope] = []
        for item in items:
            if len(selected) >= bounded_limit:
                break
            if eligible(item):
                selected.append(item)

        anchor_reserve_swap = False
        if bounded_limit > 1 and len(selected) >= bounded_limit:
            selected_refs = {self._record_key(item) for item in selected}

            def high_quality_anchor(item: RecordEnvelope) -> bool:
                hints = component_hints_by_ref.get(self._record_key(item)) or {}
                sources = {str(value) for value in hints.get("candidate_sources") or ()}
                lexical = self._safe_float(hints.get("lexical_score"))
                semantic = self._safe_float(hints.get("semantic_score"))
                vector = self._safe_float(hints.get("vector_score"))
                if "anchor" not in sources or self._safe_float(hints.get("quality_score")) < 0.8:
                    return False
                if "fts" not in sources:
                    return lexical > 0.0 or (semantic >= 0.12 and vector >= 0.35)
                return lexical <= 0.0 and semantic >= 0.12 and vector >= 0.35

            reserved = next(
                (
                    item
                    for item in items
                    if (self._record_key(item) not in selected_refs
                        and high_quality_anchor(item) and eligible(item))
                ),
                None,
            )
            if reserved is not None:
                selected[-1] = reserved
                anchor_reserve_swap = True

        delivery_priority_applied = False
        if selected and self._is_procedure_query_without_episodic_cues(query):
            gate_query = self._procedure_gate_query(query)
            # Explicit procedure intent breaks only equal-score ties. It does
            # not move a weaker standing preference ahead of stronger facts.
            prioritized = []
            index = 0
            while index < len(selected):
                end = index + 1
                while (end < len(selected)
                       and abs(score_for(selected[end]) - score_for(selected[index])) <= 1e-12
                       and is_exact_identity(selected[end]) == is_exact_identity(selected[index])):
                    end += 1
                prioritized.extend(sorted(selected[index:end], key=lambda item:
                    not self._is_project_delivery_durable_evidence(
                        gate_query, item, self._record_evidence_text(item))))
                index = end
            delivery_priority_applied = [self._record_key(item) for item in prioritized] != [
                self._record_key(item) for item in selected
            ]
            selected = prioritized

        dropped_count = max(0, len(items) - len(selected))
        return selected, {
            "policy_version": self._relevance_selector_policy_version,
            "thresholds": thresholds,
            "input_count": len(items),
            "selected_count": len(selected),
            "dropped_count": dropped_count,
            "dropped_reasons": dict(sorted(dropped_reasons.items())),
            "exact_identity_count": len(exact_identity_items),
            "authorized_exact_duplicates": len(exact_identity_items),
            "safe_exact_dominance": False,
            "early_stop": False,
            "research_multi_hit": research_multi_hit,
            "top_score": round(top_score, 12),
            "preserved_fused_order": not identity_priority_applied and not delivery_priority_applied,
            "padding": False,
            "anchor_reserve_swap": anchor_reserve_swap,
            "identity_priority_applied": identity_priority_applied,
            "delivery_priority_applied": delivery_priority_applied,
            "delivery_priority_policy": "explicit_procedure_equal_score.v1",
        }

    @staticmethod
    def _is_strongly_lexical_durable_event(query: str, item: RecordEnvelope) -> bool:
        meta = business_metadata(item.meta)
        content = item.content if isinstance(item.content, dict) else {}
        memory_type = str(meta.get("memory_type") or content.get("memory_type") or "").strip().lower()
        if item.kind != "memory" or memory_type not in {"event", "commitment"}:
            return False
        text = " ".join(
            str(value or "")[:4096]
            for value in (item.title, item.summary, item.detail, content.get("text"))
        )
        normalized_query = " ".join(str(query or "").strip().lower().split())
        normalized_text = " ".join(text.lower().split())
        return bool(normalized_query) and normalized_query in normalized_text

    def _non_exact_grounding_score(
        self,
        *,
        query: str,
        item: RecordEnvelope,
        evidence: set[str],
        component_hints_by_ref: dict[tuple[str, ExactScope, str], dict[str, Any]],
        graph_grounded_ids: set[str],
        vector_min_score: float,
        explicit_recall_boundary: bool,
        preference_request: PreferenceRecallRequest | None = None,
        temporal_support=None,
    ) -> tuple[float, str]:
        hints: list[dict[str, Any]] = [component_hints_by_ref.get(self._record_key(item)) or {}]
        text = " ".join(
            str(value or "")[:4096]
            for value in (
                item.title,
                item.summary,
                item.detail,
                item.content.get("text") if isinstance(item.content, dict) else "",
                item.content.get("excerpt") if isinstance(item.content, dict) else "",
            )
        )
        from .answer_requirements import (
            admission_query,
            requested_attribute,
            supports_answer_requirements,
        )
        # Retrieval may use a context-expanded query; admission must score the
        # host request only (Context entities are not answer constraints).
        gate_query = admission_query(query) or str(query or "")
        retrieval_query_expanded = gate_query.strip() != str(query or "").strip()
        if not supports_answer_requirements(gate_query, text, item.aliases):
            return 0.0, "requested_attribute_missing"
        if "keyword_exact" in evidence:
            return 1.0, "keyword_exact"
        min_grounding = float(self._relevance_selector_thresholds["non_exact_min_grounding"])
        # Structured attribute support is independent non-dense evidence. Task
        # history/status (and money/secret/model) already proved the record
        # answers the query; do not also demand high query-token overlap that
        # interference filters just removed from competing digest/persona hits.
        attribute = requested_attribute(gate_query)
        if attribute:
            return min_grounding, "requested_attribute"
        if temporal_support is not None and temporal_support(query, item, text):
            return min_grounding, "canonical_temporal_slot"
        if supports_preference_request(preference_request, item):
            return min_grounding, "preference_" + preference_request.mode
        if self._is_project_delivery_durable_evidence(gate_query, item, text):
            return min_grounding, "project_delivery_preference"
        lexical = analyze_lexical_signal(
            gate_query, text, record_kind=item.kind, record_source=item.source
        )
        # Source lexical scores may be raw overlap counts (one generic token
        # can score 1.0). Admission must use query-normalized text evidence,
        # not compare those incomparable source scores to this threshold.
        # FTS-marked hybrid hits still carry a normalized lexical_signal from
        # scoring; trust that same 0–1 scale when the FTS arm is present —
        # but only when that signal was computed on the same admission query.
        # Context-expanded retrieval contaminates or dilutes hint scores.
        def _hint_normalized_lexical(hint: dict[str, Any]) -> float:
            if retrieval_query_expanded:
                return 0.0
            if hint.get("_fts_arm_present") or hint.get("_lexical_arm_present"):
                signal = hint.get("lexical_signal")
                if isinstance(signal, Mapping):
                    return self._safe_float(signal.get("score"))
            if not hint.get("_provider_rank_is_hybrid"):
                return self._safe_float(hint.get("lexical_score"))
            return 0.0

        lexical_score = max(
            lexical.score,
            *(_hint_normalized_lexical(hint) for hint in hints),
        )
        semantic_score = max(
            [self._safe_float(hint.get("semantic_score")) for hint in hints],
            default=0.0,
        )
        vector_score = max(
            [self._safe_float(hint.get("vector_score")) for hint in hints],
            default=0.0,
        )
        if lexical_score >= float(self._relevance_selector_thresholds["non_exact_min_grounding"]):
            return min(1.0, lexical_score), "lexical"
        # A Chinese question frame (能有啥…可以做, …还能做吗) and a preamble
        # clause add bigrams that dilute a real topic hit below the floor.
        # Rescore on the asked-about topic only. The floor is unchanged, and a
        # record that does not contain the topic gains nothing.
        for focus in question_focus_terms(gate_query):
            focus_score = analyze_lexical_signal(
                focus, text, record_kind=item.kind, record_source=item.source
            ).score
            if focus_score >= float(self._relevance_selector_thresholds["non_exact_min_grounding"]):
                return min(1.0, focus_score), "question_focus"
        if semantic_score >= float(self._relevance_selector_thresholds["non_exact_min_grounding"]) and vector_score >= vector_min_score:
            return min(1.0, semantic_score), "semantic_vector"
        if item.record_id in graph_grounded_ids:
            return float(self._relevance_selector_thresholds["non_exact_min_grounding"]), "graph_relation"
        if explicit_recall_boundary and self._is_explicit_operational_evidence(item):
            return float(self._relevance_selector_thresholds["non_exact_min_grounding"]), "explicit_boundary"
        # Dense cosine ranks candidates; it does not establish that the record
        # answers the query. Do not compare it with the lexical grounding scale.
        # Semantic evidence already has its paired vector check above.
        return lexical_score, "grounding"

    _PROCEDURE_QUERY_RE = re.compile(
        r"验收|交付|收据|部署|切换|放行|闭环|nightly|acceptance|receipt|deploy|"
        r"stage-release|delivery",
        re.I,
    )
    _EPISODIC_QUERY_RE = re.compile(
        r"刚才|刚刚|昨晚|今天|昨天|上次|那次|just now|yesterday|last night|"
        r"上次说|那轮|当时说|对话里|这轮对话|session history|what did we say|last turn",
        re.I,
    )
    _PROJECT_DELIVERY_ITEM_EVIDENCE_RE = re.compile(
        r"(?<!未)(?:提交|分层|业务|交付|部署).{0,8}验收(?!草稿)|"
        r"(?<!未)验收(?!草稿).{0,12}(?:收据|部署|nightly|放行|闭环)|"
        r"交付.{0,4}(?:要求|品质)|"
        r"acceptance|delivery\s*quality|外部订单|需求清单",
        re.I,
    )

    @classmethod
    def _procedure_gate_query(cls, query: str) -> str:
        from .answer_requirements import admission_query

        return admission_query(query) or str(query or "")

    @classmethod
    def _is_procedure_query_without_episodic_cues(cls, query: str) -> bool:
        from .answer_requirements import is_procedure_request
        gate = cls._procedure_gate_query(query)
        if not gate or not cls._PROCEDURE_QUERY_RE.search(gate):
            return False
        return is_procedure_request(gate) and not bool(cls._EPISODIC_QUERY_RE.search(gate))

    @staticmethod
    def _record_memory_type(item: RecordEnvelope) -> str:
        meta = business_metadata(item.meta) if isinstance(item.meta, dict) else {}
        content = item.content if isinstance(item.content, dict) else {}
        return str(meta.get("memory_type") or content.get("memory_type") or "").strip().lower()

    @staticmethod
    def _record_evidence_text(item: RecordEnvelope) -> str:
        content = item.content if isinstance(item.content, dict) else {}
        return " ".join(
            str(value or "")[:4096]
            for value in (
                item.title,
                item.summary,
                item.detail,
                content.get("text"),
                content.get("excerpt"),
            )
        )

    def _is_project_delivery_durable_evidence(self, query: str, item: RecordEnvelope, text: str) -> bool:
        """Admit delivery preferences/rules after operational digests are filtered.

        Dense cosine must not admit these (dense-admission contract). Lexical
        overlap alone is often weak once digest projections that echoed the
        query tokens are blocked. Durable preference/rule memories that still
        assert delivery/acceptance guidance remain valid project evidence.
        """
        query_text = str(query or "")
        if not re.search(
            r"交付|delivery|品质|外部订单|海报|验收|收据|部署|nightly|闭环|放行|"
            r"\bacceptance\b|\breceipt\b|\bdeploy\b|stage-release",
            query_text,
            re.I,
        ):
            return False
        if item.kind not in {"memory", "rule"}:
            return False
        meta = business_metadata(item.meta)
        content = item.content if isinstance(item.content, dict) else {}
        projection_type = str(
            meta.get("projection_type")
            or item.provenance.get("projection_type")
            or content.get("projection_type")
            or ""
        ).strip().lower()
        if projection_type == "operational_knowledge":
            return False
        memory_type = str(meta.get("memory_type") or content.get("memory_type") or "").strip().lower()
        if item.kind == "rule":
            durable = True
        else:
            durable = memory_type in {
                "preference",
                "instruction",
                "operator_preference",
                "user_preference",
                "rule",
                "system_rule",
            }
        if not durable:
            return False
        # Require procedure/acceptance phrasing. Bare「验收」matches drafts such as
        # 「未验收」and soft notes like「以实际状态验收」that should not outrank
        # explicit 提交部署验收 / 分层业务验收 guidance.
        return bool(self._PROJECT_DELIVERY_ITEM_EVIDENCE_RE.search(text))

    @staticmethod
    def _is_explicit_operational_evidence(item: RecordEnvelope) -> bool:
        source = str(item.source or "").strip().lower()
        return item.kind in {
            "incident",
            "replay_result",
            "learning_eval",
            "recall_view",
            "reflection",
        } or any(
            marker in source
            for marker in ("agent_end", "outcome", "incident", "run_log", "audit", "evolution")
        )

    def _trusted_graph_grounded_ids(
        self,
        graph_edge_refs: Any,
        *,
        minimum_confidence: float,
    ) -> set[str]:
        grounded: set[str] = set()
        allowed_edge_types = {"causal", "supports", "contradicts", "depends_on", "derived_from"}
        for edge in list(graph_edge_refs or ())[:256]:
            edge_type = str(getattr(edge, "edge_type", "") or "").strip().lower()
            confidence = self._safe_float(getattr(edge, "confidence", 0.0))
            if edge_type not in allowed_edge_types or confidence < minimum_confidence:
                continue
            for record_id in (getattr(edge, "from_id", ""), getattr(edge, "to_id", "")):
                if str(record_id or "").strip():
                    grounded.add(str(record_id))
        return grounded

    def _fusion_explanation(self, items: list[RecordEnvelope], state: dict[str, Any]) -> dict[str, Any]:
        evidence_order = ("alias_hit", "exact_title", "keyword_exact", "vector_match", "graph_path")
        detail_by_ref = state.get("detail_by_ref") or {}
        evidence_by_ref = state.get("evidence_by_ref") or {}
        pool_members = state.get("pool_members") or {}
        target_identity_refs = state.get("target_identity_refs") or set()
        target_source_id = state.get("target_source_id")
        selected: list[dict[str, Any]] = []
        for item in items:
            ref = self._record_key(item)
            members = list(pool_members.get(ref) or [item])
            member_refs = [self._record_key(member) for member in members]
            evidence = {
                value
                for member_ref in member_refs
                for value in evidence_by_ref.get(member_ref, set())
                if value in evidence_order
            }
            aggregate_contributions: Counter[str] = Counter()
            aggregate_score = 0.0
            for member_ref in member_refs:
                member_detail = detail_by_ref.get(member_ref) or {}
                aggregate_score += self._safe_float(member_detail.get("score"))
                aggregate_contributions.update(
                    {
                        str(name): self._safe_float(value)
                        for name, value in dict(member_detail.get("contributions") or {}).items()
                    }
                )
            if target_source_id is None or item.source_id != target_source_id:
                item_safety = "unknown"
            elif state.get("create_safety") == "exists" and any(
                member_ref in target_identity_refs for member_ref in member_refs
            ):
                item_safety = "exists"
            elif state.get("create_safety") == "probable" and evidence:
                item_safety = "probable"
            else:
                item_safety = "unknown"
            detail = detail_by_ref.get(ref) or {}
            selected.append(
                {
                    "record_id": item.record_id,
                    "source_id": item.source_id,
                    "page_key": page_pool_key(item),
                    "evidence": [value for value in evidence_order if value in evidence],
                    "create_safety": item_safety,
                    "score": self._safe_float(detail.get("score")),
                    "ranks": dict(detail.get("ranks") or {}),
                    "contributions": dict(detail.get("contributions") or {}),
                    "chunk_count": len(members),
                    "member_record_ids": sorted(member.record_id for member in members)[:64],
                    "member_record_ids_truncated": max(0, len(members) - 64),
                    "aggregate_score": round(aggregate_score, 12),
                    "aggregate_contributions": {
                        name: round(aggregate_contributions[name], 12)
                        for name in sorted(aggregate_contributions)
                    },
                }
            )
        return {
            "policy_version": str(state.get("policy_version") or FUSION_POLICY_VERSION),
            "rrf_k": int(state.get("rrf_k") or 60),
            "weights": dict(sorted(dict(state.get("weights") or {}).items())),
            "ranking_change": "intentional_rrf_replaces_hand_weight_order",
            "pre_pool_count": int(state.get("pre_pool_count") or 0),
            "post_pool_count": int(state.get("post_pool_count") or 0),
            "create_safety": str(state.get("create_safety") or "unknown"),
            "target_source_id": str(target_source_id or ""),
            "ambiguity_reasons": list(state.get("ambiguity_reasons") or ()),
            "missing_required_components": list(state.get("missing_required_components") or ()),
            "selected": selected,
        }

    @staticmethod
    def _keyword_exact_match(
        query: str,
        record: RecordEnvelope,
        *,
        required_terms: frozenset[str] | None = None,
    ) -> bool:
        if not normalize_identity_text(query):
            return False
        bounded_text = " ".join(
            _bounded_keyword_field_text(value)
            for value in (
                record.title,
                record.summary,
                record.detail,
                record.content.get("text") if isinstance(record.content, dict) else "",
                record.content.get("excerpt") if isinstance(record.content, dict) else "",
            )
        )
        signal = analyze_lexical_signal(
            query,
            bounded_text,
            record_kind=record.kind,
            record_source=record.source,
        )
        effective_required_terms = required_terms
        if effective_required_terms is None:
            effective_required_terms = GovernedRecallEngine._keyword_required_terms(query)
        matched_terms = set(signal.token_hits) | set(signal.entity_hits) | set(signal.version_hits)
        return bool(effective_required_terms) and effective_required_terms.issubset(matched_terms)

    @staticmethod
    def _keyword_required_terms(query: str) -> frozenset[str]:
        query_signal = analyze_lexical_signal(query, query)
        return frozenset(
            set(query_signal.token_hits) | set(query_signal.entity_hits) | set(query_signal.version_hits)
        )

    def _rank_component(self, items, *, score, eligible, tie_break=None) -> list[str]:
        ranked = [item for item in items if eligible(item)]

        def rank_key(item) -> tuple[object, ...]:
            semantic_tie_break = tuple(tie_break(item)) if tie_break is not None else ()
            return (-self._safe_float(score(item)), *semantic_tie_break, self._fusion_record_token(item))

        ranked.sort(key=rank_key)
        return [self._fusion_record_token(item) for item in ranked]

    def _living_component_eligible(self, hints: dict[str, Any]) -> bool:
        # Missing quality/lifecycle evidence must not become a full RRF vote
        # merely through timestamp or random record-ID ordering.
        living = hints.get("living_score_adjustments")
        return (self._safe_float(hints.get("quality_score")) > 0
                or (isinstance(living, dict) and self._safe_float(living.get("total_adjustment")) > 0))

    def _living_component_key(self, item: RecordEnvelope, hints: dict[str, Any]) -> tuple[float, float, float, str]:
        living = hints.get("living_score_adjustments")
        living_score = self._safe_float(living.get("total_adjustment")) if isinstance(living, dict) else 0.0
        quality_score = self._safe_float(hints.get("quality_score"))
        try:
            parsed = datetime.fromisoformat(str(item.time.updated_at or "").replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            else:
                parsed = parsed.astimezone(timezone.utc)
            timestamp_rank = (
                parsed.toordinal() * 86_400_000_000
                + parsed.hour * 3_600_000_000
                + parsed.minute * 60_000_000
                + parsed.second * 1_000_000
                + parsed.microsecond
            )
        except (TypeError, ValueError, OverflowError, OSError):
            timestamp_rank = 0
        return (-living_score, -quality_score, -float(timestamp_rank), self._fusion_record_token(item))

    def _keyword_component_score(self, hints: dict[str, Any]) -> float:
        lexical_score = self._safe_float(hints.get("lexical_score"))
        if lexical_score > 0:
            return lexical_score
        provider_rank = self._safe_int(hints.get("_provider_rank"), default=0)
        return (1.0 / provider_rank) if self._keyword_component_eligible(hints) and provider_rank else 0.0

    def _keyword_component_tie_key(self, hints: dict[str, Any]) -> tuple[float, float, int]:
        provider_rank = self._safe_int(hints.get("_provider_rank"), default=0)
        return (
            -self._safe_float(hints.get("final_score")),
            -self._safe_float(hints.get("quality_score")),
            provider_rank if provider_rank > 0 else 2**31 - 1,
        )

    def _authoritative_identity_exists(
        self,
        *,
        query: str,
        request: CandidateRequest,
        target_source_id: str,
        deadline_at: float = 0.0,
    ) -> bool | None:
        return authoritative_identity_exists(
            self, query=query, request=request, target_source_id=target_source_id,
            deadline_at=deadline_at,
        )

    def _keyword_component_eligible(self, hints: dict[str, Any]) -> bool:
        """Eligibility is whether this arm has its own evidence — not whether vector_score is absent."""
        if self._safe_float(hints.get("lexical_score")) > 0:
            return True
        if bool(hints.get("identity_indexed")):
            return False
        # FTS/lexical arm presence alone is not keyword evidence when lexical_score
        # is 0. SQLite FTS can return prefix/substring noise (e.g. cat→catastrophe);
        # those hits may stay in the pool for grounding, but must not receive a
        # keyword RRF vote that can displace exact token matches.
        if bool(hints.get("_provider_rank_is_hybrid")):
            return False
        # Provider FTS/lexical rank is own evidence even when a vector_score key is also present.
        return self._safe_int(hints.get("_provider_rank"), default=0) > 0

    @staticmethod
    def _fusion_record_token(record: RecordEnvelope) -> str:
        scope = record.scope
        canonical = json.dumps(
            [
                str(record.record_id or ""),
                str(scope.tenant_id or "default"),
                str(scope.agent_id or ""),
                str(scope.workspace_id or ""),
                str(scope.user_id or ""),
                str(record.source_id or "default"),
            ],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return "exact-ref.v1:" + sha256(canonical.encode("utf-8")).hexdigest()

    @staticmethod
    def _safe_int(value: Any, *, default: int) -> int:
        try:
            return int(value)
        except (TypeError, ValueError, OverflowError):
            return default

    @staticmethod
    def _record_key(record: RecordEnvelope) -> tuple[str, ExactScope, str]:
        return (record.record_id, ExactScope.from_scope(record.scope), record.source_id)

    @staticmethod
    def _rule_identity(rule: RecordEnvelope) -> str:
        """Collapse ground-truth behavior clones; keep every other rule exact.

        Mirrors the evaluation gate's semantic ranking identity: a T0
        must-use active rule with report_type 'ground_truth_behavior_rule'
        is identified by its behavior content, not its record id.
        """
        if rule.kind != "rule":
            return GovernedRecallEngine._fusion_record_token(rule)
        meta = rule.meta if isinstance(rule.meta, dict) else {}
        content = rule.content if isinstance(rule.content, dict) else {}
        report_type = str(meta.get("report_type") or content.get("report_type") or "").strip()
        priority = str(content.get("priority") or meta.get("priority") or "").strip().upper()
        must_use = bool(content.get("must_use") or meta.get("must_use"))
        is_gt = (
            report_type == "ground_truth_behavior_rule"
            and priority == "T0"
            and must_use
            and str(rule.status or "").lower() == "active"
        )
        if not is_gt:
            return GovernedRecallEngine._fusion_record_token(rule)
        behavior = {
            "title": rule.title,
            "summary": rule.summary,
            "detail": rule.detail,
            "target_capability": str(
                content.get("target_capability") or meta.get("target_capability") or ""
            ).strip(),
            "expected_behavior": content.get("expected_behavior"),
            "trigger_condition": content.get("trigger_condition"),
            "pre_action_protocol": content.get("pre_action_protocol"),
            "behavior_check": content.get("behavior_check"),
            "gate": content.get("gate"),
        }
        canonical = json.dumps(behavior, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return "gtr:" + sha256(canonical.encode("utf-8")).hexdigest()

    @staticmethod
    def _memory_usage_key(record: RecordEnvelope) -> tuple[str, str, str, str, str, str]:
        scope = record.scope
        return (
            record.record_id,
            scope.tenant_id or "default",
            scope.agent_id,
            scope.workspace_id,
            scope.user_id,
            record.source_id,
        )

    @staticmethod
    def _record_matches_ref(record: RecordEnvelope, ref: Any) -> bool:
        return (
            record.record_id == ref.record_id
            and ExactScope.from_scope(record.scope) == ref.scope
            and record.source_id == ref.source_id
        )


    def _hydrate_records_batch(
        self,
        records: list[RecordEnvelope],
        *,
        deadline_at: float = 0.0,
    ) -> dict[tuple[str, ExactScope, str], RecordEnvelope]:
        """RET-07: prefer one batched exact-ref lookup when the store supports it."""
        if not records:
            return {}
        batch_fn = getattr(self.store, "get_by_exact_refs", None)
        refs = [
            {
                "record_id": record.record_id,
                "scope": record.scope,
                "source_id": record.source_id,
            }
            for record in records
        ]
        hydrated_map: dict[tuple[str, ExactScope, str], RecordEnvelope] = {}
        try:
            with self._local_read_scope(deadline_at):
                if callable(batch_fn):
                    found = batch_fn(refs) or []
                    for item in found:
                        if item is not None:
                            hydrated_map[self._record_key(item)] = item
                else:
                    for record in records:
                        item = self.store.get_by_exact_ref(
                            record.record_id, scope=record.scope, source_id=record.source_id
                        )
                        if item is not None:
                            hydrated_map[self._record_key(item)] = item
        except RecallReadDeadlineExceeded:
            return {}
        return hydrated_map

    def _record_is_exact_and_active(self, record: RecordEnvelope) -> bool:
        if record.status != "active":
            return False
        hydrated = self.store.get_by_exact_ref(
            record.record_id,
            scope=record.scope,
            source_id=record.source_id,
        )
        return hydrated is not None and self._record_key(hydrated) == self._record_key(record) and hydrated.status == "active"

    def _local_read_scope(self, deadline_at: float):
        return recall_read_scope(self.store, {'_recall_collection_deadline_monotonic': deadline_at})

    def _record_is_unchanged(self, record: RecordEnvelope, *, deadline_at: float = 0.0) -> bool:
        if record.status != "active":
            return False
        try:
            with self._local_read_scope(deadline_at):
                hydrated = self.store.get_by_exact_ref(
                    record.record_id, scope=record.scope, source_id=record.source_id)
        except RecallReadDeadlineExceeded:
            return False
        return (hydrated is not None and hydrated.status == "active"
                and record_digest(hydrated) == record_digest(record))

    def _visible_exact_scopes(self, scopes: list[ScopeRef]) -> list[ScopeRef]:
        visible: list[ScopeRef] = []
        seen: set[tuple[str, str, str, str]] = set()
        for scope in scopes:
            candidates = [scope]
            if scope.user_id:
                candidates.append(
                    ScopeRef(
                        tenant_id=scope.tenant_id,
                        agent_id=scope.agent_id,
                        workspace_id=scope.workspace_id,
                        user_id="",
                    )
                )
            for candidate in candidates:
                key = (candidate.tenant_id, candidate.agent_id, candidate.workspace_id, candidate.user_id)
                if key not in seen:
                    seen.add(key)
                    visible.append(candidate)
        return visible

    def _resolve_visible_record(
        self,
        record_id: str,
        scopes: list[ScopeRef],
        source_ids: tuple[str, ...] | None,
    ) -> RecordEnvelope | None:
        if not record_id or source_ids == ():
            return None
        for exact_scope in self._visible_exact_scopes(scopes):
            for record in self.store.list_by_record_id_exact_scope(
                record_id,
                scope=exact_scope,
                source_ids=source_ids,
            ):
                if self._record_is_exact_and_active(record):
                    return record
        return None

    def _report_records_from_query(
        self,
        query: str,
        scopes: list[ScopeRef],
        *,
        source_ids: tuple[str, ...] | None,
    ) -> list[RecordEnvelope]:
        records: list[RecordEnvelope] = []
        seen: set[tuple[str, ExactScope, str]] = set()
        for record_id in re.findall(r"rule_evolution_[A-Za-z0-9_-]+", str(query or "")):
            record = self._resolve_visible_record(record_id, scopes, source_ids)
            if record is None or not self._callbacks._is_recallable_report_record(record):
                continue
            key = self._record_key(record)
            if key in seen:
                continue
            seen.add(key)
            records.append(record)
        return records

    def _merge_source_reports(self, source_reports: list[dict[str, Any]], *, scored_items: list[dict[str, Any]]) -> dict[str, Any]:
        merged: dict[str, Any] = {
            "retrieval_mode": "recall_index_hybrid",
            "vector_hits": 0,
            "blocked_counts": {},
            "scored_items": scored_items,
        }
        trusted_diagnostics = isinstance(self.candidate_source, SQLiteCandidateSource)
        for report in source_reports:
            if not trusted_diagnostics:
                continue
            retrieval_mode = str(report.get("retrieval_mode") or "")
            if retrieval_mode in {"recall_index_hybrid", "hybrid", "hybrid_vector", "structured"}:
                merged["retrieval_mode"] = retrieval_mode
            merged["vector_hits"] += self._safe_nonnegative_int(report.get("vector_hits"))
            for key, value in dict(report.get("drops") or {}).items():
                safe_key = self._safe_diagnostic_label(key)
                if not safe_key:
                    continue
                merged["blocked_counts"][safe_key] = self._safe_nonnegative_int(
                    merged["blocked_counts"].get(safe_key)
                ) + self._safe_nonnegative_int(value)
        return merged

    def _engine_diagnostics(
        self,
        *,
        source_reports: list[dict[str, Any]],
        drops: Counter[str],
        limit: int,
        elapsed_ms: float,
    ) -> dict[str, Any]:
        fallback_reports = [item for item in source_reports if bool(item.get("fallback"))]
        source_name = self._safe_diagnostic_label(getattr(self.candidate_source, "name", ""))
        if not source_name:
            source_name = type(self.candidate_source).__name__[:64]
        trusted_diagnostics = isinstance(self.candidate_source, SQLiteCandidateSource)
        fallback_reason = ""
        if fallback_reports:
            reported_reason = str(fallback_reports[0].get("fallback_reason") or "")
            fallback_reason = reported_reason if trusted_diagnostics and reported_reason == "legacy_scan" else "candidate_source_fallback"
        # Keep the bounded cause of a trusted vector-source bypass (e.g.
        # circuit_open, index_lag_exceeded, recall_budget_exhausted) so
        # persisted production diagnostics can explain why recall fell back.
        fallback_error_codes: Counter[str] = Counter()
        if isinstance(self.candidate_source, PostgresVectorCandidateSource):
            for item in fallback_reports:
                postgres = item.get("postgres") if isinstance(item.get("postgres"), dict) else {}
                code = self._safe_diagnostic_label(postgres.get("error_code")) or "unknown"
                fallback_error_codes[code] += 1
        return {
            "engine_name": self.name,
            **(summarize_sources(source_reports)
               if isinstance(self.candidate_source, (SQLiteCandidateSource, PostgresVectorCandidateSource)) else {}),
            "source_names": [source_name] if source_reports else [],
            "candidate_count": sum(self._safe_nonnegative_int(item.get("candidate_count")) for item in source_reports),
            "candidate_limit": max(
                [self._safe_nonnegative_int(item.get("candidate_limit")) for item in source_reports] or [limit]
            ),
            "elapsed_ms": round(max(0.0, elapsed_ms), 3),
            "drops": {str(key): int(value) for key, value in list(sorted(drops.items()))[:8]},
            "fallback": bool(fallback_reports),
            "fallback_reason": fallback_reason,
            **({"fallback_error_codes": dict(sorted(fallback_error_codes.items())[:8])}
               if fallback_error_codes else {}),
            "policy_version": self.policy_version,
        }

    @staticmethod
    def _safe_float(value: Any) -> float:
        return finite_float(value)

    @staticmethod
    def _safe_nonnegative_int(value: Any) -> int:
        try:
            return max(0, min(1_000_000, int(value or 0)))
        except (TypeError, ValueError, OverflowError):
            return 0

    @staticmethod
    def _safe_diagnostic_label(value: Any) -> str:
        label = str(value or "")
        if re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", label):
            return label
        return ""


def _sanitize_candidate_identity(raw: object, *, source: CandidateSource) -> dict[str, object]:
    trusted_source = isinstance(source, (SQLiteCandidateSource, PostgresVectorCandidateSource))
    value = raw if trusted_source and isinstance(raw, Mapping) else {}
    result: dict[str, object] = {
        "candidate_source_type": type(source).__name__[:64],
        "name": _public_identity_label(getattr(source, "name", ""), maximum=64) if trusted_source else "",
        "policy_version": _public_identity_label(getattr(source, "policy_version", ""), maximum=64) if trusted_source else "",
        "sqlite_authority": value.get("sqlite_authority") is True,
        "authority_revision": _numeric_identity(value.get("authority_revision")),
    }
    config_fingerprint = _sha256_identity(value.get("config_fingerprint"))
    if config_fingerprint:
        result["config_fingerprint"] = config_fingerprint
    projection = _sha256_identity(value.get("projection_fingerprint"))
    if projection:
        result["projection_fingerprint"] = projection
    for flag in ("enabled", "configured"):
        if flag in value:
            result[flag] = value.get(flag) is True
    embedding = value.get("embedding")
    if isinstance(embedding, Mapping):
        result["embedding"] = {
            "provider_type": _public_identity_label(embedding.get("provider_type"), maximum=64),
            "model": _public_identity_label(embedding.get("model"), maximum=256),
            "fingerprint": _sha256_identity(embedding.get("fingerprint")),
        }
    postgres = value.get("postgres")
    if isinstance(postgres, Mapping):
        state = str(postgres.get("state") or "")
        circuit = str(postgres.get("circuit") or "")
        result["postgres"] = {
            "state": state if state in {"available", "index_verified", "bypassed", "disabled", "not_configured"} else "bypassed",
            "committed_watermark": _public_identity_label(postgres.get("committed_watermark"), maximum=256),
            "index_revision": _numeric_identity(postgres.get("index_revision")),
            "circuit": circuit if circuit in {"closed", "open", "half_open"} else "open",
            "index_verified": postgres.get("index_verified") is True,
            "query_valid": postgres.get("query_valid") is True,
            "bypass_reason": _public_identity_label(postgres.get("bypass_reason"), maximum=80),
        }
    return result


def _public_identity_label(value: object, *, maximum: int) -> str:
    text = str(value or "")[:maximum]
    # Native composite sources use '+' (sqlite+postgres_vector).
    return text if re.fullmatch(r"[A-Za-z0-9_.:/+-]{0," + str(maximum) + r"}", text) else ""


def _sha256_identity(value: object) -> str:
    text = str(value or "").lower()
    return text if re.fullmatch(r"[0-9a-f]{64}", text) else ""


def _numeric_identity(value: object) -> str:
    text = str(value or "")[:64]
    return text if text.isdigit() else ""
