---
AIGC:
  ContentProducer: '001191110102MAD55U9H0F10002'
  ContentPropagator: '001191110102MAD55U9H0F10002'
  Label: '1'
  ProduceID: 'bc7a2425-6837-4b53-b1dd-740bf81f9428'
  PropagateID: 'bc7a2425-6837-4b53-b1dd-740bf81f9428'
  ReservedCode1: '3ace922e-4b8b-4f43-9332-4696fdee4417'
  ReservedCode2: '3ace922e-4b8b-4f43-9332-4696fdee4417'
---

<h1 align="center">eimemory</h1>

<p align="center">
  <strong>Local-first memory and evidence-gated learning for long-running AI agents.</strong>
</p>

<p align="center">
  Durable context · Scoped hybrid recall · Reviewed knowledge · Replay, promotion and rollback
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#why-eimemory">Why eimemory</a> ·
  <a href="#runtime-integrations">Integrations</a> ·
  <a href="#current-validation-status">Validation status</a> ·
  <a href="https://github.com/darrowz/eimemory/releases/latest">Releases</a> ·
  <a href="#documentation">Docs</a>
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-green"></a>
  <img alt="Python 3.11 or newer" src="https://img.shields.io/badge/python-3.11%2B-blue">
  <img alt="Package version 1.15.140" src="https://img.shields.io/badge/version-1.15.140-blue">
  <img alt="Platform: Linux and macOS" src="https://img.shields.io/badge/platform-linux%20%7C%20macOS-lightgrey">
</p>

<p align="center">
  <img src="docs/assets/eimemory-github-hero.png" alt="Illustration of durable memory, retrieval, evaluation and governance" width="720">
</p>

`eimemory` preserves decisions, preferences, corrections, incidents, outcomes,
knowledge and capability evidence across agent sessions. It retrieves context
through CLI, Python, authenticated RPC and host adapters, then uses evaluation
and governance to decide whether a proposed improvement can advance.

**Package 1.15.30:** [release notes](docs/releases/v1.15.30.md) consolidate the
changes since the previous formal release, 1.14.101, including native Hermes
profiles, deployment recovery, vector readiness and hybrid recall. The notes
also describe the temporary recall policy v6 ranking floors and natural-traffic
scope requirements. Download versioned packages and checksums from the
[1.15.30 release page](https://github.com/darrowz/eimemory/releases/tag/v1.15.30).

**Native L5 maintenance:** nightly now persists the current native assessment after maintenance, uses exact-source quality and incident pages, and separates report-owned repair transactions from authorized shared product capability evidence. Watch and nightly share bounded system detection and recovery. See [the operator guide](docs/operations/l5-native-maintenance.md).

**Mainline 1.15.1:** existing memories with verified real Hermes business origins can qualify as business samples through native controlled recall. Protected source grants, exact physical versions and current-release verification bind this qualification; nightly and release closure report it as the main business result. New online traffic continues in separate `natural_*` statistics. Historical qualification reads the protected source grants directly, so new imports cannot evict the authorized cohort. Generic controlled benchmarks apply native visibility, exact scope/source and creation-cutoff filters before bounded candidate hydration, then independently recheck each actual stored source.

**Historical deployment and nightly snapshot: successful on 1.14.72 / `612dc458`.
Formal recall remains 0/3 and unaccepted.** Deployment receipt
`rec_fba7350aa0b4` records successful installation, binding refresh and health
checks on October 13, 2026 (Asia/Shanghai), with active RPC and matching current
and target releases. Nightly `ref_d6eb0f6e9c6f` ran 02:15:05–02:23:40 and
exited 0 with no failed steps.

Controlled memory evaluation passed **7 of 8 cases**. The failed known-item
case returned no final records. Its completed trace shows an available SQLite
source without fallback; the target was absent from the complete, untruncated
14-candidate source-returned window and subsequent candidate stages. This
excludes selector rejection of that target in this run. It does not establish
index absence: query generation, source matching and source-internal filtering
remain unresolved. Generated checks stay outside formal production evidence.
Collection created five cases and found 164 existing cases, with no collection
skips; all five new cases had empty candidates.
The review summary records 365 reviews, no pending/open reviews and
zero formally accepted cases. Nine evolution results each have zero candidate
hypotheses; an applicable knowledge link for the current gap revision is still
missing. See [team acceptance](docs/team-recall-acceptance.md).

One participant's small live Hermes readback on 1.14.69 reported healthy queuing,
retained source statements about a state change and an older state, but two empty
durable-memory queries. Exact source, scope, full commit and stage evidence were
not supplied; this cannot identify a particular defect or certify team recall.

Version **1.14.71** repairs mixed-input filtering, USER/ASSISTANT parsing,
current-source binding and event-time ordering in memory extraction. New
reference-only diagnostics trace the actual admission/model/write path.
The supplied execution receipts do not verify recovery of those two participant
queries, factual truth of model output or team recall quality. The 1.14.70
inventory, provider and controlled-retrieval contracts remain available;
their earlier source validation is separate from this production readback.
That historical policy v5 required three qualifying cases and trusted labels
within the exact dataset scope. The current v6 policy is described in the
[1.15.30 release notes](docs/releases/v1.15.30.md#recall-policy-changes-to-review-before-upgrading).
See the [receipt-based acceptance status](docs/acceptance-status.md).

Version **1.14.72** adds a private native trace for one controlled target,
retaining observed stage presence and the target's actual rejection reasons.
Missing measurements remain unknown. It preserves the original query, case ID,
expected record, selector, grounding and thresholds, without extra retrieval
reads or candidate injection. The supplied 1.14.72 readback verifies the trace
on that controlled failure, without certifying its recovery or formal quality.

Mainline **1.15.1** manages the existing standalone Feishu profile boundary during standard installation and checks compatibility before accepting host changes. Verified current semantic repairs can append a resolution only to their specific historical failure with complete input and result lineage. It limits deployment scope preflight to the securely loaded evaluation graph, recognizes configured agent renames without rewriting signed evidence, and verifies persisted bootstrap readiness. Report retries bind qualification and evaluator identity as well as rankings. It validates long production recall baseline ancestry without a fixed release-depth cutoff, preserving predecessor and evidence checks with cycle rejection. It captures real Hermes explicit recall calls using host invocation identity, exact source selection and opt-in private query storage. Nightly independently reviews the signed results and reports explicit relevance separately from natural recall quality and answer contribution. It also prepares owned Hermes handoff directories during installation so legacy group-writable profiles cannot silently stop automatic recall sampling. Blocked automatic prefetch now reports its reason and count while retaining the private outbox boundary and unacknowledged evidence. It keeps capability profiles and their real observations in the same exact registry partition after a configured agent rename, retires replaced bindings only after authenticated provider health and advertisement, and normalizes per-agent recall discovery to the base workspace. Genuine approved paper-pipeline sources retain their provenance for strict applicability review. Primary and supplementary FTS scans remain bounded to verified exact partitions with the original deadlines and ranking. The configured release evaluator uses the same independently authorized exact channel scope as nightly; dataset metadata cannot authorize a caller. Standard deployment and registered reruns safely carry the private binding path from the dedicated protected `runtime-authority.env` configuration file. These repairs do not replace natural-query, source-approval or formal release evidence.

1.14.118 corrects knowledge-refresh snapshot comparison for visible duplicate IDs and blocks ambiguous scope, source, projection lineage or occupied compiler targets before any batch write. A unique shared canonical paper remains readable, and unrelated duplicates do not block an independent refresh. The 254 current identity conflicts contain real payload differences and remain protected; 162 historical pairs are still unknown. See [acceptance evidence and limits](docs/acceptance-status.md).

1.14.117 gives the deterministic structured-recall selector the existing in-budget hydration and final-validation reserve. Collection receives an earlier cutoff inside the existing hard deadline. Incomplete collection remains degraded and cannot pass controlled evaluation merely because its target was returned. Slow collections may stop earlier; production acceptance requires the new release's own evidence.

1.14.116 removes four ambiguous bare Chinese words from default personal-preference triggers. Technical titles containing `直接`, `简洁`, `极简` or `废话` no longer lose valid facts merely because of those words. Existing personal and attribute queries keep their filtering contract. The 1.14.115 readback now attributes five misses to the preference branch and one to exhausted collection time; coverage and recovery still require fresh evidence.

1.14.115 verifies narrowly proven legacy identity round trips against the original payload checksum and records a separate final nightly command outcome after scheduler completion. Controlled queries removed by the runtime cleaner remain failed, explicitly unevaluable cases. It passes a uniquely authorized full channel scope to production evaluation only when the dataset exactly matches that independently resolved operator binding. It also persists memory-evaluation loader provenance and bounded replay-generation diagnostics. These changes retain strict scope, label and projection checks. It honors the existing operator-configured legacy-agent pins when resolving logical users and controlled benchmark channels. It attempts messaging recovery even when RPC start/restart or health fails, keeps application and background writers fail-closed, and isolates deployment-worker subprocess settings. It also keeps nightly dataset loading and evaluation in the same operator-bound logical scope, retains the verified release binding and execution ID in supervisor reports, and classifies rejected identity projections without bypassing their checks. These source fixes do not establish a new production nightly or formal acceptance. 1.14.90 routes the renamed agent to its existing capability registry partition. 1.14.89 supports renaming the primary agent (configured canonical id; legacy ids stay readable aliases). 1.14.88 evaluates each discovered agent in the scope its real traffic writes to, resolves operator CLI settings from the system config, and prints the deployment receipt ID. 1.14.87 adds `eimemory outcomes stats|retire-synthetic-rules` and stops the closure rehearsal from multiplying identical correction rules. 1.14.86 reports each nightly's own post-run recall smoke metrics (including `false_recall_rate`) in its diagnostics. 1.14.85 classifies Codex in-stream provider error frames and retries transient ones once. 1.14.84 makes daily research digests distinguishable (window-scoped notable claims, no re-dated copies, identical-body copies collapse to the newest in recall). 1.14.83 retries the post-deploy receipt on transient RPC warm-up. 1.14.82 fixes live-acceptance `recorded_at` provenance. 1.14.81 attributes every empty production-recall decision to its
emptying stage, exposes live-acceptance reuse provenance, and re-executes the
target deploy worker after fast-forward. 1.14.80 reports only in-run nightly rollbacks, no longer counts fully
session-deduped turns as empty production recalls, and has the deploy
worker restart every active Hermes profile gateway with the same stop-confirmed
boundary plus live-release bytecode cleanup. Since 1.14.79 the installer verifies the old Hermes gateway has stopped before starting
its replacement, so a denied stop cannot certify the still-running old process
as a fresh deployment. The installer preserves graceful-close compatibility only
after independent terminal-state verification. Platform lifecycle restrictions
still apply. 1.14.79 was deployed to honrui on 2026-10-14 (deployment receipt
and live-acceptance 10/10; formal recall quality remains unaccepted). See the
[deployment boundary](deploy/systemd/README.md#deployment-lifecycle-boundary).

Version **1.14.78** makes the nightly source-window regression deterministic
across clock-second boundaries and retains the October 13 business-closure audit fixes. Trusted
host identity governs access; Hermes captures and delivery acknowledgements
retain durable recovery state. Formal acceptance remains distinct from smoke
and legacy diagnostics. Valid failed capability checks enter the regression
state, and strict patch transactions feed their evidence back to the original
hypothesis. Backups retain the archived payloads required by their SQLite
snapshots. Knowledge previews and repeated persona corrections no longer consume
or apply the same work incorrectly.

The release also improves bounded review coverage, private Chinese query features,
configured-runtime evaluation and long-query candidate coverage. The existing
three-case floor, label trust, release authority, permissions and grounding remain
required. See the [audit and repair record](docs/audit/business-closure-remediation-2026-10-13.md).
Version **1.14.79** includes verified, exact-scope storage snapshots for knowledge reviews
and recoverable late Hermes injection/use acknowledgements. Missing source clocks
remain unknown; retries retain original verified deployment authority. Historical
usage and formal acceptance still require real signals. Deployment and business
acceptance for this candidate remain to be verified.

## Why eimemory?

- **Durable memory.** JSONL records, SQLite projections, provenance and recovery
  tools preserve operational context across sessions.
- **Scoped hybrid recall.** Lexical, graph, quality and recency signals select
  task-relevant context. Optional semantic retrieval requires an external
  OpenAI-compatible embedding API; without it, lexical and graph retrieval remain
  available. Optional [semantic admission](docs/deployment/semantic-admission.md)
  adds reranking, no-evidence decisions and separate positive/negative evaluation.
- **Reviewed knowledge.** Paper and URL intake retain raw artifacts, canonical
  text and parser manifests. Compiled claims and pages retain their provenance;
  malformed or unverifiable sources stay blocked.
- **Bounded learning.** Scheduled analysis turns weak signals and failures into
  hypotheses and candidate improvements. Isolated evaluation, evidence-bound
  replay, machine policy, observation and rollback govern promotion.
- **Explicit evidence.** Capability maturity is assessed by exact revision,
  provider binding, owner scope and deployed identity. Process health, smoke,
  memory benchmarks and formal business acceptance remain separate results.

The core is framework-agnostic and has no mandatory third-party Python runtime
dependencies. Optional PDF parsing, PostgreSQL, embedding services, model review
and host adapters add their own dependencies, costs and data boundaries.

## Quick start

Python 3.11+ is required. Install the source checkout in an isolated environment:

```bash
git clone https://github.com/darrowz/eimemory.git
cd eimemory
python -m venv .venv
source .venv/bin/activate
python -m pip install -e .

eimemory init
eimemory ingest "Be concise and direct" --title "Communication style"
eimemory recall "How should this agent reply?"
eimemory learn cycle --dry-run
eimemory doctor --json
```

For a reproducible install, check out a reviewed commit before installing.
Production uses [immutable releases](docs/deployment.md), rather than editable
source installs. The [Quick Start](docs/QUICKSTART.md) explains store paths, RPC
and evaluation; the [FAQ](FAQ.md) covers common questions.

```python
from eimemory import Runtime

runtime = Runtime.create(root="./data")
runtime.memory.ingest(
    text="Deploy only after tests and health checks pass.",
    title="Release rule",
    memory_type="fact",
    scope={"agent_id": "main", "workspace_id": "default"},
)
bundle = runtime.memory.recall(
    query="What is the release rule?",
    scope={"agent_id": "main", "workspace_id": "default"},
)
```

Use the public `Runtime`, RPC or adapter contracts. Keep runtime data and
credentials outside the source checkout.

## How it fits together

```text
CLI / Python Runtime / authenticated RPC / host adapter
  -> ingest, recall, verified outcome
  -> durable records + indexes + memory graph
  -> scoped retrieval and evidence assembly
  -> hypotheses + trusted evaluation + governance
  -> gated promotion + observation + ledger
  -> retain or rollback
```

| Plane | Main packages | Responsibility |
| --- | --- | --- |
| Data | `models`, `storage`, `raw`, `knowledge` | Records, artifacts, provenance, indexes and compiled knowledge |
| Recall | `recall`, `retrieval`, `embeddings`, `scoring` | Candidate generation, filtering, ranking and diagnostics |
| Control | `capabilities`, `experience`, `evaluation`, `governance` | Capability contracts, evidence, replay, promotion and rollback |
| Integration | `api`, `adapters`, `ei_bridge`, `cli`, `ops` | Public APIs, host hooks, RPC and operations |

See [Architecture](docs/architecture.md) and the [Module map](docs/modules.md)
for ownership and execution boundaries.

## Runtime integrations

Host adapters share the `agent.runtime.v1` lifecycle contract: recall, durable
capture, verified outcome and status. Authority is `per_channel`; Codex and
Hermes use separate channel scopes such as `embodied::channel::codex` and
`embodied::channel::hermes`. There is no implicit cross-channel recall.

| Host | Integration | Guide |
| --- | --- | --- |
| Codex | Session hooks and four MCP tools | [Plugin](integrations/codex/eimemory/README.md) |
| Hermes Agent | Native memory provider and host hook bridge | [Provider](integrations/hermes/eimemory/README.md), [hooks](integrations/hermes/eimemory_hook/README.md) |
| OpenClaw | Optional external plugin with eight lifecycle hooks | [Bridge](integrations/openclaw/eimemory-bridge/README.md) |
| eibrain / custom agents | Public Python facade and bounded HTTP/RPC | [Operations](docs/operations.md), [architecture](docs/architecture.md#integration-plane) |

OpenClaw is optional. The immutable installer accepts
`EIMEMORY_OPENCLAW_ADAPTER=auto|enabled|disabled` (default `auto`); an enabled but
incomplete integration fails closed. See the [systemd guide](deploy/systemd/README.md).

Remote clients configure `EIMEMORY_RPC_URL` and `EIMEMORY_RPC_TOKEN` outside
tracked files. Hook failures are bounded and fail-open for host availability;
persistence, trusted outcomes and promotion remain fail-closed for trust decisions.
Task attestation requires a separate host producer boundary.

```bash
eimemory serve-eibrain-rpc --host 127.0.0.1 --port 8091
curl -fsS http://127.0.0.1:8091/health
```

Health is unauthenticated; non-health RPC methods require the configured auth
and attestation policy. See the [RPC security runbook](docs/operations.md#rpc-security).

## Governed learning boundary

One production flow owns learning state:

```text
scoped outcomes + reviewed knowledge + adapter advertisements
  -> capability registry + sealed evaluation catalog
  -> hypotheses + replay + isolated evaluation
  -> autonomous_learning + promotion_manager
  -> observation + reward + ledger + rollback
  -> readiness assessment
```

- Executable evaluators come from trusted installed entry points. JSON, YAML,
  database records and advertisements cannot register evaluation code.
- A missing catalog, ambiguous hypothesis, absent binding or incomplete evidence
  remains a blocking gap.
- Code patches require exact repository identity, allowed files, digests and
  focused verification. Commit and production deployment default to off and
  require separate deployment-controlled machine policies and receipts.
- Learning cannot grant authority for spending, external sends, credentials,
  private-data export or irreversible deletion.
- L5 v3 tracks loop maturity, capability readiness, adapter readiness and
  deployment assurance separately. Historical profile readiness does not
  certify a different release or current business recall quality.

## Current package status (1.15.140, source package)

The [1.15.140 release notes](docs/releases/v1.15.140.md) are a test-only stabilization release: the raw support recovery deadline tests that race tight real-clock offsets against request setup now drive deadline expiry through a test-controlled shifted clock at the exact phase under test, so the 4-shard parallel `full_suite` no longer flakes under CPU load. Production behavior and recall-quality thresholds are unchanged.

The [1.15.139 release notes](docs/releases/v1.15.139.md) are a test-only stabilization release: migration/backup export test fakes for `_records_from_jsonl_log` now accept the `snapshot_bounds` keyword introduced in 1.15.138, and the slow-delta projection maintenance deadline test drives its embedder deterministically instead of relying on wall-clock timing, so the full suite passes under parallel shard CPU load. Production behavior and recall-quality thresholds are unchanged.

The [1.15.138 release notes](docs/releases/v1.15.138.md) eliminate live SQLite write-lock starvation during scheduled record backups by switching `_export_store_snapshot()` to a read-only WAL snapshot with point-in-time JSONL byte bounds (never holding `BEGIN IMMEDIATE`), and harden `code_evolution` lease renewal and worktree cleanup so transient `database is locked`/`busy` errors retry with bounded backoff, lease loss or DB-lock exits fail closed cleanly, and a worker that lost its lease never deletes the candidate worktree out from under a takeover owner. The [1.15.137 release notes](docs/releases/v1.15.137.md) make autonomous `code_evolution` git commits portable without host `~/.gitconfig` by supplying deterministic author/committer defaults (overridable via `EIMEMORY_GIT_*`/`GIT_*`) in `_git_environment()`, disabling GPG signing (`-c commit.gpgsign=false`) during headless commits, and catching `subprocess.SubprocessError` fail-closed across `materialize`, `commit`, and `push`. The [1.15.136 release notes](docs/releases/v1.15.136.md) tighten Hermes outbox host-root verification: when the unsandboxed host probe answers, its evidence is authoritative and a contradicting, malformed, or oversized answer is rejected instead of falling through to the read-only `/` sandbox fallback, which now applies only when the probe itself fails. The outbox namespace-owner tests pin the `/` mount flags so they no longer depend on whether the suite runs inside `bwrap --ro-bind / /`. The [1.15.135 release notes](docs/releases/v1.15.135.md) harden isolated `bwrap` sandbox root-ancestor verification (`outbox.py`, `runtime_manager_current_user.py`, and `test_current_user_enrollment.py`) and align the remaining full-suite sandbox contract tests (`test_governance_bytecode_boundary.py`, `test_installer_postgres_dependency.py`, and `test_projection_maintenance_deadline.py`) for 100% green sharded `code_evolution` live-fire verification. The [1.15.134 release notes](docs/releases/v1.15.134.md) add zero-dependency, isolated-sandbox parallel sharding for autonomous `code_evolution` `full_suite` verification, optimize the >10,000-row export test setup, and close pre-existing full-suite regressions (ARCH-01 import boundary, `chat_temporal` malformed-marker and `MemoryAPI.__new__` guards, release-impact domain coverage, and Codex plugin version sync). The [1.15.133 release notes](docs/releases/v1.15.133.md) add an official user-mode enablement command for managed incident authority (`deploy/enable_user_managed_authority.py`) and a controlled live-fire drill (`eimemory learn code-evolution-live-fire-drill`) that exercises the real patch, push, managed deploy, observation, and rollback path. The [1.15.133 release notes](docs/releases/v1.15.133.md) align all seven standing-grant code-evolution routes with the strict native policy loader (`l5.control_plane_wiring` and `release.closure_report_failure`), pre-validate policies before atomic publication, and recover orphaned machine-owned intents instead of deadlocking as `manual_policy_present`. The [1.15.128 release notes](docs/releases/v1.15.128.md) add a single bounded retry in `evaluate_memory_recall()` exclusively for transient `retrieval_status="unavailable"` (SQLite contention during nightly maintenance) while keeping `no_evidence` and persistent unavailability fail-closed. The [1.15.127 release notes](docs/releases/v1.15.127.md) make `HermesMemoryProviderCore.queue_prefetch()` a no-op so Hermes's post-turn speculative `queue_prefetch_all` hook no longer creates phantom `ever_injected=0` / `not_used` proactive decisions or poisons `session.volunteered_refs` for the next real turn. The [1.15.126 release notes](docs/releases/v1.15.126.md) stop systemd capture-scope repair from overriding `/etc/eimemory/native-capture.env` via `Environment=` in `95-release-scope-binding.conf`. The [1.15.125 release notes](docs/releases/v1.15.125.md) fix the 1.15.124 regressions: 「目的项目」「别的项目」keep 目的/别的, 「本次石湾项目」「本来石湾项目」extract 石湾, and bare 本/该/此/某 are no longer carved out of words such as 本溪 or 此刻; the 1.15.124 frame peeling is kept. The [1.15.124 release notes](docs/releases/v1.15.124.md) peel project identity with a structural `GrammarFrame* + ContentName` rule (optional trailing linking 的), so stacked frames and bare stems such as 「我们现在的石湾项目」「现在石湾项目」「石湾的项目」「新的石湾项目」extract 石湾. The [1.15.123 release notes](docs/releases/v1.15.123.md) strip leading speaker/possessor, demonstrative, or time phrases ending in 的 by grammatical class, so 「咱们的石湾项目」is 石湾. The [1.15.122 release notes](docs/releases/v1.15.122.md) drop a leading possessive or demonstrative plus 的 from project identity, so 「我的石湾项目」is 石湾. The [1.15.121 release notes](docs/releases/v1.15.121.md) drop a leading time/deixis phrase plus 的 from project identity, so 「现在的石湾项目」is 石湾. The [1.15.120 release notes](docs/releases/v1.15.120.md) keep full-query project identity for preamble names such as 石湾 while time/deixis before 项目 (`现在`) stays a non-identity. The [1.15.119 release notes](docs/releases/v1.15.119.md) rejected those false time/deixis project identities. The [1.15.118 release notes](docs/releases/v1.15.118.md) made attributed assistant conclusions deliverable. Conversation episode lanes, RelevanceAdmission, and the 0.08 floor stay unchanged.

The [1.15.111 release notes](docs/releases/v1.15.111.md) teach the L5 reader to read nested controlled-drill terminal-receipt qualification facts (`observation_valid`, `deployment_receipt_digest`, bounded-verification tags) that were previously stored under `payload.payload`, and flatten new drill receipts to the same top-level shape as organic sedimentation. Without that, a real `succeeded_sedimented` current-release drill stayed `transaction_evidence_unverified` / `observation_not_valid` even with a bound terminal receipt. These changes do not invent catalog or recall passes, treat smoke as judged quality, or lower organic-incident thresholds.


The [1.15.99 release notes](docs/releases/v1.15.99.md) stop official learn-watch and code-evolution grant admission from treating a temporarily non-active `code.implementation` definition as a missing `code.implementation.exact` Profile. The exact Profile and `l5.default` are unchanged; official incubation now runs before code evolution in the same nightly. These changes do not invent catalog or recall passes, treat smoke as judged quality, lower thresholds, or certify product L5 completion.

The [1.15.98 release notes](docs/releases/v1.15.98.md) let official capability revalidation finish when an equivalent evaluation spec is already stored under a different profile context, instead of treating `CapabilityIdempotencyConflict` as a failed acceptance and quarantining an already-active `code.implementation` definition. Other capabilities that still lack bindings or catalog cases stay waiting. These changes do not invent catalog passes, treat smoke as judged quality, lower thresholds, or certify product L5 completion.

The [1.15.97 release notes](docs/releases/v1.15.97.md) close a Hermes delivery-archive gap: official `pre_api_request` snapshots `pm:` citations from the exact model-facing request, so later persist cleanup that drops the `api_content` sidecar can no longer hide a real delivery from `post_llm_call`. Offered prefetch that never reached the request is still not acknowledged. These changes do not invent labels, treat smoke as judged quality, lower thresholds, or certify product L5 completion.

The [1.15.96 release notes](docs/releases/v1.15.96.md) keep official collection diagnostics honest about upstream HTTP 403/429 `fetch blocked` results, but no longer treat a pure upstream block as a fatal official nightly failure. Sources stay enabled and thresholds are unchanged. These changes do not invent catalog or recall passes, lower L5 thresholds, or certify product L5 completion.

The [1.15.94 release notes](docs/releases/v1.15.94.md) classify the 1.15.93 repairable-evolution detector on the official production path map and add an official exact `code.implementation` Profile bootstrap. The generic `l5.default` selector is unchanged. Standing-grant preparation can now name `code.implementation.exact` without lowering thresholds or installing a grant in the package. These changes do not invent catalog or recall passes or certify product L5 completion.

The [1.15.93 release notes](docs/releases/v1.15.93.md) describe a constrained expansion of limited self-evolution: official current-release diagnostic failures in recall quality, capability evolution, and L5 control-plane or loop steps can open a bounded transaction, while evidence waits still do not invent samples, hypotheses, receipts, or lower thresholds. These changes do not invent catalog or recall passes, install a standing grant in the package, or certify product L5 completion.

The [1.15.92 release notes](docs/releases/v1.15.92.md) describe an official-installer repair: existing tip-identity env files used by ad-hoc doctor/CLI shells have their runtime commit refreshed on switch, so those files no longer lag the managed systemd drop-ins. These changes do not invent catalog or recall passes, lower L5 thresholds, or certify product L5 completion.

The [1.15.91 release notes](docs/releases/v1.15.91.md) describe a post-deploy closure wiring repair: the isolated controller Python can import the official recall-profile helper from the release tree, and `eimemory/config/runtime_recall.py` is classified on the production path map. These changes do not invent catalog or recall passes, lower L5 thresholds, or certify product L5 completion.

The [1.15.90 release notes](docs/releases/v1.15.90.md) describe a doctor/L5 wiring repair: the CLI loads the official RPC/nightly recall profiles before opening a runtime, and current release lineage no longer falls back to an older evidence-free attestation when a newer record fails recomputation. These changes do not invent catalog or recall passes, lower L5 thresholds, or certify product L5 completion.

The [1.15.89 release notes](docs/releases/v1.15.89.md) describe doctor and catalog-incubation repairs: L5 v4 reports are no longer misread as missing legacy v1 gates, code-implementation owner inspect follows installation default scope, and a quarantined catalog definition can reopen to discovered for a new preflight cycle. These changes do not invent catalog passes, lower L5 thresholds, or certify product L5 completion.

The [1.15.88 release notes](docs/releases/v1.15.88.md) describe a separate current-user enrollment route and host-attested input provenance. Historical custody is preserved as a distinct requirement. Only authenticated external-input observations can authorize new natural-data learning credit; legacy input origin remains unknown. The deployed 1.15.87 operational release passed its persisted native closure and retained synthetic RAW Top-1 109/120 and Top-5 119/120. Each new release and native enrollment needs its own verification. These measures do not certify natural answer accuracy, delivery, human authorship or L5 task success.

The unchanged 200-question public RAW fixture retains answerable Top-1 109/120 and Top-5 119/120. Default RAW correct-empty retrieval stays 0/80; explicit fact-citation gating reaches 5/80 with no added answerable empty retrieval or admitted reorder. These are retrieval results on a repeatedly used regression set, not final model-answer accuracy. The [1.15.80 release notes](docs/releases/v1.15.80.md) describe the retained ranking baseline.

The [1.15.79 release notes](docs/releases/v1.15.79.md) cover valid-time semantics on ordinary Runtime chat capture, L1 extraction and prefetch/recall using the existing canonical store. The ordinary Runtime integration is enabled; the separate structured temporal-fact API remains opt-in. Default-off readers withhold managed temporal bodies instead of treating obsolete observations as current facts.

Supported, explicitly dated assertions retain scoped source evidence and interval-local corrections/retractions; omitted or malformed proposals conservatively remove certainty. Old-binary access to a store populated by this integration is unsupported and rollback compatibility is outside this release scope. Full knowledge-time replay, general extraction accuracy, production latency and L5 are not certified by source tests. Failed answer-form support filtering remains excluded; the accepted RAW ranking baseline is retained.

### Retained 1.15.77 recovery and diagnostics context

See the [1.15.77 release notes](docs/releases/v1.15.77.md) for native provider
routing, receipt persistence and selected L1 recovery repairs, and the
[1.15.69 release notes](docs/releases/v1.15.69.md) for installation options
and the current recall policy. The dated
production observations below retain their original version and evidence scope.

Recall mechanism acceptance may use one formally accepted role report with its original scope and release authority. Roles missing natural labels remain unevaluated; known quality, permission and execution failures still block. Role coverage and L5 are separate. Auto review uses the latest independent semantic observation, retries transient failures in later bounded cycles, and reports operator / auto_review / unknown provenance without creating natural samples.

An operator can authorize `controlled_existing_memory` production operation acceptance with the protected root-owned `/etc/eimemory-controlled-production-acceptance/policy.json` (`controlled_production_acceptance_policy.v1`). The policy binds the actual operator request digest, owning deployment scope, every colleague's exact Hermes scope/source, an old-memory cutoff, at least three cases per scope, a maximum of fifty cases, a receipt lifetime of at most 24 hours, and the live `engine_contract_digest`. Where nightly's service scope and deployment's real Hermes scope differ, the root policy can explicitly list up to four `additional_owner_scopes` under the same tenant and primary agent. Every caller must exactly match one listed owner; each receipt retains its actual owner and release authority. Derive that digest with `digest(controlled_retrieval_contract(runtime))` under the actual RPC retrieval configuration; a lexical-only evaluator cannot substitute for the configured vector path.

The native evaluator selects existing authorized records, seeds nothing, and signs a current-deployment receipt only when every colleague's controls pass with complete collection, no fallback and no exhausted budget. Verification checks policy, signature, freshness, latest attempt and exact source versions again. Standard release closure additionally checks replay, live tasks, the external channel and two actual stability observations at least 60 seconds apart. Its `controlled_production_release_closure` result admits production operation with `production_quality=controlled_accepted`; it does not certify natural-query semantics, no-answer behavior, memory contribution or L5. For historical business qualification, the protected policy additionally sets `purpose=historical_business_qualification` and an exact `business_sources` list. Each grant binds the source reference, all three physical version tokens and its native `hermes.memory` or `hermes.l1` origin. Native imports retain their file/text digests; extracted memories retain their same-scope original-turn parents. These real business memories count as qualified business samples after complete controlled retrieval. A fresh signed receipt reports `business_origin=historical_business` and `validation_method=controlled_recall`; main recall quality uses `historical_business_memory_controlled`, and closure reports `closure_scope=historical_business` with `production_quality=historical_business_accepted`. New online traffic and its collection waits remain separately visible through `natural_*` fields, without blocking this qualified business closure. The default without an operator policy retains the existing natural-evidence gate.

PostgreSQL health exposes a separate `current_readiness` observation from an actual bounded read-only vector query, with current index fingerprints and consistent SQLite authority snapshots checked before and after. Last business-query errors remain visible independently. An index catch-up can restore measured readiness without reviving an old query proof; timeouts, stale authority and incomplete observations remain blocking. Registered closure reruns return nonzero when business admission is denied.

Standard bootstrap, release closure and registered reruns load the same ordered PostgreSQL, embedding, reranker, vector-serving, caller-recall and recall profiles as the deployed runtime. The loader imports only retrieval/capture settings; RPC credentials and release authority remain separately configured. Stability observations describe the measured short interval and the latest verified backup, rather than promising long-term availability.

The subject-projection operator (`python -m eimemory.subject_projection_cli --help`) repairs only individually verified legacy Hermes turns. Preview and authorization validate the exact source versions and original Feishu DM turn; an independent root-owned authority grants the exact manifest. Apply runs as the database owner and creates new current-subject records with lineage. It preserves the original conversation layer, original records, old signatures and natural sample counts. Revocation or source drift prevents current retrieval, cached delivery and new acceptance. Never map an entire fallback-user partition: one partition can contain several real users.

Historical origin and validation method are separate facts. The protected historical-business path qualifies verified existing business memories as business samples. Generic old-memory regressions and explicit historical-evidence diagnostics retain their own narrower evidence; none reconstructs an unobserved original host delivery or creates new online traffic. Generic queries retain the default raw-conversation filter; an authorized historical-evidence diagnostic must declare its new context and preserve the exact scope/source restrictions.


The current source repair covers the audit's sixteen findings with native
positive/negative, restart, transport-loss and authorization regressions. Review
results, capability state and recovery receipts must follow actual evidence;
execution success cannot certify business success. Hermes integration remains
configuration-driven, with no hardcoded profile, identity or provider route.
See [repair contracts and verification](docs/audit/business-closure-remediation-2026-10-13.md)
and [production acceptance status](docs/acceptance-status.md).

The controlled-target eligibility and native source diagnostics remain
available. An ineligible target is not an evaluable pass; empty eligible datasets
cannot pass. The historical 1.14.127 operator readback binds 1.14.127 / `e78f1c11` to
October 18 nightly `rec_d8fabd35788b` and independent command outcome
`ref_185a0628fe88`. Controlled memory passes ten of ten with complete source
collection; the previous incomplete target returns in 308 ms. Production recall
passes three of three with three accepted cases. Identity repair reports zero
blockers and retains both original versions for all 254 governed pairs.
The command exits 0 with no failed steps. Formal overall recall quality still
awaits the other agents' valid evidence; dynamic capability evidence also waits.
The newer mainline source changes require their own deployment and same-commit
nightly evidence before production recovery is claimed.

Controlled known-item checks can observe one exact target through the native
retrieval path. This private trace binds to one engine, source, scope and query,
isolates nested/concurrent recalls, and records missing measurements explicitly.
Query-generation diagnostics retain only the source field, length and truncation,
without query text. Failed-case summaries retain the new trace for subsequent
runs. The change adds no search, record read or candidate and leaves the query,
case ID, expectation, selector, grounding and acceptance thresholds unchanged.
The 1.14.71 report cannot acquire these missing historical target measurements;
an isolated synthetic reproduction cannot establish its real query type or
target membership. See [controlled evaluation](docs/evaluation.md#controlled-target-stage-trace-11472).

Mixed input with an independent statement followed by a question can reach
the existing extractor model. An empty formatted USER section no longer absorbs
an ASSISTANT line, and an embedded USER quotation cannot create a user turn.
Whole-input secrets/automation checks, size limits and output constraints remain
in force. Source reloads use the current persisted conversation material rather
than stale caller text; state writes use an atomic source-time guard.
That guard covers already established same-key or explicit update-target
relationships; it does not merge every paraphrased state or correct every
assistant conclusion.

New extraction diagnostics bind references and material digests to actual input,
model, filter and store outcomes. They neither certify every model-generated
fact nor fill missing historical diagnostics. Existing `NoMemory` outcomes are
not bulk replayed or relabelled. See
[extraction provenance](docs/operations.md#conversation-capture-and-memory-extraction).

Knowledge inventory review now advances through bounded persistent pages instead
of treating the first fixed window as the whole corpus. Applicability remains
blocked until the complete scan supports one unambiguous eligible source.
Provider failures receive safe diagnostic categories, while controlled known-item
misses retain bounded retrieval-stage metadata. These diagnostics do not change
ranking or establish the cause of the reported 1.14.69 miss. See
[inventory progress](docs/operations.md#knowledge-applicability-for-capability-gaps)
and [controlled evaluation](docs/evaluation.md#controlled-baseline-from-existing-memory-11469).

A successfully generated replay with no retrieval cases can use existing,
authorized records for a controlled baseline when no configured dataset is
selected. It exercises the real runtime recall path and revalidates source
identity around retrieval. Configured input errors and unconfirmed replay
success cannot activate fallback. A controlled pass remains outside natural
production labels, independent memory acceptance and correct no-answer evidence.
See [controlled memory checks](docs/evaluation.md#controlled-baseline-from-existing-memory-11469).

Missing knowledge links can receive a tool-free review through the installed
Hermes runtime. Exact capability revisions, approved paper-backed knowledge,
canonical quotations and source trust bind each applicability receipt; changed
or revoked evidence invalidates it. Missing transport, evidence or unambiguous
applicability remains blocked. See
[knowledge-gap review](docs/operations.md#knowledge-applicability-for-capability-gaps).

The official Hermes v2 route can build a known-gap maintenance proposal under
the intersection of registered candidate bounds and a trusted machine policy.
Independent suite evidence, provider attestation, isolated verification and
the existing transaction owner govern effects and recovery. Known or user-reported
maintenance cannot certify autonomous discovery or product completion. The
1.14.72 readback reports successful deployment and nightly execution, but nine
evolution results still have zero candidates and no successful maintenance
transaction is supplied. See
[Hermes maintenance authority](docs/operations.md#hermes-v2-known-gap-maintenance).

Nightly diagnostics retain `production_recall_collection` with actual
new/existing counts, skips and up to 50 new pending/capture references, preferring
nonempty new cases. Only those exact IDs are joined to this run's review results.
Missing, ambiguous, reused and truncated references remain explicit; signals
not yet checked remain unknown. Semantic observations have separate counters.
See [the collection contract](docs/operations.md#nightly-production-case-collection-diagnostics).

Nightly failure reasons now include up to five native review-receipt/pending-case
ID pairs per reason. A rare reason retains its own window even when common
failures dominate. Missing references and truncated projections remain explicit;
no query or memory body is copied. See
[review reference diagnostics](docs/operations.md#nightly-review-receipt-references).

New proactive decisions persist `retrieval_diagnostics.session_dedupe` with
removed record/source IDs, prior decision/citation references, observed state
and timestamps, and the deduplication basis. Reads share one SQLite snapshot.
Up to 64 witnesses are retained; total counts and truncation remain explicit.
An in-flight reservation is distinguished from prior injection or host feedback.
These diagnostics do not certify actual use, recall quality or a correct
no-answer, and do not add historical items to the current evaluation candidates.
See [the diagnostic contract](docs/operations.md#session-deduplication-provenance).

Authenticated health uses bounded, runtime-local storage and retrieval
snapshots. A failed storage probe refuses readiness; optional retrieval timeout
marks the source unavailable. Repeated requests reuse one in-flight reader,
and expired healthy snapshots do not certify blocked refreshes. Authenticated
liveness skips these readers and cannot substitute for deployment health.
The operator's subsequent 1.14.66 readback reports deployment and nightly
execution success; business evidence remains insufficient.

Current policy **`production_recall_gate_policy.v6`** retains the minimum of
**3 qualifying cases and 3 trusted labels** introduced by v5. It temporarily
sets the absolute **MRR floor to 0.50** and **nDCG@5 floor to 0.55**. Historical
v5 payloads retain their **0.80/0.80** ranking floors; v4/v3/v2 payloads also
retain their original 15-case/15-label minimums. Historical baselines are
validated against their recorded supported policy, without rewriting receipts.
Pollution, leakage, release authorization, exact scope/source, other metric
limits and noninferiority checks remain in force. G2c forces separate evaluation
only for authorized agent/profile scopes with natural traffic; zero-traffic
profiles remain visible in inventory and diagnostics. The G3 semantic judge
retains its `max_new=8` limit. These temporary floors and traffic
coverage rules do not establish recovered quality for every installed profile.
The reported 1.14.72 execution does not certify business recall quality. Existing memory can supply
controlled positive targets and companion checks; generated questions remain
controlled acceptance, outside natural production gold. See
[using existing memory](docs/team-recall-acceptance.md#using-existing-memory-for-four-checks).

Digest/synthesis pages now use their full content, date and evidence identity
for deduplication. A shared summary prefix no longer merges different daily
aggregates or replaces a digest with a topic page. An isolated native smoke
reproduces the earlier loss and retains the dated target after this repair,
using the same query and expected ID. Exact duplicate collapse, source quotas
and ordinary-query digest suppression remain in place.

Persisted diagnostic recall reports now retain expected record IDs alongside
returned IDs, and explicit error-rate numerator/denominator counts. Query text,
titles and memory bodies remain excluded. These fields help trace a failed
known-item case without changing the metric or the ≤0.05 error-rate threshold.
The historical 1.14.63 nightly reports smoke 10/10. The subsequent 1.14.66
execution succeeded, but formal business evidence remains insufficient.

Nightly summaries now preserve the fixed review failure codes for capture
authority, missing original queries, low-signal features, unavailable candidates
and semantic input failures. A versioned diagnostic catalog replaces the
incomplete reason list. Unknown text stays redacted; oversized reason maps
report truncation. This changes diagnosis, not review eligibility or quality gates.

Automatic production-query review now records a durable **pass or fail** for each
scanned case. Insufficient signals, unavailable semantic review or disabled
approval produce a completed non-passing conclusion with reasons. They do not
create trusted labels. Original captures remain active, and later evidence can
trigger a new review; repeating unchanged evidence reuses the same receipt.

Semantic review and research review share Hermes runtime discovery, including
relocated launchers and console installations. Semantic review retains its
tool-free, read-only child process. Nightly receipts preserve review conclusion
counts/reasons, memory dataset diagnostics and reported hypothesis counts;
missing fields remain unknown.

Research review now automatically discovers the service user's installed Hermes
runtime and reads its current provider, model and credential configuration.
It supports installation-bound launchers, Python console installs and legacy
source virtual environments without a fixed host path or model. Explicit review
commands remain available. SDK responses must identify the actual model, and
failed or tool-calling responses remain unavailable.
The requested model selection is `gpt-6.1-sol` with `low` reasoning; the bridge
reads it from the active Hermes profile and delegates reasoning wire parameters
to the installed provider adapter.

Deployment tests isolate the service account's OS home and system PATH. They
separately require rejection without a service Hermes installation and discovery
of an installed runtime with its current configuration, even when the deployment
controller uses a different HOME or route. Changing only the test process's HOME
does not isolate the account lookup used by deployment preflight.

Earlier repairs add durable research-review diagnostics and check managed
review configuration before switching releases. They also include
configured model review, strict review validation, separate catalog and retrieval evaluation, persisted
not-run memory receipts, and exact binding diagnostics with consistent time
cutoffs. Package and Codex/Hermes plugin versions are aligned.

The operator reports accepted deployment, healthy current services and successful
nightly execution for **1.14.63 / `4fbcbbc9`**. Smoke is 10/10; formal recall
quality and capability evolution remain unaccepted. These results belong to
that exact deployed commit. See [1.14.63 changes](CHANGELOG.md#11463) and
[workflow repair details](docs/acceptance-status.md#mainline-workflow-repairs).

## Current validation status

The earlier detailed controlled-recall readback is **1.14.72**, full commit
`612dc458322eb60f1631b4605b0a30eb8a517e99`: deployment acceptance passed
(`rec_fba7350aa0b4`), and nightly `ref_d6eb0f6e9c6f` exited 0 without failed
steps. Controlled checks passed seven of eight cases. The empty known-item case's
target was absent from the complete source-returned window of 14 candidates and
subsequent candidate stages. It therefore did not enter the selector in this run;
the cause before source return remains unconfirmed. Five new captures have empty
candidates; 365 reviews have no pending/open work and **0/3** formally accepted
cases. Nine evolution results have zero candidates and lack an applicable
current-revision knowledge link. Participant-level recovery, formal business
quality and a successful evolution transaction remain unverified. Earlier
1.14.71 and 1.14.69 outcomes retain their own run identity, including the older
failure and historical off-topic references in
[the receipt history](docs/acceptance-status.md).

### Historical 1.14.63 deployment and smoke

An earlier operator-supplied persisted-receipt readback covers **1.14.63**,
full commit `4fbcbbc99e228c753c2e0e255b7bad264a98c01a`. Deployment completed on
October 11, 2026 at 12:09:26; nightly ran 12:09:26–12:17:36 (reported local
times; receipt timezone field not supplied).
Nightly produced 5,981, promoted 10 and rolled back 54. At that readback, the RPC process,
storage and readiness are reported healthy. References: deployment association
`rec_c37c15ee113e`, nightly `ref_840ade0e6fbf`, quality `ref_6ae80df64e32`.
The operator only read existing receipts, without a rerun or production change.
The documentation publisher has not independently queried production.

| Check | Reported result | Meaning |
| --- | --- | --- |
| Deployment and current services | `ok=true`; install, binding refresh and health exits 0; live path matches receipt | Deployment receipt acceptance passed; RPC/storage/readiness healthy |
| Nightly execution | Exit 0, `execution_ok=true`, no failed steps | The preceding smoke violation did not recur; evidence insufficiency remains a non-actionable execution wait |
| Known-item smoke | **10/10**, 0 failed; error rate **0.00**, hit@1/hit@5 **1.00** | Fixed known items are retrievable; natural-query quality is not certified |
| Team recall in actual Feishu conversations | **Unverified** | Each participant needs verified session identity, natural questions, no-answer near neighbors, permission checks and source readback |
| Automatic recall-label reviews | **321 reviewed, 0 passed, 0 pending** | Reviews concluded; no accepted cases produced |
| Formal recall quality | **Not accepted**: `gate_ok=false`, `recall_quality_evidence_incomplete`, 0/15 cases | Policy v4 requires 15 cases / 15 labels overall; coverage is limited to observed dataset hosts |
| Memory benchmark | **Not evaluated**: 0 retrieval cases, `memory_eval_dataset_empty` | No memory benchmark ran; current dataset source was not supplied |
| Dynamic evolution | **9 results**, each with 0 candidate hypotheses | Producer lacks an applicable knowledge link: `no_applicable_knowledge_link_for_gap_revision` |

These are historical production checks for 1.14.63. The new 1.14.64 minimum is
3 cases / 3 labels; it does not rewrite the reported denominator or produce new
accepted cases. Team conversation checks remain unverified.

The earlier **1.14.62** durable summary confirmed the classification repair:
`pending_capture_boundary_invalid` **10**, `pending_capture_decision_missing`
**186**, `semantic_judgment_not_delivered` **6**. These three codes are preserved
directly. The last count was 5 in the earlier 1.14.61 run and 6 in 1.14.62;
current 1.14.63 reason counts were not supplied.
Reason occurrences can overlap and do not establish the cause of the smoke miss.
That run's failed target `digest_bc2b3a1308f3d795` returned a topic and another digest,
matched neither, and had smoke noise 1.0. Operator comparison confirms the two
digests have different dates (October 10 and 11), identical 256-source sets and
identical summary prefixes. The local collision repair matches that record
shape; the actual failed run's stage trace was not supplied, so the loss at
deduplication is not independently confirmed for that historical execution.
The later 1.14.63 receipt reports zero smoke failures. A per-case identity
comparison or historical stage trace was not supplied, so it cannot establish
which previous case was rerun or prove the historical loss stage.

The earlier **1.14.57 / `eab88240`** smoke passed 10/10, with hit@1, hit@5 and
MRR 1.00 and P95 340.8 ms. Its noise **0.80** and precision@3 **0.333** remain
historical smoke observations. The 1.14.62 error-rate violation was a separate
measured failure; the historical 1.14.63 smoke reports 0.00. Formal standards remain noise **≤0.40** and
precision@3 **≥0.60**; completed failed reviews do not count as accepted labels.

The intervening **1.14.58 / `534bb2f0`** nightly failed at research review
(`ref_4cc83efb2f5d`). Separate detailed-record readback established
`research_review_llm_unconfigured`; its durable summary omitted per-record
errors. That historical failure does not describe the latest execution result.

Mainline **1.14.59** adds bounded review failure reasons to durable nightly
receipts, including command/bridge failures and review validation errors, and
blocks managed deployment before switching when the durable review route is missing or invalid.
Mainline **1.14.60** adds automatic Hermes review routing and configuration
discovery to deployment preflight. These changes keep all formal quality gates.
Version **1.14.61** completes non-passing automatic reviews and shares runtime
discovery with the semantic judge. Version **1.14.62** expands safe reason
diagnostics, confirmed in the earlier operator readback. Version **1.14.63**
repairs digest identity collisions and preserves expected IDs/error-rate counts.
Deployment, nightly and smoke have now passed their reported checks; formal
business acceptance remains open.
The 1.14.58 repairs covered model-command routing, memory/catalog separation,
persisted not-run evidence and binding diagnostics. Those historical repairs
did not establish new production acceptance or change thresholds. The temporary
ranking-floor changes in 1.15.30 are documented separately in the
[release notes](docs/releases/v1.15.30.md#recall-policy-changes-to-review-before-upgrading).
See [acceptance status and remaining work](docs/acceptance-status.md).

## Development and deployment

Install `pytest` separately and run the suites affected by the change. Then:

```bash
python -m compileall -q eimemory
git diff --check
```

Release verification and production acceptance are separate checks. See
[Contributing](CONTRIBUTING.md). Production installation uses an exact commit:

```bash
deploy/install_immutable_release.sh <full-40-character-commit>
```

Verify the current-release symlink, RPC identity, managed services and persisted
acceptance evidence after installation. Health or a systemd exit code alone
cannot close the recall gate.

## Documentation

| Document | Contents |
| --- | --- |
| [Documentation index](docs/README.md) | Guides by task and historical evidence boundaries |
| [Quick Start](docs/QUICKSTART.md) | Install, ingest, recall and local diagnostics |
| [FAQ](FAQ.md) | Configuration, integrations and readiness questions |
| [Acceptance status](docs/acceptance-status.md) | Latest reported receipts, unchanged standards and remaining work |
| [Architecture](docs/architecture.md) / [Module map](docs/modules.md) | Data flow, public surfaces and ownership |
| [Evaluation](docs/evaluation.md) | Smoke, memory benchmarks, catalogs and formal acceptance |
| [Deployment](docs/deployment.md) / [systemd templates](deploy/systemd/README.md) | Immutable releases, services and recovery |
| [Operations](docs/operations.md) | Channel setup, security and live verification |
| [Comparison](docs/COMPARISON.md) | Choosing and combining memory approaches |
| [L5 v3 architecture](docs/architecture.md#dynamic-l5-v3) | Readiness axes and maturity contracts |
| [Changelog](CHANGELOG.md) | Released behavior and historical changes |

Dated audit and plan documents preserve their original evidence. Read them as
historical records; use current release-bound receipts for acceptance.

## Maintainer contact

Maintainer: [darrowz](https://github.com/darrowz)  
Email: [shelinedouville@gmail.com](mailto:shelinedouville@gmail.com)

## License

[MIT](LICENSE).

> AI生成
