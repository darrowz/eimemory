from __future__ import annotations

import pytest

pytestmark = pytest.mark.usefixtures("local_collection_boundary")

import json
from dataclasses import asdict

from eimemory.cli.main import main as cli_main
from eimemory.scheduler.jobs import (
    _production_recall_smoke_dataset,
    _run_memory_eval_ci,
    _run_production_recall_eval,
    run_nightly_jobs,
)
from eimemory.models.records import RecordEnvelope, ScopeRef


def test_intake_review_promote_policy_and_pack_cli_flow(tmp_path, monkeypatch, capsys) -> None:
    runtime_root = tmp_path / "runtime"
    doc = tmp_path / "source.md"
    pack_dir = tmp_path / "pack"
    doc.write_text(
        "Durable active intake knowledge can be reviewed, promoted, packed, and migrated.",
        encoding="utf-8",
    )
    monkeypatch.setenv("EIMEMORY_ROOT", str(runtime_root))

    assert cli_main(["source", "add", "--source-kind", "manual", "--title", "Durable note", "--uri", str(doc)]) == 0
    capsys.readouterr()
    assert cli_main(["intake", "run", "--persist"]) == 0
    run_report = json.loads(capsys.readouterr().out)
    fingerprint = run_report["candidates"][0]["fingerprint"]

    assert cli_main(["intake", "queue"]) == 0
    queue = json.loads(capsys.readouterr().out)
    candidate_id = queue[0]["record_id"]
    assert fingerprint[:12] in candidate_id

    assert cli_main(["intake", "review", candidate_id, "approve", "--reviewer", "tester"]) == 0
    reviewed = json.loads(capsys.readouterr().out)
    assert reviewed["status"] == "reviewed"

    assert cli_main(["intake", "promote", candidate_id, "--promoter", "tester"]) == 0
    promoted = json.loads(capsys.readouterr().out)
    assert promoted["kind"] == "memory"
    assert promoted["meta"]["promoted_from"] == candidate_id

    assert cli_main(["intake", "policy", "--gap", "active intake gaps"]) == 0
    policy = json.loads(capsys.readouterr().out)
    assert "active intake gaps" in policy["gap_queries"]

    assert cli_main(["intake", "pack", "export", str(pack_dir), "--include-candidates"]) == 0
    exported = json.loads(capsys.readouterr().out)
    assert exported["record_count"] >= 1

    assert cli_main(["intake", "pack", "import", str(pack_dir), "--dry-run"]) == 0
    imported = json.loads(capsys.readouterr().out)
    assert imported["dry_run"] is True
    assert imported["record_count"] == exported["record_count"]


def test_nightly_jobs_include_active_intake_reports(tmp_path, monkeypatch) -> None:
    from eimemory.api.runtime import Runtime

    runtime = Runtime.create(root=tmp_path / "runtime")
    monkeypatch.setattr(
        runtime,
        "build_replay_dataset",
        lambda *, scope, persist=False: {
            "ok": True,
            "cases": [
                {
                    "case_id": "nightly-replay",
                    "query": "nightly intake durable knowledge",
                    "expected_text": ["durable knowledge"],
                    "scope": scope,
                }
            ],
        },
    )
    monkeypatch.setattr(
        runtime,
        "run_memory_eval_ci",
        lambda dataset, *, emit_incidents=False: {
            "ok": True,
            "pass_rate": 0.25,
            "passed_threshold": False,
            "incident_count": 0,
            "fail_count": 1,
            "name": "nightly-memory-ci-smoke",
        },
    )
    doc = tmp_path / "nightly.md"
    doc.write_text(
        "Nightly intake can safely persist durable knowledge candidates for later review.",
        encoding="utf-8",
    )
    runtime.sources.add_source(
        {
            "source_kind": "manual",
            "title": "Nightly source",
            "uri": str(doc),
            "enabled": True,
        }
    )

    report = run_nightly_jobs(runtime, scope={"agent_id": "main"})
    reloaded_source = runtime.sources.list_sources()[0]

    assert report["knowledge_intake"]["candidate_count"] == 1
    assert report["knowledge_intake"]["written_count"] == 1
    assert report["source_quality"]["source_count"] == 1
    assert reloaded_source.last_scanned_at
    assert reloaded_source.metadata["last_scan"]["status"] == "candidate"
    assert report["memory_eval_ci"]["ok"] is True
    assert report["memory_eval_ci"]["passed_threshold"] is False
    assert report["memory_eval_ci"]["pass_rate"] == 0.25
    assert report["memory_eval_ci"]["persisted"] is True
    persisted_eval = runtime.store.get_by_id(
        report["memory_eval_ci"]["persisted_record_id"],
        scope={"agent_id": "main"},
    )
    assert persisted_eval is not None
    assert persisted_eval.meta["report_type"] == "memory_eval_ci"
    assert report["production_recall"]["ok"] is True
    assert report["production_recall"]["configured"] is False
    assert report["production_recall"]["eval_skipped_reason"] == "production_recall_dataset_unconfigured"


def test_memory_eval_ci_uses_generated_replay_cases_and_emits_incidents(monkeypatch) -> None:
    monkeypatch.delenv("EIMEMORY_MEMORY_EVAL_DATASET", raising=False)
    calls = {}

    class Store:
        def __init__(self) -> None:
            self.records = []

        def append(self, record):
            self.records.append(record)
            return record

    class Runtime:
        def __init__(self) -> None:
            self.store = Store()

        def build_replay_dataset(self, *, scope, persist=False):
            calls["build_replay_dataset"] = {"scope": scope, "persist": persist}
            return {
                "ok": True,
                "cases": [
                    {
                        "case_id": "generated-replay",
                        "query": "repair failed task",
                        "expected_text": ["repair hint"],
                    }
                ],
            }

        def run_memory_eval_ci(self, dataset, *, emit_incidents=False):
            calls["run_memory_eval_ci"] = {"dataset": dataset, "emit_incidents": emit_incidents}
            return {
                "ok": True,
                "name": "nightly-memory-ci-smoke",
                "pass_rate": 1.0,
                "passed_threshold": True,
                "fail_count": 0,
                "incident_record_ids": [],
            }

    report = _run_memory_eval_ci(Runtime(), scope={"agent_id": "main"})

    assert calls["build_replay_dataset"] == {"scope": {"agent_id": "main"}, "persist": False}
    assert calls["run_memory_eval_ci"]["emit_incidents"] is True
    assert calls["run_memory_eval_ci"]["dataset"]["cases"][0]["case_id"] == "generated-replay"
    assert report["ok"] is True
    assert report["persisted"] is True


def test_memory_eval_ci_persists_evidence_wait_when_dataset_is_empty(monkeypatch) -> None:
    monkeypatch.delenv("EIMEMORY_MEMORY_EVAL_DATASET", raising=False)

    class Store:
        def __init__(self) -> None:
            self.records = []

        def append(self, record):
            self.records.append(record)
            return record

    class Runtime:
        def __init__(self) -> None:
            self.store = Store()

        def build_replay_dataset(self, *, scope, persist=False):
            return {"ok": True, "cases": []}

        def run_memory_eval_ci(self, dataset, *, emit_incidents=False):
            raise AssertionError("empty fallback datasets should not run memory eval")

    runtime = Runtime()
    report = _run_memory_eval_ci(runtime, scope={"agent_id": "main"})

    assert report["ok"] is True
    assert report["configured"] is False
    assert report["persisted"] is True
    assert report["eval_skipped_reason"] == "memory_eval_dataset_empty"
    assert report["memory_benchmark_status"] == "not_run"
    assert report["memory_benchmark_accepted"] is False
    assert report["passed_threshold"] is False
    assert report["retrieval_case_count"] == 0
    assert runtime.store.records[0].content["report"] == {key: value for key, value in report.items()
                                                        if key not in {"persisted", "persisted_record_id"}}
    assert runtime.store.records[0].meta["pass_rate"] is None


def test_nightly_jobs_falls_back_when_memory_eval_ci_is_unavailable(tmp_path, monkeypatch) -> None:
    from eimemory.api.runtime import Runtime

    runtime = Runtime.create(root=tmp_path / "runtime")
    monkeypatch.setattr(runtime, "run_memory_eval_ci", None)

    report = run_nightly_jobs(runtime, scope={"agent_id": "main"})

    assert report["memory_eval_ci"]["ok"] is False
    assert report["memory_eval_ci"]["pass_rate"] == 0.0
    assert report["memory_eval_ci"]["passed_threshold"] is False
    assert report["memory_eval_ci"]["eval_skipped_reason"] == "run_memory_eval_ci_unavailable"


def test_nightly_jobs_can_run_configured_production_recall_eval(
    tmp_path,
    monkeypatch,
    trusted_dataset_path_ancestors,
) -> None:
    from eimemory.api.runtime import Runtime

    runtime = Runtime.create(root=tmp_path / "runtime")
    scope = {"agent_id": "main", "workspace_id": "project"}
    runtime.memory.ingest(
        text="Deployment acceptance rule: releases must pass acceptance tests, "
        "verify the deployment receipt, and have rollback ready.",
        memory_type="preference",
        title="Nightly production recall target",
        scope=scope,
        force_capture=True,
    )
    runtime.memory.ingest(
        text="Nightly production recall should find the deployment acceptance rule.",
        memory_type="preference",
        title="Nightly production recall meta-description hard-negative",
        scope=scope,
        force_capture=True,
    )
    dataset_path = tmp_path / "production-recall.json"
    dataset_path.write_text(
        json.dumps(
            {
                "name": "nightly-production-recall",
                "evaluation_contract": "known_item_smoke.v1",
                "scope": scope,
                "cases": [
                    {
                        "case_id": "target",
                        "query": "deployment acceptance rule",
                        "expected_titles": ["Nightly production recall target"],
                        "topk": 5,
                        "scope": scope,
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    dataset_path.chmod(0o600)
    monkeypatch.setenv("EIMEMORY_PRODUCTION_RECALL_DATASET", str(dataset_path))

    report = run_nightly_jobs(runtime, scope=scope)

    assert report["production_recall"]["ok"] is True
    assert report["production_recall"]["configured"] is True
    assert report["production_recall"]["seeded"] is False
    assert report["production_recall"]["hit_at_1"] == 1.0
    assert report["production_recall"]["evaluation_contract"] == "known_item_smoke.v1"
    assert report["production_recall"]["quality_gate"]["ok"] is False
    assert report["production_recall"]["quality_gate"]["evidence_status"] == "insufficient"
    assert report["production_recall"]["passed_threshold"] is False
    assert report["recall_quality_gate"]["ok"] is False
    assert report["production_recall"]["latency_ms_p95"] >= 0.0


def test_production_recall_eval_can_use_runtime_generated_dataset(monkeypatch) -> None:
    monkeypatch.delenv("EIMEMORY_PRODUCTION_RECALL_DATASET", raising=False)
    calls = {}

    class Runtime:
        def build_production_recall_dataset(self, *, scope, persist=False):
            calls["build_production_recall_dataset"] = {"scope": scope, "persist": persist}
            return {
                "name": "generated-production-recall",
                "scope": scope,
                "cases": [
                    {
                        "case_id": "generated-recall",
                        "query": "deployment acceptance rule",
                        "expected_titles": ["Deployment acceptance"],
                    }
                ],
            }

        def run_production_recall_eval(self, dataset, *, seed=False, scope=None):
            calls["run_production_recall_eval"] = {"dataset": dataset, "seed": seed, "scope": scope}
            return {"ok": True, "hit_at_1": 1.0, "latency_ms_p95": 0.0}

    report = _run_production_recall_eval(Runtime(), scope={"agent_id": "main"})

    assert calls["build_production_recall_dataset"] == {"scope": {"agent_id": "main"}, "persist": False}
    assert calls["run_production_recall_eval"]["dataset"]["cases"][0]["case_id"] == "generated-recall"
    assert calls["run_production_recall_eval"]["seed"] is False
    assert report["ok"] is True
    assert report["configured"] is True
    assert report["dataset_source"] == "runtime_generated"


def test_production_recall_smoke_skips_newer_outcomes_and_uses_clean_canonical_record(tmp_path) -> None:
    from eimemory.api.runtime import Runtime

    runtime = Runtime.create(root=tmp_path / "runtime")
    scope = ScopeRef(agent_id="hongtu", workspace_id="embodied", user_id="darrow")
    clean = runtime.store.append(
        RecordEnvelope.create(
            kind="memory",
            title="Canonical delivery preference",
            summary="Always verify deployment health before declaring success.",
            content={"text": "Always verify deployment health before declaring success.", "memory_type": "preference"},
            scope=scope,
            source="operator.preference",
            meta={"memory_type": "preference"},
        )
    )
    for index in range(6):
        runtime.store.append(
            RecordEnvelope.create(
                kind="memory",
                title="OpenClaw agent outcome",
                summary=f"agent outcome summary {index}",
                content={"text": f"agent outcome summary {index}", "memory_type": "fact"},
                scope=scope,
                source="openclaw.agent_end",
            )
        )

    dataset = _production_recall_smoke_dataset(runtime, scope=asdict(scope))

    assert [case["expected_record_ids"] for case in dataset["cases"]] == [[clean.record_id]]
    assert all("expected_titles" not in case and "expected_text" not in case for case in dataset["cases"])
    assert dataset["cases"][0]["task_context"] == {
        "exact_scope_only": True,
        "source_ids": [clean.source_id],
        "kinds": ["memory", "multimodal_memory", "knowledge_page", "claim_card"],
    }
    runtime.close()


def test_production_recall_smoke_pages_past_pollution_without_unbounded_read(tmp_path) -> None:
    from eimemory.api.runtime import Runtime

    runtime = Runtime.create(root=tmp_path / "runtime")
    scope = ScopeRef(agent_id="hongtu", workspace_id="embodied", user_id="darrow")
    clean_record = RecordEnvelope.create(
        kind="memory",
        title="Older canonical preference",
        summary="Verify the live release receipt before reporting deployment success.",
        scope=scope,
        source="operator.preference",
        meta={"memory_type": "preference"},
    )
    clean_record.time.created_at = "2000-01-01T00:00:00+00:00"
    clean_record.time.updated_at = "2000-01-01T00:00:00+00:00"
    clean = runtime.store.append(clean_record)
    for index in range(205):
        outcome = RecordEnvelope.create(
            kind="memory",
            title="OpenClaw agent outcome",
            summary=f"agent outcome summary {index}",
            scope=scope,
            source="openclaw.agent_end",
            meta={"memory_type": "conversation"},
        )
        outcome.time.created_at = "2100-01-01T00:00:00+00:00"
        outcome.time.updated_at = "2100-01-01T00:00:00+00:00"
        runtime.store.append(outcome)

    dataset = _production_recall_smoke_dataset(runtime, scope=asdict(scope))

    assert [case["expected_record_ids"] for case in dataset["cases"]] == [[clean.record_id]]
    runtime.close()


def test_production_recall_smoke_fails_closed_when_only_pollution_records_exist(tmp_path) -> None:
    from eimemory.api.runtime import Runtime

    runtime = Runtime.create(root=tmp_path / "runtime")
    scope = ScopeRef(agent_id="hongtu", workspace_id="embodied", user_id="darrow")
    runtime.store.append(
        RecordEnvelope.create(
            kind="memory",
            title="OpenClaw agent outcome",
            summary="agent execution failed",
            content={"text": "agent execution failed", "memory_type": "fact"},
            scope=scope,
            source="openclaw.agent_end",
        )
    )

    dataset = _production_recall_smoke_dataset(runtime, scope=asdict(scope))

    assert dataset["cases"] == []
    runtime.close()


def test_production_recall_smoke_deduplicates_queries_without_identity_prevalidation(tmp_path) -> None:
    from eimemory.api.runtime import Runtime

    runtime = Runtime.create(root=tmp_path / "runtime")
    scope = ScopeRef(agent_id="hongtu", workspace_id="embodied", user_id="darrow")
    for _index in range(2):
        runtime.store.append(
            RecordEnvelope.create(
                kind="memory",
                title="Repeated task episode",
                summary="A repeated title cannot identify one authoritative record.",
                scope=scope,
                source="test.task_episode",
                source_id="alpha",
                meta={"memory_type": "task_episode"},
            )
        )
    unique = runtime.store.append(
        RecordEnvelope.create(
            kind="memory",
            title="Unique production recall target",
            summary="This exact title identifies one authoritative record.",
            scope=scope,
            source="operator.preference",
            source_id="alpha",
            meta={"memory_type": "preference"},
        )
    )

    dataset = _production_recall_smoke_dataset(runtime, scope=asdict(scope))

    expected_ids = [case["expected_record_ids"][0] for case in dataset["cases"]]
    # 1.14.96: a query shared by several records cannot identify one known
    # item, so none of the duplicates is a case (it would score as a false
    # recall whichever duplicate ranks first).
    assert expected_ids == [unique.record_id]
    runtime.close()


def test_production_recall_smoke_collects_quality_gate_sample_floor(tmp_path) -> None:
    from eimemory.api.runtime import Runtime
    from eimemory.evaluation.production_recall import MIN_QUALITY_GATE_SAMPLES

    runtime = Runtime.create(root=tmp_path / "runtime")
    scope = ScopeRef(agent_id="hongtu", workspace_id="embodied", user_id="darrow")
    for index in range(MIN_QUALITY_GATE_SAMPLES + 3):
        runtime.store.append(
            RecordEnvelope.create(
                kind="memory",
                title=f"Canonical preference {index}",
                summary=f"Distinct live recall target {index} must remain eligible.",
                scope=scope,
                source="operator.preference",
                source_id=f"pref-{index}",
                meta={"memory_type": "preference"},
            )
        )

    dataset = _production_recall_smoke_dataset(runtime, scope=asdict(scope))

    assert len(dataset["cases"]) >= MIN_QUALITY_GATE_SAMPLES
    runtime.close()


def test_nightly_jobs_do_not_reset_reviewed_candidates(tmp_path) -> None:
    from eimemory.api.runtime import Runtime

    runtime = Runtime.create(root=tmp_path / "runtime")
    scope = {"agent_id": "main"}
    # Local intake requires URI under the runtime root (allowed_roots).
    doc = tmp_path / "runtime" / "reviewed.md"
    doc.write_text(
        "Reviewed candidates should not be reset by the next nightly run.",
        encoding="utf-8",
    )
    runtime.sources.add_source(
        {
            "source_kind": "manual",
            "title": "Reviewed source",
            "uri": str(doc),
            "enabled": True,
        }
    )

    first = run_nightly_jobs(runtime, scope=scope)
    candidate = runtime.store.list_records(kinds=["knowledge_candidate"], scope=scope, limit=1)[0]
    runtime.review_intake_candidate(
        record_id=candidate.record_id,
        decision="approve",
        reviewer="tester",
        scope=scope,
    )
    # Exercise a genuinely due second scan, not the daily scheduling no-op.
    for source in runtime.sources.list_sources(source_kind="manual"):
        runtime.sources.mark_source_scanned(
            source.source_id, scanned_at="2000-01-01T00:00:00Z", status="ok"
        )
    second = run_nightly_jobs(runtime, scope=scope)
    reloaded = runtime.store.get_by_id(candidate.record_id)

    assert first["knowledge_intake"]["written_count"] == 1
    assert second["knowledge_intake"]["skipped_existing_count"] == 1
    assert reloaded.status == "reviewed"


def test_nightly_jobs_fetch_and_persist_external_candidates(tmp_path) -> None:
    from eimemory.api.runtime import Runtime

    runtime = Runtime.create(root=tmp_path / "runtime")
    scope = {"agent_id": "main"}
    source = runtime.sources.add_source(
        {
            "source_kind": "rss",
            "title": "External feed",
            "uri": "https://example.test/feed.xml",
            "enabled": True,
        }
    )

    def fake_fetch_text(url: str) -> str:
        assert url == "https://example.test/feed.xml"
        return """<?xml version="1.0"?>
        <rss><channel><item>
          <title>External intake item</title>
          <link>https://example.test/items/1</link>
          <description>Fetched external knowledge with enough durable detail for review.</description>
          <pubDate>Thu, 23 Apr 2026 03:30:00 GMT</pubDate>
        </item></channel></rss>"""

    report = run_nightly_jobs(runtime, scope=scope, external_fetch_text=fake_fetch_text)
    collected_records = runtime.store.list_records(kinds=["knowledge_candidate", "news"], scope=scope, limit=10)
    reloaded_source = runtime.sources.list_sources()[0]

    assert report["external_collection"]["ok"] is True
    assert report["external_collection"]["source_count"] == 1
    assert report["external_collection"]["fetched_item_count"] == 1
    assert report["external_collection"]["written_count"] == 1
    assert report["external_collection"]["error_count"] == 0
    assert reloaded_source.source_id == source.source_id
    assert reloaded_source.last_scanned_at
    assert reloaded_source.metadata["last_scan"]["status"] == "ok"
    assert reloaded_source.metadata["last_scan"]["item_count"] == 1
    assert reloaded_source.metadata["last_scan"]["written_count"] == 1
    assert any("External intake item" in record.title for record in collected_records)


def test_external_collection_applies_source_and_global_item_limits(tmp_path) -> None:
    from eimemory.api.runtime import Runtime

    runtime = Runtime.create(root=tmp_path / "runtime")
    scope = {"agent_id": "main"}
    runtime.sources.add_source(
        {
            "source_kind": "rss",
            "title": "Large feed",
            "uri": "https://example.test/feed.xml",
            "enabled": True,
            "metadata": {"max_items": 2},
        }
    )

    def fake_fetch_text(_url: str) -> str:
        return """<?xml version="1.0"?>
        <rss><channel>
          <item><title>Item 1</title><link>https://example.test/1</link><description>Durable fetched content one.</description></item>
          <item><title>Item 2</title><link>https://example.test/2</link><description>Durable fetched content two.</description></item>
          <item><title>Item 3</title><link>https://example.test/3</link><description>Durable fetched content three.</description></item>
        </channel></rss>"""

    report = runtime.collect_external_sources(
        fetch=True,
        persist=True,
        fetch_text=fake_fetch_text,
        limit=1,
        scope=scope,
    )

    assert report["source_count"] == 1
    assert report["item_count"] == 1
    assert report["written_count"] == 1
    assert report["results"][0]["metadata"]["truncated"] is True


def test_nightly_jobs_reports_external_errors_without_failing(tmp_path) -> None:
    from eimemory.api.runtime import Runtime

    runtime = Runtime.create(root=tmp_path / "runtime")
    scope = {"agent_id": "main"}
    runtime.sources.add_source(
        {
            "source_kind": "rss",
            "title": "Broken feed",
            "uri": "https://example.test/broken.xml",
            "enabled": True,
        }
    )

    def fake_fetch_text(url: str) -> str:
        raise OSError("network unavailable")

    report = run_nightly_jobs(runtime, scope=scope, external_fetch_text=fake_fetch_text)
    reloaded_source = runtime.sources.list_sources()[0]

    # Optional external intake: nested ok stays false and the error is
    # recorded, but collection itself is not a failed nightly step. A bare
    # tmp runtime may still fail later core steps for unrelated reasons.
    assert report["external_collection"]["ok"] is False
    assert report["external_collection"]["execution_ok"] is True
    assert report["external_collection"]["source_count"] == 1
    assert report["external_collection"]["written_count"] == 0
    assert report["external_collection"]["error_count"] == 1
    assert report["external_collection"]["errors"][0]["error"] == "fetch failed"
    diagnostics = report["nightly_diagnostics"]
    assert "external_collection" not in diagnostics["failed_steps"]
    assert diagnostics["upstream_fetch_errors"] == ["external_collection"]
    assert diagnostics["external_collection"]["error_codes"] == {"fetch failed": 1}
    for name in (
        "paper_promotion",
        "research_digest",
        "source_quality",
        "collection_policy",
        "source_discovery",
    ):
        assert name not in diagnostics["failed_steps"]
    assert report["paper_promotion"]["ok"] is True
    assert report["research_digest"]["ok"] is True
    assert report["source_discovery"]["ok"] is True
    assert reloaded_source.last_scanned_at
    assert reloaded_source.metadata["last_scan"]["status"] == "error"
    assert reloaded_source.metadata["last_scan"]["error"] == "fetch failed"


def test_nightly_jobs_fetch_persist_and_promote_paper_candidates(tmp_path) -> None:
    from eimemory.api.runtime import Runtime

    runtime = Runtime.create(root=tmp_path / "runtime")
    scope = {"agent_id": "main"}
    runtime.sources.add_source(
        {
            "source_kind": "url",
            "title": "ChatPaper arXiv cs.AI",
            "uri": "https://www.chatpaper.ai/zh/dashboard/arxiv/cs/AI",
            "enabled": True,
            "tags": ["chatpaper", "arxiv", "paper"],
        }
    )

    def fake_fetch_text(url: str) -> str:
        assert url == "https://www.chatpaper.ai/api/papers/arxiv?category=cs.AI&page=1&language=zh"
        return json.dumps(
            {
                "papers": [
                    {
                        "id": "2604.19740v1",
                        "title": "Operational Memory for OpenClaw",
                        "abstract": "This paper shows that memory recall policy improves OpenClaw runtime responses with enough reusable detail.",
                        "publishedDate": "2026-04-21T17:59:02Z",
                        "arxivUrl": "https://arxiv.org/abs/2604.19740v1",
                        "pdfUrl": "https://arxiv.org/pdf/2604.19740v1.pdf",
                        "primaryCategory": "cs.AI",
                        "categories": ["cs.AI"],
                        "paper_translations": [
                            {
                                "language_code": "zh",
                                "title": "OpenClaw 的运行时记忆",
                                "abstract": "本文表明记忆召回策略可以改善 OpenClaw runtime responses，并提供足够可复用的细节。",
                            }
                        ],
                    }
                ],
                "total": 1,
            },
            ensure_ascii=False,
        )

    report = run_nightly_jobs(runtime, scope=scope, external_fetch_text=fake_fetch_text)

    paper_sources = runtime.store.list_records(kinds=["paper_source"], scope=scope, limit=10)
    claim_cards = runtime.store.list_records(kinds=["claim_card"], scope=scope, limit=10)
    knowledge_pages = runtime.store.list_records(kinds=["knowledge_page"], scope=scope, limit=10)
    candidates = runtime.store.list_records(kinds=["knowledge_candidate"], scope=scope, limit=10)

    assert report["external_collection"]["written_count"] == 1
    assert report["paper_promotion"]["promoted_count"] == 1
    assert paper_sources
    assert claim_cards
    assert knowledge_pages
    assert candidates[0].status == "promoted"
    assert candidates[0].meta["promoted_to_paper_source_id"] == paper_sources[0].record_id


def test_nightly_jobs_expand_sources_before_external_collection(
    tmp_path,
    monkeypatch,
) -> None:
    from eimemory.api.runtime import Runtime
    from eimemory.models.records import RecordEnvelope, ScopeRef

    monkeypatch.delenv("EIMEMORY_SOURCE_EXPANSION_LLM_COMMAND", raising=False)
    monkeypatch.delenv("EIMEMORY_LLM_COMMAND", raising=False)
    monkeypatch.delenv("EIMEMORY_SOURCE_EXPANSION_LLM_API_KEY", raising=False)
    monkeypatch.delenv("EIMEMORY_LLM_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    runtime = Runtime.create(root=tmp_path / "runtime")
    scope = {"agent_id": "hongtu", "workspace_id": "embodied", "user_id": "darrow"}
    runtime.sources.add_source(
        {
            "source_kind": "url",
            "title": "ChatPaper arXiv cs.AI",
            "uri": "https://www.chatpaper.ai/zh/dashboard/arxiv/cs/AI",
            "enabled": True,
            "tags": ["chatpaper", "arxiv", "paper"],
            "metadata": {"categories": ["cs.AI"], "max_items": 10},
        }
    )
    runtime.store.append(
        RecordEnvelope.create(
            kind="unknown",
            title="Need embodied robotics papers",
            summary="Recall missed embodied robotics papers.",
            detail="Recall missed embodied robotics papers.",
            scope=ScopeRef.from_dict(scope),
        )
    )
    fetched_urls: list[str] = []

    def fake_fetch_text(url: str) -> str:
        fetched_urls.append(url)
        return json.dumps({"papers": [], "total": 0})

    report = run_nightly_jobs(runtime, scope=scope, external_fetch_text=fake_fetch_text)
    source = runtime.sources.list_sources()[0]
    runtime.close()

    assert report["source_expansion"]["applied_count"] >= 1
    assert "cs.RO" in source.metadata["categories"]
    assert any("category=cs.RO" in url for url in fetched_urls)


def test_nightly_jobs_close_daily_brief_rule_evolution_and_source_discovery(tmp_path) -> None:
    from eimemory.api.runtime import Runtime
    from eimemory.models.records import RecordEnvelope, ScopeRef

    runtime = Runtime.create(root=tmp_path / "runtime")
    scope = {"agent_id": "hongtu", "workspace_id": "embodied", "user_id": "darrow"}
    memory = runtime.memory.ingest(
        text="Decision: nightly should prepare a daily brief outbox without calling Feishu.",
        memory_type="decision",
        title="Daily brief decision",
        source="openclaw.agent_end",
        force_capture=True,
        scope=scope,
    )
    runtime.evolution.feedback(
        target_ref={"kind": "memory", "record_id": memory.record_id},
        decision="accept",
        reason="Prefer concise operator-facing daily memory summaries",
        reviewed_by="tester",
        scope=scope,
    )
    runtime.store.append(
        RecordEnvelope.create(
            kind="unknown",
            title="Need news and product launches for AI memory tools",
            summary="Track news and product launches for AI memory tools.",
            scope=ScopeRef.from_dict(scope),
        )
    )

    report = run_nightly_jobs(runtime, scope=scope)
    rules = runtime.store.list_records(kinds=["rule"], scope=scope, status="accepted", limit=10)
    briefs = [
        record
        for record in runtime.store.list_records(kinds=["reflection"], scope=scope, limit=20)
        if record.source == "eimemory.daily_brief"
    ]
    source_candidates = [
        record
        for record in runtime.store.list_records(kinds=["source_candidate"], scope=scope, limit=20)
        if record.source == "eimemory.source_discovery"
    ]
    from eimemory.governance.snapshot import build_governance_snapshot

    snapshot = build_governance_snapshot(runtime, scope)
    runtime.close()

    assert report["daily_brief"]["ok"] is True
    assert report["daily_brief"]["persisted"] is True
    assert report["daily_brief"]["delivery_pending"] is False
    assert report["daily_brief"]["message_count"] >= 1
    assert briefs
    assert briefs[0].content["delivery"]["network_called"] is False
    assert report["rule_evolution"]["ok"] is True
    assert report["rule_evolution"]["created_rule_count"] == 1
    assert rules[0].meta["evolution_source"] == "rule_evolution_loop"
    assert report["source_discovery"]["ok"] is True
    assert report["source_discovery"]["proposal_count"] >= 1
    assert source_candidates
    assert source_candidates[0].meta["decision"] in {"approve", "needs_review"}
    assert snapshot["daily_brief"]["latest"]["delivery_status"] == "prepared"
    assert snapshot["rule_evolution"]["latest"]["created_rule_count"] == 1
    assert snapshot["source_discovery"]["count"] >= 1


def test_nightly_jobs_summarize_outcome_traces(tmp_path) -> None:
    from eimemory.api.runtime import Runtime
    from eimemory.models.records import RecordEnvelope, ScopeRef

    runtime = Runtime.create(root=tmp_path / "runtime")
    scope = {"agent_id": "hongtu", "workspace_id": "embodied"}
    scope_ref = ScopeRef.from_dict(scope)
    for title, primary_label, signals, risk_level, content in [
        (
            "Bad missing visual evidence",
            "missing_tool_call",
            ["missing_visual_evidence", "operator_gap"],
            "L1",
            {"operator_gap": {"missing_confirmation": True}},
        ),
        (
            "Bad stale world state",
            "stale_context",
            ["world_state_mismatch", "operator_gap"],
            "L2",
            {"world_state": {"expected": "screen_a", "observed": "screen_b"}},
        ),
        (
            "Successful outcome",
            "success",
            [],
            "L0",
            {"visual_evidence": {"status": "present"}},
        ),
    ]:
        runtime.store.append(
            RecordEnvelope.create(
                kind="reflection",
                title=title,
                summary=title,
                scope=scope_ref,
                content=content,
                meta={
                    "report_type": "outcome_trace",
                    "schema_version": "outcome_trace.v1",
                    "primary_label": primary_label,
                    "diagnosis_signals": signals,
                    "risk_level": risk_level,
                },
            )
        )
    runtime.store.append(
        RecordEnvelope.create(
            kind="reflection",
            title="Partial outcome trace",
            summary="Missing optional diagnosis fields should not break nightly.",
            scope=scope_ref,
            content={},
            meta={"report_type": "outcome_trace", "schema_version": "outcome_trace.v1"},
        )
    )

    report = run_nightly_jobs(runtime, scope=scope)

    assert report["outcome_evolution"] == {
        "ok": True,
        "outcome_trace_count": 4,
        "bad_outcome_count": 2,
        "bad_outcome_rate": 0.5,
        "top_primary_labels": [
            {"label": "missing_tool_call", "count": 1},
            {"label": "stale_context", "count": 1},
            {"label": "success", "count": 1},
        ],
        "top_signals": [
            {"signal": "operator_gap", "count": 2},
            {"signal": "missing_visual_evidence", "count": 1},
            {"signal": "world_state_mismatch", "count": 1},
        ],
        "operator_gap_count": 2,
        "visual_gap_count": 1,
        "world_state_mismatch_count": 1,
        "generated_rule_count": 0,
        "shadow_rule_count": 0,
        "promoted_rule_count": 0,
        "rolled_back_count": 0,
    }


def test_nightly_jobs_outcome_evolution_summary_is_zero_without_traces(tmp_path) -> None:
    from eimemory.api.runtime import Runtime

    runtime = Runtime.create(root=tmp_path / "runtime")

    report = run_nightly_jobs(runtime, scope={"agent_id": "hongtu"})

    steps = {item["step"]: item for item in report["step_reports"]}
    for name in ("source_quality", "collection_policy", "outcome_evolution"):
        assert steps[name]["ok"] is True
        assert steps[name]["error"] == ""
    assert report["outcome_evolution"] == {
        "ok": True,
        "outcome_trace_count": 0,
        "bad_outcome_count": 0,
        "bad_outcome_rate": 0.0,
        "top_primary_labels": [],
        "top_signals": [],
        "operator_gap_count": 0,
        "visual_gap_count": 0,
        "world_state_mismatch_count": 0,
        "generated_rule_count": 0,
        "shadow_rule_count": 0,
        "promoted_rule_count": 0,
        "rolled_back_count": 0,
    }


def test_memory_ci_routes_declared_execution_types(monkeypatch):
    from types import SimpleNamespace
    import eimemory.governance.capability.capability_replay_executor as replay
    from eimemory.scheduler.jobs import _run_memory_eval_ci
    calls = []
    cases = [
        {"case_id": "retrieval", "query": "rotation schedule", "execution_type": "retrieval"},
        {"case_id": "hongtu_code_implementation_v2", "query": '{"operation":"propose_patch_v2"}',
         "execution_type": "recorded_execution"},
        {"case_id": "unknown", "query": "rotation schedule", "execution_type": "unknown"},
    ]
    monkeypatch.delenv("EIMEMORY_MEMORY_EVAL_DATASET", raising=False)
    monkeypatch.setattr(replay, "execute_capability_replay_case",
                        lambda runtime, case, **kwargs: {"verdict": "not_run", "reason": "contract_backed_outcome_evidence_missing"})
    runtime = SimpleNamespace(store=SimpleNamespace(append=lambda record: record),
        build_replay_dataset=lambda **kwargs: {"cases": cases},
        run_memory_eval_ci=lambda dataset, **kwargs: calls.append(dataset) or {"ok": True})
    result = _run_memory_eval_ci(runtime, scope={"agent_id": "main"})
    assert [case["case_id"] for case in calls[0]["cases"]] == ["retrieval"]
    assert result["execution_results"][0]["memory_benchmark_status"] == "not_applicable"
    assert result["execution_results"][0]["evaluation"]["verdict"] == "not_run"
    assert result["execution_results"][1]["reason"] == "unknown_execution_type"
    assert result["ok"] is False


def test_operation_replay_rejects_catalog_digest_mismatch(tmp_path):
    from eimemory.evaluation.capability_catalog import CapabilityEvaluationCatalog
    from eimemory.evaluation.capability_catalog import ApplicationCatalogBootstrap
    from eimemory.evaluation.hongtu_code_implementation import install_code_implementation_catalog
    from eimemory.api.runtime import Runtime
    from eimemory.governance.capability.capability_replay_executor import execute_capability_replay_case
    runtime = Runtime.create(root=tmp_path)
    try:
        case = {"case_id": "hongtu_code_implementation_v2", "target_capability": "code.implementation",
                "evaluation_case_digest": "0" * 64, "scope": {"agent_id": "main"}}
        catalog = CapabilityEvaluationCatalog()
        install_code_implementation_catalog(ApplicationCatalogBootstrap(catalog))
        result = execute_capability_replay_case(runtime, case, catalog=catalog)
        assert result["verdict"] == "fail"
        assert "evaluation_case_digest" in result["reason"]
        assert execute_capability_replay_case(runtime, case)["verdict"] == "not_run"
    finally:
        runtime.close()


def test_operation_only_ci_reports_pass_and_missing_evidence(monkeypatch):
    import pytest
    from types import SimpleNamespace
    import eimemory.governance.capability.capability_replay_executor as replay
    from eimemory.scheduler.jobs import _run_memory_eval_ci
    monkeypatch.delenv("EIMEMORY_MEMORY_EVAL_DATASET", raising=False)
    scope = {"agent_id": "main", "workspace_id": "local-test"}
    case = {"case_id": "arbitrary-operation", "query": "original failure input",
            "execution_type": "recorded_execution"}
    runtime = SimpleNamespace(store=SimpleNamespace(append=lambda record: record),
        build_replay_dataset=lambda **kwargs: {"cases": [case]},
        run_memory_eval_ci=lambda *args, **kwargs: pytest.fail("operation must not enter retrieval"))
    for verdict in ("pass", "not_run"):
        def recorded_evaluation(runtime, routed_case, **kwargs):
            assert routed_case["scope"] == scope
            assert routed_case["query"] == "original failure input"
            return {"verdict": verdict, "reason": "" if verdict == "pass" else "evidence_missing"}
        monkeypatch.setattr(replay, "execute_capability_replay_case", recorded_evaluation)
        report = _run_memory_eval_ci(runtime, scope=scope)
        assert report["execution_results"][0]["evaluation"]["verdict"] == verdict
        assert report["eval_skipped_reason"] == "memory_eval_dataset_empty"
        assert report["ok"] is (verdict == "pass")
        assert report["memory_benchmark_status"] == "not_run"
        assert report["memory_benchmark_accepted"] is False
        assert report["passed_threshold"] is False
        assert report["persisted"] is True
        assert report["execution_counts"][verdict] == 1


def test_operation_ci_never_rebinds_cross_scope_case(monkeypatch):
    from types import SimpleNamespace
    from eimemory.scheduler.jobs import _run_memory_eval_ci
    monkeypatch.delenv("EIMEMORY_MEMORY_EVAL_DATASET", raising=False)
    runtime = SimpleNamespace(store=SimpleNamespace(append=lambda record: record),
        build_replay_dataset=lambda **kwargs: {"cases": [{"case_id": "operation", "query": "original",
            "scope": {"user_id": "another-user"}, "execution_type": "recorded_execution"}]},
        run_memory_eval_ci=lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("wrong executor")))
    report = _run_memory_eval_ci(runtime, scope={"user_id": "local-user"})
    assert report["ok"] is False
    assert report["execution_results"][0]["reason"] == "case_scope_mismatch"


def test_capability_ci_missing_catalog_is_not_run_and_persisted(monkeypatch):
    from types import SimpleNamespace
    from eimemory.scheduler.jobs import _run_memory_eval_ci
    monkeypatch.delenv("EIMEMORY_MEMORY_EVAL_DATASET", raising=False)
    records = []
    runtime = SimpleNamespace(store=SimpleNamespace(append=records.append),
        capability_catalog=SimpleNamespace(execute=lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("scheduler lacks local execution authority"))),
        build_replay_dataset=lambda **kwargs: {"cases": [{"case_id": "arbitrary",
            "executor_id": "declared-executor", "evaluation_input": {"operation": "fixture"},
            "execution_type": "capability_evaluation"}]},
        run_memory_eval_ci=lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("retrieval")))
    result = _run_memory_eval_ci(runtime, scope={"agent_id": "main"})
    assert result["ok"] is False and result["persisted"] is True
    assert result["execution_counts"] == {"pass": 0, "fail": 0, "not_run": 1, "rejected": 0}
    assert records[0].content["report"]["execution_results"] == result["execution_results"]
    assert records[0].content["report"]["execution_counts"] == result["execution_counts"]


@pytest.mark.parametrize("mutation", [None, "digest", "input", "executor", "scope"])
def test_capability_ci_dispatches_registered_fixture(monkeypatch, mutation):
    from types import SimpleNamespace
    from eimemory.evaluation.capability_catalog import CapabilityEvaluationCatalog, CatalogCase
    calls, records = [], []
    catalog = CapabilityEvaluationCatalog()
    registration = catalog.register_executor(executor_id="local.fixture", revision="v1",
        handler=lambda data, fixture, runtime: calls.append(data) or {"ok": True})
    canonical = catalog.register_case(CatalogCase(case_id="operation", capability_id="fixture.operation",
        executor_id=registration.executor_id, executor_revision=registration.revision,
        executor_contract_digest=registration.contract_digest, input_data={"value": 1}, fixture={},
        expected_invariants=[{"field": "ok", "op": "eq", "value": True}]))
    case = {"case_id": canonical.case_id, "target_capability": canonical.capability_id,
        "executor_id": canonical.executor_id, "evaluation_input": dict(canonical.input_data),
        "evaluation_case_digest": canonical.case_digest, "execution_type": "capability_evaluation"}
    if mutation == "digest": case["evaluation_case_digest"] = "0" * 64
    if mutation == "input": case["evaluation_input"] = {"value": 2}
    if mutation == "executor": case["executor_id"] = "unknown"
    if mutation == "scope": case["scope"] = {"user_id": "other"}
    monkeypatch.delenv("EIMEMORY_MEMORY_EVAL_DATASET", raising=False)
    runtime = SimpleNamespace(store=SimpleNamespace(append=records.append), capability_catalog=catalog,
        build_replay_dataset=lambda **kwargs: {"cases": [case]},
        run_memory_eval_ci=lambda *args, **kwargs: pytest.fail("retrieval route"))
    report = _run_memory_eval_ci(runtime, scope={"agent_id": "main"})
    assert report["ok"] is (mutation is None)
    assert len(calls) == (1 if mutation is None else 0)
    assert report["persisted"] is True


@pytest.mark.parametrize("with_rule", [False, True])
def test_deployment_rule_old_and_corrected_corpus_pair(tmp_path, with_rule):
    from eimemory.api.runtime import Runtime
    from eimemory.evaluation.production_recall import run_production_recall_eval

    runtime = Runtime.create(root=tmp_path)
    scope = {"agent_id": "main", "workspace_id": "project"}
    original = "Nightly production recall should find the deployment acceptance rule."
    try:
        runtime.memory.ingest(
            text=("Deployment acceptance rule: releases must pass acceptance tests, "
                  "verify the deployment receipt, and have rollback ready." if with_rule else original),
            title="Nightly production recall target", memory_type="preference",
            scope=scope, force_capture=True,
        )
        if with_rule:
            runtime.memory.ingest(
                text=original, title="Meta-description hard-negative",
                memory_type="preference", scope=scope, force_capture=True,
            )
        report = run_production_recall_eval(runtime, {
            "evaluation_contract": "known_item_smoke.v1", "scope": scope,
            "cases": [{"query": "deployment acceptance rule", "scope": scope,
                       "expected_titles": ["Nightly production recall target"], "topk": 5}],
        })
        assert report["hit_at_1"] == (1.0 if with_rule else 0.0)
        assert "Meta-description hard-negative" not in report["samples"][0]["returned_titles"]
        assert report["quality_gate"]["evidence_status"] == "insufficient"
        assert report["quality_gate"]["ok"] is False
        assert report["cross_channel_leakage_count"] == 0
    finally:
        runtime.close()
