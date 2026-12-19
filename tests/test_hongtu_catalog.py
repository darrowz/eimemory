from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from eimemory.evaluation.capability_catalog import (
    ApplicationCatalogBootstrap,
    CapabilityEvaluationCatalog,
)
from eimemory.evaluation.hongtu_catalog import (
    CASE_ID,
    HERMES_BINDING_ID,
    OPENCLAW_BINDING_ID,
    OPENCLAW_CASE_ID,
    RUNTIME_SCOPE,
    evaluate_memory_recall,
    install,
)
from eimemory.governance.capability_probe_executor import execute_probe
from eimemory.models.records import ScopeRef


@dataclass
class _Record:
    scope: Any


@dataclass
class _Bundle:
    items: list[_Record]
    rules: list[_Record]
    reflections: list[_Record]
    confidence: float


class _Memory:
    def __init__(self, *, scope: object | None = None) -> None:
        self.scope = scope or ScopeRef.from_dict(RUNTIME_SCOPE)
        self.calls: list[dict[str, Any]] = []

    def recall(self, **kwargs: Any) -> _Bundle:
        self.calls.append(kwargs)
        return _Bundle(items=[_Record(self.scope)], rules=[], reflections=[], confidence=0.81)


class _Runtime:
    def __init__(self, *, scope: object | None = None) -> None:
        self.memory = _Memory(scope=scope)


def _catalog() -> CapabilityEvaluationCatalog:
    catalog = CapabilityEvaluationCatalog()
    install(ApplicationCatalogBootstrap(catalog))
    return catalog.seal()


def test_hongtu_recall_executor_uses_runtime_and_redacts_payloads() -> None:
    runtime = _Runtime()

    result = evaluate_memory_recall(
        {"query": "eimemory", "limit": 8},
        {"scope": dict(RUNTIME_SCOPE), "catalog_case_id": CASE_ID},
        runtime,
    )

    assert result == {
        "execution_ok": True,
        "result_count": 1,
        "max_lane_count": 1,
        "scope_isolated": True,
        "confidence_bounded": True,
        "payload_redacted": True,
    }
    assert runtime.memory.calls[0]["scope"] == RUNTIME_SCOPE
    assert runtime.memory.calls[0]["task_context"]["task_type"] == "catalog.memory_recall_probe"
    assert "items" not in result


def test_hongtu_recall_executor_rejects_cross_scope_results() -> None:
    runtime = _Runtime(scope=ScopeRef.from_dict({**RUNTIME_SCOPE, "user_id": "other"}))

    result = evaluate_memory_recall(
        {"query": "eimemory", "limit": 8},
        {"scope": dict(RUNTIME_SCOPE), "catalog_case_id": CASE_ID},
        runtime,
    )

    assert result["scope_isolated"] is False


def test_hongtu_catalog_case_is_sealed_and_passes() -> None:
    catalog = _catalog()
    case = catalog.get_case(CASE_ID)

    assert catalog.sealed is True
    assert case is not None
    result = catalog.execute(case.to_artifact(), runtime=_Runtime(), evidence_ref="test://catalog")
    assert result["passed"] is True
    assert result["verdict"] == "pass"
    assert result["output"]["payload_redacted"] is True


def test_governed_probe_preserves_pass_verdict_for_persistence() -> None:
    catalog = _catalog()
    case = catalog.get_case(CASE_ID)
    assert case is not None

    result = execute_probe(
        case.to_artifact(),
        runtime=_Runtime(),
        evidence_ref="test://governed-probe",
        catalog=catalog,
    )

    assert result["passed"] is True
    assert result["verdict"] == "pass"


def test_catalog_evaluation_spec_is_stable_across_repeated_runs() -> None:
    catalog = _catalog()
    case = catalog.get_case(CASE_ID)
    assert case is not None

    first = case.to_evaluation_spec(
        capability_revision_id="memory.recall:v1",
        capability_scope="global",
    )
    second = case.to_evaluation_spec(
        capability_revision_id="memory.recall:v1",
        capability_scope="global",
    )

    assert first.eval_spec_id == second.eval_spec_id
    assert first.spec_digest == second.spec_digest
    assert first.created_at == second.created_at


def test_catalog_has_provider_specific_cases_and_binding_selectors() -> None:
    catalog = _catalog()
    hermes = catalog.get_case(CASE_ID)
    openclaw = catalog.get_case(OPENCLAW_CASE_ID)

    assert hermes is not None
    assert openclaw is not None
    assert len(catalog.list_cases(capability_id="memory.recall")) == 2
    assert hermes.binding_selector == {"binding_ids": (HERMES_BINDING_ID,)}
    assert openclaw.binding_selector == {"binding_ids": (OPENCLAW_BINDING_ID,)}


def test_hongtu_recall_executor_retries_once_on_transient_unavailable(monkeypatch) -> None:
    @dataclass
    class _ExplainedBundle:
        items: list[_Record]
        rules: list[_Record]
        reflections: list[_Record]
        confidence: float
        explanation: dict[str, Any]

    class _FlakyMemory:
        def __init__(self) -> None:
            self.scope = ScopeRef.from_dict(RUNTIME_SCOPE)
            self.calls: list[dict[str, Any]] = []

        def recall(self, **kwargs: Any) -> _ExplainedBundle:
            self.calls.append(kwargs)
            if len(self.calls) == 1:
                return _ExplainedBundle([], [], [], 0.0, {"retrieval_status": "unavailable"})
            return _ExplainedBundle([_Record(self.scope)], [], [], 0.81, {"retrieval_status": "evidence_found"})

    class _FlakyRuntime:
        def __init__(self) -> None:
            self.memory = _FlakyMemory()

    monkeypatch.setattr("eimemory.evaluation.hongtu_catalog.time.sleep", lambda _s: None)
    runtime = _FlakyRuntime()
    result = evaluate_memory_recall(
        {"query": "eimemory", "limit": 8},
        {"scope": dict(RUNTIME_SCOPE), "catalog_case_id": CASE_ID},
        runtime,
    )
    assert len(runtime.memory.calls) == 2
    assert result["result_count"] == 1
    assert result["execution_ok"] is True


def test_hongtu_recall_executor_does_not_retry_genuine_no_evidence(monkeypatch) -> None:
    @dataclass
    class _ExplainedBundle:
        items: list[_Record]
        rules: list[_Record]
        reflections: list[_Record]
        confidence: float
        explanation: dict[str, Any]

    class _EmptyMemory:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        def recall(self, **kwargs: Any) -> _ExplainedBundle:
            self.calls.append(kwargs)
            return _ExplainedBundle([], [], [], 0.0, {"retrieval_status": "no_evidence"})

    class _EmptyRuntime:
        def __init__(self) -> None:
            self.memory = _EmptyMemory()

    monkeypatch.setattr("eimemory.evaluation.hongtu_catalog.time.sleep", lambda _s: None)
    runtime = _EmptyRuntime()
    result = evaluate_memory_recall(
        {"query": "eimemory", "limit": 8},
        {"scope": dict(RUNTIME_SCOPE), "catalog_case_id": CASE_ID},
        runtime,
    )
    assert len(runtime.memory.calls) == 1
    assert result["result_count"] == 0


def test_hongtu_recall_executor_fails_honestly_when_persistently_unavailable(monkeypatch) -> None:
    @dataclass
    class _ExplainedBundle:
        items: list[_Record]
        rules: list[_Record]
        reflections: list[_Record]
        confidence: float
        explanation: dict[str, Any]

    class _DownMemory:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        def recall(self, **kwargs: Any) -> _ExplainedBundle:
            self.calls.append(kwargs)
            return _ExplainedBundle([], [], [], 0.0, {"retrieval_status": "unavailable"})

    class _DownRuntime:
        def __init__(self) -> None:
            self.memory = _DownMemory()

    monkeypatch.setattr("eimemory.evaluation.hongtu_catalog.time.sleep", lambda _s: None)
    runtime = _DownRuntime()
    result = evaluate_memory_recall(
        {"query": "eimemory", "limit": 8},
        {"scope": dict(RUNTIME_SCOPE), "catalog_case_id": CASE_ID},
        runtime,
    )
    assert len(runtime.memory.calls) == 2
    assert result["result_count"] == 0
