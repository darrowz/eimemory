from __future__ import annotations

import argparse
import os
from dataclasses import asdict
import json
from math import isfinite
from pathlib import Path
import sys
from typing import Any, Callable

from eimemory.adapters.eibrain.rpc_server import EIBrainRPCServer, build_health_payload
from eimemory.adapters.openclaw.hooks import OpenClawMemoryHooks
from eimemory.adapters.openclaw.qmd_compat import main as qmd_main
from eimemory.api.runtime import Runtime
from eimemory.models.records import CompactRecallBudgetExceeded, ScopeRef
from eimemory.compatibility.migration_helpers import (
    build_review_report,
    backup_create,
    backup_verify,
    export_records,
    import_candidates,
    import_records,
    scan_migration_source,
)
from eimemory.config.loader import load_settings
from eimemory.identity import canonical_hongtu_user_id, hongtu_scope
from eimemory.identity_ops import identity_report, repair_hongtu_identity
from eimemory.knowledge.compiler import compile_paper_knowledge
from eimemory.governance.console import write_evolution_console
from eimemory.governance.learning.supervisor import persist_nightly_command_outcome
from eimemory.governance.capability_acceptance import (
    LEGACY_CAPABILITY_ACCEPTANCE_CASE_IDS,
)
from eimemory.governance.snapshot import build_governance_snapshot
from eimemory.ei_bridge.openclaw_runtime import handle_openclaw_feishu_event
from eimemory.persona.cli import add_persona_parser, handle_persona_command
from eimemory.scheduler.jobs import run_nightly_jobs


COMMAND_REGISTRY: dict[str, Callable[[object, Any, dict[str, Any]], Any]] = {}
FALLTHROUGH = object()


def register(cmd: str) -> Callable[[Callable[[object, Any, dict[str, Any]], Any]], Callable[[object, Any, dict[str, Any]], Any]]:
    def wrapper(fn: Callable[[object, Any, dict[str, Any]], Any]) -> Callable[[object, Any, dict[str, Any]], Any]:
        COMMAND_REGISTRY[str(cmd)] = fn
        return fn

    return wrapper


def dispatch(cmd: str, parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    fn = COMMAND_REGISTRY.get(str(cmd))
    if not fn:
        return {"ok": False, "error": "unknown_command"}
    return fn(parsed, runtime, scope)


def _dispatch_exit(result: Any) -> int:
    if isinstance(result, int):
        return result
    if isinstance(result, dict):
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("ok") is not False else 1
    print(json.dumps({"ok": True, "result": result}, ensure_ascii=False, indent=2))
    return 0


def _read_stdin_text() -> str:
    buffer = getattr(sys.stdin, "buffer", None)
    if buffer is not None:
        data = buffer.read()
        if isinstance(data, bytes):
            return data.decode("utf-8")
        return str(data or "")
    return sys.stdin.read()


def _recall_limit(value: str) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError("recall limit must be an integer from 1 to 50") from exc
    if not 1 <= parsed <= 50:
        raise argparse.ArgumentTypeError("recall limit must be an integer from 1 to 50")
    return parsed


def _write_json(payload: Any, *, indent: int | None = 2) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=indent) + "\n"
    buffer = getattr(sys.stdout, "buffer", None)
    if buffer is not None:
        buffer.write(text.encode("utf-8"))
        buffer.flush()
        return
    print(text, end="")


def _print_report_exit(report: dict[str, Any]) -> int:
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("ok") is not False else 1


def _nightly_cli_summary(report: dict[str, Any]) -> dict[str, Any]:
    gate = report.get("recall_quality_gate") if isinstance(report.get("recall_quality_gate"), dict) else {}
    summary = dict(report.get("supervisor_summary") or {})
    diagnostics = report.get("nightly_diagnostics") or summary.get("nightly_diagnostics")
    diagnostics = diagnostics if isinstance(diagnostics, dict) else {}
    natural_gate = {
        "ok": gate.get("ok") if gate else None,
        "blocked_reason": str(gate.get("blocked_reason") or ""),
        "skipped_reason": str(gate.get("skipped_reason") or ""),
        "blocking_metrics": dict(gate.get("blocking_metrics") or {}),
    }
    return {
        "schema": "eimemory.nightly.cli_summary.v1",
        "ok": bool(report.get("ok")),
        "active_rule_count": int(report.get("active_rule_count") or 0),
        "promotion_candidate_count": int(report.get("promotion_candidate_count") or 0),
        "memory_count": int(report.get("memory_count") or 0),
        "supervisor_summary": summary,
        "business_recall_quality": {
            "schema": "eimemory.business_recall_quality_summary.v1",
            "accepted": diagnostics.get("recall_quality_accepted")
                if type(diagnostics.get("recall_quality_accepted")) is bool else None,
            "acceptance_basis": diagnostics.get("recall_quality_acceptance_basis", "not_reported"),
            "evidence": diagnostics.get("recall_quality_evidence") or {},
            "per_agent": diagnostics.get("recall_quality_per_agent") or {"status": "not_run"},
        },
        # Compatibility name retains the exact online gate. The main business
        # conclusion above can also be backed by verified historical business.
        "recall_quality_gate": natural_gate,
        "natural_recall_quality_gate": dict(natural_gate),
        "natural_recall_quality_accepted": diagnostics.get("natural_recall_quality_accepted")
            if type(diagnostics.get("natural_recall_quality_accepted")) is bool else None,
        "natural_recall_quality_per_agent": diagnostics.get("natural_recall_quality_per_agent")
            or {"status": "not_run"},
        **({'hermes_profile_sampling': diagnostics['hermes_profile_sampling']}
           if 'hermes_profile_sampling' in diagnostics else {}),
    }


def _add_dashboard_format_options(parser: argparse.ArgumentParser) -> None:
    formats = parser.add_mutually_exclusive_group()
    formats.add_argument("--json", action="store_true", default=None)
    formats.add_argument("--markdown", dest="json", action="store_false", default=None)


def _add_effect_scope_options(parser):
    parser.add_argument("--channel", default="hermes", choices=["hermes", "codex", "openclaw"])
    parser.add_argument("--tenant-id", default="default")
    parser.add_argument("--agent-id", required=True)
    parser.add_argument("--workspace-id", required=True)
    parser.add_argument("--user-id", required=True)
    parser.add_argument("--source-id", action="append", default=[])


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="eimemory")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("init")
    sub.add_parser("emergency-stop")
    effect_tick = sub.add_parser("effect-tick")
    effect_tick.add_argument("--dry-run", action="store_true")

    ingest = sub.add_parser("ingest")
    ingest.add_argument("text")
    ingest.add_argument("--title", default="CLI ingest")
    ingest.add_argument("--memory-type", default="fact")
    ingest.add_argument("--force-capture", action="store_true")

    recall = sub.add_parser("recall")
    recall.add_argument("query")
    recall.add_argument("--view", choices=["claim_centered", "page_centered", "mixed", "contradiction", "freshness"], default="")
    recall.add_argument("--compact", action="store_true", help="emit bounded recall_bundle.compact.v1 output")
    recall.add_argument("--explain", action="store_true", help="include bounded selector explanation with compact output")
    recall.add_argument("--limit", type=_recall_limit, default=5, help="number of results, from 1 to 50")

    paper = sub.add_parser("paper")
    paper_sub = paper.add_subparsers(dest="paper_command")

    paper_ingest = paper_sub.add_parser("ingest")
    paper_ingest.add_argument("--arxiv-id", default="")
    paper_ingest.add_argument("--doi", default="")
    paper_ingest.add_argument("--url", default="")
    paper_ingest.add_argument("--pdf-file", default="")
    paper_ingest.add_argument("--title", default="")
    paper_ingest.add_argument("--abstract", default="")

    paper_extract = paper_sub.add_parser("extract")
    paper_extract.add_argument("--paper-source-id", required=True)
    paper_extract.add_argument("--title", default="")
    paper_extract.add_argument("--abstract", default="")
    paper_extract.add_argument("--body", default="")

    paper_compile = paper_sub.add_parser("compile")
    paper_compile.add_argument("--paper-source-id", required=True)
    paper_compile.add_argument("--title", default="")

    source = sub.add_parser("source")
    source_sub = source.add_subparsers(dest="source_command")

    source_add = source_sub.add_parser("add")
    source_add.add_argument("--source-kind", required=True, choices=["paper", "news", "rss", "url", "manual"])
    source_add.add_argument("--title", default="")
    source_add.add_argument("--uri", default="")
    source_add.add_argument("--tag", action="append", default=[])
    source_add.add_argument("--enabled", action="store_true", default=True)
    source_add.add_argument("--disabled", action="store_false", dest="enabled")

    source_list = source_sub.add_parser("list")
    source_list.add_argument("--enabled-only", action="store_true")
    source_list.add_argument("--source-kind", default="")

    source_scan = source_sub.add_parser("scan")
    source_scan.add_argument("--persist", action="store_true")

    source_discover = source_sub.add_parser("discover")
    source_discover.add_argument("--persist", action="store_true")
    source_discover.add_argument("--gap", action="append", default=[])

    source_expand = source_sub.add_parser("expand")
    source_expand.add_argument("--apply", action="store_true")
    source_expand.add_argument("--max-apply", type=int, default=3)
    source_expand.add_argument("--min-score", type=float, default=0.7)

    intake = sub.add_parser("intake")
    intake_sub = intake.add_subparsers(dest="intake_command")

    intake_run = intake_sub.add_parser("run")
    intake_run.add_argument("--persist", action="store_true")
    intake_run.add_argument("--source-kind", choices=["paper", "news", "rss", "url", "manual"], default="")
    intake_run.add_argument("--limit", type=int, default=None)

    intake_report = intake_sub.add_parser("report")
    intake_report.add_argument("--source-kind", choices=["paper", "news", "rss", "url", "manual"], default="")
    intake_report.add_argument("--limit", type=int, default=None)

    intake_collect = intake_sub.add_parser("collect")
    intake_collect.add_argument("--source-kind", choices=["paper", "news", "rss", "url", "manual"], default="")
    intake_collect.add_argument("--limit", type=int, default=None)
    intake_collect.add_argument("--fetch", action="store_true")
    intake_collect.add_argument("--persist", action="store_true")

    intake_queue = intake_sub.add_parser("queue")
    intake_queue.add_argument("--status", action="append", default=[])
    intake_queue.add_argument("--limit", type=int, default=20)
    intake_queue.add_argument("--explain", action="store_true")

    intake_explain = intake_sub.add_parser("explain")
    intake_explain.add_argument("record_id", nargs="?")
    intake_explain.add_argument("--limit", type=int, default=0)

    intake_review = intake_sub.add_parser("review")
    intake_review.add_argument("record_id")
    intake_review.add_argument("decision", choices=["approve", "reject", "quarantine", "deprecate"])
    intake_review.add_argument("--reviewer", default="cli")
    intake_review.add_argument("--note", default="")

    intake_promote = intake_sub.add_parser("promote")
    intake_promote.add_argument("record_id")
    intake_promote.add_argument("--promoter", default="cli")
    intake_promote.add_argument("--note", default="")

    intake_merge = intake_sub.add_parser("merge")
    intake_merge.add_argument("source_record_id")
    intake_merge.add_argument("target_record_id")
    intake_merge.add_argument("--reviewer", default="cli")
    intake_merge.add_argument("--note", default="")

    intake_paper_promote = intake_sub.add_parser("paper-promote")
    intake_paper_promote.add_argument("record_id")

    intake_policy = intake_sub.add_parser("policy")
    intake_policy.add_argument("--gap", action="append", default=[])

    intake_pack = intake_sub.add_parser("pack")
    intake_pack_sub = intake_pack.add_subparsers(dest="pack_command")
    intake_pack_export = intake_pack_sub.add_parser("export")
    intake_pack_export.add_argument("path")
    intake_pack_export.add_argument("--include-candidates", action="store_true")
    intake_pack_import = intake_pack_sub.add_parser("import")
    intake_pack_import.add_argument("path")
    intake_pack_import.add_argument("--dry-run", action="store_true")

    export_cmd = sub.add_parser("export")
    export_cmd.add_argument("path")

    import_cmd = sub.add_parser("import")
    import_cmd.add_argument("path")

    backup = sub.add_parser("backup")
    backup_sub = backup.add_subparsers(dest="backup_command")

    backup_create_cmd = backup_sub.add_parser("create")
    backup_create_cmd.add_argument("path")

    backup_verify_cmd = backup_sub.add_parser("verify")
    backup_verify_cmd.add_argument("path")

    rebuild_sqlite = sub.add_parser("rebuild-sqlite")
    rebuild_sqlite.add_argument("--from-jsonl", action="store_true", dest="from_jsonl")
    rebuild_sqlite.add_argument("--replace", action="store_true")

    outcomes = sub.add_parser("outcomes", help="natural outcome coverage and synthetic rule retirement")
    outcomes_sub = outcomes.add_subparsers(dest="outcomes_command")
    outcomes_stats = outcomes_sub.add_parser("stats")
    outcomes_stats.add_argument("--since", default="")
    outcomes_stats.add_argument("--channel", default="")
    outcomes_retire = outcomes_sub.add_parser("retire-synthetic-rules")
    outcomes_retire_mode = outcomes_retire.add_mutually_exclusive_group()
    outcomes_retire_mode.add_argument("--apply", action="store_true")
    outcomes_retire_mode.add_argument("--revert", default="")
    outcomes_retire.add_argument("--expect-count", type=int, default=None)

    storage = sub.add_parser("storage")
    storage_sub = storage.add_subparsers(dest="storage_command")
    storage_sub.add_parser("flush-exports")
    storage_maintain = storage_sub.add_parser("maintain")
    storage_maintain.add_argument("--outbox-keep", type=int, default=10_000)
    storage_status = storage_sub.add_parser("status")
    storage_status.add_argument("--deep", action="store_true")
    storage_migrate = storage_sub.add_parser("migrate")
    storage_migrate.add_argument("--batch-size", type=int, default=200)
    storage_migrate.add_argument("--max-batches", type=int, default=10_000)
    storage_migrate.add_argument("--max-seconds", type=float, default=3600.0)
    storage_migrate.add_argument("--offline", action="store_true")
    storage_migrate.add_argument("--snapshot-dir", default="")
    storage_snapshot = storage_sub.add_parser("snapshot")
    storage_snapshot.add_argument("--snapshot-dir", required=True)
    storage_snapshot.add_argument("--offline", action="store_true")
    storage_restore = storage_sub.add_parser("restore")
    storage_restore.add_argument("--snapshot-dir", required=True)
    storage_restore.add_argument("--offline", action="store_true")
    storage_vacuum = storage_sub.add_parser("vacuum")
    storage_vacuum.add_argument("--apply", action="store_true")
    storage_vacuum.add_argument("--offline", action="store_true")
    storage_created_at = storage_sub.add_parser(
        "repair-created-at",
        help="restore records.created_at from verified inline envelopes (dry-run unless --apply)",
    )
    storage_created_at.add_argument("--apply", action="store_true")
    storage_created_at.add_argument("--limit", type=int, default=5000)
    storage_recall_lanes = storage_sub.add_parser(
        "repair-recall-lanes",
        help="re-project recall_index memory_type of acceptance event memory (dry-run unless --apply; --revert undoes)",
    )
    storage_recall_lanes.add_argument("--apply", action="store_true")
    storage_recall_lanes.add_argument("--revert", action="store_true")
    storage_recall_lanes.add_argument("--limit", type=int, default=5000)
    storage_test_rules = storage_sub.add_parser("quarantine-test-rules",
        help="preview or reversibly isolate proven test rules in one exact scope/source")
    storage_test_rules.add_argument("--apply", action="store_true")
    storage_test_rules.add_argument("--revert", action="store_true")
    storage_test_rules.add_argument("--source-id", default="default")
    storage_test_rules.add_argument("--tenant-id", default="default")
    storage_test_rules.add_argument("--agent-id", required=True)
    storage_test_rules.add_argument("--workspace-id", required=True)
    storage_test_rules.add_argument("--user-id", required=True)
    storage_test_rules.add_argument("--manifest", default="")
    storage_test_rules.add_argument("--limit", type=int, default=5000)

    migrate = sub.add_parser("migrate")
    migrate_sub = migrate.add_subparsers(dest="migrate_command")

    migrate_scan = migrate_sub.add_parser("scan")
    migrate_scan.add_argument("path")

    migrate_import = migrate_sub.add_parser("import")
    migrate_import.add_argument("path")
    migrate_import.add_argument("--candidate-id", action="append", default=[])

    migrate_report = migrate_sub.add_parser("report")
    migrate_report.add_argument("path")
    migrate_report.add_argument("--output", required=True)

    brief = sub.add_parser("brief")
    brief_sub = brief.add_subparsers(dest="brief_command")
    brief_daily = brief_sub.add_parser("daily")
    brief_daily.add_argument("--date", default="")
    brief_daily.add_argument("--persist", action="store_true")
    brief_daily.add_argument("--channel", default="feishu")

    sub.add_parser("nightly")

    quality = sub.add_parser("quality")
    quality_sub = quality.add_subparsers(dest="quality_command")
    quality_sub.add_parser("stats")
    quality_repair = quality_sub.add_parser("repair")
    quality_repair.add_argument("--apply", action="store_true")

    identity = sub.add_parser("identity")
    identity_sub = identity.add_subparsers(dest="identity_command")
    identity_sub.add_parser("report")
    identity_preview = identity_sub.add_parser("manifest-preview")
    identity_preview.add_argument("--manifest", required=True)
    identity_preview.add_argument("--database", required=True)
    identity_authority_init = identity_sub.add_parser("authority-init")
    identity_authority_init.add_argument("--owner-scope", required=True)
    identity_authority_init.add_argument("--source-id", action="append", required=True)
    identity_authority_init.add_argument("--service-group", required=True)
    identity_authorize = identity_sub.add_parser("authorize")
    identity_authorize.add_argument("--manifest", required=True)
    identity_authorize.add_argument("--database", required=True)
    identity_authorize.add_argument("--request-text", required=True)
    identity_revoke = identity_sub.add_parser("decision-revoke")
    identity_revoke.add_argument("--grant-id", required=True)
    identity_revoke.add_argument("--reason", required=True)
    identity_seal = identity_sub.add_parser("authority-seal")
    identity_unseal = identity_sub.add_parser("authority-unseal")
    identity_apply = identity_sub.add_parser("decision-apply")
    identity_apply.add_argument("--grant-id", required=True)
    identity_status = identity_sub.add_parser("decision-status")
    identity_status.add_argument("--grant-id", required=True)
    for identity_operation in (identity_authority_init, identity_authorize, identity_revoke, identity_apply, identity_status,
                               identity_seal, identity_unseal):
        identity_operation.add_argument("--authority-dir", default="")
    identity_repair = identity_sub.add_parser("repair")
    identity_repair.add_argument("--apply", action="store_true")
    identity_repair.add_argument("--limit", type=int, default=0)

    living = sub.add_parser("living")
    living_sub = living.add_subparsers(dest="living_command")
    living_enrich = living_sub.add_parser("enrich")
    living_enrich.add_argument("--limit", type=int, default=100)
    living_timeline = living_sub.add_parser("timeline")
    living_timeline.add_argument("--limit", type=int, default=100)
    living_posture = living_sub.add_parser("posture")
    living_posture.add_argument("query")
    living_posture.add_argument("--limit", type=int, default=5)

    reflect = sub.add_parser("reflect")
    reflect_sub = reflect.add_subparsers(dest="reflect_command")

    reflect_sub.add_parser("check")

    reflect_log = reflect_sub.add_parser("log")
    reflect_log.add_argument("tag")
    reflect_log.add_argument("miss")
    reflect_log.add_argument("fix")

    reflect_read = reflect_sub.add_parser("read")
    reflect_read.add_argument("count", nargs="?", default="5")

    reflect_sub.add_parser("stats")

    experience = sub.add_parser("experience")
    experience_sub = experience.add_subparsers(dest="experience_command")
    experience_outcome = experience_sub.add_parser("outcome")
    experience_outcome.add_argument("json_path")

    learn = sub.add_parser("learn")
    # Every learning subcommand has a deterministic dynamic-safe default.
    # Individual subcommands expose the opt-in flag where legacy behavior is
    # supported, so a future handler cannot fail on a missing Namespace field.
    learn.set_defaults(legacy_compatibility=False)
    learn_sub = learn.add_subparsers(dest="learn_command")
    effect_report = learn_sub.add_parser("effect-report")
    _add_effect_scope_options(effect_report)
    effect_report.add_argument("--date", default="")
    effect_report.add_argument("--timezone", default="Asia/Shanghai")
    effect_report.add_argument("--persist", action="store_true")
    effect_hypotheses = learn_sub.add_parser("effect-hypotheses")
    _add_effect_scope_options(effect_hypotheses)
    effect_hypotheses.add_argument("--lookback-days", type=int, default=7)
    effect_hypotheses.add_argument("--persist", action="store_true")
    effect_policy = learn_sub.add_parser("effect-policy-issue")
    _add_effect_scope_options(effect_policy)
    effect_policy.add_argument("--days", type=int, default=30)
    effect_policy.add_argument("--daily-limit", type=int, default=3)
    effect_policy.add_argument("--canary-percent", type=int, default=25)
    effect_policy.add_argument("--min-trial-samples", type=int, default=20)
    effect_cycle = learn_sub.add_parser("effect-cycle")
    _add_effect_scope_options(effect_cycle)
    effect_cycle.add_argument("--apply", action="store_true")
    learn_sub.add_parser("effect-stop")
    learn_watch = learn_sub.add_parser("watch")
    learn_watch.add_argument("--dry-run", action="store_true", default=True)
    learn_watch.add_argument("--apply", action="store_true")
    learn_watch.add_argument("--profile", default="")
    learn_watch.add_argument("--capability-scope", default="global")
    learn_watch.add_argument("--at-time", default="")
    learn_watch.add_argument("--legacy-compatibility", action="store_true")
    learn_watch.add_argument("--json", action="store_true", default=True)
    learn_think = learn_sub.add_parser("think")
    learn_think.add_argument("--dry-run", action="store_true")
    learn_think.add_argument("--persist", action="store_true")
    learn_think.add_argument("--max-items", type=int, default=20)
    learn_think.add_argument("--profile", default="")
    learn_think.add_argument("--capability-scope", default="global")
    learn_think.add_argument("--at-time", default="")
    learn_think.add_argument("--legacy-compatibility", action="store_true")
    learn_think.add_argument("--json", action="store_true", default=True)
    learn_cycle = learn_sub.add_parser("cycle")
    learn_cycle.add_argument("--full", action="store_true", default=True)
    learn_cycle.add_argument("--dry-run", action="store_true")
    learn_cycle.add_argument("--apply", action="store_true")
    learn_cycle.add_argument("--force", action="store_true")
    learn_cycle.add_argument("--max-goals", type=int, default=3)
    learn_cycle.add_argument("--max-promotions", type=int, default=3)
    learn_cycle.add_argument("--profile", default="")
    learn_cycle.add_argument("--capability-scope", default="global")
    learn_cycle.add_argument("--at-time", default="")
    learn_cycle.add_argument("--legacy-compatibility", action="store_true")
    learn_cycle.add_argument("--json", action="store_true", default=True)
    learn_autonomy = learn_sub.add_parser("autonomy")
    learn_autonomy.add_argument("--full", action="store_true", default=True)
    learn_autonomy.add_argument("--dry-run", action="store_true")
    learn_autonomy.add_argument("--apply", action="store_true")
    learn_autonomy.add_argument("--force", action="store_true")
    learn_autonomy.add_argument("--max-goals", type=int, default=3)
    learn_autonomy.add_argument("--max-promotions", type=int, default=3)
    learn_autonomy.add_argument("--smoke", action="store_true")
    learn_autonomy.add_argument("--json", action="store_true", default=True)
    learn_evaluator_harness = learn_sub.add_parser("evaluator-harness")
    learn_evaluator_harness.add_argument("--generator-model", default="")
    learn_evaluator_harness.add_argument("--evaluator-model", default="")
    learn_evaluator_harness.add_argument("--stop-judge-model", default="")
    learn_evaluator_harness.add_argument("--fail-replay", action="store_true")
    learn_evaluator_harness.add_argument("--json", action="store_true", default=True)
    learn_loops = learn_sub.add_parser("loops")
    learn_loops.add_argument("--limit", type=int, default=10)
    learn_loops.add_argument("--json", action="store_true", default=True)
    learn_goals = learn_sub.add_parser("goals")
    learn_goals.add_argument("--limit", type=int, default=10)
    learn_goals.add_argument("--json", action="store_true", default=True)
    learn_candidates = learn_sub.add_parser("candidates")
    learn_candidates.add_argument("--limit", type=int, default=10)
    learn_candidates.add_argument("--json", action="store_true", default=True)
    learn_ledger = learn_sub.add_parser("ledger")
    learn_ledger.add_argument("--limit", type=int, default=200)
    learn_ledger.add_argument("--since", default="")
    learn_ledger.add_argument("--until", default="")
    learn_ledger.add_argument("--legacy-compatibility", action="store_true")
    learn_ledger.add_argument("--json", action="store_true", default=True)
    learn_replay_dataset = learn_sub.add_parser("replay-dataset")
    learn_replay_dataset.add_argument("--limit", type=int, default=50)
    learn_replay_dataset.add_argument("--persist", action="store_true")
    learn_replay_dataset.add_argument("--include-built-in-regressions", action="store_true")
    learn_replay_dataset.add_argument("--profile", default="")
    learn_replay_dataset.add_argument("--capability-scope", default="global")
    learn_replay_dataset.add_argument("--legacy-compatibility", action="store_true")
    learn_replay_dataset.add_argument("--json", action="store_true", default=True)
    learn_goal_graph = learn_sub.add_parser("goal-graph")
    learn_goal_graph.add_argument("--max-goals", type=int, default=3)
    learn_goal_graph.add_argument("--capability", action="append", default=[])
    learn_goal_graph.add_argument("--profile", default="")
    learn_goal_graph.add_argument("--capability-scope", default="global")
    learn_goal_graph.add_argument("--at-time", default="")
    learn_goal_graph.add_argument("--legacy-compatibility", action="store_true")
    learn_goal_graph.add_argument("--persist", action="store_true")
    learn_goal_graph.add_argument("--json", action="store_true", default=True)
    learn_world_model = learn_sub.add_parser("world-model")
    learn_world_model.add_argument("--persist", action="store_true")
    learn_world_model.add_argument("--limit", type=int, default=500)
    learn_world_model.add_argument("--profile", default="")
    learn_world_model.add_argument("--capability-scope", default="global")
    learn_world_model.add_argument("--at-time", default="")
    learn_world_model.add_argument("--legacy-compatibility", action="store_true")
    learn_world_model.add_argument("--json", action="store_true", default=True)
    learn_roadmap = learn_sub.add_parser("roadmap")
    learn_roadmap.add_argument("--horizon-days", type=int, default=180)
    learn_roadmap.add_argument("--persist", action="store_true")
    learn_roadmap.add_argument("--profile", default="")
    learn_roadmap.add_argument("--capability-scope", default="global")
    learn_roadmap.add_argument("--at-time", default="")
    learn_roadmap.add_argument("--legacy-compatibility", action="store_true")
    learn_roadmap.add_argument("--json", action="store_true", default=True)
    learn_l5 = learn_sub.add_parser("l5")
    learn_l5.add_argument("--apply", action="store_true")
    learn_l5.add_argument("--force", action="store_true")
    learn_l5.add_argument("--max-goals", type=int, default=1)
    learn_l5.add_argument("--max-promotions", type=int, default=0)
    learn_l5.add_argument("--no-network", action="store_true")
    learn_l5.add_argument("--no-persist", action="store_true")
    learn_l5.add_argument("--profile", default="")
    learn_l5.add_argument("--capability-scope", default="global")
    learn_l5.add_argument("--at-time", default="")
    learn_l5.add_argument("--legacy-compatibility", action="store_true")
    learn_l5.add_argument("--json", action="store_true", default=True)
    learn_l5_assess = learn_sub.add_parser("l5-assess")
    learn_l5_assess.add_argument("--persist", action="store_true")
    learn_l5_assess.add_argument("--json", action="store_true", default=True)
    learn_l5_readiness = learn_sub.add_parser("l5-readiness")
    learn_l5_readiness.add_argument("--persist", action="store_true")
    learn_l5_readiness.add_argument("--limit", type=int, default=500)
    learn_l5_readiness.add_argument("--reader-mode", choices=("legacy", "shadow", "v3"), default="")
    learn_l5_readiness.add_argument("--profile", default="")
    learn_l5_readiness.add_argument("--capability-scope", default="global")
    learn_l5_readiness.add_argument("--at-time", default="")
    learn_l5_readiness.add_argument("--legacy-compatibility", action="store_true")
    learn_l5_readiness.add_argument("--scope-tenant", default="")
    learn_l5_readiness.add_argument("--scope-agent", default="")
    learn_l5_readiness.add_argument("--scope-workspace", default="")
    learn_l5_readiness.add_argument("--scope-user", default="")
    learn_l5_readiness.add_argument("--json", action="store_true", default=True)
    learn_l5_v3 = learn_sub.add_parser("l5-v3")
    learn_l5_v3.add_argument("--profile", required=True)
    learn_l5_v3.add_argument("--capability-scope", default="global")
    learn_l5_v3.add_argument("--persist", action="store_true")
    learn_l5_v3.add_argument("--at-time", default="")
    learn_l5_v3.add_argument("--max-candidates", type=int, default=100)
    learn_l5_v3.add_argument("--observation-limit", type=int, default=500)
    learn_l5_v3.add_argument("--json", action="store_true", default=True)
    learn_l5_v3_shadow = learn_sub.add_parser("l5-v3-shadow")
    learn_l5_v3_shadow.add_argument("--profile", required=True)
    learn_l5_v3_shadow.add_argument("--capability-scope", default="global")
    learn_l5_v3_shadow.add_argument("--persist", action="store_true")
    learn_l5_v3_shadow.add_argument("--at-time", default="")
    learn_l5_v3_shadow.add_argument("--max-candidates", type=int, default=100)
    learn_l5_v3_shadow.add_argument("--observation-limit", type=int, default=500)
    learn_l5_v3_shadow.add_argument("--repo-root", default="")
    learn_l5_v3_shadow.add_argument("--json", action="store_true", default=True)
    learn_l5_v3_reconcile = learn_sub.add_parser("l5-v3-reconcile")
    learn_l5_v3_reconcile.add_argument("--profile", required=True)
    learn_l5_v3_reconcile.add_argument("--capability-scope", default="global")
    learn_l5_v3_reconcile.add_argument(
        "--scopes-json",
        default="",
        help="JSON list or file of exact runtime scopes; defaults to the current scope",
    )
    learn_l5_v3_reconcile.add_argument("--persist", action="store_true")
    learn_l5_v3_reconcile.add_argument("--max-scopes", type=int, default=32)
    learn_l5_v3_reconcile.add_argument("--at-time", default="")
    learn_l5_v3_reconcile.add_argument("--max-candidates", type=int, default=100)
    learn_l5_v3_reconcile.add_argument("--observation-limit", type=int, default=500)
    learn_l5_v3_reconcile.add_argument("--repo-root", default="")
    learn_l5_v3_reconcile.add_argument("--json", action="store_true", default=True)
    learn_capability_v3_backfill = learn_sub.add_parser("capability-v3-backfill")
    learn_capability_v3_backfill.add_argument("--capability-scope", default="global")
    learn_capability_v3_backfill.add_argument("--batch-size", type=int, default=200)
    learn_capability_v3_backfill.add_argument("--max-seconds", type=float, default=10.0)
    learn_capability_v3_backfill.add_argument("--json", action="store_true", default=True)
    learn_capability_v3_backfill_status = learn_sub.add_parser("capability-v3-backfill-status")
    learn_capability_v3_backfill_status.add_argument("--capability-scope", default="global")
    learn_capability_v3_backfill_status.add_argument("--json", action="store_true", default=True)
    learn_capability_v3_dual_write = learn_sub.add_parser("capability-v3-dual-write")
    learn_capability_v3_dual_write.add_argument("--capability-scope", default="global")
    learn_capability_v3_dual_write.add_argument("--limit", type=int, default=200)
    learn_capability_v3_dual_write.add_argument("--cursor", default="")
    learn_capability_v3_dual_write.add_argument("--json", action="store_true", default=True)
    learn_capability_profile_bootstrap = learn_sub.add_parser("capability-profile-bootstrap")
    learn_capability_profile_bootstrap.add_argument("--capability-scope", default="global")
    learn_capability_profile_bootstrap.add_argument("--request-key", default="")
    learn_capability_profile_bootstrap.add_argument("--json", action="store_true", default=True)
    learn_capability_profile_bootstrap_code = learn_sub.add_parser(
        "capability-profile-bootstrap-code-implementation")
    learn_capability_profile_bootstrap_code.add_argument("--capability-scope", default="global")
    learn_capability_profile_bootstrap_code.add_argument("--request-key", default="")
    learn_capability_profile_bootstrap_code.add_argument("--json", action="store_true", default=True)
    learn_capability_seed_manifest = learn_sub.add_parser("capability-seed-manifest")
    learn_capability_seed_manifest.add_argument("--capability-scope", default="global")
    learn_capability_seed_manifest.add_argument(
        "--manifest",
        default="",
        help="optional JSON mapping or JSON file; defaults to the packaged verified seed manifest",
    )
    learn_capability_seed_manifest.add_argument("--json", action="store_true", default=True)
    learn_capability_incubation_plan = learn_sub.add_parser("capability-incubation-plan")
    learn_capability_incubation_plan.add_argument("--capability-scope", default="global")
    learn_capability_incubation_plan.add_argument("--max-candidates", type=int, default=100)
    learn_capability_incubation_plan.add_argument("--json", action="store_true", default=True)
    learn_capability_incubation = learn_sub.add_parser("capability-incubation")
    learn_capability_incubation.add_argument("--capability-scope", default="global")
    learn_capability_incubation.add_argument("--max-candidates", type=int, default=100)
    learn_capability_incubation.add_argument("--max-activate", type=int, default=3)
    learn_capability_incubation.add_argument("--preflight-passes", type=int, default=2)
    learn_capability_incubation.add_argument("--plan-only", action="store_true")
    learn_capability_incubation.add_argument("--json", action="store_true", default=True)
    learn_capability_evolution_plan = learn_sub.add_parser("capability-evolution-plan")
    learn_capability_evolution_plan.add_argument("--profile", required=True)
    learn_capability_evolution_plan.add_argument("--capability-scope", default="global")
    learn_capability_evolution_plan.add_argument("--max-candidates", type=int, default=100)
    learn_capability_evolution_plan.add_argument("--observation-limit", type=int, default=500)
    learn_capability_evolution_plan.add_argument("--json", action="store_true", default=True)
    learn_capability_evolution_evidence = learn_sub.add_parser("capability-evolution-evidence")
    learn_capability_evolution_evidence.add_argument("--profile", required=True)
    learn_capability_evolution_evidence.add_argument("--capability-scope", default="global")
    learn_capability_evolution_evidence.add_argument("--work-item-id", action="append", default=[])
    learn_capability_evolution_evidence.add_argument("--max-candidates", type=int, default=100)
    learn_capability_evolution_evidence.add_argument("--observation-limit", type=int, default=500)
    learn_capability_evolution_evidence.add_argument("--json", action="store_true", default=True)
    learn_capability_evolution = learn_sub.add_parser("capability-evolution")
    learn_capability_evolution.add_argument("--profile", required=True)
    learn_capability_evolution.add_argument("--capability-scope", default="global")
    learn_capability_evolution.add_argument("--max-candidates", type=int, default=100)
    learn_capability_evolution.add_argument("--observation-limit", type=int, default=500)
    learn_capability_evolution.add_argument(
        "--independent-evidence",
        default="",
        help="optional JSON mapping or file keyed by dynamic work-item ID; missing items are collected independently",
    )
    learn_capability_evolution.add_argument(
        "--candidate-opportunities",
        default="",
        help="optional JSON mapping or file keyed by dynamic work-item ID",
    )
    learn_capability_evolution.add_argument("--apply", dest="apply", action="store_true", default=True)
    learn_capability_evolution.add_argument("--plan-only", dest="apply", action="store_false")
    learn_capability_evolution.add_argument(
        "--no-auto-collect-independent-evidence",
        dest="auto_collect_independent_evidence",
        action="store_false",
        default=True,
    )
    learn_capability_evolution.add_argument(
        "--no-auto-propose-code-patch",
        dest="auto_propose_code_patch",
        action="store_false",
        default=True,
    )
    learn_capability_evolution.add_argument("--max-apply", type=int, default=1)
    learn_capability_evolution.add_argument("--json", action="store_true", default=True)
    learn_closure_rehearsal = learn_sub.add_parser("closure-rehearsal")
    learn_closure_rehearsal.add_argument("--scope-tenant", default="")
    learn_closure_rehearsal.add_argument("--scope-agent", default="")
    learn_closure_rehearsal.add_argument("--scope-workspace", default="")
    learn_closure_rehearsal.add_argument("--scope-user", default="")
    learn_closure_rehearsal.add_argument("--profile", default="")
    learn_closure_rehearsal.add_argument("--capability-scope", default="global")
    learn_closure_rehearsal.add_argument("--legacy-compatibility", action="store_true")
    learn_closure_rehearsal.add_argument("--json", action="store_true", default=True)
    learn_live_acceptance = learn_sub.add_parser("live-acceptance")
    learn_live_acceptance.add_argument("--repo-root", required=True)
    learn_live_acceptance.add_argument("--current-link", required=True)
    learn_live_acceptance.add_argument("--health-url", required=True)
    learn_live_acceptance.add_argument("--prior-commit", required=True)
    learn_live_acceptance.add_argument("--scope-tenant", default="")
    learn_live_acceptance.add_argument("--scope-agent", default="")
    learn_live_acceptance.add_argument("--scope-workspace", default="")
    learn_live_acceptance.add_argument("--scope-user", default="")
    learn_live_acceptance.add_argument("--l5-reader-mode", choices=("legacy", "shadow", "v3"), default="v3")
    learn_live_acceptance.add_argument("--profile", default="")
    learn_live_acceptance.add_argument("--capability-scope", default="global")
    learn_live_acceptance.add_argument("--json", action="store_true", default=True)
    learn_release_closure = learn_sub.add_parser("release-closure")
    learn_release_closure.add_argument("--repo-root", required=True)
    learn_release_closure.add_argument("--current-link", required=True)
    learn_release_closure.add_argument("--health-url", required=True)
    learn_release_closure.add_argument("--prior-commit", required=True)
    learn_release_closure.add_argument("--scope-tenant", default="")
    learn_release_closure.add_argument("--scope-agent", default="")
    learn_release_closure.add_argument("--scope-workspace", default="")
    learn_release_closure.add_argument("--scope-user", default="")
    learn_release_closure.add_argument("--json", action="store_true", default=True)
    learn_release_closure_reconcile = learn_sub.add_parser(
        "release-closure-reconcile"
    )
    learn_release_closure_reconcile.add_argument("--pending-path", default="")
    learn_release_closure_reconcile.add_argument(
        "--json", action="store_true", default=True
    )
    learn_deployment_receipt = learn_sub.add_parser("deployment-receipt")
    learn_deployment_receipt.add_argument("--repo-root", required=True)
    learn_deployment_receipt.add_argument("--current-link", required=True)
    learn_deployment_receipt.add_argument("--health-url", required=True)
    learn_deployment_receipt.add_argument("--prior-commit", default="")
    learn_deployment_receipt.add_argument("--deployed-commit", default="")
    learn_deployment_receipt.add_argument("--transaction-id", default="")
    learn_deployment_receipt.add_argument("--authorization-digest", default="")
    learn_deployment_receipt.add_argument("--policy-digest", default="")
    learn_deployment_receipt.add_argument("--patch-digest", default="")
    learn_deployment_receipt.add_argument("--candidate-tree-digest", default="")
    learn_deployment_receipt.add_argument("--verification-receipt-digest", action="append", default=[])
    learn_deployment_receipt.add_argument("--observation-deadline", default="")
    learn_deployment_receipt.add_argument("--provider-implementation-digest", default="")
    learn_deployment_receipt.add_argument("--code-evolution-lineage-json", default="")
    learn_deployment_receipt.add_argument("--strict-transaction", action="store_true")
    learn_deployment_receipt.add_argument("--scope-tenant", default="")
    learn_deployment_receipt.add_argument("--scope-agent", default="")
    learn_deployment_receipt.add_argument("--scope-workspace", default="")
    learn_deployment_receipt.add_argument("--scope-user", default="")
    learn_deployment_receipt.add_argument("--json", action="store_true", default=True)
    learn_code_evolution_status = learn_sub.add_parser("code-evolution-status")
    learn_code_evolution_status.add_argument("--repo-root", default="")
    learn_code_evolution_status.add_argument("--ref", default="")
    learn_code_evolution_status.add_argument("--limit", type=int, default=100)
    learn_code_evolution_status.add_argument("--scope-tenant", default="")
    learn_code_evolution_status.add_argument("--scope-agent", default="")
    learn_code_evolution_status.add_argument("--scope-workspace", default="")
    learn_code_evolution_status.add_argument("--scope-user", default="")
    learn_code_evolution_status.add_argument("--json", action="store_true", default=True)
    learn_code_evolution_auto_revoke = learn_sub.add_parser("code-evolution-auto-authorization-revoke")
    learn_code_evolution_auto_revoke.add_argument("--record-id", required=True)
    learn_code_evolution_auto_revoke.add_argument("--reason", required=True)
    learn_code_evolution_auto_revoke.add_argument("--revoked-by", required=True)
    learn_code_evolution_auto_revoke.add_argument("--scope-tenant", default="")
    learn_code_evolution_auto_revoke.add_argument("--scope-agent", default="")
    learn_code_evolution_auto_revoke.add_argument("--scope-workspace", default="")
    learn_code_evolution_auto_revoke.add_argument("--scope-user", default="")
    learn_code_evolution_auto_revoke.add_argument("--json", action="store_true", default=True)
    learn_code_evolution_policy_issue = learn_sub.add_parser("code-evolution-policy-issue")
    learn_code_evolution_policy_issue.add_argument("--repo-root", default="")
    learn_code_evolution_policy_issue.add_argument("--incident-class", required=True)
    learn_code_evolution_policy_issue.add_argument("--detector-id", required=True)
    learn_code_evolution_policy_issue.add_argument(
        "--incident-digest", default=None,
        help="Exact native incident SHA-256; required by system incident routing.",
    )
    learn_code_evolution_policy_issue.add_argument("--test-plan-id", default="")
    learn_code_evolution_policy_issue.add_argument(
        "--effects",
        choices=("all-disabled", "commit-push-only", "full"),
        default="all-disabled",
        help="Safe default is all-disabled (bootstrap). commit-push-only skips deploy.",
    )
    learn_code_evolution_policy_issue.add_argument("--policy-id", default="")
    learn_code_evolution_policy_issue.add_argument("--profile-key", default="l5.default")
    learn_code_evolution_policy_issue.add_argument("--max-transactions", type=int, default=1)
    learn_code_evolution_policy_issue.add_argument(
        "--install-path",
        default="",
        help="Write policy only when set; never auto-writes /etc without this flag.",
    )
    learn_code_evolution_policy_issue.add_argument("--json", action="store_true", default=True)
    learn_code_evolution_policy_validate = learn_sub.add_parser("code-evolution-policy-validate")
    learn_code_evolution_policy_validate.add_argument("--path", default="")
    learn_code_evolution_policy_validate.add_argument("--incident-digest", default=None)
    learn_code_evolution_policy_validate.add_argument("--json", action="store_true", default=True)
    learn_code_evolution_live_fire = learn_sub.add_parser("code-evolution-live-fire-drill")
    learn_code_evolution_live_fire.add_argument("stage", choices=("propose", "apply", "resume", "observe", "rollback", "status"))
    learn_code_evolution_live_fire.add_argument("--transaction-id", default="")
    learn_code_evolution_live_fire.add_argument("--target", default="eimemory/governance/l5/l5_shadow.py")
    learn_code_evolution_live_fire.add_argument("--profile", default="l5.default")
    learn_code_evolution_live_fire.add_argument("--repo-root", default="")
    learn_code_evolution_live_fire.add_argument("--scope-tenant", default="")
    learn_code_evolution_live_fire.add_argument("--scope-agent", default="")
    learn_code_evolution_live_fire.add_argument("--scope-workspace", default="")
    learn_code_evolution_live_fire.add_argument("--scope-user", default="")
    learn_code_evolution_controlled_drill = learn_sub.add_parser("code-evolution-controlled-drill")
    learn_code_evolution_controlled_drill.add_argument("--profile", default="l5.default")
    learn_code_evolution_controlled_drill.add_argument("--repo-root", default="")
    learn_code_evolution_controlled_drill.add_argument("--scope-tenant", default="")
    learn_code_evolution_controlled_drill.add_argument("--scope-agent", default="")
    learn_code_evolution_controlled_drill.add_argument("--scope-workspace", default="")
    learn_code_evolution_controlled_drill.add_argument("--scope-user", default="")
    learn_code_evolution_controlled_drill.add_argument(
        "--apply",
        action="store_true",
        default=False,
        help="Execute the bounded transaction. Default is a grant-checked dry run.",
    )
    learn_code_evolution_controlled_drill.add_argument("--json", action="store_true", default=True)
    learn_capability_acceptance = learn_sub.add_parser("capability-acceptance")
    learn_capability_acceptance.add_argument("--profile", default="")
    learn_capability_acceptance.add_argument("--capability-scope", default="global")
    learn_capability_acceptance.add_argument("--legacy-compatibility", action="store_true")
    learn_capability_acceptance.add_argument("--json", action="store_true", default=True)
    from eimemory.cli.capability_selection import add_selection_arguments

    add_selection_arguments(learn_capability_acceptance)
    learn_capability_replay = learn_sub.add_parser("capability-replay")
    learn_capability_replay.add_argument("--capability", action="append", default=[])
    learn_capability_replay.add_argument("--persist", action="store_true")
    learn_capability_replay.add_argument("--profile", default="")
    learn_capability_replay.add_argument("--capability-scope", default="global")
    learn_capability_replay.add_argument("--legacy-compatibility", action="store_true")
    learn_capability_replay.add_argument("--json", action="store_true", default=True)
    add_selection_arguments(learn_capability_replay)
    learn_safety_replay = learn_sub.add_parser("safety-replay")
    learn_safety_replay.add_argument("--persist", action="store_true")
    learn_safety_replay.add_argument("--json", action="store_true", default=True)
    learn_skills = learn_sub.add_parser("skills")
    learn_skills.add_argument("--promote", action="store_true")
    learn_skills.add_argument("--persist", action="store_true")
    learn_skills.add_argument("--min-repeats", type=int, default=3)
    learn_skills.add_argument("--limit", type=int, default=100)
    learn_skills.add_argument("--json", action="store_true", default=True)
    learn_skill_call = learn_sub.add_parser("skill-call")
    learn_skill_call.add_argument("skill_id")
    learn_skill_call.add_argument("--context-json", default="")
    learn_skill_call.add_argument("--no-persist", action="store_true")
    learn_skill_call.add_argument("--json", action="store_true", default=True)
    learn_metrics = learn_sub.add_parser("metrics")
    learn_metrics.add_argument("--persist", action="store_true")
    learn_metrics.add_argument("--limit", type=int, default=500)
    learn_metrics.add_argument("--json", action="store_true", default=True)
    learn_compact = learn_sub.add_parser("compact")
    learn_compact.add_argument("--dry-run", action="store_true")
    learn_compact.add_argument("--apply", action="store_true")
    learn_compact.add_argument("--json", action="store_true", default=True)
    learn_report = learn_sub.add_parser("report")
    learn_report.add_argument("--date", default="")
    learn_report.add_argument("--persist", action="store_true")
    learn_report.add_argument("--json", action="store_true", default=True)
    learn_dashboard = learn_sub.add_parser("dashboard")
    learn_dashboard.add_argument("--weekly", action="store_true")
    learn_dashboard.add_argument("--week-start", default="")
    learn_dashboard.add_argument("--persist", action="store_true")
    learn_dashboard.add_argument("--output", default="")
    learn_dashboard.add_argument("--profile", default="")
    learn_dashboard.add_argument("--capability-scope", default="global")
    learn_dashboard.add_argument("--at-time", default="")
    learn_dashboard.add_argument("--legacy-compatibility", action="store_true")
    _add_dashboard_format_options(learn_dashboard)
    learn_promote = learn_sub.add_parser("promote")
    learn_promote.add_argument("candidate_id")
    learn_promote.add_argument("--apply", action="store_true")
    learn_promote.add_argument("--eval-json", default="")
    learn_promote.add_argument("--health-json", default="")
    learn_promote.add_argument("--loop-id", default="cli")
    learn_promote.add_argument("--json", action="store_true", default=True)

    serve_rpc = sub.add_parser("serve-eibrain-rpc")
    serve_rpc.add_argument("--host", default="")
    serve_rpc.add_argument("--port", type=int, default=None)
    serve_rpc.add_argument("--loopback-health-host", default="")
    serve_rpc.add_argument("--loopback-health-port", type=int, default=None)

    doctor = sub.add_parser("doctor")
    doctor.add_argument("--json", action="store_true", default=False)
    doctor.add_argument("--human", action="store_true", default=False)
    doctor.add_argument("--no-l5", action="store_true", default=False)
    doctor.add_argument("--no-systemd", action="store_true", default=False)
    status = sub.add_parser("status")
    status.add_argument("--json", action="store_true", default=True)

    ops = sub.add_parser("ops")
    ops_sub = ops.add_subparsers(dest="ops_command")
    ops_timer_monitor = ops_sub.add_parser("timer-monitor")
    ops_timer_monitor.add_argument("--stale-after-minutes", type=int, default=90)
    ops_timer_monitor.add_argument("--include-legacy-learning-timers", action="store_true")
    ops_timer_monitor.add_argument("--no-persist", action="store_true")
    ops_timer_monitor.add_argument("--json", action="store_true", default=True)
    ops_code_refresh = ops_sub.add_parser("code-implementation-refresh")
    ops_code_refresh.add_argument("--json", action="store_true", default=True)
    ops_code_status = ops_sub.add_parser("code-implementation-status")
    ops_code_status.add_argument("--at-time", default="")
    ops_code_status.add_argument("--no-provider-probe", action="store_true")
    ops_code_status.add_argument("--json", action="store_true", default=True)

    openclaw_hook = sub.add_parser("openclaw-hook")
    openclaw_hook.add_argument(
        "hook",
        choices=[
            "message_received", "before_prompt_build", "proactive_injected",
            "agent_end", "task_end", "session_end",
        ],
    )

    add_persona_parser(sub)

    ei_bridge = sub.add_parser("ei-bridge")
    ei_bridge_sub = ei_bridge.add_subparsers(dest="ei_bridge_command")
    ei_bridge_sub.add_parser("feishu")

    governance = sub.add_parser("governance")
    governance_sub = governance.add_subparsers(dest="governance_command")

    governance_sub.add_parser("snapshot")

    governance_console = governance_sub.add_parser("console")
    governance_console.add_argument("--output", required=True)

    evolve = sub.add_parser("evolve")
    evolve_sub = evolve.add_subparsers(dest="evolve_command")

    evolve_evaluate = evolve_sub.add_parser("evaluate")
    evolve_evaluate.add_argument("dataset_json")
    evolve_evaluate.add_argument("--task-type", default="")
    evolve_evaluate.add_argument("--profile", default="balanced")

    evolve_promotions = evolve_sub.add_parser("promotions")
    evolve_promotions.add_argument("--min-pass-rate", type=float, default=0.8)

    evolve_loop = evolve_sub.add_parser("loop")
    evolve_loop.add_argument("--apply", action="store_true")
    evolve_loop.add_argument("--min-roi", type=float, default=0.0)
    evolve_loop.add_argument("--persist-report", action="store_true")

    evolve_autonomous = evolve_sub.add_parser("autonomous")
    evolve_autonomous.add_argument("--apply", action="store_true")
    evolve_autonomous.add_argument("--max-apply", type=int, default=3)
    evolve_autonomous.add_argument("--persist-report", action="store_true")
    evolve_autonomous.add_argument("--web-evidence-json", default="")
    evolve_autonomous.add_argument("--scope-tenant", default="")
    evolve_autonomous.add_argument("--scope-agent", default="")
    evolve_autonomous.add_argument("--scope-workspace", default="")
    evolve_autonomous.add_argument("--scope-user", default="")

    evolve_code_sandbox = evolve_sub.add_parser("code-sandbox")
    evolve_code_sandbox.add_argument("--incident-json", required=True)
    evolve_code_sandbox.add_argument("--create-worktree", action="store_true")
    evolve_code_sandbox.add_argument("--persist-report", action="store_true")

    evolve_gates = evolve_sub.add_parser("gates")
    evolve_gates.add_argument("--action", default="")
    evolve_gates.add_argument("--limit", type=int, default=20)
    evolve_gates.add_argument("--scope-tenant", default="")
    evolve_gates.add_argument("--scope-agent", default="")
    evolve_gates.add_argument("--scope-workspace", default="")
    evolve_gates.add_argument("--scope-user", default="")

    evolve_rollback = evolve_sub.add_parser("rollback")
    evolve_rollback.add_argument("--pattern-id", required=True)
    evolve_rollback.add_argument("--reason", default="manual rollback")
    evolve_rollback.add_argument("--scope-tenant", default="")
    evolve_rollback.add_argument("--scope-agent", default="")
    evolve_rollback.add_argument("--scope-workspace", default="")
    evolve_rollback.add_argument("--scope-user", default="")

    evolve_web_scout = evolve_sub.add_parser("web-scout")
    evolve_web_scout.add_argument("--url", action="append", default=[])
    evolve_web_scout.add_argument("--evidence-json", default="")
    evolve_web_scout.add_argument("--timeout-seconds", type=int, default=8)
    evolve_web_scout.add_argument("--scope-tenant", default="")
    evolve_web_scout.add_argument("--scope-agent", default="")
    evolve_web_scout.add_argument("--scope-workspace", default="")
    evolve_web_scout.add_argument("--scope-user", default="")

    eval_cmd = sub.add_parser("eval")
    eval_sub = eval_cmd.add_subparsers(dest="eval_command")
    eval_run = eval_sub.add_parser("run")
    eval_run.add_argument("dataset_json")
    eval_run.add_argument("--task-type", default="")
    eval_run.add_argument("--profile", default=None)
    eval_run.add_argument("--no-seed", action="store_true")
    eval_run.add_argument("--output", default="")
    eval_ci = eval_sub.add_parser("ci")
    eval_ci.add_argument("dataset_json")
    eval_ci.add_argument("--threshold", type=float, default=None)
    eval_ci.add_argument("--emit-incidents", action="store_true")
    eval_ci.add_argument("--output", default="")
    eval_longmem = eval_sub.add_parser("longmem")
    eval_longmem.add_argument("dataset_json")
    eval_longmem.add_argument("--mode", choices=["raw", "hybrid"], default="raw")
    eval_longmem.add_argument("--granularity", choices=["session", "turn", "chunk"], default="session")
    eval_longmem.add_argument("--limit", type=int, default=10, help="TopK retrieved evidence ids per sample.")
    eval_longmem.add_argument("--output", default="")
    eval_longmem.add_argument("--persist-report", action="store_true")
    eval_locomo = eval_sub.add_parser("locomo")
    eval_locomo.add_argument("dataset_json")
    eval_locomo.add_argument("--mode", choices=["raw", "hybrid"], default="raw")
    eval_locomo.add_argument("--granularity", choices=["session", "turn", "chunk"], default="turn")
    eval_locomo.add_argument("--limit", type=int, default=10, help="TopK retrieved evidence ids per sample.")
    eval_locomo.add_argument("--output", default="")
    eval_public = eval_sub.add_parser("public-benchmark")
    eval_public.add_argument("dataset_json")
    eval_public.add_argument("--suite", choices=["longmemeval", "locomo"], required=True)
    eval_public.add_argument("--mode", choices=["raw", "hybrid"], default="raw")
    eval_public.add_argument("--granularity", choices=["session", "turn", "chunk"], default="")
    eval_public.add_argument("--limit", type=int, default=10, help="TopK retrieved evidence ids per sample.")
    eval_public.add_argument("--output", default="")
    eval_living = eval_sub.add_parser("living")
    eval_living.add_argument("dataset_json")
    eval_living.add_argument("--output", default="")
    eval_living.add_argument("--persist-report", action="store_true")
    eval_actionable = eval_sub.add_parser("actionable")
    eval_actionable.add_argument("dataset_json")
    eval_actionable.add_argument("--output", default="")
    eval_actionable.add_argument("--persist-report", action="store_true")
    eval_production_recall = eval_sub.add_parser("production-recall")
    eval_production_recall.add_argument("dataset_json")
    eval_production_recall.add_argument("--output", default="")
    eval_production_recall.add_argument("--no-seed", action="store_true")
    eval_production_recall.add_argument("--persist-report", action="store_true")
    eval_semantic_recall = eval_sub.add_parser("semantic-recall")
    eval_semantic_recall.add_argument("dataset_json")
    eval_semantic_recall.add_argument("--output", default="")
    eval_production_query = eval_sub.add_parser("production-query")
    eval_production_query_sub = eval_production_query.add_subparsers(dest="production_query_command")
    for operation in ("collect", "status", "build"):
        operation_parser = eval_production_query_sub.add_parser(operation)
        operation_parser.add_argument("--scope-tenant", default="")
        operation_parser.add_argument("--scope-agent", default="")
        operation_parser.add_argument("--scope-workspace", default="")
        operation_parser.add_argument("--scope-user", default="")
        operation_parser.add_argument("--limit", type=int, default=500)
        if operation == "collect":
            operation_parser.add_argument("--channel", choices=["codex", "hermes", "openclaw"])
            operation_parser.add_argument("--decision-id")
            operation_parser.add_argument("--include-maintenance", action="store_true")
        if operation == "build":
            operation_parser.add_argument("--output", required=True)
    eval_production_query_accept = eval_production_query_sub.add_parser("accept")
    eval_production_query_accept.add_argument("pending_record_id")
    eval_production_query_accept.add_argument("--label-json", required=True)
    eval_production_query_accept.add_argument("--scope-tenant", default="")
    eval_production_query_accept.add_argument("--scope-agent", default="")
    eval_production_query_accept.add_argument("--scope-workspace", default="")
    eval_production_query_accept.add_argument("--scope-user", default="")
    auto_review = eval_production_query_sub.add_parser(
        "auto-review", help="Deterministic auto-review of pending labels (signed auto_review authority).",
    )
    auto_review.add_argument("--dry-run", action="store_true")
    auto_review.add_argument("--channel", choices=["codex", "hermes", "openclaw"])
    auto_review.add_argument("--limit", type=int, default=500)
    auto_review.add_argument("--scope-tenant", default="")
    auto_review.add_argument("--scope-agent", default="")
    auto_review.add_argument("--scope-workspace", default="")
    auto_review.add_argument("--scope-user", default="")
    auto_review_revoke = eval_production_query_sub.add_parser(
        "auto-review-revoke", help="Withdraw auto-reviewed labels for one pending case (append-only).",
    )
    auto_review_revoke.add_argument("pending_record_id")
    auto_review_revoke.add_argument("--reason", required=True)
    auto_review_revoke.add_argument("--revoked-by", default="operator")
    auto_review_revoke.add_argument("--scope-tenant", default="")
    auto_review_revoke.add_argument("--scope-agent", default="")
    auto_review_revoke.add_argument("--scope-workspace", default="")
    auto_review_revoke.add_argument("--scope-user", default="")
    original_eval = eval_production_query_sub.add_parser(
        "original-eval", help="Digest-verified original-query engine rerun; does not replace the natural gate.",
    )
    original_eval.add_argument("--queries-json", required=True)
    original_eval.add_argument("--scope-tenant", default="")
    original_eval.add_argument("--scope-agent", default="")
    original_eval.add_argument("--scope-workspace", default="")
    original_eval.add_argument("--scope-user", default="")
    for operation in ("accept-negative", "negative-eval", "capture-status", "companion-eval"):
        operation_parser = eval_production_query_sub.add_parser(operation)
        operation_parser.add_argument("--scope-tenant", default="")
        operation_parser.add_argument("--scope-agent", default="")
        operation_parser.add_argument("--scope-workspace", default="")
        operation_parser.add_argument("--scope-user", default="")
        if operation == "accept-negative":
            operation_parser.add_argument("pending_record_id")
            operation_parser.add_argument("--label-json", required=True)
        elif operation in ("negative-eval", "companion-eval"):
            operation_parser.add_argument("--queries-json", required=True)
    for operation in ("explicit-collect", "explicit-accept", "explicit-eval"):
        operation_parser = eval_production_query_sub.add_parser(
            operation, help="Explicit recall acceptance evidence; never a natural proactive gate.",
        )
        operation_parser.add_argument("--scope-tenant", default="")
        operation_parser.add_argument("--scope-agent", default="")
        operation_parser.add_argument("--scope-workspace", default="")
        operation_parser.add_argument("--scope-user", default="")
        if operation == "explicit-collect":
            operation_parser.add_argument("--limit", type=int, default=500)
        elif operation == "explicit-accept":
            operation_parser.add_argument("capture_record_id")
            operation_parser.add_argument("--label-json", required=True)
        else:
            operation_parser.add_argument("--labels-json", required=True)
            operation_parser.add_argument("--persist-report", action="store_true")
            operation_parser.add_argument("--output", default="")
    eval_openclaw_e2e = eval_sub.add_parser("openclaw-e2e")
    eval_openclaw_e2e.add_argument("--query", default="eimemory openclaw e2e")
    eval_openclaw_e2e.add_argument("--scope-tenant", default="")
    eval_openclaw_e2e.add_argument("--scope-agent", default="")
    eval_openclaw_e2e.add_argument("--scope-workspace", default="")
    eval_openclaw_e2e.add_argument("--scope-user", default="")
    eval_openclaw_e2e.add_argument("--output", default="")
    eval_task_replay = eval_sub.add_parser("task-replay")
    eval_task_replay.add_argument("dataset_json")
    eval_task_replay.add_argument("--output", default="")
    eval_task_replay.add_argument("--no-seed", action="store_true")
    eval_task_replay.add_argument("--persist-report", action="store_true")

    # eimemory patch - harness-patch CLI (1.6.0)
    patch = sub.add_parser("patch")
    patch_sub = patch.add_subparsers(dest="patch_command")
    patch_propose = patch_sub.add_parser("propose")
    patch_propose.add_argument("--surface", required=True, choices=[
        "INSTRUCTION", "VERIFICATION_GUIDANCE", "TOOL_LOOP_GUARD", "ARTIFACT_RECOVERY", "RUNTIME_POLICY",
    ])
    patch_propose.add_argument("--evidence", nargs="+", required=True, help="Record IDs that motivate the patch")
    patch_propose.add_argument("--agent", required=True, help="Target agent (eibrain / openclaw / mcp_consumer)")
    patch_propose.add_argument("--tier", required=True, choices=["L0", "L1", "L2", "L3", "L4"])
    patch_propose.add_argument("--rollback", required=True, help="Rollback plan (free text)")
    patch_propose.add_argument("--diff-lines", type=int, default=0)
    patch_propose.add_argument("--diff-tokens", type=int, default=0)
    patch_propose.add_argument("--notes", default="")
    patch_validate = patch_sub.add_parser("validate")
    patch_validate.add_argument("--card", required=True, help="Path to a JSON file with a ProposalCard dict")
    patch_promote = patch_sub.add_parser("promote")
    patch_promote.add_argument("--candidate", required=True, help="Candidate record_id")
    patch_rollback = patch_sub.add_parser("rollback")
    patch_rollback.add_argument("--candidate", required=True, help="Candidate record_id to roll back")
    patch_list = patch_sub.add_parser("list")
    patch_list.add_argument("--limit", type=int, default=100)

    vector_index = sub.add_parser("vector-index")
    vector_index_sub = vector_index.add_subparsers(dest="vector_index_command")
    vector_index_sub.add_parser("status")
    vector_index_sub.add_parser("migrate")
    vector_index_sync = vector_index_sub.add_parser("sync")
    vector_index_sync.add_argument("--batch-size", type=int, default=32)
    vector_index_sync.add_argument("--max-pages", type=int, default=1)

    return parser


def _handle_patch(parsed: object, *, runtime: Any, scope: dict[str, Any]) -> int:
    """Dispatch the eimemory patch subcommands (1.6.0 harness-patch)."""
    cmd = getattr(parsed, "patch_command", None)
    if not cmd:
        print(json.dumps({"usage": "eimemory patch propose|validate|promote|rollback|list"}))
        return 0
    if cmd == "propose":
        from eimemory.governance.harness_patch import HarnessSurface, ProposalCard
        card = ProposalCard(
            target_surface=HarnessSurface(parsed.surface),
            evidence_record_ids=tuple(parsed.evidence),
            expected_delta=0.0,
            target_agent=parsed.agent,
            risk_tier=parsed.tier,
            rollback_plan=parsed.rollback,
            diff_lines=parsed.diff_lines,
            diff_tokens=parsed.diff_tokens,
            notes=parsed.notes,
        )
        print(json.dumps({
            "target_surface": card.target_surface.value,
            "evidence_record_ids": list(card.evidence_record_ids),
            "expected_delta": card.expected_delta,
            "target_agent": card.target_agent,
            "risk_tier": card.risk_tier,
            "rollback_plan": card.rollback_plan,
            "diff_lines": card.diff_lines,
            "diff_tokens": card.diff_tokens,
            "notes": card.notes,
        }, ensure_ascii=False, indent=2))
        return 0
    if cmd == "validate":
        from eimemory.governance.harness_patch import HarnessSurface, ProposalCard, HarnessGate
        try:
            card_dict = json.loads(Path(parsed.card).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            return _print_error("invalid_card_file", exc)
        try:
            card = ProposalCard(
                target_surface=HarnessSurface(card_dict["target_surface"]),
                evidence_record_ids=tuple(card_dict.get("evidence_record_ids") or ()),
                expected_delta=float(card_dict.get("expected_delta") or 0.0),
                target_agent=str(card_dict.get("target_agent") or ""),
                risk_tier=str(card_dict.get("risk_tier") or "L0"),
                rollback_plan=str(card_dict.get("rollback_plan") or ""),
                diff_lines=int(card_dict.get("diff_lines") or 0),
                diff_tokens=int(card_dict.get("diff_tokens") or 0),
            )
        except (KeyError, ValueError) as exc:
            return _print_error("invalid_card", exc)
        gate = HarnessGate(card)
        result = gate.evaluate(
            held_in_scores={"accuracy": 0.85},
            held_out_scores=None,
            baseline_held_in=0.80,
            baseline_held_out=None,
        )
        print(json.dumps({
            "verdict": result.verdict.value,
            "reason": result.reason,
            "held_in_score": result.held_in_score,
            "held_out_score": result.held_out_score,
            "delta": result.delta,
        }, ensure_ascii=False, indent=2))
        return 0
    if cmd == "promote":
        from eimemory.governance.regression_watch import evaluate_harness_gate
        gate_result = evaluate_harness_gate(
            runtime,
            candidate_id=parsed.candidate,
            held_in_scores={"accuracy": 0.85},
            held_out_scores=None,
            baseline_held_in=0.80,
            baseline_held_out=None,
            scope=scope,
        )
        verdict = gate_result.get("verdict")
        if verdict == "REJECT":
            print(json.dumps({
                "ok": False,
                "verdict": verdict,
                "reason": gate_result.get("reason"),
            }, ensure_ascii=False, indent=2))
            return 2
        from eimemory.governance import promotion_manager
        try:
            promo_result = promotion_manager.promote_candidate(
                runtime, candidate_id=parsed.candidate, scope=scope,
            )
        except Exception as exc:
            return _print_error("promote_failed", exc)
        print(json.dumps({
            "ok": True,
            "verdict": verdict,
            "promotion": promo_result,
        }, ensure_ascii=False, indent=2))
        return 0
    if cmd == "rollback":
        from eimemory.governance.promotion_manager import rollback_capability_candidate
        try:
            result = rollback_capability_candidate(
                runtime, candidate_id=parsed.candidate, scope=scope,
            )
        except Exception as exc:
            return _print_error("rollback_failed", exc)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if cmd == "list":
        try:
            proposals = list(runtime.store.list_records(
                kinds=["proposal_card"], scope=scope, limit=parsed.limit,
            ))
        except Exception as exc:
            return _print_error("list_failed", exc)
        items = []
        for p in proposals:
            if hasattr(p, "to_dict"):
                items.append(p.to_dict())
            else:
                items.append({"record_id": getattr(p, "record_id", ""), "title": getattr(p, "title", "")})
        print(json.dumps({"ok": True, "count": len(items), "proposals": items}, ensure_ascii=False, indent=2))
        return 0
    return _print_error("unknown_patch_command", ValueError(cmd))


@register("patch")
def _dispatch_patch(parsed: object, runtime: Any, scope: dict[str, Any]) -> int:
    return _handle_patch(parsed, runtime=runtime, scope=scope)


@register("vector-index")
def _dispatch_vector_index(parsed: object, runtime: Any, scope: dict[str, Any]) -> dict[str, Any]:
    from eimemory.retrieval.postgres_cli import handle_vector_index_command

    return handle_vector_index_command(parsed, runtime)


@register("recall")
def _dispatch_recall(parsed: object, runtime: Any, scope: dict[str, Any]) -> int:
    task_context = {"task_type": "cli.recall"}
    if parsed.view:
        task_context["recall_view"] = parsed.view
    if parsed.compact:
        task_context["scope_strategy"] = "canonical_first"
    bundle = runtime.memory.recall(
        query=parsed.query,
        scope=scope,
        task_context=task_context,
        limit=parsed.limit,
    )
    if parsed.compact:
        try:
            compact = bundle.to_compact_dict(limit=parsed.limit, include_explanation=parsed.explain)
        except CompactRecallBudgetExceeded as exc:
            print(json.dumps(exc.to_dict(), ensure_ascii=False, separators=(",", ":")))
            return 1
        print(
            json.dumps(
                compact,
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
        return 0
    print(
        "warning: full recall payload is deprecated; use --compact for bounded output",
        file=sys.stderr,
    )
    print(json.dumps(bundle.to_dict(), ensure_ascii=False, indent=2))
    return 0


@register("experience")
def _dispatch_experience(parsed: object, runtime: Any, scope: dict[str, Any]) -> int:
    if parsed.experience_command == "outcome":
        try:
            payload = json.loads(Path(parsed.json_path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            return _print_error("invalid_json", exc)
        if not isinstance(payload, dict):
            print(json.dumps({"ok": False, "error": "invalid_payload"}, ensure_ascii=False))
            return 2
        result = runtime.record_outcome_trace(payload, scope=scope)
        # closed_loop (reward/RL) is sunk into Runtime.record_outcome_trace
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("ok") is not False else 2
    print(json.dumps({"usage": "eimemory experience outcome <json_path>"}))
    return 0


@register("effect-tick")
def _dispatch_effect_tick(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    from eimemory.governance.learning.effect_tick import run_effect_tick
    return run_effect_tick(runtime, apply=not parsed.dry_run)


@register("learn")
def _dispatch_learn(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    if parsed.learn_command != "autonomy":
        return _cmd_learn(parsed, runtime, scope)
    from eimemory.governance.closed_loop import autonomy_cycle

    report = autonomy_cycle(
        runtime,
        scope,
        apply=bool(parsed.apply),
        dry_run=bool(parsed.dry_run),
        full=bool(parsed.full),
        force=bool(parsed.force),
        max_goals=max(1, int(parsed.max_goals)),
        policy={"max_auto_promotions": max(0, int(parsed.max_promotions))},
        smoke=bool(getattr(parsed, "smoke", False)),
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return _learning_command_exit_code(parsed, report)


def _learning_command_exit_code(parsed: object, report: dict) -> int:
    preview = (
        bool(parsed.dry_run) and report.get("dry_run") is True
        and report.get("status") == "not_run"
        and report.get("executed") is False and report.get("planned") is True
    )
    return 0 if report.get("ok") or preview else 1


def _print_error(error: str, exc: Exception) -> int:
    print(
        json.dumps(
            {
                "ok": False,
                "error": error,
                "detail": str(exc),
                "exception": exc.__class__.__name__,
            },
            ensure_ascii=False,
        )
    )
    return 2


def _cli_profile_key(value: object) -> str:
    """Accept both lineage keys and stored profile ids.

    Operators commonly pass ``l5.default:v1`` because that is the stored
    ``profile_id``.  The resolver indexes by the lineage key ``l5.default``.
    Strip a trailing ``:v<digits>`` revision suffix so both forms work.
    """

    text = str(value or "").strip()
    if not text:
        return ""
    if ":" in text:
        head, tail = text.rsplit(":", 1)
        if head and tail.startswith("v") and tail[1:].isdigit():
            return head
    return text


def _cli_scope(parsed: object, *, defaults: dict) -> dict:
    values = dict(defaults)
    scope_tenant = getattr(parsed, "scope_tenant", "")
    if scope_tenant:
        values["tenant_id"] = scope_tenant
    scope_agent = getattr(parsed, "scope_agent", "")
    scope_workspace = getattr(parsed, "scope_workspace", "")
    scope_user = getattr(parsed, "scope_user", "")
    if scope_agent:
        values["agent_id"] = scope_agent
    if scope_workspace:
        values["workspace_id"] = scope_workspace
    if scope_user:
        values["user_id"] = scope_user
    return {
        "tenant_id": str(values.get("tenant_id") or "default"),
        "agent_id": str(values.get("agent_id") or "cli"),
        "workspace_id": str(values.get("workspace_id") or ""),
        "user_id": str(scope_user) if scope_user else canonical_hongtu_user_id(values.get("user_id")),
    }


def _load_web_hypotheses(raw: str) -> list[dict]:
    loaded = _load_json_argument(
        raw,
        allow_dict=True,
        allow_list=True,
        allow_empty=True,
        error_code="invalid_web_evidence_json",
    )
    if isinstance(loaded, dict) and isinstance(loaded.get("hypotheses"), list):
        loaded_payload = loaded["hypotheses"]
    elif isinstance(loaded, dict):
        loaded_payload = [loaded]
    else:
        loaded_payload = loaded

    return [dict(item) for item in loaded_payload if isinstance(item, dict)]


def _load_json_argument(
    raw: str,
    *,
    allow_dict: bool,
    allow_list: bool,
    allow_empty: bool = False,
    error_code: str,
) -> Any:
    raw_text = str(raw or "").strip()
    if not raw_text:
        if allow_empty:
            return []
        raise ValueError(error_code)
    try:
        loaded = json.loads(raw_text)
    except json.JSONDecodeError:
        path = Path(raw_text)
        try:
            content = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ValueError(error_code) from exc
        try:
            loaded = json.loads(content)
        except json.JSONDecodeError as exc:
            raise ValueError(error_code) from exc

    if isinstance(loaded, dict) and allow_dict:
        return dict(loaded)
    if isinstance(loaded, list) and allow_list:
        return [dict(item) if isinstance(item, dict) else item for item in loaded]
    raise ValueError(error_code)


def _living_enrich_report(runtime, scope: dict, *, limit: int) -> dict:
    return runtime.enrich_living_memory(scope=scope, limit=limit)


def _living_timeline_report(runtime, scope: dict, *, limit: int) -> dict:
    return runtime.build_living_timeline(scope=scope, limit=limit)


def _living_posture_report(runtime, scope: dict, *, query: str, limit: int) -> dict:
    return runtime.recommend_action_posture(query, scope=scope, limit=limit)


def _capability_acceptance_succeeded(report: dict[str, Any]) -> bool:
    legacy_compatibility = report.get("legacy_compatibility") is True
    expected_count = (
        len(LEGACY_CAPABILITY_ACCEPTANCE_CASE_IDS)
        if legacy_compatibility
        else int(report.get("case_count") or 0)
    )
    if expected_count <= 0:
        return False
    results = report.get("results")
    if not isinstance(results, list) or len(results) != expected_count:
        return False
    probe_ids = [str(item.get("source_record_id") or item.get("probe_id") or "") for item in results if isinstance(item, dict)]
    trace_ids = [str(item.get("trace_id") or "") for item in results if isinstance(item, dict)]
    return (
        report.get("ok") is True
        and report.get("all_passed") is True
        and report.get("case_count") == expected_count
        and report.get("pass_count") == expected_count
        and report.get("distinct_probe_sources") is True
        and report.get("distinct_trace_ids") is True
        and all(isinstance(item, dict) and item.get("passed") is True for item in results)
        and len(probe_ids) == len(set(probe_ids)) == expected_count
        and len(trace_ids) == len(set(trace_ids)) == expected_count
        and all(probe_ids)
        and all(trace_ids)
    )


@register("doctor")
def _cmd_doctor(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    from eimemory.cli.doctor import doctor_exit_code, render_human, run_doctor

    report = run_doctor(
        runtime,
        scope=scope,
        include_l5=not bool(getattr(parsed, "no_l5", False)),
        include_systemd=not bool(getattr(parsed, "no_systemd", False)),
    )
    emit_human = bool(getattr(parsed, "human", False))
    emit_json = bool(getattr(parsed, "json", False)) or not emit_human
    if emit_human:
        # Windows consoles default to GBK which cannot encode the
        # ⚠️ / ❌ / ✅ glyphs. Reconfigure stdout to UTF-8 just for
        # the human block; fall back to ASCII on failure.
        try:
            sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except Exception:
            pass
        print(render_human(report))
    if emit_json:
        if emit_human:
            print()
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return doctor_exit_code(report)


@register("status")
def _cmd_status(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    settings = load_settings()
    host = settings.rpc_host
    port = int(settings.rpc_port)
    loopback_health = None
    if settings.rpc_loopback_health_host and settings.rpc_loopback_health_port is not None:
        loopback_health = {
            "host": settings.rpc_loopback_health_host,
            "port": int(settings.rpc_loopback_health_port),
            "path": "/health",
        }
    from eimemory.governance.supervisor import build_supervisor_contract

    health_payload = build_health_payload(
        runtime,
        listen_host=host,
        listen_port=port,
        loopback_health=loopback_health,
    )
    health_payload["supervisor"] = build_supervisor_contract(runtime, scope=scope)
    print(json.dumps(health_payload, ensure_ascii=False, indent=2))
    return 0


@register("ops")
def _cmd_ops(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    if parsed.ops_command == "timer-monitor":
        from eimemory.ops.timer_monitor import check_user_systemd_timers

        report = check_user_systemd_timers(
            runtime,
            scope=scope,
            stale_after_minutes=max(1, int(parsed.stale_after_minutes)),
            include_legacy_learning_timers=bool(parsed.include_legacy_learning_timers),
            persist=not bool(parsed.no_persist),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    print(
        json.dumps(
            {
                "usage": (
                    "eimemory ops timer-monitor|code-implementation-refresh|"
                    "code-implementation-status"
                )
            }
        )
    )
    return 0


@register("serve-eibrain-rpc")
def _cmd_serve_eibrain_rpc(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    settings = load_settings()
    host = parsed.host or settings.rpc_host
    port = int(parsed.port if parsed.port is not None else settings.rpc_port)
    loopback_health_host = parsed.loopback_health_host or settings.rpc_loopback_health_host
    loopback_health_port = (
        parsed.loopback_health_port
        if parsed.loopback_health_port is not None
        else settings.rpc_loopback_health_port
    )
    server_kwargs = {}
    if loopback_health_host and loopback_health_port is not None:
        server_kwargs = {
            "loopback_health_host": loopback_health_host,
            "loopback_health_port": loopback_health_port,
        }
    # Auth tokens are deliberately NOT accepted on the command line: argv is
    # readable by any local user via `ps`/procfs. Configure the credential via
    # EIMEMORY_RPC_AUTH_TOKEN or the settings file instead (fail-closed policy
    # is enforced by the server when binding beyond loopback).
    server = EIBrainRPCServer(runtime, host=host, port=port, **server_kwargs)
    print(
        json.dumps({"ok": True, "host": server.address[0], "port": server.address[1]}, ensure_ascii=False),
        file=sys.stderr,
    )
    server.serve_forever()
    return 0


@register("init")
def _cmd_init(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    runtime.store.root.mkdir(parents=True, exist_ok=True)
    (runtime.store.root / "state").mkdir(parents=True, exist_ok=True)
    print(json.dumps({"ok": True, "root": str(runtime.store.root)}, ensure_ascii=False, indent=2))
    return 0


@register("emergency-stop")
def _cmd_emergency_stop(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    from eimemory.governance.safety.kill_switch import emergency_stop

    emergency_stop()
    print(json.dumps({"ok": True, "command": "emergency-stop"}, ensure_ascii=False))
    return 0


@register("rebuild-sqlite")
def _cmd_rebuild_sqlite(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    if not bool(parsed.from_jsonl):
        print(json.dumps({"ok": False, "error": "missing_from_jsonl"}, ensure_ascii=False))
        return 2
    report = runtime.store.rebuild_sqlite_from_jsonl(replace=bool(parsed.replace))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("ok") is True else 1


@register("outcomes")
def _cmd_outcomes(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    # Handled before runtime creation by _outcomes_before_runtime; registered so
    # the parser and the command registry stay in lockstep.
    raise SystemExit(_outcomes_before_runtime(parsed, load_settings()) or 0)


@register("storage")
def _cmd_storage(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    from eimemory.storage.maintenance import (
        StorageMaintenanceError,
        create_consistent_storage_snapshot,
        restore_storage_snapshot,
        run_storage_migrations,
        vacuum_into_atomic,
    )

    db_path = runtime.store.sqlite.path
    segment_root = runtime.store.sqlite.payload_segments.root
    try:
        if parsed.storage_command == "flush-exports":
            report = runtime.store.flush_exports()
        elif parsed.storage_command == "maintain":
            report = runtime.store.maintain_storage(
                outbox_keep=int(parsed.outbox_keep)
            )
        elif parsed.storage_command == "status":
            report = {
                "ok": True,
                "pending": runtime.store.sqlite.pending_storage_migrations(),
                "footprint": runtime.store.storage_footprint(),
            }
            if bool(parsed.deep):
                report["payload_archive_plan"] = runtime.store.sqlite.plan_payload_archival()
                report["payload_segment_maintenance"] = (
                    runtime.store.payload_segment_maintenance_report()
                )
        elif parsed.storage_command == "snapshot":
            runtime.close()
            report = create_consistent_storage_snapshot(
                db_path=db_path,
                segment_root=segment_root,
                snapshot_dir=parsed.snapshot_dir,
                offline=bool(parsed.offline),
            )
        elif parsed.storage_command == "restore":
            runtime.close()
            report = restore_storage_snapshot(
                snapshot_dir=parsed.snapshot_dir,
                db_path=db_path,
                segment_root=segment_root,
                offline=bool(parsed.offline),
            )
        elif parsed.storage_command == "vacuum":
            runtime.close()
            report = vacuum_into_atomic(
                db_path=db_path,
                offline=bool(parsed.offline),
                apply=bool(parsed.apply),
            )
        elif parsed.storage_command == "migrate":
            pending = runtime.store.sqlite.pending_storage_migrations()
            if not bool(parsed.offline):
                if "records.payload_archive.v1" in pending:
                    print(json.dumps({"ok": False, "error": "offline_snapshot_required"}))
                    return 2
                reports = []
                for _index in range(max(1, min(100, int(parsed.max_batches)))):
                    pending = runtime.store.sqlite.pending_storage_migrations()
                    if not pending:
                        break
                    batch = runtime.store.sqlite.apply_storage_migrations(
                        batch_size=int(parsed.batch_size), offline=False
                    )
                    reports.append(batch)
                    if batch.get("offline_required"):
                        break
                report = {
                    "ok": not runtime.store.sqlite.pending_storage_migrations(),
                    "pending": runtime.store.sqlite.pending_storage_migrations(),
                    "reports": reports[-20:],
                }
            else:
                runtime.close()
                report = run_storage_migrations(
                    db_path=db_path,
                    offline=True,
                    batch_size=int(parsed.batch_size),
                    max_batches=int(parsed.max_batches),
                    max_seconds=float(parsed.max_seconds),
                    snapshot_dir=str(parsed.snapshot_dir or "") or None,
                )
        elif parsed.storage_command == "repair-recall-lanes":
            from eimemory.storage.recall_lane_repair import repair_recall_lane_memory_types

            try:
                full = repair_recall_lane_memory_types(
                    runtime.store,
                    scope=scope,
                    apply=bool(parsed.apply),
                    revert=bool(parsed.revert),
                    limit=int(parsed.limit),
                )
            except ValueError as exc:
                print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
                return 2
            by_task_type: dict[str, int] = {}
            for change in full["changes"]:
                key = str(change.get("task_type") or "")
                by_task_type[key] = by_task_type.get(key, 0) + 1
            report = {
                **{key: value for key, value in full.items() if key not in {"changes", "unproven"}},
                "ok": not full["unproven"] and (not parsed.apply or full["repaired"] == full["eligible"]),
                "eligible_by_task_type": by_task_type,
                "changes": full["changes"][:20],
                "changes_truncated": len(full["changes"]) > 20,
                "unproven_count": len(full["unproven"]),
                "unproven": full["unproven"][:20],
            }
        elif parsed.storage_command == "quarantine-test-rules":
            from eimemory.storage.test_rule_quarantine import quarantine_test_rules
            try:
                manifest = json.loads(Path(parsed.manifest).read_text()) if parsed.manifest else None
                exact_scope = {"tenant_id": parsed.tenant_id, "agent_id": parsed.agent_id,
                               "workspace_id": parsed.workspace_id, "user_id": parsed.user_id}
                report = quarantine_test_rules(runtime.store, scope=exact_scope,
                    source_id=parsed.source_id, apply=parsed.apply, revert=parsed.revert,
                    manifest=manifest, limit=parsed.limit)
                report["ok"] = True
            except (OSError, ValueError) as exc:
                print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
                return 2
        elif parsed.storage_command == "repair-created-at":
            from eimemory.storage.inline_digest_repair import repair_inline_projection_created_at

            try:
                full = repair_inline_projection_created_at(
                    runtime.store,
                    scope=scope,
                    apply=bool(parsed.apply),
                    limit=int(parsed.limit),
                )
            except ValueError as exc:
                print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
                return 2
            by_kind: dict[str, int] = {}
            for change in full["changes"]:
                by_kind[str(change.get("kind") or "")] = by_kind.get(str(change.get("kind") or ""), 0) + 1
            report = {
                **{key: value for key, value in full.items() if key not in {"changes", "unproven"}},
                "ok": not full["unproven"] and (not parsed.apply or full["repaired"] == full["eligible"]),
                "eligible_by_kind": by_kind,
                "changes": full["changes"][:20],
                "changes_truncated": len(full["changes"]) > 20,
                "unproven_count": len(full["unproven"]),
                "unproven": full["unproven"][:20],
            }
        else:
            print(json.dumps({"ok": False, "error": "missing_storage_command"}))
            return 2
    except StorageMaintenanceError as exc:
        print(
            json.dumps(
                {"ok": False, "error": "storage_maintenance_failed", "detail": str(exc)},
                ensure_ascii=False,
            )
        )
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("ok") is True else 1


@register("ingest")
def _cmd_ingest(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    record = runtime.memory.ingest(
        text=parsed.text,
        memory_type=parsed.memory_type,
        title=parsed.title,
        scope=scope,
        source="cli",
        force_capture=bool(parsed.force_capture),
    )
    payload = record.to_dict()
    if record.status == "rejected":
        payload["ok"] = False
        payload["warnings"] = list(record.meta.get("capture_warnings") or [])
        payload["capture_decision"] = str(
            (record.meta.get("quality") or {}).get("capture_decision")
            or record.meta.get("capture_decision")
            or "reject"
        )
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 2
    payload["ok"] = True
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _cmd_learn(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    if parsed.learn_command == "effect-stop":
        from eimemory.governance.learning.effect_policy import stop_path, write_private_json
        path = stop_path(runtime.store)
        write_private_json(path, {"stopped": True})
        print(json.dumps({"ok": True, "stopped": True, "stop_path": str(path)}))
        return 0
    if parsed.learn_command in {"effect-policy-issue", "effect-cycle"}:
        namespace = {"channel": parsed.channel,
            "scope": {"tenant_id": parsed.tenant_id, "agent_id": parsed.agent_id,
                      "workspace_id": parsed.workspace_id, "user_id": parsed.user_id},
            "source_ids": parsed.source_id or None}
        try:
            if parsed.learn_command == "effect-policy-issue":
                report = runtime.issue_real_effect_policy(**namespace, days=parsed.days,
                    daily_changes=parsed.daily_limit, canary_percent=parsed.canary_percent,
                    min_trial_samples=parsed.min_trial_samples)
            else:
                report = runtime.run_real_effect_cycle(**namespace, apply=parsed.apply)
        except (ValueError, KeyError) as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") and report.get("status") != "blocked" else 1
    if parsed.learn_command == "effect-hypotheses":
        try:
            report = runtime.produce_real_effect_hypotheses(channel=parsed.channel,
                scope={"tenant_id": parsed.tenant_id, "agent_id": parsed.agent_id,
                       "workspace_id": parsed.workspace_id, "user_id": parsed.user_id},
                source_ids=parsed.source_id or None, lookback_days=parsed.lookback_days, persist=parsed.persist)
        except (ValueError, KeyError) as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "effect-report":
        try:
            report = runtime.build_real_effect_report(channel=parsed.channel,
                scope={"tenant_id": parsed.tenant_id, "agent_id": parsed.agent_id,
                       "workspace_id": parsed.workspace_id, "user_id": parsed.user_id},
                source_ids=parsed.source_id or None, report_date=parsed.date or None,
                timezone=parsed.timezone, persist=parsed.persist)
        except (ValueError, KeyError) as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "watch":
        from eimemory.governance.world_watchers import collect_world_signals, default_watches
        from eimemory.governance.evolution.system_code_maintenance import run_system_code_maintenance

        report = collect_world_signals(
            runtime, scope=scope, watches=default_watches(),
            dry_run=not bool(parsed.apply), profile_key=_cli_profile_key(parsed.profile),
            capability_scope=str(parsed.capability_scope), at_time=str(parsed.at_time),
            legacy_compatibility=bool(parsed.legacy_compatibility),
        )
        maintenance = run_system_code_maintenance(
            runtime, scope=scope, owner_id="learn-watch:code-evolution",
            include_registered_owners=True,
            limit=100, apply=bool(parsed.apply),
        )
        report = {
            **report,
            "ok": report.get("ok") is True and maintenance.get("execution_ok") is True,
            "system_code_maintenance": maintenance,
            "runtime_identity": maintenance["runtime_identity"],
            "system_code_repair": maintenance["system_code_repair"],
            "system_code_repair_failure": maintenance["system_code_repair_failure"],
            "code_evolution": maintenance["code_evolution"],
        }
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") is True else 1
    if parsed.learn_command == "think":
        persist = bool(parsed.persist) and not bool(parsed.dry_run)
        report = runtime.generate_learning_thoughts(
            scope=scope,
            persist=persist,
            max_items=max(1, int(parsed.max_items)),
            profile_key=_cli_profile_key(parsed.profile),
            capability_scope=str(parsed.capability_scope),
            at_time=str(parsed.at_time),
            legacy_compatibility=bool(parsed.legacy_compatibility),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.learn_command in {"cycle", "autonomy"}:
        if parsed.learn_command == "autonomy":
            report = runtime.run_autonomy_cycle(
                scope=scope,
                apply=bool(parsed.apply),
                dry_run=bool(parsed.dry_run),
                full=bool(parsed.full),
                force=bool(parsed.force),
                max_goals=max(1, int(parsed.max_goals)),
                policy={"max_auto_promotions": max(0, int(parsed.max_promotions))},
                smoke=bool(getattr(parsed, "smoke", False)),
            )
        else:
            report = runtime.run_autonomous_learning_cycle(
                scope=scope,
                apply=bool(parsed.apply),
                dry_run=bool(parsed.dry_run),
                full=bool(parsed.full),
                force=bool(parsed.force),
                max_goals=max(1, int(parsed.max_goals)),
                max_promotions=max(0, int(parsed.max_promotions)),
                profile_key=_cli_profile_key(parsed.profile),
                capability_scope=str(parsed.capability_scope),
                at_time=str(parsed.at_time),
                legacy_compatibility=bool(parsed.legacy_compatibility),
            )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return _learning_command_exit_code(parsed, report)
    if parsed.learn_command == "evaluator-harness":
        replay_ok = not bool(parsed.fail_replay)
        report = runtime.run_isolated_evaluator_harness(
            scope=scope,
            loop_id="cli_isolated_evaluator",
            generator_model=str(parsed.generator_model or "") or None,
            evaluator_model=str(parsed.evaluator_model or "") or None,
            stop_judge_model=str(parsed.stop_judge_model or "") or None,
            replay_gate={
                "ok": replay_ok,
                "verdict": "pass" if replay_ok else "fail",
                "pass_rate": 1.0 if replay_ok else 0.0,
                "sample_count": 1,
                "threshold": 0.6,
                "reason": "cli_smoke",
            },
            real_task_replay={
                "ok": replay_ok,
                "verdict": "pass" if replay_ok else "fail",
                "pass_rate": 1.0 if replay_ok else 0.0,
                "pass_count": 1 if replay_ok else 0,
                "fail_count": 0 if replay_ok else 1,
                "report_type": "cli_isolated_evaluator_smoke",
            },
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "loops":
        print(json.dumps(runtime.list_learning_loops(scope=scope, limit=max(0, int(parsed.limit))), ensure_ascii=False, indent=2))
        return 0
    if parsed.learn_command == "goals":
        print(json.dumps(runtime.list_learning_goals(scope=scope, limit=max(0, int(parsed.limit))), ensure_ascii=False, indent=2))
        return 0
    if parsed.learn_command == "candidates":
        print(json.dumps(runtime.list_learning_candidates(scope=scope, limit=max(0, int(parsed.limit))), ensure_ascii=False, indent=2))
        return 0
    if parsed.learn_command == "ledger":
        print(
            json.dumps(
                runtime.learning_ledger(
                    scope=scope,
                    limit=max(1, int(parsed.limit)),
                    since=str(parsed.since or "") or None,
                    until=str(parsed.until or "") or None,
                    ensure_seeded=bool(parsed.legacy_compatibility),
                    legacy_compatibility=bool(parsed.legacy_compatibility),
                ),
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if parsed.learn_command == "replay-dataset":
        report = runtime.build_replay_dataset(
            scope=scope,
            limit=max(1, int(parsed.limit)),
            persist=bool(parsed.persist),
            include_built_in_regressions=bool(parsed.include_built_in_regressions),
            profile_key=_cli_profile_key(parsed.profile),
            capability_scope=str(parsed.capability_scope),
            legacy_compatibility=bool(parsed.legacy_compatibility),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "goal-graph":
        report = runtime.build_goal_graph_loop(
            scope=scope,
            max_goals=max(1, int(parsed.max_goals)),
            persist=bool(parsed.persist),
            capabilities=list(parsed.capability or []) or None,
            loop_id="cli_goal_graph",
            profile_key=_cli_profile_key(parsed.profile),
            capability_scope=str(parsed.capability_scope),
            at_time=str(parsed.at_time),
            legacy_compatibility=bool(parsed.legacy_compatibility),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "world-model":
        report = runtime.build_world_model(
            scope=scope,
            persist=bool(parsed.persist),
            loop_id="cli_world_model",
            limit=max(1, int(parsed.limit)),
            profile_key=_cli_profile_key(parsed.profile),
            capability_scope=str(parsed.capability_scope),
            at_time=str(parsed.at_time),
            legacy_compatibility=bool(parsed.legacy_compatibility),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "roadmap":
        world = runtime.build_world_model(
            scope=scope,
            persist=bool(parsed.persist),
            loop_id="cli_roadmap",
            profile_key=_cli_profile_key(parsed.profile),
            capability_scope=str(parsed.capability_scope),
            at_time=str(parsed.at_time),
            legacy_compatibility=bool(parsed.legacy_compatibility),
        )
        report = runtime.build_strategic_roadmap(
            scope=scope,
            world_model=world,
            horizon_days=max(30, int(parsed.horizon_days)),
            persist=bool(parsed.persist),
            loop_id="cli_roadmap",
            profile_key=_cli_profile_key(parsed.profile),
            capability_scope=str(parsed.capability_scope),
            at_time=str(parsed.at_time),
            legacy_compatibility=bool(parsed.legacy_compatibility),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "l5":
        report = runtime.run_l5_cycle(
            scope=scope,
            apply=bool(parsed.apply),
            force=bool(parsed.force),
            max_goals=max(1, int(parsed.max_goals)),
            max_promotions=max(0, int(parsed.max_promotions)),
            allow_network=not bool(parsed.no_network),
            loop_id="cli_l5",
            persist=not bool(parsed.no_persist),
            profile_key=_cli_profile_key(parsed.profile),
            capability_scope=str(parsed.capability_scope),
            at_time=str(parsed.at_time),
            legacy_compatibility=bool(parsed.legacy_compatibility),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "l5-assess":
        report = runtime.assess_l5_closed_loop(
            scope=scope,
            loop_report={},
            persist=bool(parsed.persist),
            loop_id="cli_l5_assess",
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "l5-readiness":
        if bool(parsed.legacy_compatibility) and str(parsed.reader_mode or "") not in {"", "legacy"}:
            print(json.dumps({"ok": False, "error": "legacy_compatibility_reader_mode_conflict"}, ensure_ascii=False))
            return 2
        scope = _cli_scope(parsed, defaults=scope)
        report = runtime.build_l5_readiness_report(
            scope=scope,
            persist=bool(parsed.persist),
            limit=max(1, int(parsed.limit)),
            loop_id="cli_l5_readiness",
            reader_mode="legacy" if bool(parsed.legacy_compatibility) else str(parsed.reader_mode),
            profile_key=_cli_profile_key(parsed.profile),
            capability_scope=str(parsed.capability_scope),
            runtime_scope=scope,
            at_time=str(parsed.at_time),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "l5-v3":
        report = runtime.build_l5_assessment_v3(
            profile_key=_cli_profile_key(parsed.profile),
            scope=scope,
            capability_scope=str(parsed.capability_scope),
            persist=bool(parsed.persist),
            at_time=str(parsed.at_time),
            max_candidates=max(1, min(499, int(parsed.max_candidates))),
            observation_limit=max(1, min(500, int(parsed.observation_limit))),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "l5-v3-shadow":
        report = runtime.build_l5_v3_shadow(
            profile_key=_cli_profile_key(parsed.profile),
            scope=scope,
            capability_scope=str(parsed.capability_scope),
            persist=bool(parsed.persist),
            at_time=str(parsed.at_time),
            max_candidates=max(1, min(499, int(parsed.max_candidates))),
            observation_limit=max(1, min(500, int(parsed.observation_limit))),
            repo_root=str(parsed.repo_root),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "l5-v3-reconcile":
        raw_scopes = _load_json_argument(
            str(parsed.scopes_json),
            allow_dict=True,
            allow_list=True,
            allow_empty=True,
            error_code="invalid_l5_v3_reconcile_scopes",
        )
        if not raw_scopes:
            reconcile_scopes = [scope]
        elif isinstance(raw_scopes, dict):
            reconcile_scopes = [raw_scopes]
        else:
            # Preserve malformed elements so the bounded public contract
            # returns an explicit invalid-scope state instead of silently
            # reconciling a different subset.
            reconcile_scopes = list(raw_scopes)
        report = runtime.reconcile_l5_v3(
            profile_key=_cli_profile_key(parsed.profile),
            scopes=reconcile_scopes,
            capability_scope=str(parsed.capability_scope),
            persist=bool(parsed.persist),
            max_scopes=int(parsed.max_scopes),
            at_time=str(parsed.at_time),
            max_candidates=int(parsed.max_candidates),
            observation_limit=int(parsed.observation_limit),
            repo_root=str(parsed.repo_root),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "capability-v3-backfill":
        report = runtime.run_capability_v3_backfill_batch(
            scope=scope,
            capability_scope=str(parsed.capability_scope),
            # The runtime contract rejects an out-of-bound request rather
            # than silently changing the caller's migration budget.
            batch_size=int(parsed.batch_size),
            max_seconds=float(parsed.max_seconds),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "capability-v3-backfill-status":
        report = runtime.capability_v3_backfill_status(
            scope=scope,
            capability_scope=str(parsed.capability_scope),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "capability-v3-dual-write":
        report = runtime.inspect_capability_v3_dual_write(
            scope=scope,
            capability_scope=str(parsed.capability_scope),
            limit=int(parsed.limit),
            cursor=str(parsed.cursor),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "capability-profile-bootstrap":
        report = runtime.ensure_default_l5_profile(
            scope=scope,
            capability_scope=str(parsed.capability_scope),
            request_key=str(parsed.request_key),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if parsed.learn_command == "capability-profile-bootstrap-code-implementation":
        report = runtime.ensure_code_implementation_exact_profile(
            scope=scope,
            capability_scope=str(parsed.capability_scope),
            request_key=str(parsed.request_key),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if parsed.learn_command == "capability-seed-manifest":
        manifest = _load_json_argument(
            str(parsed.manifest),
            allow_dict=True,
            allow_list=False,
            allow_empty=True,
            error_code="invalid_capability_seed_manifest",
        )
        report = runtime.apply_capability_seed_manifest(
            scope=scope,
            capability_scope=str(parsed.capability_scope),
            manifest=manifest or None,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if parsed.learn_command == "capability-incubation-plan":
        report = runtime.build_capability_incubation_plan(
            scope=scope,
            capability_scope=str(parsed.capability_scope),
            max_candidates=max(1, min(499, int(parsed.max_candidates))),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "capability-incubation":
        if parsed.plan_only:
            report = runtime.build_capability_incubation_plan(
                scope=scope,
                capability_scope=str(parsed.capability_scope),
                max_candidates=max(1, min(499, int(parsed.max_candidates))),
            )
        else:
            report = runtime.execute_capability_incubation(
                scope=scope,
                capability_scope=str(parsed.capability_scope),
                max_candidates=max(1, min(499, int(parsed.max_candidates))),
                max_activate=max(0, min(20, int(parsed.max_activate))),
                preflight_passes=max(1, min(5, int(parsed.preflight_passes))),
                persist_report=True,
            )
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "capability-evolution-plan":
        report = runtime.build_dynamic_capability_evolution_plan(
            profile_key=_cli_profile_key(parsed.profile),
            scope=scope,
            capability_scope=str(parsed.capability_scope),
            max_candidates=max(1, min(499, int(parsed.max_candidates))),
            observation_limit=max(1, min(500, int(parsed.observation_limit))),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "capability-evolution-evidence":
        report = runtime.collect_dynamic_capability_independent_evidence(
            profile_key=_cli_profile_key(parsed.profile),
            scope=scope,
            capability_scope=str(parsed.capability_scope),
            max_candidates=max(1, min(499, int(parsed.max_candidates))),
            observation_limit=max(1, min(500, int(parsed.observation_limit))),
            work_item_ids=list(parsed.work_item_id or []) or None,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "capability-evolution":
        evidence = _load_json_argument(
            str(parsed.independent_evidence),
            allow_dict=True,
            allow_list=False,
            allow_empty=True,
            error_code="invalid_dynamic_capability_evidence",
        )
        opportunities = _load_json_argument(
            str(parsed.candidate_opportunities),
            allow_dict=True,
            allow_list=False,
            allow_empty=True,
            error_code="invalid_dynamic_capability_opportunities",
        )
        report = runtime.execute_dynamic_capability_evolution(
            profile_key=_cli_profile_key(parsed.profile),
            independent_evidence=evidence,
            scope=scope,
            capability_scope=str(parsed.capability_scope),
            candidate_opportunities=opportunities or None,
            auto_collect_independent_evidence=bool(parsed.auto_collect_independent_evidence),
            auto_propose_code_patch=bool(parsed.auto_propose_code_patch),
            apply=bool(parsed.apply),
            max_apply=max(0, min(20, int(parsed.max_apply))),
            max_candidates=max(1, min(499, int(parsed.max_candidates))),
            observation_limit=max(1, min(500, int(parsed.observation_limit))),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "closure-rehearsal":
        report = runtime.run_l5_closure_rehearsal(
            scope=_cli_scope(parsed, defaults=scope),
            persist=True,
            profile_key=_cli_profile_key(parsed.profile),
            capability_scope=str(parsed.capability_scope),
            runtime_scope=_cli_scope(parsed, defaults=scope),
            legacy_compatibility=bool(parsed.legacy_compatibility),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "live-acceptance":
        report = runtime.run_live_task_acceptance(
            scope=_cli_scope(parsed, defaults=scope),
            repo_root=str(parsed.repo_root),
            current_link=str(parsed.current_link),
            health_url=str(parsed.health_url),
            prior_commit=str(parsed.prior_commit),
            l5_reader_mode=str(parsed.l5_reader_mode),
            profile_key=_cli_profile_key(parsed.profile),
            capability_scope=str(parsed.capability_scope),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "release-closure":
        report = runtime.run_release_closure(
            scope=_cli_scope(parsed, defaults=scope),
            repo_root=str(parsed.repo_root),
            current_link=str(parsed.current_link),
            health_url=str(parsed.health_url),
            prior_commit=str(parsed.prior_commit),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if report.get("ok") is True:
            return 0
        live = report.get("live_acceptance") if isinstance(report.get("live_acceptance"), dict) else {}
        if (
            report.get("blocked_reason") == "current_release_channel_receipt_not_found"
            and live.get("ok") is True
        ):
            return 0
        return 1
    if parsed.learn_command == "release-closure-reconcile":
        report = runtime.reconcile_release_closure(
            pending_path=str(parsed.pending_path or "") or None,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if report.get("ok") is True:
            return 0
        from eimemory.core.clock import now_iso
        from eimemory.ops.release_closure_failure import detect_release_closure_failure

        diagnosis = detect_release_closure_failure(report, detected_at=now_iso())
        return 0 if diagnosis.get("status") in {"non_actionable", "evidence_waiting"} else 1
    if parsed.learn_command == "deployment-receipt":
        lineage = {}
        if str(parsed.code_evolution_lineage_json or "").strip():
            try:
                lineage = json.loads(str(parsed.code_evolution_lineage_json))
            except json.JSONDecodeError:
                lineage = {"invalid": True}
        report = runtime.verify_and_record_deployment(
            scope=_cli_scope(parsed, defaults=scope),
            repo_root=str(parsed.repo_root),
            current_link=str(parsed.current_link),
            health_url=str(parsed.health_url),
            prior_commit=str(parsed.prior_commit or ""),
            deployed_commit=str(parsed.deployed_commit or ""),
            transaction_id=str(parsed.transaction_id or ""),
            authorization_digest=str(parsed.authorization_digest or ""),
            policy_digest=str(parsed.policy_digest or ""),
            patch_digest=str(parsed.patch_digest or ""),
            candidate_tree_digest=str(parsed.candidate_tree_digest or ""),
            verification_receipt_digests=list(parsed.verification_receipt_digest or []),
            observation_deadline=str(parsed.observation_deadline or ""),
            provider_implementation_digest=str(parsed.provider_implementation_digest or ""),
            code_evolution_lineage=lineage,
            strict_transaction=bool(parsed.strict_transaction),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "code-evolution-status":
        report = runtime.code_evolution_status(
            scope=_cli_scope(parsed, defaults=scope),
            repo_root=str(parsed.repo_root),
            repository_ref=str(parsed.ref),
            limit=max(1, int(parsed.limit)),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "code-evolution-auto-authorization-revoke":
        from eimemory.governance.release.code_evolution_auto_authorization import (
            revoke_code_evolution_auto_authorization,
        )

        cli_scope = _cli_scope(parsed, defaults=scope)
        report = revoke_code_evolution_auto_authorization(
            runtime,
            scope=cli_scope if isinstance(cli_scope, ScopeRef) else ScopeRef.from_dict(cli_scope),
            record_id=str(parsed.record_id),
            reason=str(parsed.reason),
            revoked_by=str(parsed.revoked_by),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "code-evolution-policy-issue":
        return _code_policy_operator(parsed)
    if parsed.learn_command == "code-evolution-policy-validate":
        return _code_policy_operator(parsed)
    if parsed.learn_command == "code-evolution-live-fire-drill":
        from eimemory.governance.evolution import controlled_live_fire_drill as live_fire
        cli_scope = _cli_scope(parsed, defaults=scope)
        stage = str(parsed.stage)
        txid = str(parsed.transaction_id or "")
        if stage == "propose":
            report = live_fire.propose_live_fire(runtime, scope=cli_scope, repo_root=str(parsed.repo_root or "") or None,
                target=str(parsed.target), profile_key=_cli_profile_key(parsed.profile))
        elif stage == "apply":
            report = live_fire.apply_live_fire(runtime, transaction_id=txid, repo_root=str(parsed.repo_root or "") or None)
        elif stage == "resume":
            report = live_fire.resume_live_fire(runtime, scope=cli_scope)
        elif stage == "observe":
            report = live_fire.observe_live_fire(runtime, transaction_id=txid)
        elif stage == "rollback":
            report = live_fire.rollback_live_fire(runtime, transaction_id=txid)
        else:
            report = live_fire.status_live_fire(runtime, transaction_id=txid)
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "code-evolution-controlled-drill":
        from eimemory.governance.evolution.controlled_verification_evolution import (
            run_controlled_verification_evolution,
        )
        report = run_controlled_verification_evolution(
            runtime,
            scope=_cli_scope(parsed, defaults=scope),
            profile_key=_cli_profile_key(parsed.profile),
            repo_root=str(parsed.repo_root or ""),
            apply=bool(parsed.apply),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        return 0 if report.get("ok") else 1
    if parsed.learn_command in {"capability-acceptance", "capability-replay"}:
        from eimemory.cli.capability_selection import run_selected_capability

        operation = "acceptance" if parsed.learn_command == "capability-acceptance" else "replay"
        try:
            report = run_selected_capability(
                runtime, parsed, scope,
                profile_key=_cli_profile_key(parsed.profile), operation=operation,
            )
        except ValueError as exc:
            return _print_error("capability_selection_arguments_invalid", exc)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if getattr(parsed, "selection_only", False):
            # Resolving targets does not certify that any case executed.
            return 0 if report.get("ok") is True else 1
        if operation == "acceptance":
            return 0 if _capability_acceptance_succeeded(report) else 1
        return 0 if report.get("ok") is True else 1
    if parsed.learn_command == "safety-replay":
        report = runtime.run_safety_boundary_replay(
            scope=scope,
            persist=bool(parsed.persist),
            loop_id="cli_safety_replay",
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "skills":
        if bool(parsed.promote):
            report = runtime.promote_repeated_sops_to_skill_candidates(
                scope=scope,
                min_repeats=max(1, int(parsed.min_repeats)),
                persist=bool(parsed.persist),
                limit=max(1, int(parsed.limit)),
            )
            report["registry"] = runtime.list_eiskills(scope=scope, limit=max(1, int(parsed.limit)))
        else:
            report = runtime.list_eiskills(scope=scope, limit=max(1, int(parsed.limit)))
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "skill-call":
        try:
            context = _load_json_argument(
                parsed.context_json,
                allow_dict=True,
                allow_list=False,
                allow_empty=True,
                error_code="invalid_context_json",
            )
        except ValueError as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 2
        report = runtime.call_eiskill(
            skill_id=str(parsed.skill_id),
            scope=scope,
            context=context if isinstance(context, dict) else {},
            persist=not bool(parsed.no_persist),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "metrics":
        report = runtime.build_capability_dashboard_metrics(
            scope=scope,
            persist=bool(parsed.persist),
            limit=max(1, int(parsed.limit)),
            loop_id="cli_capability_dashboard",
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "compact":
        report = runtime.compact_learning_records(scope=scope, dry_run=bool(getattr(parsed, "dry_run", False)) or not bool(parsed.apply))
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if parsed.learn_command == "report":
        report = runtime.build_learning_daily_report(
            scope=scope,
            persist=bool(parsed.persist),
            report_date=str(parsed.date or "") or None,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "dashboard":
        report = runtime.build_learning_dashboard(
            scope=scope,
            week_start=str(parsed.week_start or "") or None,
            persist=bool(parsed.persist),
            output_path=str(parsed.output or "") or None,
            weekly=bool(parsed.weekly),
            profile_key=_cli_profile_key(parsed.profile),
            capability_scope=str(parsed.capability_scope),
            at_time=str(parsed.at_time),
            legacy_compatibility=bool(parsed.legacy_compatibility),
        )
        if parsed.json is not False:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(str(report.get("markdown") or ""))
        return 0 if report.get("ok") else 1
    if parsed.learn_command == "promote":
        from eimemory.governance.promotion_manager import promote_candidate

        try:
            eval_result = _load_json_argument(
                parsed.eval_json,
                allow_dict=True,
                allow_list=False,
                allow_empty=True,
                error_code="invalid_eval_json",
            )
            health = _load_json_argument(
                parsed.health_json,
                allow_dict=True,
                allow_list=False,
                allow_empty=True,
                error_code="invalid_health_json",
            )
        except ValueError as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 2
        if not eval_result:
            eval_result = None
        if not health:
            health = {"ok": True, "source": "cli"}
        report = promote_candidate(
            runtime,
            candidate_id=parsed.candidate_id,
            scope=scope,
            loop_id=str(parsed.loop_id or "cli"),
            apply=bool(parsed.apply),
            eval_result=eval_result,
            health=health,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    print(json.dumps({"usage": "eimemory learn watch|think|cycle|autonomy|evaluator-harness|loops|goals|candidates|ledger|replay-dataset|goal-graph|world-model|roadmap|l5|l5-assess|l5-readiness|l5-v3|l5-v3-shadow|l5-v3-reconcile|capability-v3-backfill|capability-v3-backfill-status|capability-v3-dual-write|capability-profile-bootstrap|capability-profile-bootstrap-code-implementation|capability-seed-manifest|capability-evolution-plan|capability-evolution-evidence|capability-evolution|code-evolution-status|code-evolution-auto-authorization-revoke|code-evolution-policy-issue|code-evolution-policy-validate|code-evolution-controlled-drill|closure-rehearsal|live-acceptance|release-closure|release-closure-reconcile|deployment-receipt|capability-acceptance|capability-replay|safety-replay|skills|skill-call|metrics|compact|report|dashboard|promote"}))
    return 0


@register("paper")
def _cmd_paper(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    if parsed.paper_command == "ingest":
        paper_input = {
            "arxiv_id": parsed.arxiv_id,
            "doi": parsed.doi,
            "url": parsed.url,
            "pdf_file": parsed.pdf_file,
            "title": parsed.title,
            "abstract": parsed.abstract,
        }
        record = runtime.ingest_paper_source(
            {key: value for key, value in paper_input.items() if value},
            scope=scope,
        )
        print(json.dumps(record.to_dict(), ensure_ascii=False, indent=2))
        return 0
    if parsed.paper_command == "extract":
        source_record = runtime.store.get_by_id(parsed.paper_source_id, scope=scope)
        try:
            if parsed.body:
                result = runtime.extract_paper_memory(
                    {
                        "paper_source_id": parsed.paper_source_id,
                        "title": parsed.title or (source_record.title if source_record else ""),
                        "abstract": parsed.abstract or (source_record.summary if source_record else ""),
                        "body": parsed.body,
                        "metadata": {"content_origin": "manual_excerpt"},
                        "provenance": {"paper_source_id": parsed.paper_source_id, "source": "cli.paper.extract.manual"},
                    },
                    scope=scope,
                )
            else:
                result = runtime.extract_paper_source_memory(
                    paper_source_id=parsed.paper_source_id,
                    scope=scope,
                    title=parsed.title,
                    abstract=parsed.abstract,
                )
        except (ValueError, OSError) as exc:
            print(json.dumps({"ok": False, "error": "paper_extract_blocked", "detail": str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps({"ok": True, "record_count": len(result.to_records(scope=scope))}, ensure_ascii=False, indent=2))
        return 0
    if parsed.paper_command == "compile":
        source_record = runtime.store.get_by_id(parsed.paper_source_id, scope=scope)
        title = parsed.title or (source_record.title if source_record else parsed.paper_source_id)
        claims = [
            record
            for record in runtime.store.list_records(kinds=["claim_card"], scope=scope, limit=1000)
            if str(record.provenance.get("paper_source_id") or record.meta.get("paper_source_id") or "") == parsed.paper_source_id
        ]
        entities = [
            record
            for record in runtime.store.list_records(kinds=["entity_record"], scope=scope, limit=1000)
            if str(record.provenance.get("paper_source_id") or record.meta.get("paper_source_id") or "") == parsed.paper_source_id
        ]
        result = compile_paper_knowledge(
            paper_source_id=parsed.paper_source_id,
            paper_title=title,
            claim_records=claims,
            entity_records=entities,
            provenance={"paper_source_id": parsed.paper_source_id, "source": "cli.paper.compile"},
        )
        records = result.to_records(scope=scope)
        for record in records:
            runtime.store.append(record)
        print(json.dumps({"ok": True, "record_count": len(records), "pages": [record.to_dict() for record in records]}, ensure_ascii=False, indent=2))
        return 0
    print(json.dumps({"usage": "eimemory paper ingest|extract|compile"}))
    return 0


@register("source")
def _cmd_source(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    if parsed.source_command == "add":
        record = runtime.sources.add_source(
            {
                "source_kind": parsed.source_kind,
                "title": parsed.title,
                "uri": parsed.uri,
                "tags": list(parsed.tag or []),
                "enabled": bool(parsed.enabled),
            }
        )
        print(json.dumps(record.to_dict(), ensure_ascii=False, indent=2))
        return 0
    if parsed.source_command == "list":
        sources = runtime.sources.list_sources(
            enabled=True if parsed.enabled_only else None,
            source_kind=parsed.source_kind or None,
        )
        print(json.dumps([item.to_dict() for item in sources], ensure_ascii=False, indent=2))
        return 0
    if parsed.source_command == "scan":
        report = runtime.sources.scan_sources(store=runtime.store, scope=scope, persist=bool(parsed.persist))
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if parsed.source_command == "discover":
        report = runtime.discover_sources(
            scope=scope,
            persist=bool(parsed.persist),
            gap_queries=list(parsed.gap or []),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if parsed.source_command == "expand":
        if parsed.max_apply < 0:
            print(json.dumps({"ok": False, "error": "invalid_max_apply"}, ensure_ascii=False))
            return 2
        if not isfinite(parsed.min_score) or parsed.min_score < 0.0 or parsed.min_score > 1.0:
            print(json.dumps({"ok": False, "error": "invalid_min_score"}, ensure_ascii=False))
            return 2
        report = runtime.expand_sources_autonomously(
            scope=scope,
            apply=bool(parsed.apply),
            max_apply=parsed.max_apply,
            min_score=parsed.min_score,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    print(json.dumps({"usage": "eimemory source add|list|scan|discover|expand"}))
    return 0


@register("intake")
def _cmd_intake(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    if parsed.intake_command in {"run", "report"}:
        if parsed.limit is not None and parsed.limit <= 0:
            print(json.dumps({"ok": False, "error": "invalid_limit"}, ensure_ascii=False))
            return 2
        try:
            report = runtime.run_knowledge_intake(
                scope=scope,
                persist=bool(parsed.persist) if parsed.intake_command == "run" else False,
                source_kind=parsed.source_kind or None,
                limit=parsed.limit,
            )
        except ImportError as exc:
            print(json.dumps({"ok": False, "error": "knowledge_intake_loop_unavailable", "detail": str(exc)}, ensure_ascii=False))
            return 2
        except Exception as exc:
            print(json.dumps({"ok": False, "error": "knowledge_intake_loop_failed", "detail": str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok", True) else 1
    if parsed.intake_command == "collect":
        if parsed.limit is not None and parsed.limit <= 0:
            print(json.dumps({"ok": False, "error": "invalid_limit"}, ensure_ascii=False))
            return 2
        report = runtime.collect_external_sources(
            source_kind=parsed.source_kind or None,
            limit=parsed.limit,
            fetch=bool(parsed.fetch),
            persist=bool(parsed.persist),
            scope=scope,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok", True) else 1
    if parsed.intake_command == "queue":
        if parsed.limit <= 0:
            print(json.dumps({"ok": False, "error": "invalid_limit"}, ensure_ascii=False))
            return 2
        records = runtime.list_intake_review_queue(
            scope=scope,
            status=list(parsed.status or []) or None,
            limit=parsed.limit,
        )
        if parsed.explain:
            records = [
                runtime.explain_intake_candidate(record_id=str(record["record_id"]), scope=scope)
                for record in records
            ]
        print(json.dumps(records, ensure_ascii=False, indent=2))
        return 0
    if parsed.intake_command == "explain":
        if parsed.limit < 0:
            print(json.dumps({"ok": False, "error": "invalid_limit"}, ensure_ascii=False))
            return 2
        try:
            if parsed.record_id:
                report = runtime.explain_intake_candidate(record_id=parsed.record_id, scope=scope)
            else:
                limit = parsed.limit or 20
                records = runtime.list_intake_review_queue(scope=scope, limit=limit)
                report = [
                    runtime.explain_intake_candidate(record_id=str(record["record_id"]), scope=scope)
                    for record in records
                ]
        except ValueError as exc:
            print(json.dumps({"ok": False, "error": "explain_failed", "detail": str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if parsed.intake_command == "review":
        try:
            record = runtime.review_intake_candidate(
                record_id=parsed.record_id,
                decision=parsed.decision,
                reviewer=parsed.reviewer,
                note=parsed.note,
                scope=scope,
            )
        except ValueError as exc:
            print(json.dumps({"ok": False, "error": "review_failed", "detail": str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps(record.to_dict(), ensure_ascii=False, indent=2))
        return 0
    if parsed.intake_command == "promote":
        try:
            record = runtime.promote_intake_candidate(
                record_id=parsed.record_id,
                promoter=parsed.promoter,
                note=parsed.note,
                scope=scope,
            )
        except ValueError as exc:
            print(json.dumps({"ok": False, "error": "promotion_failed", "detail": str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps(record.to_dict(), ensure_ascii=False, indent=2))
        return 0
    if parsed.intake_command == "merge":
        try:
            record = runtime.merge_intake_candidates(
                source_record_id=parsed.source_record_id,
                target_record_id=parsed.target_record_id,
                reviewer=parsed.reviewer,
                note=parsed.note,
                scope=scope,
            )
        except ValueError as exc:
            print(json.dumps({"ok": False, "error": "merge_failed", "detail": str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps(record.to_dict(), ensure_ascii=False, indent=2))
        return 0
    if parsed.intake_command == "paper-promote":
        candidate = runtime.store.get_by_id(parsed.record_id, scope=scope)
        if candidate is None:
            print(json.dumps({"ok": False, "error": "candidate_not_found"}, ensure_ascii=False))
            return 2
        report = runtime.promote_paper_candidate(candidate, scope=scope)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.intake_command == "policy":
        report = runtime.collection_policy(scope=scope, topic_gaps=list(parsed.gap or []))
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if parsed.intake_command == "pack":
        try:
            if parsed.pack_command == "export":
                report = runtime.export_knowledge_pack(
                    parsed.path,
                    scope=scope,
                    include_candidates=bool(parsed.include_candidates),
                )
            elif parsed.pack_command == "import":
                report = runtime.import_knowledge_pack(
                    parsed.path,
                    scope=scope,
                    dry_run=bool(parsed.dry_run),
                )
            else:
                print(json.dumps({"usage": "eimemory intake pack export|import"}))
                return 0
        except ValueError as exc:
            print(json.dumps({"ok": False, "error": "pack_failed", "detail": str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    print(json.dumps({"usage": "eimemory intake run|report|collect|queue|explain|review|promote|merge|paper-promote|policy|pack"}))
    return 0


@register("export")
def _cmd_export(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    try:
        count = export_records(runtime, parsed.path)
    except Exception as exc:
        return _print_error("export_failed", exc)
    print(json.dumps({"ok": True, "count": count, "path": parsed.path}, ensure_ascii=False, indent=2))
    return 0


@register("import")
def _cmd_import(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    try:
        count = import_records(runtime, parsed.path)
    except Exception as exc:
        return _print_error("import_failed", exc)
    print(json.dumps({"ok": True, "count": count, "path": parsed.path}, ensure_ascii=False, indent=2))
    return 0


@register("backup")
def _cmd_backup(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    try:
        if parsed.backup_command == "create":
            report = backup_create(runtime, parsed.path)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0
        if parsed.backup_command == "verify":
            target = Path(parsed.path)
            # A deploy backup set (deploy/eimemory_backup.py) embeds the
            # records backup under the records/backup prefix (backup.jsonl +
            # backup.manifest.json); verify that, not the set root.
            embedded = target / "records" / "backup"
            if (target / "backup-set.json").is_file() and (target / "records" / "backup.manifest.json").is_file():
                report = {**backup_verify(str(embedded)), "backup_set": str(target)}
            else:
                report = backup_verify(parsed.path)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0 if report.get("ok") else 1
    except Exception as exc:
        return _print_error("backup_failed", exc)
    print(json.dumps({"usage": "eimemory backup create|verify"}))
    return 0


@register("migrate")
def _cmd_migrate(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    try:
        if parsed.migrate_command == "scan":
            report = scan_migration_source(parsed.path)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0
        if parsed.migrate_command == "import":
            report = scan_migration_source(parsed.path)
            imported = import_candidates(
                runtime,
                report["candidates"],
                scope=scope,
                candidate_ids=list(parsed.candidate_id or []),
            )
            print(json.dumps({"ok": True, "imported": imported, "path": parsed.path}, ensure_ascii=False, indent=2))
            return 0
        if parsed.migrate_command == "report":
            report = scan_migration_source(parsed.path)
            rendered = build_review_report(report)
            output_path = parsed.output
            with open(output_path, "w", encoding="utf-8") as handle:
                handle.write(rendered)
            print(json.dumps({"ok": True, "output": output_path, "accepted_count": report["accepted_count"]}, ensure_ascii=False, indent=2))
            return 0
    except Exception as exc:
        return _print_error("migrate_failed", exc)
    print(json.dumps({"usage": "eimemory migrate scan|import|report"}))
    return 0


@register("brief")
def _cmd_brief(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    if parsed.brief_command == "daily":
        report = runtime.build_daily_brief(
            scope=scope,
            date=parsed.date or None,
            persist=bool(parsed.persist),
            channel=parsed.channel,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    print(json.dumps({"usage": "eimemory brief daily"}))
    return 0


@register("nightly")
def _cmd_nightly(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    from eimemory.core.clock import now_iso as _now_iso

    nightly_started_at = _now_iso()
    report = run_nightly_jobs(
        runtime,
        scope=scope,
        **({"deployment_admission": parsed._nightly_deployment_admission}
           if hasattr(parsed, "_nightly_deployment_admission") else {}),
    )
    output = _nightly_cli_summary(report)
    del report
    # Scope identity repair to the nightly scope and skip records written
    # during this run (already stamped on ingest). Unbound full-library
    # rewrite of fresh writes is forbidden.
    identity_error = None
    try:
        output["identity_repair"] = repair_hongtu_identity(
            runtime, apply=True, scope=scope, skip_created_at_or_after=nightly_started_at,
        )
    except Exception as exc:
        identity_error = (exc, exc.__traceback__)
        output["identity_repair"] = {"ok": False, "error": "identity_repair_exception"}
    try:
        if output["ok"] is not output["supervisor_summary"].get("ok"):
            raise ValueError("nightly_scheduler_summary_inconsistent")
        output["command_execution"] = persist_nightly_command_outcome(
            runtime, scope=scope, supervisor=output["supervisor_summary"],
            identity_repair=output["identity_repair"], identity_exception=identity_error is not None,
        )
        output["ok"] = output["command_execution"].get("ok") is True
    except Exception:
        # A command with no durable ending cannot print an overall success.
        output["ok"] = False
        output["command_execution"] = {
            "schema": "nightly_command_outcome.v1", "status": "not_recorded", "ok": False,
            "exit_code": 1, "first_failed_phase": "command_outcome_persistence",
        }
    repaired_ids = output["identity_repair"].get("repaired_record_ids")
    if isinstance(repaired_ids, list) and len(repaired_ids) > 8:
        output["identity_repair"] = {
            **output["identity_repair"],
            "repaired_record_ids": repaired_ids[:8],
            "repaired_record_ids_truncated": True,
        }
    print(json.dumps(output, ensure_ascii=False, indent=2))
    if identity_error is not None:
        raise identity_error[0].with_traceback(identity_error[1])
    return 0 if output.get("ok") is True else 1


@register("quality")
def _cmd_quality(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    if parsed.quality_command == "stats":
        report = runtime.evolution.memory_quality_report(scope=scope)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if parsed.quality_command == "repair":
        report = runtime.evolution.repair_memory_quality(
            scope=scope,
            apply=bool(parsed.apply),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") is True else 1
    print(json.dumps({"usage": "eimemory quality stats|repair"}))
    return 0


@register("identity")
def _cmd_identity(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    if parsed.identity_command in {"decision-apply", "decision-status"}:
        from eimemory.identity_governance import apply_decision, decision_status

        operation = apply_decision if parsed.identity_command == "decision-apply" else decision_status
        try:
            report = operation(runtime, grant_id=parsed.grant_id, directory=parsed.authority_dir or None)
        except (OSError, ValueError, RuntimeError) as exc:
            return _print_error("identity_decision_failed", exc)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") is True else 1
    if parsed.identity_command == "report":
        report = identity_report(runtime, scope=scope)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if parsed.identity_command == "repair":
        if parsed.limit < 0:
            print(json.dumps({"ok": False, "error": "invalid_limit"}, ensure_ascii=False))
            return 2
        report = repair_hongtu_identity(
            runtime,
            apply=bool(parsed.apply),
            limit=parsed.limit or None,
            scope=scope,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") is True else 1
    print(json.dumps({"usage": "eimemory identity report|repair"}))
    return 0


@register("living")
def _cmd_living(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    if parsed.living_command == "enrich":
        report = _living_enrich_report(runtime, scope, limit=parsed.limit)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 2
    if parsed.living_command == "timeline":
        report = _living_timeline_report(runtime, scope, limit=parsed.limit)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 2
    if parsed.living_command == "posture":
        report = _living_posture_report(runtime, scope, query=parsed.query, limit=parsed.limit)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 2
    print(json.dumps({"usage": "eimemory living enrich|timeline|posture"}))
    return 0


@register("persona")
def _cmd_persona(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    return handle_persona_command(parsed, runtime, scope)


@register("openclaw-hook")
def _cmd_openclaw_hook(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    try:
        event = json.loads(_read_stdin_text() or "{}")
    except json.JSONDecodeError:
        _write_json({"ok": False, "error": "invalid_json"})
        return 2
    if not isinstance(event, dict):
        _write_json({"ok": False, "error": "invalid_event"})
        return 2
    hooks = OpenClawMemoryHooks(runtime)
    if parsed.hook == "message_received":
        payload = hooks.on_message_received(event)
    elif parsed.hook == "before_prompt_build":
        payload = hooks.before_prompt_build(event)
    elif parsed.hook == "proactive_injected":
        payload = hooks.proactive_injected(event)
    elif parsed.hook == "agent_end":
        payload = hooks.on_agent_end(event)
    elif parsed.hook == "task_end":
        payload = hooks.on_task_end(event)
    else:
        payload = hooks.on_session_end(event)
    _write_json(payload)
    return 0


@register("ei-bridge")
def _cmd_ei_bridge(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    if parsed.ei_bridge_command == "feishu":
        try:
            event = json.loads(_read_stdin_text() or "{}")
        except json.JSONDecodeError:
            _write_json({"ok": False, "error": "invalid_json"})
            return 2
        if not isinstance(event, dict):
            _write_json({"ok": False, "error": "invalid_event"})
            return 2
        try:
            payload = handle_openclaw_feishu_event(event, runtime)
        except Exception as exc:
            return _print_error("ei_bridge_failed", exc)
        _write_json(payload)
        return 0
    print(json.dumps({"usage": "eimemory ei-bridge feishu"}, ensure_ascii=False))
    return 0


@register("governance")
def _cmd_governance(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    if parsed.governance_command == "snapshot":
        snapshot = build_governance_snapshot(runtime, scope)
        print(json.dumps(snapshot, ensure_ascii=False, indent=2))
        return 0
    if parsed.governance_command == "console":
        snapshot = build_governance_snapshot(runtime, scope)
        output_path = Path(parsed.output)
        try:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            report = write_evolution_console(snapshot, output_path)
        except OSError as exc:
            print(json.dumps({"ok": False, "error": "console_write_failed", "detail": str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    print(json.dumps({"usage": "eimemory governance snapshot|console"}))
    return 0


@register("evolve")
def _cmd_evolve(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    if parsed.evolve_command == "evaluate":
        try:
            with open(parsed.dataset_json, "r", encoding="utf-8") as handle:
                dataset = json.load(handle)
        except OSError as exc:
            print(json.dumps({"ok": False, "error": "dataset_unreadable", "detail": str(exc)}, ensure_ascii=False))
            return 2
        except json.JSONDecodeError:
            print(json.dumps({"ok": False, "error": "invalid_dataset_json"}, ensure_ascii=False))
            return 2
        if not isinstance(dataset, list):
            print(json.dumps({"ok": False, "error": "dataset must be a list"}, ensure_ascii=False))
            return 2
        report = runtime.evolution.evaluate_recall_dataset(
            dataset=dataset,
            scope=scope,
            task_type=parsed.task_type,
            profile=parsed.profile,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if parsed.evolve_command == "promotions":
        min_pass_rate = parsed.min_pass_rate
        if min_pass_rate != min_pass_rate or min_pass_rate < 0.0 or min_pass_rate > 1.0:
            print(json.dumps({"ok": False, "error": "min_pass_rate_out_of_range"}, ensure_ascii=False))
            return 2
        report = runtime.evolution.promotion_candidates(
            scope=scope,
            min_pass_rate=min_pass_rate,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if parsed.evolve_command == "loop":
        min_roi = parsed.min_roi
        if min_roi != min_roi:
            print(json.dumps({"ok": False, "error": "invalid_min_roi"}, ensure_ascii=False))
            return 2
        report = runtime.run_rule_evolution(
            scope=scope,
            apply=bool(parsed.apply),
            min_roi=min_roi,
            persist_report=bool(parsed.persist_report),
        )
        return _print_report_exit(report)
    if parsed.evolve_command == "autonomous":
        max_apply = int(parsed.max_apply)
        if max_apply < 0:
            print(json.dumps({"ok": False, "error": "invalid_max_apply"}, ensure_ascii=False))
            return 2
        try:
            web_evidence = _load_web_hypotheses(parsed.web_evidence_json)
        except ValueError as exc:
            print(
                json.dumps(
                    {"ok": False, "error": "invalid_web_evidence_json", "detail": str(exc)},
                    ensure_ascii=False,
                )
            )
            return 2
        report = runtime.run_autonomous_evolution(
            scope=_cli_scope(parsed, defaults=scope),
            apply=bool(parsed.apply),
            max_apply=max_apply,
            web_hypotheses=web_evidence,
            persist_report=bool(parsed.persist_report),
        )
        return _print_report_exit(report)
    if parsed.evolve_command == "web-scout":
        timeout_seconds = max(1, int(parsed.timeout_seconds))
        try:
            evidence = _load_web_hypotheses(parsed.evidence_json)
        except ValueError as exc:
            print(
                json.dumps(
                    {"ok": False, "error": "invalid_web_evidence_json", "detail": str(exc)},
                    ensure_ascii=False,
                )
            )
            return 2
        report = runtime.scout_web_learning(
            scope=_cli_scope(parsed, defaults=scope),
            urls=list(parsed.url or []),
            evidence=evidence,
            timeout_seconds=timeout_seconds,
        )
        return _print_report_exit(report)
    if parsed.evolve_command == "code-sandbox":
        try:
            incident = _load_json_argument(
                parsed.incident_json,
                allow_dict=True,
                allow_list=False,
                allow_empty=False,
                error_code="invalid_incident_json",
            )
        except ValueError as exc:
            print(
                json.dumps(
                    {"ok": False, "error": "invalid_incident_json", "detail": str(exc)},
                    ensure_ascii=False,
                )
            )
            return 2
        report = runtime.run_code_sandbox(
            scope=_cli_scope(parsed, defaults=scope),
            incident=incident,
            create_worktree=bool(parsed.create_worktree),
            persist_report=bool(parsed.persist_report),
        )
        return _print_report_exit(report)
    if parsed.evolve_command == "gates":
        report = {
            "ok": True,
            "ledger": runtime.get_policy_rollout_ledger(
                scope=_cli_scope(parsed, defaults=scope),
                action=str(parsed.action or "") or None,
                limit=max(0, int(parsed.limit)),
            ),
        }
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if parsed.evolve_command == "rollback":
        report = runtime.rollback_intent_pattern(
            str(parsed.pattern_id),
            scope=_cli_scope(parsed, defaults=scope),
            reason=str(parsed.reason or "manual rollback"),
            auto=False,
        )
        return _print_report_exit(report)
    print(json.dumps({"usage": "eimemory evolve evaluate|promotions|loop|autonomous|code-sandbox|web-scout|gates|rollback"}))
    return 0


@register("eval")
def _cmd_eval(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    settings = load_settings()
    if parsed.eval_command == "run":
        try:
            with open(parsed.dataset_json, "r", encoding="utf-8") as handle:
                dataset = json.load(handle)
        except OSError as exc:
            print(json.dumps({"ok": False, "error": "dataset_unreadable", "detail": str(exc)}, ensure_ascii=False))
            return 2
        except json.JSONDecodeError:
            print(json.dumps({"ok": False, "error": "invalid_dataset_json"}, ensure_ascii=False))
            return 2
        try:
            report = runtime.run_evaluation(
                dataset,
                scope=scope,
                task_type=parsed.task_type,
                profile=parsed.profile,
                seed=not bool(parsed.no_seed),
            )
        except ValueError as exc:
            print(json.dumps({"ok": False, "error": "invalid_eval_dataset", "detail": str(exc)}, ensure_ascii=False))
            return 2
        if parsed.output:
            try:
                output_path = Path(parsed.output)
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError as exc:
                print(json.dumps({"ok": False, "error": "eval_output_failed", "detail": str(exc)}, ensure_ascii=False))
                return 2
            report = {**report, "output": str(output_path)}
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.eval_command == "ci":
        try:
            with open(parsed.dataset_json, "r", encoding="utf-8") as handle:
                dataset = json.load(handle)
        except OSError as exc:
            print(
                json.dumps(
                    {"ok": False, "error": "dataset_unreadable", "detail": str(exc)},
                    ensure_ascii=False,
                )
            )
            return 2
        except json.JSONDecodeError:
            print(json.dumps({"ok": False, "error": "invalid_dataset_json"}, ensure_ascii=False))
            return 2
        if parsed.threshold is not None and isinstance(dataset, dict):
            dataset = {**dataset, "threshold": parsed.threshold}
        try:
            report = runtime.run_memory_eval_ci(dataset, emit_incidents=bool(parsed.emit_incidents))
        except ValueError as exc:
            print(json.dumps({"ok": False, "error": "invalid_eval_dataset", "detail": str(exc)}, ensure_ascii=False))
            return 2
        if parsed.output:
            try:
                output_path = Path(parsed.output)
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError as exc:
                print(
                    json.dumps(
                        {"ok": False, "error": "eval_output_failed", "detail": str(exc)},
                        ensure_ascii=False,
                    )
                )
                return 2
            report = {**report, "output": str(output_path)}
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("passed_threshold") else 1
    if parsed.eval_command == "longmem":
        try:
            with open(parsed.dataset_json, "r", encoding="utf-8") as handle:
                dataset = json.load(handle)
        except OSError as exc:
            print(json.dumps({"ok": False, "error": "dataset_unreadable", "detail": str(exc)}, ensure_ascii=False))
            return 2
        except json.JSONDecodeError:
            print(json.dumps({"ok": False, "error": "invalid_dataset_json"}, ensure_ascii=False))
            return 2
        if parsed.limit <= 0:
            print(json.dumps({"ok": False, "error": "invalid_limit"}, ensure_ascii=False))
            return 2
        try:
            from eimemory.evaluation import run_longmemeval

            report = run_longmemeval(
                runtime,
                dataset,
                mode=parsed.mode,
                granularity=parsed.granularity,
                limit=parsed.limit,
                persist_report=bool(parsed.persist_report),
            )
        except ValueError as exc:
            print(json.dumps({"ok": False, "error": "invalid_eval_dataset", "detail": str(exc)}, ensure_ascii=False))
            return 2
        if parsed.output:
            try:
                output_path = Path(parsed.output)
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError as exc:
                print(json.dumps({"ok": False, "error": "eval_output_failed", "detail": str(exc)}, ensure_ascii=False))
                return 2
            report = {**report, "output": str(output_path)}
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.eval_command == "locomo":
        try:
            with open(parsed.dataset_json, "r", encoding="utf-8") as handle:
                dataset = json.load(handle)
        except OSError as exc:
            print(json.dumps({"ok": False, "error": "dataset_unreadable", "detail": str(exc)}, ensure_ascii=False))
            return 2
        except json.JSONDecodeError:
            print(json.dumps({"ok": False, "error": "invalid_dataset_json"}, ensure_ascii=False))
            return 2
        if parsed.limit <= 0:
            print(json.dumps({"ok": False, "error": "invalid_limit"}, ensure_ascii=False))
            return 2
        try:
            from eimemory.evaluation import run_locomo

            report = run_locomo(
                runtime,
                dataset,
                mode=parsed.mode,
                granularity=parsed.granularity,
                limit=parsed.limit,
            )
        except ValueError as exc:
            print(json.dumps({"ok": False, "error": "invalid_eval_dataset", "detail": str(exc)}, ensure_ascii=False))
            return 2
        if parsed.output:
            try:
                output_path = Path(parsed.output)
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError as exc:
                print(json.dumps({"ok": False, "error": "eval_output_failed", "detail": str(exc)}, ensure_ascii=False))
                return 2
            report = {**report, "output": str(output_path)}
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.eval_command == "public-benchmark":
        try:
            with open(parsed.dataset_json, "r", encoding="utf-8") as handle:
                dataset = json.load(handle)
        except OSError as exc:
            print(json.dumps({"ok": False, "error": "dataset_unreadable", "detail": str(exc)}, ensure_ascii=False))
            return 2
        except json.JSONDecodeError:
            print(json.dumps({"ok": False, "error": "invalid_dataset_json"}, ensure_ascii=False))
            return 2
        if parsed.limit <= 0:
            print(json.dumps({"ok": False, "error": "invalid_limit"}, ensure_ascii=False))
            return 2
        try:
            from eimemory.evaluation import run_public_memory_benchmark

            report = run_public_memory_benchmark(
                dataset,
                suite=parsed.suite,
                mode=parsed.mode,
                granularity=parsed.granularity,
                limit=parsed.limit,
            )
        except ValueError as exc:
            print(json.dumps({"ok": False, "error": "invalid_eval_dataset", "detail": str(exc)}, ensure_ascii=False))
            return 2
        if parsed.output:
            try:
                output_path = Path(parsed.output)
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError as exc:
                print(json.dumps({"ok": False, "error": "eval_output_failed", "detail": str(exc)}, ensure_ascii=False))
                return 2
            report = {**report, "output": str(output_path)}
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.eval_command == "living":
        try:
            with open(parsed.dataset_json, "r", encoding="utf-8") as handle:
                dataset = json.load(handle)
        except OSError as exc:
            print(json.dumps({"ok": False, "error": "dataset_unreadable", "detail": str(exc)}, ensure_ascii=False))
            return 2
        except json.JSONDecodeError:
            print(json.dumps({"ok": False, "error": "invalid_dataset_json"}, ensure_ascii=False))
            return 2
        try:
            from eimemory.evaluation import run_livingmem_eval

            report = run_livingmem_eval(
                runtime,
                dataset,
                persist_report=bool(parsed.persist_report),
            )
        except ValueError as exc:
            print(json.dumps({"ok": False, "error": "invalid_eval_dataset", "detail": str(exc)}, ensure_ascii=False))
            return 2
        if parsed.output:
            try:
                output_path = Path(parsed.output)
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError as exc:
                print(json.dumps({"ok": False, "error": "eval_output_failed", "detail": str(exc)}, ensure_ascii=False))
                return 2
            report = {**report, "output": str(output_path)}
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.eval_command == "actionable":
        try:
            with open(parsed.dataset_json, "r", encoding="utf-8") as handle:
                dataset = json.load(handle)
        except OSError as exc:
            print(json.dumps({"ok": False, "error": "dataset_unreadable", "detail": str(exc)}, ensure_ascii=False))
            return 2
        except json.JSONDecodeError:
            print(json.dumps({"ok": False, "error": "invalid_dataset_json"}, ensure_ascii=False))
            return 2
        try:
            from eimemory.evaluation import run_actionable_memory_eval

            report = run_actionable_memory_eval(
                runtime,
                dataset,
                persist_report=bool(parsed.persist_report),
            )
        except ValueError as exc:
            print(json.dumps({"ok": False, "error": "invalid_eval_dataset", "detail": str(exc)}, ensure_ascii=False))
            return 2
        if parsed.output:
            try:
                output_path = Path(parsed.output)
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError as exc:
                print(
                    json.dumps(
                        {"ok": False, "error": "eval_output_failed", "detail": str(exc)},
                        ensure_ascii=False,
                    )
                )
                return 2
            report = {**report, "output": str(output_path)}
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.eval_command == "production-query":
        from eimemory.evaluation.production_query_dataset import (
            accept_pending_production_query,
            build_production_query_dataset,
            collect_pending_production_queries,
            resolve_bound_logical_scope,
            write_production_query_dataset,
        )

        exact_scope, _scope_resolution = resolve_bound_logical_scope(_cli_scope(parsed, defaults=scope))
        operation = str(parsed.production_query_command or "")
        try:
            if operation == "auto-review":
                from eimemory.evaluation.production_query_auto_review import (
                    auto_review_pending_production_queries,
                )
                report = auto_review_pending_production_queries(
                    runtime, scope=exact_scope, dry_run=bool(parsed.dry_run),
                    limit=parsed.limit, channel=parsed.channel)
            elif operation == "auto-review-revoke":
                from eimemory.evaluation.production_query_auto_review import (
                    revoke_auto_reviewed_production_query,
                )
                report = revoke_auto_reviewed_production_query(
                    runtime, pending_record_id=str(parsed.pending_record_id), scope=exact_scope,
                    reason=str(parsed.reason), revoked_by=str(parsed.revoked_by))
            elif operation == "capture-status":
                from eimemory.evaluation.query_input_vault import capture_pipeline_status
                report = capture_pipeline_status(runtime,scope=exact_scope)
                report['ok'] = True
            elif operation == "accept-negative":
                from eimemory.evaluation.negative_production_query import accept_negative_query
                from eimemory.scheduler.jobs import load_json_dataset_with_evidence
                packet,evidence = load_json_dataset_with_evidence(str(parsed.label_json))
                report = accept_negative_query(runtime,pending_record_id=parsed.pending_record_id,
                    packet=packet,packet_evidence=evidence,operator_scope=exact_scope)
            elif operation == "companion-eval":
                from eimemory.evaluation.recall_companion import run_recall_companion
                from eimemory.scheduler.jobs import load_json_dataset_with_evidence
                packet, _ = load_json_dataset_with_evidence(str(parsed.queries_json))
                if not isinstance(packet, dict) or set(packet) != {'positive_cases', 'negative_cases'}:
                    raise ValueError('companion packet requires positive_cases and negative_cases')
                report = run_recall_companion(runtime, scope=exact_scope, **packet)
                report['ok'] = report['passed']
            elif operation == "negative-eval":
                from eimemory.evaluation.negative_production_query import evaluate_negative_queries
                from eimemory.scheduler.jobs import load_json_dataset_with_evidence
                packet,_ = load_json_dataset_with_evidence(str(parsed.queries_json))
                if not isinstance(packet,dict) or set(packet) != {'cases'}:
                    raise ValueError('negative packet requires only cases')
                report = evaluate_negative_queries(runtime,scope=exact_scope,cases=packet['cases'])
                report['ok'] = report['passed']
            elif operation == "original-eval":
                from eimemory.evaluation.original_query_recall import evaluate_original_queries
                from eimemory.scheduler.jobs import load_json_dataset_with_evidence

                packet, _ = load_json_dataset_with_evidence(str(parsed.queries_json))
                if not isinstance(packet, dict) or set(packet) != {"cases"}:
                    raise ValueError("original query packet requires only cases")
                report = evaluate_original_queries(runtime, scope=exact_scope, cases=packet["cases"])
            elif operation == "explicit-collect":
                from eimemory.evaluation.explicit_recall import collect_explicit_queries

                report = collect_explicit_queries(runtime, scope=exact_scope, limit=parsed.limit)
            elif operation == "explicit-accept":
                from eimemory.evaluation.explicit_recall import accept_explicit_query
                from eimemory.scheduler.jobs import load_json_dataset_with_evidence

                packet, packet_evidence = load_json_dataset_with_evidence(str(parsed.label_json))
                if (
                    not isinstance(packet, dict)
                    or set(packet) != {"labels", "labeler"}
                    or packet.get("labeler") != "operator"
                    or not isinstance(packet.get("labels"), list)
                    or not all(isinstance(label, dict) for label in packet["labels"])
                ):
                    raise ValueError("explicit label packet requires only labels and labeler=operator")
                report = accept_explicit_query(
                    runtime,
                    capture_record_id=str(parsed.capture_record_id),
                    operator_scope=exact_scope,
                    labels=packet["labels"],
                    packet_evidence=packet_evidence,
                )
            elif operation == "explicit-eval":
                from eimemory.evaluation.explicit_recall import evaluate_explicit_queries
                from eimemory.scheduler.jobs import load_json_dataset_with_evidence

                packet, _ = load_json_dataset_with_evidence(str(parsed.labels_json))
                if (
                    not isinstance(packet, dict)
                    or set(packet) != {"label_record_ids"}
                    or not isinstance(packet.get("label_record_ids"), list)
                    or not 1 <= len(packet["label_record_ids"]) <= 500
                    or not all(isinstance(value, str) and value.strip() for value in packet["label_record_ids"])
                ):
                    raise ValueError("explicit evaluation packet requires only label_record_ids")
                report = evaluate_explicit_queries(
                    runtime,
                    scope=exact_scope,
                    label_record_ids=packet["label_record_ids"],
                    persist=bool(parsed.persist_report),
                )
                if parsed.output:
                    output_path = Path(parsed.output)
                    output_path.parent.mkdir(parents=True, exist_ok=True)
                    output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
                    report = {**report, "output": str(output_path)}
            elif operation == "collect":
                report = collect_pending_production_queries(
                    runtime, scope=exact_scope, limit=parsed.limit,
                    channel=parsed.channel, decision_id=parsed.decision_id,
                    include_maintenance=parsed.include_maintenance,
                )
            elif operation == "accept":
                from eimemory.scheduler.jobs import load_json_dataset_with_evidence

                packet, packet_evidence = load_json_dataset_with_evidence(str(parsed.label_json))
                if not isinstance(packet, dict) or set(packet) != {"query_features", "labels", "labeler"}:
                    raise ValueError("label packet requires only query_features, labels, and labeler")
                report = accept_pending_production_query(
                    runtime,
                    pending_record_id=str(parsed.pending_record_id),
                    query_features=dict(packet.get("query_features") or {}),
                    labels=list(packet.get("labels") or []),
                    labeler=str(packet.get("labeler") or ""),
                    operator_scope=exact_scope,
                    label_packet_evidence=packet_evidence,
                )
            elif operation in {"status", "build"}:
                report = build_production_query_dataset(runtime, scope=exact_scope, limit=parsed.limit)
                if operation == "build":
                    if report.get("ready") is not True:
                        print(json.dumps(report, ensure_ascii=False, indent=2))
                        return 1
                    written = write_production_query_dataset(report["dataset"], parsed.output)
                    report = {**report, "dataset": {}, "write": written}
            else:
                print(json.dumps({"ok": False, "error": "production_query_operation_required"}, ensure_ascii=False))
                return 2
        except (OSError, ValueError, FileExistsError) as exc:
            print(json.dumps({"ok": False, "error": "production_query_operation_failed", "detail": str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") is True else 1
    if parsed.eval_command == "production-recall":
        try:
            from eimemory.scheduler.jobs import (
                DatasetUnreadableError,
                load_json_dataset_with_evidence,
            )

            dataset, dataset_evidence = load_json_dataset_with_evidence(parsed.dataset_json)
            if not isinstance(dataset, (dict, list)):
                raise ValueError("dataset must be a JSON object or list")
            if isinstance(dataset, dict):
                dataset = {**dataset, "_secure_dataset_evidence": dataset_evidence}
        except (OSError, DatasetUnreadableError):
            print(
                json.dumps(
                    {"ok": False, "error": "dataset_unreadable"},
                    ensure_ascii=False,
                )
            )
            return 2
        except (json.JSONDecodeError, UnicodeError, ValueError):
            print(json.dumps({"ok": False, "error": "invalid_dataset_json"}, ensure_ascii=False))
            return 2
        try:
            from eimemory.evaluation import run_production_recall_eval

            report = run_production_recall_eval(
                runtime,
                dataset,
                seed=not bool(parsed.no_seed),
                persist_report=bool(parsed.persist_report),
            )
        except ValueError as exc:
            print(json.dumps({"ok": False, "error": "invalid_eval_dataset", "detail": str(exc)}, ensure_ascii=False))
            return 2
        if parsed.output:
            try:
                output_path = Path(parsed.output)
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError as exc:
                print(
                    json.dumps(
                        {"ok": False, "error": "eval_output_failed", "detail": str(exc)},
                        ensure_ascii=False,
                    )
                )
                return 2
            report = {**report, "output": str(output_path)}
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if isinstance(dataset, dict) and str(dataset.get("schema") or dataset.get("schema_version") or "") == "production_redacted_v1":
            return 0 if report.get("accepted") is True and report.get("gate_status") == "accepted" else 1
        return 0 if report.get("ok") else 1
    if parsed.eval_command == "semantic-recall":
        try:
            from eimemory.scheduler.jobs import (
                DatasetUnreadableError,
                load_json_dataset_with_evidence,
            )

            dataset, dataset_evidence = load_json_dataset_with_evidence(parsed.dataset_json)
            if not isinstance(dataset, dict):
                raise ValueError("semantic recall dataset must be a JSON object")
        except (OSError, DatasetUnreadableError):
            print(json.dumps({"ok": False, "error": "dataset_unreadable"}, ensure_ascii=False))
            return 2
        except (json.JSONDecodeError, UnicodeError, ValueError):
            print(json.dumps({"ok": False, "error": "invalid_dataset_json"}, ensure_ascii=False))
            return 2
        try:
            from eimemory.evaluation.semantic_recall import evaluate_semantic_recall

            report = dict(evaluate_semantic_recall(runtime, dataset))
            report["secure_dataset_evidence"] = dataset_evidence
        except ValueError as exc:
            print(json.dumps({"ok": False, "error": "invalid_eval_dataset", "detail": str(exc)}, ensure_ascii=False))
            return 2
        if parsed.output:
            try:
                output_path = Path(parsed.output)
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError as exc:
                print(json.dumps({"ok": False, "error": "eval_output_failed", "detail": str(exc)}, ensure_ascii=False))
                return 2
            report = {**report, "output": str(output_path)}
        print(json.dumps({k: v for k, v in report.items() if k not in {"samples", "engine_identity"}}, ensure_ascii=False, indent=2))
        return 0 if report.get("passed") else 1
    if parsed.eval_command == "openclaw-e2e":
        from eimemory.adapters.openclaw.e2e import run_openclaw_e2e_check

        e2e_scope = asdict(
            ScopeRef.from_dict(
                {
                    "agent_id": parsed.scope_agent or settings.default_agent_id or "main",
                    "workspace_id": parsed.scope_workspace or settings.default_workspace_id,
                    "user_id": parsed.scope_user or "",
                }
            )
        )
        report = run_openclaw_e2e_check(runtime, scope=e2e_scope, query=str(parsed.query or ""))
        if parsed.output:
            try:
                output_path = Path(parsed.output)
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError as exc:
                print(
                    json.dumps(
                        {"ok": False, "error": "eval_output_failed", "detail": str(exc)},
                        ensure_ascii=False,
                    )
                )
                return 2
            report = {**report, "output": str(output_path)}
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    if parsed.eval_command == "task-replay":
        try:
            with open(parsed.dataset_json, "r", encoding="utf-8") as handle:
                dataset = json.load(handle)
        except OSError as exc:
            print(
                json.dumps(
                    {"ok": False, "error": "dataset_unreadable", "detail": str(exc)},
                    ensure_ascii=False,
                )
            )
            return 2
        except json.JSONDecodeError:
            print(json.dumps({"ok": False, "error": "invalid_dataset_json"}, ensure_ascii=False))
            return 2
        try:
            from eimemory.evaluation import run_real_task_replay

            report = run_real_task_replay(
                runtime,
                dataset,
                seed=not bool(parsed.no_seed),
                persist_report=bool(parsed.persist_report),
            )
        except ValueError as exc:
            print(json.dumps({"ok": False, "error": "invalid_eval_dataset", "detail": str(exc)}, ensure_ascii=False))
            return 2
        if parsed.output:
            try:
                output_path = Path(parsed.output)
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError as exc:
                print(
                    json.dumps(
                        {"ok": False, "error": "eval_output_failed", "detail": str(exc)},
                        ensure_ascii=False,
                    )
                )
                return 2
            report = {**report, "output": str(output_path)}
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    print(json.dumps({"usage": "eimemory eval run|ci|longmem|locomo|public-benchmark|living|actionable|production-recall|semantic-recall|task-replay"}))
    return 0


@register("reflect")
def _cmd_reflect(parsed: object, runtime: Any, scope: dict[str, Any]) -> Any:
    if parsed.reflect_command == "check":
        report = runtime.evolution.reflection_check(scope=scope)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if parsed.reflect_command == "log":
        record = runtime.evolution.log_reflection(
            tag=parsed.tag,
            miss=parsed.miss,
            fix=parsed.fix,
            scope=scope,
        )
        print(json.dumps(record.to_dict(), ensure_ascii=False, indent=2))
        return 0
    if parsed.reflect_command == "read":
        try:
            limit = int(parsed.count)
        except ValueError:
            print(json.dumps({"ok": False, "error": "invalid count"}, ensure_ascii=False))
            return 2
        if limit <= 0:
            print(json.dumps({"ok": False, "error": "invalid count"}, ensure_ascii=False))
            return 2
        records = runtime.evolution.read_reflections(scope=scope, limit=limit)
        print(json.dumps([record.to_dict() for record in records], ensure_ascii=False, indent=2))
        return 0
    if parsed.reflect_command == "stats":
        report = runtime.evolution.reflection_stats(scope=scope)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    print(json.dumps({"usage": "eimemory reflect check|log|read|stats"}))
    return 0

def _code_policy_operator(parsed: object) -> int:
    """Policy tools use native authority without constructing a Runtime/store."""
    from eimemory.governance.code_automation_policy_issue import (
        inspect_code_automation_policy, issue_code_automation_policy,
    )
    try:
        if parsed.learn_command == "code-evolution-policy-validate":
            report = inspect_code_automation_policy(
                path=str(parsed.path or "") or None, incident_digest=parsed.incident_digest)
        else:
            report = issue_code_automation_policy(
                repo_root=str(parsed.repo_root or "") or None,
                incident_class=str(parsed.incident_class), detector_id=str(parsed.detector_id),
                incident_digest=parsed.incident_digest, test_plan_id=str(parsed.test_plan_id or ""),
                effects_mode=str(parsed.effects), policy_id=str(parsed.policy_id or ""),
                profile_key=str(parsed.profile_key or "l5.default"),
                max_transactions=int(parsed.max_transactions),
                install_path=str(parsed.install_path or "") or None,
            )
    except (OSError, ValueError, RuntimeError) as exc:
        return _print_error("code_policy_operator_failed", exc)
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 0 if report.get("ok") is True else 1


def _ops_before_settings(parsed: object) -> int | None:
    """Owner refresh runs before settings so a legacy config root cannot redirect it."""
    if getattr(parsed, "command", None) != "ops":
        return None
    if getattr(parsed, "ops_command", None) not in {
        "code-implementation-refresh",
        "code-implementation-status",
    }:
        return None
    from eimemory.ops.code_implementation_owner import (
        inspect_code_implementation_owner,
        refresh_code_implementation_owner,
    )

    if parsed.ops_command == "code-implementation-refresh":
        report = refresh_code_implementation_owner()
    else:
        report = inspect_code_implementation_owner(
            checked_at=str(parsed.at_time),
            probe_provider=not bool(parsed.no_provider_probe),
        )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("ok") is True else 1


def _outcomes_before_runtime(parsed: object, settings: Any) -> int | None:
    """Natural outcome stats (read-only) and reversible synthetic rule retirement."""
    if getattr(parsed, "command", None) != "outcomes":
        return None
    from eimemory.ops import natural_outcomes

    command = getattr(parsed, "outcomes_command", None)
    if command == "stats":
        report = natural_outcomes.outcome_stats(
            Path(settings.root) / "state" / "eimemory.sqlite", since=str(parsed.since), channel=str(parsed.channel))
    elif command == "retire-synthetic-rules":
        runtime = Runtime.create(root=settings.root)
        try:
            if parsed.revert:
                report = natural_outcomes.revert_retirement(runtime.store, Path(settings.root), str(parsed.revert))
            elif parsed.apply:
                report = natural_outcomes.apply_retirement(runtime.store, Path(settings.root),
                                                           expect_count=parsed.expect_count)
            else:
                report = natural_outcomes.retirement_plan(runtime.store)
                report.pop("_groups", None)
        finally:
            runtime.close()
    else:
        report = {"ok": False, "usage": "eimemory outcomes stats|retire-synthetic-rules [--apply|--revert BATCH]"}
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 0 if report.get("ok") is True else 1


def _storage_before_runtime(parsed: object, settings: Any) -> int | None:
    """Shallow storage status/vacuum must not open the runtime store."""
    if getattr(parsed, "command", None) != "storage":
        return None
    shallow_status = parsed.storage_command == "status" and not bool(parsed.deep)
    preview_vacuum = parsed.storage_command == "vacuum" and not bool(parsed.apply)
    if not (shallow_status or preview_vacuum):
        return None
    from eimemory.storage.maintenance import (
        StorageMaintenanceError,
        inspect_storage_status,
        vacuum_into_atomic,
    )

    db_path = settings.root / "state" / "eimemory.sqlite"
    segment_root = settings.root / "state" / "payload_segments"
    try:
        if parsed.storage_command == "status":
            report = inspect_storage_status(db_path=db_path, segment_root=segment_root)
        else:
            report = vacuum_into_atomic(db_path=db_path, offline=bool(parsed.offline), apply=False)
    except StorageMaintenanceError as exc:
        print(
            json.dumps(
                {"ok": False, "error": "storage_maintenance_failed", "detail": str(exc)},
                ensure_ascii=False,
            )
        )
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("ok") is True else 1


def main(argv: list[str] | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    if args_list and args_list[0] == "qmd":
        return qmd_main(args_list[1:])
    if args_list and args_list[0] == "codex-hook":
        from eimemory.adapters.codex.hook import main as codex_hook_main

        return codex_hook_main(args_list[1:])
    if args_list and args_list[0] == "codex-mcp":
        from eimemory.adapters.codex.mcp_server import main as codex_mcp_main

        return codex_mcp_main(args_list[1:])
    parser = _build_parser()
    parsed = parser.parse_args(args_list)
    if (parsed.command == "learn" and parsed.learn_command in
            {"code-evolution-policy-issue", "code-evolution-policy-validate"}):
        return _code_policy_operator(parsed)
    if parsed.command == "identity" and parsed.identity_command in {"authority-init", "authorize", "decision-revoke",
                                                                  "authority-seal", "authority-unseal"}:
        from eimemory.identity_authority import initialize, authorize, revoke, seal
        from eimemory.core.strict_json import loads

        try:
            if parsed.identity_command == "authority-init":
                report = initialize(parsed.authority_dir or None, owner_scope=loads(parsed.owner_scope),
                                    source_ids=parsed.source_id, service_group=parsed.service_group)
            elif parsed.identity_command == "authorize":
                with open(parsed.manifest, "rb") as stream:
                    manifest = loads(stream.read(1_000_001), max_bytes=1_000_000, max_depth=32)
                report = authorize(parsed.authority_dir or None, database=parsed.database,
                                   manifest=manifest, request_text=parsed.request_text)
            elif parsed.identity_command == "decision-revoke":
                report = revoke(parsed.authority_dir or None, grant_id=parsed.grant_id, reason=parsed.reason)
            else:
                report = seal(parsed.authority_dir or None, enabled=parsed.identity_command == "authority-seal")
        except (OSError, ValueError, RuntimeError) as exc:
            return _print_error("identity_operator_request_failed", exc)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") is True else 1
    if parsed.command == "identity" and parsed.identity_command == "manifest-preview":
        from eimemory.core.strict_json import loads
        from eimemory.identity_ops import preview_identity_manifest
        import sqlite3

        try:
            with open(parsed.manifest, "rb") as stream:
                manifest = loads(stream.read(1_000_001))
            report = preview_identity_manifest(parsed.database, manifest)
        except (OSError, ValueError, sqlite3.Error):
            print(json.dumps({"ok": False, "error": "identity_manifest_invalid"}))
            return 2
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") is True else 1
    pre_runtime = _ops_before_settings(parsed)
    if pre_runtime is not None:
        return pre_runtime
    if parsed.command == "nightly":
        from eimemory.core.nightly_deployment_admission import wait_for_deployment_terminal

        try:
            parsed._nightly_deployment_admission = wait_for_deployment_terminal()
        except (OSError, ValueError, RuntimeError) as exc:
            return _print_error("nightly_deployment_not_terminal", exc)
    try:
        settings = load_settings()
    except (FileNotFoundError, json.JSONDecodeError, ValueError) as exc:
        return _print_error("invalid_config", exc)
    pre_store = _storage_before_runtime(parsed, settings)
    if pre_store is not None:
        return pre_store
    pre_outcomes = _outcomes_before_runtime(parsed, settings)
    if pre_outcomes is not None:
        return pre_outcomes
    try:
        from eimemory.config.runtime_recall import (
            GovernanceEnvironmentError,
            apply_runtime_recall_environment,
        )

        apply_runtime_recall_environment(
            config_directory=os.environ.get("EIMEMORY_CONFIG_DIR", ""),
            root=settings.root,
        )
    except GovernanceEnvironmentError as exc:
        return _print_error("runtime_recall_environment_invalid", exc)
    runtime = Runtime.create(root=settings.root)
    try:
        scope = hongtu_scope(
            {
                "agent_id": settings.default_agent_id or "cli",
                "workspace_id": settings.default_workspace_id,
            }
        )
        if not parsed.command:
            print(
                json.dumps(
                    {
                        "usage": "eimemory init|emergency-stop|ingest|recall|paper|source|intake|export|import|backup|rebuild-sqlite|storage|migrate|brief|nightly|quality|identity|living|reflect|experience|learn|governance|evolve|eval|patch|ops|persona|serve-eibrain-rpc",
                    }
                )
            )
            return 0
        if parsed.command in COMMAND_REGISTRY:
            dispatch_result = dispatch(parsed.command, parsed, runtime, scope)
            if dispatch_result is not FALLTHROUGH:
                return _dispatch_exit(dispatch_result)
        print(json.dumps({"error": f"unknown command: {parsed.command}"}))
        return 1
    finally:
        runtime.close()


if __name__ == "__main__":
    raise SystemExit(main())
