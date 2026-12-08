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
  <img alt="Package version 1.15.106" src="https://img.shields.io/badge/version-1.15.106-blue">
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

## Current package status (1.15.106, source package)

The [1.15.106 release notes](docs/releases/v1.15.106.md) clear a verified controlled drill that stayed nonterminal after a later official deploy: learn-watch/nightly recovery terminalizes that stale release-bound drill with an auditable abort receipt so the repository lock and `effect_execution_not_authorized` cascade no longer block the current-release path. Current-release drills still resume through the 1.15.105 consume/authorization bind when they remain on the live commit. A drill stays tagged `origin=controlled_drill` and is never rewritten as an organic `system_detector` incident. These changes do not invent catalog or recall passes, treat smoke as judged quality, or lower organic-incident thresholds.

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
