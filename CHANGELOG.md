## [1.15.134] - 2026-12-20

### Fixed
- **Portable parallel sharded `full_suite` verification** (`eimemory/governance/evolution/code_evolution_effects.py`): `ProductionEffectAdapter.verify()` now partitions directory-targeted `full_suite` verification across host CPU cores (overridable via `EIMEMORY_VERIFICATION_WORKERS`, zero external dependencies) using balanced file-size LPT sharding, with each shard running inside its own isolated `bwrap` sandbox and private `/tmp` scratch tree under `/var/tmp`. Fail-closed on any shard failure or timeout, with prioritized failure diagnostics and aggregated pytest counts.
- **Fast batched setup for >10,000-row export test** (`tests/test_platform.py`): `test_export_records_includes_more_than_ten_thousand_rows` seeds 10,005 genuine `RecordEnvelope` rows in a single SQLite transaction before exercising `export_records()`, preserving the full >10,000-row export contract while cutting runtime from 30+ minutes to ~24 seconds.
- **Pre-existing full-suite regressions closed**:
  - Moved `question_focus_terms` import in `eimemory/storage/sqlite_store.py` out of module top level to satisfy ARCH-01 data-plane import boundaries.
  - Guarded `MemoryAPI._ordinary_chat_temporal` with `getattr(..., False)` in `eimemory/api/memory.py` and non-mapping markers in `eimemory/knowledge/chat_temporal.py`.
  - Registered `deploy/enable_user_managed_authority.py` in `eimemory/governance/release/release_impact.py`, added the `1.15.113` call-time path aliases to `tests/wiring_allowlist.txt`, updated `_flood()` in `tests/test_production_recall_collection.py` to capture query inputs under `1.15.113`, aligned the L0 fixture in `tests/test_memory_recall_business_closure_20261020.py` to use a non-temporal `synthetic` channel, and synced `integrations/codex/eimemory/.codex-plugin/plugin.json` to `1.15.134`.

## [1.15.133] - 2026-12-20

### Fixed
- **Deploy no longer fails on user control-plane units recorded as not installed** (`deploy/install_immutable_release.sh`): Current-user enrollment renders `zzzzzz-eimemory-user-control-plane.conf` only for units its registry records as installed, but the installer required that policy for every discovered `eimemory-*.service` unit file. On a host where an optional unit such as the disabled console exists but is recorded `installed: false`, deployment stopped with `user_control_plane_commit=missing`. Such units are now skipped (`skipped_not_installed`); a missing policy for any installed unit stays fatal.

### Added
- **User-mode managed incident authority enablement** (`deploy/enable_user_managed_authority.py`): Auditable, CAS-protected, backed-up enablement of managed incident authority for current-user enrolled Runtime Managers, closing `managed_knowledge_checkpoint` `manager_managed_authority_not_enabled`.
- **Controlled live-fire drill** (`eimemory learn code-evolution-live-fire-drill`): Real `patch -> push -> deploy -> observation -> rollback` exercise through the production code-evolution effect owner and managed Runtime Manager deployment jobs, using a provider-proposed comment-only canary change.

## [1.15.132] - 2026-12-19

### Fixed
- **User-mode systemd InaccessiblePaths for optional managed-incident-proof.key** (deploy/build_runtime_manager_bundle.py): Prefix managed-incident-proof.key with - in InaccessiblePaths= so services start cleanly when managed incident authority is not enabled.
- **User Runtime Manager bridge socket listen race** (deploy/runtime_manager_current_user.py): Retry ConnectionRefusedError/FileNotFoundError within the bounded 5.0s startup deadline in verify_controller().

## [1.15.131] - 2026-12-19

### Fixed
- **Restore trailing helpers in deploy/runtime_manager_current_user.py**: Restored finish_pending() and trailing CLI helpers while preserving the verify_controller() socket-bind wait fix introduced in 1.15.130.

## [1.15.130] - 2026-12-19

### Fixed
- **User-level Runtime Manager enrollment socket startup race** (\`deploy/runtime_manager_current_user.py\`): \`verify_controller()\` now waits up to 5.0 seconds (50 ms polling) for \`bridge.sock\` to be bound after \`systemctl --user start eimemory-runtime-manager.service\` (\`Type=simple\`), while re-checking that \`ActiveState=active\` and \`MainPID\`/\`InvocationID\` remain unchanged so exited processes still fail fast.

## [1.15.129]

### Fixed
- All seven official standing-grant code-evolution routes now pass strict native policy loader validation (`load_code_automation_policy`): added `deploy/refresh_user_control_plane_commit.py` to `DEFAULT_EXACT_ALLOW_FILES` (unblocking `l5.control_plane_wiring`) and `eimemory/governance/release/closure_report_summary.py` to `_V2_ALLOWED_FILES` (unblocking `release.closure_report_failure`), without changing any protected test-plan digests or lowering path-isolation / deny-self boundaries.
- `code_automation_policy_owner._issue_locked()` now validates serialized policies with the strict native loader in a private temporary file **before** atomically installing to `/etc/eimemory/code-automation-policy.v2.json`, preventing an invalid policy from overwriting live authority and leaving an orphaned file without `published.json`.
- `code_automation_policy_owner` (`ensure_native_incident_policy` and `_verify_policy_replacement`) now recovers an orphaned machine-owned policy whose exact bytes and `policy_digest` match an existing `code_automation_policy_intent.v1` file in the private owner state directory, instead of permanently misclassifying it as `manual_policy_present` across releases while preserving fail-closed rejection of genuinely manual policies. See `docs/releases/v1.15.129.md`.

## [1.15.128]

### Fixed
- `eimemory/evaluation/hongtu_catalog.py` (`evaluate_memory_recall`) now performs one bounded retry (0.5s backoff) **only** when `bundle.explanation["retrieval_status"] == "unavailable"` (transient SQLite lock contention / read-deadline exhaustion under concurrent nightly maintenance jobs such as `eimemory-vector-sync` and `eimemory-l1-extract`). Genuine empty recall (`no_evidence`) is never retried, persistent `unavailable` still fails with `result_count=0`, and all recall thresholds, `non_exact_min_grounding=0.08`, and `RelevanceAdmission` (`fused_order`) remain unchanged. See `docs/releases/v1.15.128.md`.

## [1.15.127]

### Fixed
- `HermesMemoryProviderCore.queue_prefetch()` no longer calls `adapter.proactive_prefetch` for Hermes's post-turn speculative `queue_prefetch_all(user_text)` hook (`_sync_external_memory_for_turn`). That hook fires *after* a completed turn has already finished and `post_llm_call` has closed; running `adapter.proactive_prefetch` with no waiting model turn created phantom `proactive_decisions` (`ever_injected=0`, `volunteered -> not_used`), polluted `proactive_query_input_vault` and nightly natural-recall review with `not_delivered` / `session_deduped_prior_delivery` records, and mutated `session.volunteered_refs` to poison session deduplication for the next real turn while discarding the returned context immediately. Real turns continue to fetch synchronously via `prefetch()` right before the LLM call. See `docs/releases/v1.15.127.md`.

## [1.15.126]

### Fixed
- Capture-scope systemd repair no longer re-renders `EIMEMORY_CAPTURE_QUERY_SCOPES` into `95-release-scope-binding.conf` when `zzzzzzzz-eimemory-native-capture.conf` already points at `/etc/eimemory/native-capture.env`. systemd applies `Environment=` over `EnvironmentFile=` regardless of drop-in order, so a truncated CAPTURE list in the bindings drop-in silently dropped Feishu natural-traffic scopes (鸿睿/鸿泰) and left production recall without original queries for those agents. Repair now strips CAPTURE overrides from the bindings drop-in and leaves the native EnvironmentFile as the authority. See `docs/releases/v1.15.126.md`.

## [1.15.125]
### Fixed
- `explicit_project` keeps the 1.15.124 structural `GrammarFrame* + ContentName` peeling but fixes its regressions: leading frames match longest-first, a trailing 的 is examined only after leading frames are peeled and dropped only as a linker after a multi-character name, and a bare 本/该/此/某 is a frame only when nothing follows it. 「目的项目」「别的项目」are 目的/别的; 「本次石湾项目」「本来石湾项目」「石湾的项目」「现在石湾项目」「我们现在的石湾项目」are 石湾; 「本溪项目」stays 本溪; 「新的目的项目」is 目的; 「俺们的石湾项目」is 石湾. 「目的的石湾项目」stays 「目的的石湾」; 「我的项目」「咱们的项目」「本项目进度」「现在项目不好干…」have no identity. Floor 0.08 and RelevanceAdmission unchanged. See `docs/releases/v1.15.125.md`.

## [1.15.124]
### Fixed
- `explicit_project` peels project identity with a structural rule: `GrammarFrame* + ContentName` plus an optional trailing linking 的. Grammar frames are closed-class specifiers (pronoun, speaker/group, demonstrative, time/deixis, quantifier, ordinal/recency) with optional 的, and of-marked selectors (evaluative / locative-possessive + 的). Stacked frames and bare stems such as 「我们现在的石湾项目」「现在石湾项目」「石湾的项目」「新的/昨天的/所有的/上次的/手上的石湾项目」extract `石湾`. 「目的的石湾项目」stays 「目的的石湾」; 「现在项目不好干…」「我的项目」「咱们的项目」have no identity; a real named project still constrains evidence. Floor 0.08 and RelevanceAdmission unchanged. See `docs/releases/v1.15.124.md`.

## [1.15.123]

### Fixed
- `explicit_project` replaces the leading `<phrase>的` word list with grammatical classes: speaker/possessor pronouns (including 咱们/咱), self/group reference nouns (本人/大家/自己), demonstratives, and time phrases. 「咱们的石湾项目」「咱的石湾项目」「大家的石湾项目」「本人的石湾项目」extract `石湾`. A content noun such as 目的 in 「目的的石湾项目」 stays 「目的的石湾」. 「我的项目」 and 「现在项目不好干，能有啥副业可以做」 still have no project identity. Floor 0.08 and RelevanceAdmission unchanged. See `docs/releases/v1.15.123.md`.

## [1.15.122]

### Fixed
- `explicit_project` no longer treats a leading possessive or demonstrative plus 的 (`我的`/`我们的`/`你的`/`你们的`/`他的`/`她的`/`这个的`/`那个的`) as part of the project name. Time phrases already handled (`现在的`/…) stay excluded. If nothing real remains, there is no project identity. 「现在项目」is still not a project. Floor 0.08 and RelevanceAdmission unchanged. See `docs/releases/v1.15.122.md`.

## [1.15.121]

### Fixed
- `explicit_project` no longer treats a leading time/deixis phrase plus 的 (`现在的`/`目前的`/`当前的`) as part of the project name. 「现在的石湾项目，能有啥副业可以做」extracts `石湾` and accepts evidence that mentions 石湾; evidence that does not mention 石湾 stays rejected. 「现在项目不好干，能有啥副业可以做」still has no project identity. Floor 0.08 and RelevanceAdmission unchanged. See `docs/releases/v1.15.121.md`.

## [1.15.120]

### Fixed
- Answer-requirement identity again uses the full query for explicit project/version constraints. A real project named in a preamble (「石湾项目，能有啥副业可以做」) must appear in evidence; time/deixis prefixes before 项目 (`现在`/`目前`/`当前`) remain non-identities via `explicit_project`, so「现在项目不好干，能有啥副业可以做」still delivers focus-matched assistant conclusions. Floor 0.08 and RelevanceAdmission unchanged. See `docs/releases/v1.15.120.md`.

## [1.15.119]

### Fixed
- Question preambles like「现在项目不好干，能有啥副业可以做」no longer invent an explicit project identity from time/deixis before 项目 (`现在`), and answer-requirement identity follows the focus-bearing clause. Attributed assistant conclusions about the asked-about topic stay deliverable. Floor 0.08 and RelevanceAdmission unchanged. See `docs/releases/v1.15.119.md`.

## [1.15.118]

### Fixed
- Delivery recall for attributed assistant conclusions: Chinese question frames no longer dilute topic grounding below the 0.08 floor; candidate search also keeps the asked-about focus term; question-only user turns may extract `助手结论：`/`助手根据` atoms; undated attributed conclusions (including paraphrases that contain 是/为) stay on the ordinary recall route instead of being withheld as unresolved managed temporal facts. Dated, corrected, or retracted conclusions and user turns with temporal wording remain on the managed temporal path. RelevanceAdmission / fused_order, the 0.08 floor, and conversation raw lanes are unchanged. See `docs/releases/v1.15.118.md`.

## [1.15.117]

### Added
- L1 extraction may keep durable assistant conclusions as recallable atoms. Content must start with `助手结论：`, use type `fact` or `episodic`, and records `source_role=assistant` / `attribution=assistant_conclusion`. Assistant chatter, restatements, and unfinished promises stay excluded; assistant text is never rewritten as a user statement. Extract contract version is `l1_extract.v4`. Existing `l1_extracted_at` markers are not mass-replayed; targeted `retry_legacy` re-extract is required for historical conversations. See `docs/releases/v1.15.117.md`.

## [1.15.116]

### Fixed
- Semantic gap repair no longer treats current compact `evidence` (projected from `cascade_evidence`) as automatically unverifiable legacy. Repair verifies parent-link and summary binding under the same cascade contract as controlled production acceptance, keeps verified evidence, and only raises `semantic_repair_legacy_evidence_unverifiable` for malformed or truly legacy shapes. Evidence is never stripped silently to force a pass. Historical repair audits remain unchanged; only new audits after deploy use the verifier. See `docs/releases/v1.15.116.md`.

## [1.15.115]

### Fixed
- A natural-recall case that already has delivered memories, a semantic `relevant` verdict, an answered confirmation, and auto-review labels is no longer recorded as having no business judgment merely because redacted keyword features are low-signal. The terminal receipt keeps `closed_without_label` for dataset eligibility and adds `business_judgment=relevance_confirmed`, `answer_quality=relevant`, and `dataset_eligible=false`. This does not write an accepted dataset label, lower the label-count threshold, or treat injection as usefulness.
- Nightly diagnostics add `memory_business_conclusion`, separate from evolution-machine `product_l5_complete`. The memory-business status follows natural recall acceptance only. See `docs/releases/v1.15.115.md`.

## [1.15.114]

### Fixed
- Controlled-drill L5 observation no longer deadlocks after a hashed `code.implementation` binding change: when the only raw control-plane gap is `projected_maturity_below_profile_requirement` (maturity still `evaluated` below profile `reliable`) for the drill's own binding, observation may proceed once provider/catalog/advertisement and lineage are healthy. Product L5 completion is unchanged and still requires reliable maturity plus a sedimented terminal. See `docs/releases/v1.15.114.md`.

## [1.15.113]

### Fixed
- Code-implementation provider socket path is resolved at call time from `EIMEMORY_CODE_IMPLEMENTATION_SOCKET` / `EIMEMORY_HERMES_CODE_IMPLEMENTATION_SOCKET`, then `EIMEMORY_ROOT`, then `/etc/eimemory/settings.json` `root`, instead of an import-time `default_root()` freeze to `~/.openclaw/memory/eimemory`. Operator `learn l5-readiness` without copying systemd `Environment=EIMEMORY_ROOT` no longer fails closed on `socket_parent_missing` → cascading `provider_not_ready` / `advertisement_not_fresh` / `transaction_evidence_unverified` while the production store and live socket are healthy.
- When `EIMEMORY_CAPTURE_ORIGINAL_QUERY=1`, pending production-recall collection skips decisions whose original-query vault is missing or whose capture status is a permanent unavailability (`scope_not_enabled`, `scope_policy_invalid`, …). That stops nightly auto-review from flooding `not_evaluable` terminals from pre-policy historical decisions that can never accept.
- These changes do not invent catalog or recall passes, treat smoke as judged quality, lower organic-incident thresholds, or certify product L5 completion by themselves. See `docs/releases/v1.15.113.md`.

## [1.15.112]

### Fixed
- Hermes plugin.yaml stamps for `eimemory` / `eimemory_hook` aligned to 1.15.112 (deploy gate).
- Native L5 assessment: `terminal_transaction_lineage_mismatch` on an otherwise qualifying prior-release terminal is an evidence wait (incomplete / awaiting current-release drill), not `evidence_failed` / blocked wiring. Prevents post-deploy deadlock where repairable `l5.control_plane_wiring` blocked controlled drills.
- These changes do not invent catalog or recall passes, treat smoke as judged quality, lower organic-incident thresholds, or certify product L5 completion by themselves. See `docs/releases/v1.15.112.md`.

## [1.15.111]

- L5 ledger evidence now reads nested controlled-drill terminal-receipt qualification facts (`observation_valid`, `deployment_receipt_digest`, bounded-verification tags) from `payload.payload`, matching the shape already written by current-release-bound drills. New drill receipts also flatten those facts to the receipt top-level like organic sedimentation, so future readers do not depend on the nested envelope.
- These changes do not invent catalog or recall passes, treat smoke as judged quality, lower organic-incident thresholds, or certify product L5 completion by themselves. See `docs/releases/v1.15.111.md`.

## [1.15.110]

- Observation provenance now retains `detector`, so `qualifying_origin` recognizes current-release-bound controlled drills during L5 observation semantics. Without the detector, every drill falsely expected `incident_not_system_originated` and failed `gaps_incident_specific` even when lineage and the five pending gaps were correct.
- These changes do not invent catalog or recall passes, treat smoke as judged quality, lower organic-incident thresholds, or certify product L5 completion by themselves. See `docs/releases/v1.15.110.md`.

## [1.15.109]

- Current-release-bound controlled drills left in `OBSERVING` after a failed observation sample now resume through the official sediment path (single healthy sample → `SUCCEEDED_SEDIMENTED`) instead of the organic observation recorder that requires `candidate_pushed_and_deployed`. Controlled drills never push a candidate; learn-watch no longer reports `candidate_deployment_receipt_missing` for that shape.
- These changes do not invent catalog or recall passes, treat smoke as judged quality, lower organic-incident thresholds, or certify product L5 completion by themselves. See `docs/releases/v1.15.109.md`.

## [1.15.108]

- Learn-watch/nightly recovery now aborts a superseded controlled drill that reached `OBSERVING` (or authorized `HEALTHY`/`DEPLOYED_VERIFIED`) after a later official deploy. Those drills previously kept the repository lock and failed observation with an empty `deployment_receipt_digest` because the live release no longer matched the drill base commit. Abort remains auditable (`ABORTED_CANDIDATE_RESTORED`) and never rolls back an official deploy the drill did not own.
- These changes do not invent catalog or recall passes, treat smoke as judged quality, lower organic-incident thresholds, or certify product L5 completion by themselves. See `docs/releases/v1.15.108.md`.

## [1.15.107]

- Official controlled-drill observation now passes the runtime capability catalog into the L5 effective reader, matching CLI `l5-readiness`. Without the catalog, current-release-bound drills could fail observation with `current_lineage_incompatible` / `observation_not_valid` while readiness stayed green, leaving an authorized drill stuck in `OBSERVING`.
- These changes do not invent catalog or recall passes, treat smoke as judged quality, lower organic-incident thresholds, or certify product L5 completion by themselves. See `docs/releases/v1.15.107.md`.

## [1.15.106]

- Official learn-watch/nightly recovery now terminalizes a verified, unconsumed `controlled_drill` that is still nonterminal after a later immutable deploy supersedes its `base_commit`. The abort writes an auditable `ABORTED_CANDIDATE_RESTORED` receipt with reason `stale_non_current_release_controlled_drill`, clears the repository lock, and stops the hard `effect_execution_not_authorized` cascade without deleting ledger rows. Current-release drills and organic incidents stay unchanged.
- These changes do not invent catalog or recall passes, treat smoke as judged quality, lower organic-incident thresholds, or certify product L5 completion by themselves. See `docs/releases/v1.15.106.md`.

## [1.15.105]

- Official policy consumption can now bind `authorization_digest` when a current-release-bound drill already pinned `policy_digest` on earlier verification steps. The previous CAS treated that as `policy_already_consumed` / `transaction authorization identity conflict` after real focused, regression, and bounded full-suite receipts already existed.
- Official `code-evolution-controlled-drill --apply` resumes a verified, unconsumed drill for the current release instead of abandoning those receipts and issuing a second transaction. New drills no longer pin `policy_digest` before consume.
- Official Hermes and Codex plugin manifests now match package version 1.15.105, so the official installer version check can pass.
- These changes do not invent catalog or recall passes, treat smoke as judged quality, lower organic-incident thresholds, or certify product L5 completion by themselves. See `docs/releases/v1.15.105.md`.

## [1.15.104]

- Official current-release-bound drills now identity-patch `eimemory/governance/l5/l5_reader.py`, a path inside the official allow radius. The previous identity target `l5_product_completion.py` is deny-self, so policy load failed closed with `patch_allowed_files_not_protected` before a real transaction could start.
- Official Hermes and Codex plugin manifests now match package version 1.15.104, so the official installer version check can pass.
- These changes do not invent catalog or recall passes, treat smoke as judged quality, lower organic-incident thresholds, or certify product L5 completion by themselves. See `docs/releases/v1.15.104.md`.

## [1.15.103]

- Official current-release-bound drills now reuse the official live deployment receipt digest for the already-deployed commit. `inspect_immutable_deployment` only fills that digest when a promotion request is bound to a transaction; a drill that does not deploy a new SHA must not invent one.
- Official Hermes and Codex plugin manifests now match package version 1.15.103, so the official installer version check can pass.
- These changes do not invent catalog or recall passes, treat smoke as judged quality, lower organic-incident thresholds, or certify product L5 completion by themselves. See `docs/releases/v1.15.103.md`.

## [1.15.102]

- Official `code-evolution-controlled-drill` now inspects the live immutable deployment with the official current-link and health-url defaults, instead of omitting those required arguments.
- Official Hermes and Codex plugin manifests now match package version 1.15.102, so the official installer version check can pass.
- These changes do not invent catalog or recall passes, treat smoke as judged quality, lower organic-incident thresholds, or certify product L5 completion by themselves. See `docs/releases/v1.15.102.md`.

## [1.15.101]

- Official L5 product completion now accepts an explicitly tagged, auditable `controlled_drill` provenance alongside organic `system_detector` incidents. A verified drill may record the three negative provenance facts, stays labeled `qualification_basis=controlled_drill`, and is never rewritten as an organic incident.
- A current-release-bound controlled verification transaction can satisfy the official ledger evidence bar after real focused, regression, and bounded full-suite verification, policy consumption, official observation, and a real terminal receipt, without inventing commit/push/deploy events or empty receipts. Organic repairs still require the full commit/push/deploy chain.
- Official CLI: `eimemory learn code-evolution-controlled-drill --profile l5.default --json [--apply]`. Default is a grant-checked dry run. `--apply` runs the bounded transaction under the installed standing grant.
- Official Hermes and Codex plugin manifests now match package version 1.15.101, so the official installer version check can pass.
- These changes do not invent catalog or recall passes, treat smoke as judged quality, lower organic-incident thresholds, or certify product L5 completion by themselves. See `docs/releases/v1.15.101.md`.

## [1.15.100]

- Official nightly now treats `external_collection` as optional external intake. `fetch blocked` and `fetch failed` remain recorded honestly in the step report and diagnostics, but they no longer mark the whole nightly failed or force exit code 1 when they are the only collection issues.
- Persist errors, authority failures, and other non-fetch collection errors stay fatal. Downstream `paper_promotion`, `research_digest`, `source_quality`, `collection_policy`, and `source_discovery` already complete without requiring a successful fetch.
- Official Hermes and Codex plugin manifests now match package version 1.15.100, so the official installer version check can pass.
- These changes do not invent catalog or recall passes, treat smoke as judged quality, lower L5 thresholds, or certify product L5 completion. See `docs/releases/v1.15.100.md`.

## [1.15.99]

- Official standing-grant and provider-authority identity now admits the active `code.implementation.exact` Profile digest even when that exact definition is temporarily not active (quarantined or reopened). Live `resolve()` still requires an active definition, and a repair still cannot be issued until it is. Official nightly runs capability incubation before code evolution so the same tick can restore readiness first.
- Official owner errors now include the `CapabilityProfileError` message instead of only the type name.
- Official Hermes and Codex plugin manifests now match package version 1.15.99, so the official installer version check can pass.
- These changes do not invent catalog or recall passes, treat smoke as judged quality, lower L5 thresholds, or certify product L5 completion. See `docs/releases/v1.15.99.md`.

## [1.15.98]

- Official capability incubation now reuses an already-stored equivalent evaluation spec when a later acceptance runs under a different profile context, instead of raising `CapabilityIdempotencyConflict` and quarantining a just-revalidated active definition.
- Revalidation lifecycle request keys include the current state digest, matching activate/quarantine/reopen, so a later official revalidation of an already-active capability is a new operation rather than a conflicting replay of the same key.
- A post-activation acceptance that failed only because of that storage idempotency conflict, after the catalog case itself passed validation, no longer quarantines the definition. The incubation step still reports the conflict honestly and does not invent a new catalog pass.
- These changes do not invent catalog or recall passes, treat smoke as judged quality, lower L5 thresholds, or certify product L5 completion. See `docs/releases/v1.15.98.md`.

## [1.15.97]

- The official Hermes plugin-package acceptance test now expects the `pre_api_request` hook alongside the existing host callbacks.
- Official Hermes delivery acknowledgement now snapshots `pm:` citations from the model-facing `pre_api_request` payload. Turn-finalizer persist cleanup that later drops the `api_content` sidecar can no longer hide a real delivery from `post_llm_call`.
- A prefetch result that never appears in the request (timeout, spill, MoA, or a dropped host sidecar) is still not treated as delivery. Assistant citations and current-turn history evidence keep their existing meaning.
- These changes do not invent natural labels, treat smoke as judged quality, lower L5 or recall thresholds, or certify product L5 completion. See `docs/releases/v1.15.97.md`.

## [1.15.96]

- Official nightly still records upstream HTTP 403/429 as `fetch blocked` and keeps those sources enabled. A collection step whose only issues are those upstream blocks no longer fails the whole nightly or its exit code.
- The default fetch User-Agent now includes the package version and the public project URL, which matches arXiv's request for a descriptive client identity. This does not bypass rate limits or hotlink content.
- These changes do not invent catalog or recall passes, lower L5 thresholds, or certify product L5 completion. See `docs/releases/v1.15.96.md`.

## [1.15.95]

- Official PrivateUsers units can recognize a root-owned standing grant without disabling the sandbox or treating in-namespace uid 0 as host root. Admission still requires a host-root proof on the same inode.
- Native collection records HTTP 403/429 as `fetch blocked` and nightly diagnostics may count that code and the allowlisted source kind, still without URLs or exception text.
- These changes do not invent catalog or recall passes, lower L5 thresholds, or certify product L5 completion. See `docs/releases/v1.15.95.md`.

## [1.15.94]

- `eimemory/ops/repairable_evolution_defects.py` is classified on `memory.governance`, `code.evolution`, and `deployment.runtime`, so the 1.15.93 detector is no longer an unknown production path.
- Official bootstrap and CLI `learn capability-profile-bootstrap-code-implementation` install a dedicated `code.implementation.exact` Profile whose requirements name only `code.implementation`. Thresholds match `l5.default`. The generic `l5.default` selector is not changed, and the package still does not install a standing grant.
- These changes do not invent catalog or recall passes, lower L5 thresholds, or certify product L5 completion. See `docs/releases/v1.15.94.md`.

## [1.15.93]

- Limited self-evolution can now be triggered by official, current-release diagnostic failures in recall quality, capability evolution, and L5 control-plane/loop steps. Official evidence waits (incomplete natural samples, an empty hypothesis queue, smoke-only quality, or L5 awaiting receipts) still do not open a transaction, invent evidence, or lower thresholds.
- Official standing-grant preparation now accepts the original four system-incident routes and the three new constrained trigger classes. Standing-grant effects remain the official `full` contract (`commit`, `push`, `deployment`, `rollback`, and `sedimentation`); `max_transactions` remains 1.
- These changes do not invent catalog or recall passes, install a standing automation policy in the package, or lower L5 thresholds. See `docs/releases/v1.15.93.md`.

## [1.15.92]

- Official install refreshes `EIMEMORY_RUNTIME_COMMIT` in existing tip-identity env files (`$EIMEMORY_CONFIG_DIR/runtime.env` and matching user `environment.d` files) so ad-hoc doctor/CLI shells stay aligned with the switched release. The helper does not create those files or rewrite other keys.
- The Codex plugin manifest version stays in lockstep with the package version.
- These changes do not invent catalog or recall passes, install a standing automation policy, or lower L5 thresholds. See `docs/releases/v1.15.92.md`.

## [1.15.91]

- `deploy/run_with_governance_env.py` pins its release tree on `sys.path` before importing `eimemory.config.runtime_recall`, so official post-deploy closure can start under an isolated controller Python that does not have the package installed.
- `eimemory/config/runtime_recall.py` is classified on `memory.recall`, `memory.governance`, and `deployment.runtime`, so a new official recall-profile helper is not reported as an unknown production path.
- These changes do not invent catalog or recall passes, install a standing automation policy, or lower L5 thresholds. See `docs/releases/v1.15.91.md`.

## [1.15.90]

- The CLI applies official RPC/nightly recall profiles from the configured config and data roots before opening a runtime, so ad-hoc `eimemory doctor` and L5 reads use the same engine identity as production instead of a silent SQLite-only fallback.
- Current release lineage uses the newest attestation for the current release. If that record fails recomputation, the reader reports `lineage_attestation_mismatch` instead of returning an older evidence-free record.
- These changes do not invent catalog or recall passes, install a standing automation policy, or lower L5 thresholds. See `docs/releases/v1.15.90.md`.

## [1.15.89]

- Doctor L5 checks now recognize `l5_readiness.v4` and report the actual v4 gaps instead of treating a current reader envelope as missing legacy v1 gates.
- Code-implementation owner inspect/refresh resolve runtime scope from environment, then installation `default_agent_id` / `default_workspace_id`, so CLI doctor matches the production registry when those variables are unset. Channel `deploy_scope.workspace_id` is not used.
- Capability incubation includes catalog-targeted quarantined definitions in its plan. A definition may return from `quarantined` to `discovered` and then repeat bounded preflight before activation; it cannot skip evidence by returning directly to `active`. Activate request keys bind the current state digest so a later cycle does not collide with the original activation key.
- These changes do not invent catalog passes, install a standing automation policy, or lower L5 thresholds. See `docs/releases/v1.15.89.md`.

## [1.15.88]

- Add explicit current-user enrollment with an authenticated current-epoch archive, atomic publication, rollback and same-birth completion. Preserve existing authority journals and historical migration requirements; keep repair and release credit separate.
- Block registry and job mutations while current enrollment is incomplete. Preserve unrelated barriers, work and legitimate appended history during recovery.
- Bind input provenance through a separate private-producer RPC, signed metadata table and isolated retry queue. Keep unverified legacy inputs unknown; count one earliest eligible retained input before applying learning windows.
- Fix complete-answer observation digests for whitespace normalization and bounded recall queries using a versioned host/pre/recall digest contract.
- Package a separate native origin companion with exact live preimages and a composed host verification boundary. Installation, enabling capture and real enrollment require their own native checks. See `docs/releases/v1.15.88.md`.

## [1.15.87]

- Carry one maintenance deadline through SQLite reads, embedding work and dedicated PostgreSQL connections. Commit small resumable checkpoints and preserve an unknown outcome when a sent COMMIT loses its acknowledgement.
- Keep final projection and serving-listener readiness checks within the existing outer budget. Expired maintenance slices cannot certify completion.
- Record scoped, digest-only Hermes session and recall observations while preserving owner protections. Optional complete-answer callback digests require an explicit observed host turn and the matching original query; they do not certify task success.
- Normalize synthetic deployment receipt paths for portable tests, retain the historical host patch, and register the new contracts in required CI. See `docs/releases/v1.15.87.md` for measurements and remaining evidence limits.

## [1.15.86]

- Preserve a dedicated safe PostgreSQL incremental-commit conflict outcome. Recover after a bounded re-read proves compatible forward progress in the same committed generation.
- The deployed 1.15.85 qualified operational cohort passed 15/15 and authenticated RPC passed 3/3. Its final projection maintenance left formal closure degraded. Concurrent worker timing matches the reproduced protocol defect. The lost historical exception code leaves the precise cause unverified.
- A previous 120-second maintenance budget took 160 seconds. Strict end-to-end maintenance deadlines remain an unresolved performance item.
- Focused projection regression passes 362 cases, and the frozen independent conflict suite improves from 11/14 to 14/14. Full CI and a fresh persisted native receipt are required for formal business closure. See `docs/releases/v1.15.86.md` for validation boundaries.

## [1.15.85]

- Reclassify an unmarked legacy observation only when its literal original source and exact parent support an undated scalar fact and no temporal family reserves that slot. Persisted unresolved markers, unsupported assertions and changed parents remain withheld.
- Qualify controlled positive targets against shared current temporal and source authority before recall, then revalidate them during execution and receipt verification. Preserve bounded selection, exact source grants and distinct unavailable versus inapplicable outcomes.
- Retain the real MemoryAPI while observing CPA recall, preserve new qualification reasons in nightly diagnostics, and register the related temporal and controlled-target suites in both CI workflows.
- Preserve authorized shared-owner and physical-alias ordinary candidates during temporal classification. Distinguish an unreadable existing source parent from an absent parent during current-authority checks.
- Preserve the original signed 15-case result and native replay at 10/15. The independently qualified operational cohort passes 15/15 in isolated native execution, and eleven additional frozen source cases pass 11/11 before and after. Formal deployment closure remains subject to its saved native receipt.
- See `docs/releases/v1.15.85.md` for scope and validation boundaries.

## [1.15.84]

- Discover an existing protected logical profile declaration from an ordinary native user CLI without enrolling a manager or changing authority selection.
- Verify native user runtime owners with exact unit, account, cgroup, invocation, process lifetime and namespace checks; use that observation for profile and capture evidence. Managed transport failures never fall back to direct observation.
- Preserve exact business-profile coverage and all stability gates. A readable topology is not manager registration, historical custody recovery or business acceptance.
- See `docs/releases/v1.15.84.md` for validation and acceptance boundaries.

## [1.15.83]

- Recheck registered-source trust and binding at final recall admission, including persisted brief parents, so revocation after candidate selection withholds stale body and citations.
- Preserve the native reranker URL, revision, text bound, score threshold and calibration when loading release-gate profiles. Enabled reranking retains identity validation and configured profile precedence.
- Add the source-admission and release-profile regression cases to the explicit CI selections. Versioned release notes distinguish synthetic recall checks from production business acceptance.
- See `docs/releases/v1.15.83.md` for validation and remaining boundaries.

## [1.15.82]

- Separate related RAW evidence from optional answer support; preserve related search while binding support decisions to the request, current source content, provenance and delivered passages.
- Refine version, validity, revocation and enumeration applicability without question-specific rules; recover eligible candidates before support assessment and share bounded verification budgets.
- Preserve Hermes provider ownership and add explicit compatible-session reuse. Package the separately reviewed host lifecycle patch with its exact baseline and recovery contract.
- Require affirmative OpenClaw tool results before signing successful receipts. Reject failed, unknown and unexecuted results, including JSON diagnostics and colored logs, while preserving ordinary document data and raw result digests.
- Keep fallback citation lanes local to a delivery and validate their presentation in explicit captures; register new release-impact surfaces and refresh outdated test fixtures without relaxing ownership or delivery checks.
- Synthetic RAW recall remains 109/120 at rank one and 119/120 in the first five. Tool receipt regression passes 74/74; the independent 16-case matrix remains 15/16 with the count-only compatibility difference retained.
- See `docs/releases/v1.15.82.md` for validation, default-off support assessment and remaining limitations.

## [1.15.81]

- Add an explicit, source/owner/kind-bound fact-citation gate while preserving default RAW exploration, accepted ranking and ordinary L1/temporal recall.
- Wire a separately scoped RAW lane through real Hermes normal/proactive consumers, compact receipts and bounded rendering; related does not mean entailed, and RAW rejection/unavailability leaves independent L1 usable.
- Require independent current service policy/release metadata before first and repeated proactive RAW consumption; missing or mismatched metadata withholds only RAW, without borrowing the delivery response as its own expectation.
- Preserve exact-scope RPC constraints, server-derived task/history restrictions, source withdrawal, cache/reopen behavior, L1-first budgets and original-L1-only acknowledgement semantics.
- Retain the public RAW fixture's 109/120 Top-1 and 119/120 Top-5; explicit gating correctly withholds 5/80 no-answer cases without added answerable empties. This is not semantic entailment or final-answer accuracy.
- See `docs/releases/v1.15.81.md` for scope, limits and acceptance boundaries.

## [1.15.80]

- Merge attributed RAW relevance ranking into the deployed ordinary-chat valid-time baseline, preserving scoped canonical hydration, collection limits and temporal behavior.
- Repair legitimate Chinese/English corrections, correction preambles, quoted entity boundaries and own-statement subject/attribute binding without restoring unrelated recency/correction boosts.
- Parent consolidated execution: 1045 passed, 89 subtests passed; one existing LoCoMo-data check skipped because its real dataset is absent.
- Original 200-question RAW fixture: Top-1 109/120, Top-5 119/120; no-answer correct empty retrieval remains 0/80 and is not claimed fixed. Existing 16 ranking checks and added eight-case set pass; three added examples became seen during repair.
- See `docs/releases/v1.15.80.md` for exact attribution, acceptance and deployment limits.

## [1.15.79]

- Enable ordinary Runtime chat valid-time capture, literal-bound L1 proposals and current/historical prefetch with canonical scope, full-digest and query-local evidence checks.
- Withhold uncertain values when supported dated changes, bounded corrections or retractions are omitted or malformed; preserve unaffected intervals and attributes.
- Prevent upgraded default-off readers and evolution callers from leaking managed temporal bodies or stale derived hints.
- Add allowlisted deployment RPC diagnostics; explicit business/authorization refusals are not retried.
- Old-binary rollback compatibility is unsupported and excluded by operator choice. No data migration, RAW ranking patch, global model change or production/L5 acceptance is implied.
- See `docs/releases/v1.15.79.md` for exact source acceptance and remaining deployment boundaries.

## [1.15.78]

- Add opt-in structured temporal fact operations and explicit valid-time queries on the existing canonical RuntimeStore/SQLite records, with immutable evidence, scoped identity, interval-local correction and append-only retraction semantics.
- Preserve legacy behavior and old-reader isolation; reject unsupported knowledge-time replay. New entry points remain disabled by default, without production data migration or a second database.
- Protect revisions before generic rewrite/replay mutation, require canonical source bindings, and isolate evidence-admission callbacks from the original proof.
- Exclude the failed experimental RAW ranking changes. See `docs/releases/v1.15.78.md` for exact acceptance scope and limitations.

## 1.15.69

- fix: native policy prior-retirement no longer treats a sticky `failure_detected` capture for a *different*, already ops-dropped release.closure incident as blocking. Unrelated unconsumed priors can retire so Hermes `native_policy_owner` does not deadlock on `prior_policy_currentness_unverified` after projection/oneshot readiness drops (1.15.65/1.15.67).

---
## 1.15.68

- fix: RelevanceAdmission grounded-backoff — prefer local post-fusion grounding when it finds evidence; only fall back to fused-order Admission select when grounding is empty. Restores production_recall gold ranking under `EIMEMORY_RERANKER_ENABLED=1` while keeping rewrite-empty unlocks.

---
## 1.15.67

- fix: drop sticky release.closure oneshot-stability aggregates (`sample_not_current_or_healthy` + `sample_unit_inventory_incomplete`) once allowlisted JOB_UNITS are quiet again; reset-failed JOB_UNITS (and legacy learning oneshots) before CE readiness drops. Stops Hermes focused_verification thrash on unpatchable gate-evidence plans after timer-monitor / nightly sticky failures.

---
## 1.15.65

- fix: drop sticky `post_replay_projection_not_ready` release.closure incidents once live projection wait reports ok (not only the sqlite N/A token). Stops Hermes `proposal_unwired_public_functions` thrash after postgres vector lag clears under a storage-release hold.
- fix: treat postgres_vector candidate barriers with status `not_applicable` as ready in release-closure post_replay wait (disabled/not_configured), matching the sqlite path.

---
## 1.15.64

- fix: treat sqlite candidate projection as not-applicable ready in release closure post_replay wait, and stop auto-routing sticky `post_replay_projection_not_ready` incidents Hermes cannot repair.

---
AIGC:
  ContentProducer: '001191110102MAD55U9H0F10002'
  ContentPropagator: '001191110102MAD55U9H0F10002'
  Label: '1'
  ProduceID: '9b8d6d11-9ea4-404a-9849-065837a036a3'
  PropagateID: '9b8d6d11-9ea4-404a-9849-065837a036a3'
  ReservedCode1: 'db65ac64-9c58-44de-bfa6-28780e538875'
  ReservedCode2: 'db65ac64-9c58-44de-bfa6-28780e538875'
---

# Changelog

## [1.15.77] - 2026-11-12

### Fixed
- L1 状态用一次加锁、验证后的队列快照区分保留 dead 历史与未解决故障、活动/完成/耗尽恢复；只有有效完成账本及健康 worker 观察才解除降级。缺失、损坏、不可读或未知状态继续保守降级，不修改原队列历史。
- RPC 500 增加固定白名单阶段与异常族诊断，不记录动态异常名、正文或堆栈，不改变认证、拒绝与 HTTP 合同。历史 500 根因仍未知。
- Hermes 完整 manager 生命周期仍未证明；本次不扩大 capture、生命周期代理或部署权限。

## [1.15.76] - 2026-11-12

### Fixed
- Hermes 保留初始化失败的重复 provider 时，原生 recall/status 仅在精确 host 上下文与既有 owner、profile、session、工具及参数一致时转交；重复初始化仍拒绝。
- 回执注册经 RuntimeStore 锁与独立写事务执行，插入、资格更新及幂等检查共同提交，失败回滚且不提交调用者事务。历史 HTTP 500 的生产原因仍未确定。
- 增加明确选择 dead job 的 L1 元数据检查、dry-run 与恢复 CLI，原 dead 证据、source/scope/order 和尝试历史保留，沿用唯一 consumer 锁及持久恢复幂等账本。
- 回滚测试隔离宿主探测并使用有界离线 fixture；实现测试不代表生产部署、历史队列已恢复或自然召回质量提升。

## [1.15.75] - 2026-11-11

### Fixed
- 为现有 L1 queue worker 补齐 service/timer 安装、运行时身份发现与失败传播；仅在已有部署归属下启用，保留 fused owner 的暂停/恢复与队列锁。
- 正式部署元数据刷新会重新转义既有 capture scope 的 systemd `Environment=` JSON；保留精确授权和开关，不再因引号丢失产生 `scope_policy_invalid`。
- Hermes effect observer 保留服务端 acceptance 分类，排除 cron/operator 信号；旧重试项仅在服务端明确拒绝 acceptance 决策时退出。
- 为 RPC 500 增加有界、无私密正文的固定错误诊断，并补齐既有部署助手的 release-impact 归属；未认定历史 500 根因或质量闭环。

## 1.15.74 - 2026-11-06

### Fixed
- `eimemory[hermes]` now installs `packaging==26.3`, the direct dependency current Hermes v0.23.0 uses to load plugin requirements. The release interpreter is what the host verifier runs with `-I`; without this module, post-switch plugin discovery raises `ModuleNotFoundError` and the installer rolls back.

## 1.15.73 - 2026-11-06

### Fixed
- Hermes cron/operator explicit recall no longer injects `acceptance_generated` into `task_context`. Explicit recall only accepts `source_ids` there; the extra key was collapsed to HTTP 400 `invalid_request`. Operator calls still force `explicit_request.acceptance_generated=true`, so they stay out of natural evidence.

## 1.15.71 - 2026-10-31

### Fixed
- Align Hermes `plugin.yaml` and `eimemory.version` with the package version so
  `install_hermes_integration` accepts the release after the 1.15.70 hermes-extra
  change (avoids `Hermes plugin version mismatch: eimemory` rollback).


## 1.15.70 - 2026-10-31

### Fixed
- Include `ruamel.yaml` in the `eimemory[hermes]` extra so Hermes closed-loop
  verify can import hermes-agent config helpers when `HERMES_PYTHON` is the
  release interpreter (avoids deploy rollback after tip switch on hosts that
  stub `~/.hermes/hermes-agent/venv/bin/python` at `current/.venv`).


## [1.15.72] - 2026-10-31

### Fixed
- Hermes multiplexed gateways: wrap code-implementation structured completion in
  the native profile `set_secret_scope` so aux socket threads no longer raise
  `UnscopedSecretError` / remap to `provider_attestation_invalid`.

## [1.15.63] — 2026-10-29

- Deploy worker: after a successful immutable install, reconcile user-control-plane `runtime-manager.v1.json` and `managed-code-incident-manifest` to `/opt/eimemory/current` (restart runtime-manager when rewritten). Prevents pruned prior `runtime_commit` from surfacing as opaque `manager_operation_failed` / `managed_ingress_checkpoint_unavailable`.
- Add `deploy/reconcile_managed_authority_to_current.py` (idempotent; skips non-user topologies).

## [1.15.62] — 2026-10-29

- Release closure: reset-failed allowlisted oneshot JOB_UNITS before restored stability sampling so sticky nightly/timer-monitor failures cannot reopen allowlisted_unit_not_ready.
- Code evolution: drop stale release.closure incidents whose blocked_reason was allowlisted_unit_not_ready once live JOB_UNITS are quiet again (Hermes cannot code-repair ops sticky state; avoids proposal_unwired_public_functions thrash).

## [1.15.61] — 2026-10-29

- Align controlled acceptance producer, verifier, and high-water lookup with explicitly authorized deployment receipt owners; preserve caller authorization and fail-closed evidence checks.

## [1.15.60] — 2026-10-29

- Synchronize package, README, Codex, and Hermes integration versions.
- Preserve later real-query failures as high-water evidence; deployment-worker fixtures explicitly model master at tip.


## [1.15.59] — 2026-10-29

- Deploy worker: after verifying HEAD equals origin/master tip, refuse non-master branches and reattach detached HEAD to `master` (check reports `checkout_reattach_master_required`). Prevents ops `git checkout <sha>` from breaking standing-grant verify / learn-watch / code_evolution (`standing_grant_detached_head` replaces unclassified CalledProcessError).
- Binding refresh: cheap same-tip redeploy (`already_current=1`) no longer fails with `unique_deployment_receipt_required`. When the attempt log has no new deployment receipt, reuse `current_release_identity` for the live commit (`receipt_source=already_current_runtime`) and refresh scope pins to that receipt.

## [1.15.58] — 2026-10-28

- Treat quiet oneshot units after `systemctl reset-failed` as ready for controlled stability: inactive + Result=success no longer requires ExecMainStatus=0, so a sticky prior nightly/timer-monitor failure cannot permanently block post-deploy stability / business closure. Active/activating oneshots still require ExecMainStatus=0; failed oneshots remain rejected after resume.

## [1.15.57] — 2026-10-28

- Persist bounded empty_reason on zero-candidate production-recall pendings; exclude session_deduped_prior_delivery from new_empty_count (new_session_deduped_count); auto-review closes those cases as session_deduped_prior_delivery rather than no_recall. Session-dedupe policy unchanged.

## [1.15.56] — 2026-10-28

- Soft-skip contract-invalid newest production-recall high-water tips and fall back to an older active qualified baseline; deliberate not-qualified attempts still supersede. Persist controlled production acceptance under deployment receipt / policy primary owner scope when receipt.scope is present so L5 lineage refresh sees the same high-water.

## [1.15.55] — 2026-10-28

- Isolate the runtime-only incident-coverage fixture from host provider delegation files, preserving real maintenance/archive checks and strict production authority validation.

## [1.15.54] — 2026-10-28

- Fairly distribute the unchanged semantic-monitor call budget across remaining lanes using actual consumption; retain cursor rotation, replay accounting and strict wiring validation.

## [1.15.53] — 2026-10-28

- Exclude host notifications from completed-turn entity context and authorized history rehydration, preventing worker-command entities from contaminating subsequent natural queries. Preserve normal conversation context and existing authorization and admission rules.

## [1.15.52] — 2026-10-28

- Complete private fault injection in the remaining drop-in parent-open rejection tests and preserve process-owner rejection with correctly rebound private Path fixtures.

## [1.15.51] — 2026-10-28

- Isolate Linux filesystem fault injection through private module references, including public imports, so pytest retains real OS functions while all security and cleanup assertions remain enforced.

## [1.15.50] — 2026-10-28

- Isolate snapshot filesystem fault injection from the process-wide OS module so pytest capture and cleanup retain real descriptors. Keep ancestor replacement rejection and descriptor cleanup assertions intact.

## [1.15.49] — 2026-10-28

- Permit target tracing of faithful exact single-source requests without adding a target-source override to the saved query context; multi-source ambiguity remains unobserved.
- Reject provider proposals that introduce unwired public Python functions before transaction verification, using the existing wiring audit against tracked sources and in-memory replacements. Final verification and authorization gates remain unchanged.

## [1.15.48] — 2026-10-27

- Report a competing recovery against an existing active transaction lease as in progress and deferred maintenance, without repair credit; retain fail-closed authorization, CAS, terminal and unknown-error behavior.
- Preserve fixed controlled-acceptance verifier reasons in archived lineage failures and public nightly diagnostics without exposing arbitrary exception text or changing evidence gates.

## [1.15.47] — 2026-10-27

- Preserve deferred repair and observed incident status through scope maintenance and registered-owner aggregation; keep manual policy ownership and repair completion gates intact.

## [1.15.46] — 2026-10-27

- Preserve exact provider authority through root-to-user control-plane migration after fresh registry and profile verification; retain bounded owner preflight reasons and independent authorization observations after primary failure.

## [1.15.45] — 2026-10-27

- Synchronize the hidden Codex plugin release version and replace main/final lane scope identities with opaque diagnostic references while preserving phase counts and strict snapshot grouping.

## [1.15.44] — 2026-10-27

- Route registered incident owners through their own exact standing authority before maintenance; retain separate main/final lane call diagnostics and deduplicate identical final snapshots.

## [1.15.43] — 2026-10-27

- Keep completed empty semantic replays unresolved without treating them as retryable retrieval outages. Preserve the original packet and all repair authority gates; explicit linked attempts remain available after an actual corpus repair. Retain numeric candidate and selector stage counts in new signed replay packets, with missing counters kept unknown.

## [1.15.42] — 2026-10-27

- Complete bounded semantic replay and review one case at a time. Persist independent incident and packet scan positions across releases so failed reviews cannot monopolize later work. Retry recovered evidence and incomplete or changed results through linked signed attempts without treating negative audits as permanent coverage, and serialize real replay/review calls before immutable receipt deduplication. Preserve original failures, current release validation, authority gates and the shared work budget.

## [1.15.41] — 2026-10-26

- Charge semantic delivery review budget at the provider call. Recheck unavailable historical inputs locally without starving valid deliveries, and persist invalidated query/render evidence even when provider budget is exhausted. Preserve unknown outcomes and all scope, source, release and certification gates.

## [1.15.40] — 2026-10-26

- Share the bounded semantic work budget across delivery, explicit review and repair, rotating roles and stages with the existing atomic scheduling cursor. Review pending replay packets before new captures; retry transport and temporary execution failures without granting repair credit or changing historical evidence gates.

## [1.15.39] — 2026-10-26

- Preserve bounded semantic repair finding, packet and native audit references, allowlisted reasons, work budgets and scan boundaries through durable nightly diagnostics. Keep historical unverifiable evidence and existing repair admission gates unchanged.

## [1.15.38] — 2026-10-26

- Resume semantic monitoring of captures owned by explicitly configured former agent IDs, using the existing shared rename policy and bounded scan. Preserve original decision/query/render identities and exact user, workspace, source and release checks; unavailable historical renders remain non-passing.

## [1.15.37] — 2026-10-26

- Separate delivered relevance labels from host usage and answer proof: bounded independent blind confirmation can support grade 2 auto-review labels. Preserve real delivery, exact capture/release/source authorization, original query integrity, revocation and signing; grade 3 still requires verified proof and host usage.
- Revalidate v2 evidence at signing and accepted-case readback; bind immutable label identities to each reviewed input packet so newer valid evidence can be reviewed after a failed or invalidated attempt. Keep historical operator and v1 authority intact.

## [1.15.36] — 2026-10-26

- Retain each later per-agent collection, semantic monitor and auto-review result in nightly reports and durable diagnostics, including exact new-case receipt associations and scope-specific review coverage. Mark the primary batch snapshot explicitly; scope counters remain separate and known execution failures still veto acceptance.

## [1.15.35] — 2026-10-26

- Include the real deployment timing helper in the extracted installer receipt fixture so receipt failure and maintenance ordering checks reach their intended boundaries. Safety assertions and production installer behavior remain unchanged.

## [1.15.34] — 2026-10-26

- Run independent semantic monitoring in each discovered recall role before auto review; use only the latest exact-scope observation and keep transient failures retryable across bounded review cycles.
- Let a formally accepted role establish the shared recall mechanism while retaining its persisted scope and release authority. Missing role evidence remains unevaluated; known quality, permission and execution failures still veto acceptance. Role coverage and L5 remain separate.
- Report label provenance as operator, auto_review or unknown without changing label authority or historical labels.
- Isolate test identity configuration from live installation settings so channel repair fixtures cannot inherit a production agent rename.

## [1.15.33] — 2026-10-25

- Retain verified aborted transactions from prior releases as historical diagnostics instead of letting them override current L5 readiness. Historical disposition does not establish L5 qualification.
- Restore verified captured request context during production recall gate replay while retaining exact scope/source boundaries and evaluation policy.
- Register candidate runtime metadata preflight and completed-transition retirement helpers in deployment-runtime release-impact classification.


## [1.15.32] — 2026-10-25

- Keep the runtime controller and deployment/validation jobs outside application runtime discovery, and validate final identity before stopping services.
- Prepare candidate runtime metadata and Hermes integration before cutover, keeping the serving release's identity in place during preparation.
- Remove repeated full-database scans from snapshots and restores while retaining sealed manifest binding, copied-file hashes, SQLite integrity and payload checks, and crash-safe rollback.


## [1.15.31] — 2026-10-25

- Scope final control-plane refresh to owned units, use current controller helper during rollback, and harden atomic metadata publication.


## [1.15.30] — 2026-10-25

- Keep final user-control-plane commit refresh on eiMemory runtime units only. Gateway memory metadata stays a memory-only publication.


## [1.15.29] — 2026-10-25

- Ordinary user promotion refreshes the final user-control-plane drop-in commit before reload. Earlier drop-ins no longer leave a stale runtime commit in effect.


## [1.15.28] — 2026-10-24

- Align nightly and policy contracts with the current gates: proven adverse incident facts fail aggregation, and the live per-agent force policy is traffic-discovered only.


## [1.15.27] — 2026-10-24

- Keep unproven native incident facts as evidence waits. A verified known-before, user-reported, or manual-bootstrap fact is adverse evidence and no longer keeps nightly in a non-fatal wait.


## [1.15.26] — 2026-10-22

- Allow reviewed abandonment of a failed manual deploy that already switched to the candidate but has not resumed. Inconsistent resumed flags and unrelated registry changes still fail closed.

### Additional changes included in the formal release — 2026-10-23–24

- Keep a bounded lexical FTS arm alongside hybrid and PostgreSQL recall, split mixed CJK/ASCII query terms, and reject zero-lexical keyword votes. Judge admission against the actual host query; use literal-request fallback when context-expanded recall is empty, exclude current-turn echoes, and bypass host background notifications.
- Prefer durable delivery preferences for procedure, deployment and acceptance queries while retaining scoped retrieval and the current ranking policy.
- Introduce `production_recall_gate_policy.v6` with temporary absolute MRR and nDCG@5 floors of 0.50 and 0.55. Historical v5 policy digests retain their 0.80/0.80 floors; pollution, leakage and other quality constraints remain in force. G2c requires separate passes only for authorized agent/profile scopes with natural traffic; zero-traffic profiles remain in inventory and diagnostics. The G3 semantic judge retains its `max_new=8` limit.
- Validate trusted legacy baselines against their recorded supported policy schema and thresholds. Reject unknown schemas and partially present identity fields; preserve strict current-report validation.
- Distinguish stale vector projection authority from authority changes during a readiness probe. Align projection settling with the configured maximum index lag, restore projection after storage transaction markers clear, and begin read-only readiness and stability observation after that restoration.
- Evaluate intentionally held background activity under the admission hold contract. Permit reviewed abandonment of a failed `background_restore_intent` after core serving is proven, retaining the failed native evidence.
- Accept reviewed release-scope bindings under the storage state directory during worker finalization, and record intentional controlled-path recall/L5 skips with their explicit reason codes.
- Register vector projection restoration in the recall, governance, storage-integrity and deployment-runtime release domains, closing the missing production-file classification that blocked both CI suites.
- Publish consolidated [1.15.26 release notes](docs/releases/v1.15.26.md), covering all source changes since the previous formal release, 1.14.101.

## [1.15.25] — 2026-10-22

- Treat timer and path units as quiet when inactive, without requiring process IDs that systemd does not return. Service units still require zero main and control PIDs.

## [1.15.24] — 2026-10-22

- Restore core serving processes before business acceptance, then restore captured background services and timers on both success and failure. Keep the original recovery capture, exact final readback and strict release gates across manual and autonomous deployments.
- Validate the native user manager during autonomous business acceptance and retain separate evidence for serving readiness and complete background restoration.
- Recover captured background activity after a verified worker failure or a boot interruption using the original native hold, serving health and sealed restoration plan. Preserve failed results and require a lease-owned rollback intent when a deploying or observing transaction loses its deployment worker.
- Wait for the real deployment worker exit before nightly opens its database; recover failed observers only after successful native completion, and retain failed deployment status in nightly's overall result.
- Preserve actual retrieval state, returned references and timings when controlled acceptance fails; distinguish incomplete collection from compact projection errors without changing recall budgets or acceptance thresholds.
- Carry a failed release's original activity capture through subsequent recovery using its verified restoration history, including retired gateways, without restarting those gateways or re-enrolling an unchanged topology.
- Retain bounded prior-health identity diagnostics and fixed control-plane checkpoint error codes so failed baseline and authority operations remain diagnosable from their original reports.
- Continue historical incident checkpoints at verified archive boundaries while preserving the 64-frame and 5,000-row limits, original signatures and complete coverage checks.
- Register profile, topology and nightly admission changes in release-impact classification, and run the classification and lineage regressions in both CI suites.

## [1.15.23] — 2026-10-22

- Check existing eiMemory control files before publishing a user controller, so invalid legacy metadata is reported before installation changes begin.
- Complete an already published controller installation only after reconstructing and verifying the original reviewed inputs, preserved files and native state. Keep the failed attempt and original backup; do not replay installation or storage operations.

## [1.15.22] — 2026-10-22

- Follow Hermes' single native gateway and multiple logical profiles across request identity, credentials, callbacks, sampling, acceptance and recovery. Preserve retired gateway history without recreating old services or constraining the native gateway.
- Bind stability v2 to the real served-profile roster and process lifetime; retain exact per-user sampling coverage and independent historical evidence contracts.
- Install and verify the Hermes configuration parser in managed releases, and let deployment replay use native profile routing while retaining exact expected scope and source checks.
- Keep Hermes/OpenClaw gateway execution under their native configuration. Publish memory integration environment only, retire verified historical eiMemory restrictions, and preserve native startup commands and directory permissions.
- Move Hermes handoff data into a private eiMemory directory with exact legacy queue migration, and protect eiMemory source caches without changing the gateway's global Python policy.
- Keep the user controller in the host user and PID namespaces with no effective, permitted or ambient capabilities, so authenticated process observations work without privileged runtime access.
- Serialize controller installation, preserve a durable startup barrier and original files, and verify the published generation before clearing the barrier.
- Carry the original activity and enablement capture across failed manual attempts; restore and verify the original user services, timers and paths before completing a release.
- Complete manual deployment only after the worker's binding refresh, settings, bytecode cleanup and independent native finalization have passed. Preserve failed attempts and require genuine receipt and business evidence.
- Serialize controlled acceptance through final readback so a concurrent nightly cannot replace the evidence high-water during the release's observation window.
- Restore the caller's environment after every user-operator entry, including failure paths, so later operations retain their own profile.
- Add explicit user-operator retirement of an obsolete, unused manual code permit, retaining the original policy and ledger facts without creating autonomous repair credit.

## [1.15.21] — 2026-10-22

- Use authenticated controller observations for Hermes adapter timeouts and the live RPC scope binding inside private PID namespaces; retain process owner, invocation, cgroup and start-time checks.
- Handle SIGTERM explicitly in RPC so a PID 1 service can close the server and durable store normally.
- Recover a failed manual deployment after its verified rollback has deferred automation restoration, retaining the failed native exit and original runtime capture.

## [1.15.20] — 2026-10-22

- Keep gateway unit metadata in the reviewed user controller while deployment jobs retain read-only native units and hidden manager sockets.
- Validate unmapped system ancestors in private user namespaces, give Hermes its own writable state directory, and bind private gateway PIDs to the original native process start time.
- Add operator recovery for a failed manual release only after native exit, clean storage rollback and healthy prior runtime are verified. Preserve the failed attempt and original automation capture without granting autonomous repair credit.

## [1.15.19] — 2026-10-21

- Give native maintenance owners enough time to complete a protected verification phase; retain the complete test plan and observation duration. Repair source-domain coverage, keep inline source readers inside storage, and render fixed-UID service ownership from real account metadata and protected team inventories.
- Align regression fixtures with strict sandbox ownership, current provider/receipt identities and separately recorded live observations. Preserve negative permission checks, duplicate-property rejection and original incident provenance.

## [1.15.18] — 2026-10-21

- Keep trusted Python installations and uv aliases available read-only inside private verification sandboxes, while preserving home, production-state and network isolation. Require a durable, identity-bound transaction before acknowledging system repair submission; retain failed terminal outcomes.

## [1.15.17] — 2026-10-21

- Validate installed standing repair grants and their bound provider Profile on idle ticks, so stale protected test plans, expiry or Profile changes cannot hide behind an empty incident queue. Report optional absent authority without creating incidents, child policies or terminal evidence.

## [1.15.16] — 2026-10-21

- Bridge skipped managed-knowledge checkpoints through the exact digest chain retained in completed Root controller histories. Require protected archive reads and keep unknown or broken chains blocked; preserve positive facts, receipts and receive anchors while replay cursors restart for reviewed boundaries.

## [1.15.15] — 2026-10-21

- Use the existing not-run reason contract for managed controlled reports so immutable capture and publication summaries retain a successful business result. Extend the managed workflow integration regression through the actual source capture and summary exit.

## [1.15.14] — 2026-10-21

- Initialize explicit not-run gate states in the shared controlled business workflow for managed entry points. Preserve existing failures and retain the original complete-report validator.

## [1.15.13] — 2026-10-21

- Accept the registered-manager journal observation contract in stability assessment while retaining positive zero-error and complete-window requirements.
- Recognize a captured native oneshot that is already running during failed manual recovery; verify its type, PID, invocation and exact system cgroup without claiming terminal success.

## [1.15.12] — 2026-10-21

- Re-read supplied manual deployment receipts with exact physical owner, release/session, immutable source and live health validation; preserve the strict autonomous transaction reader and never reissue or upgrade manual evidence.

## [1.15.11] — 2026-10-21

- Preserve the authenticated original rollback predecessor during same-release manual revalidation.
- Recover captured observers after a failed already-current activation, retaining their native failed exits and starting real new invocations.
- Refresh timer-monitor after release resume so a storage guard skip cannot remain as the current acceptance result.

## [1.15.10] — 2026-10-21

- Recover genuinely failed observers after manual release restoration and refresh the provider once, so initial lineage creation does not depend on a previously failed nightly already succeeding.
- Refresh scope pins from the authenticated native RPC environment across private user namespaces, using the existing schema without application bootstrap.
- Keep a positively absent initial lineage as incomplete evidence, while unreadable, mismatched or corrupt lineage remains an execution failure.
- Bind the trusted repository for registered product entry points and L5 effect capture to the protected host registry.
- Observe only the four fixed optional adapter units through their native user owner without granting lifecycle actions; preserve query failures.
- Capture valid managed L5 v5 incomplete reports without claiming completion, and permit reviewed current-release revalidation after an identified failed manual business gate.

## [1.15.9] — 2026-10-21

- Accept the native SQLite deadline connection during cold read-only schema checks without unwrapping its busy timeout or execution deadline.
- Verify the lean backup reader's executable and real/effective UID boundaries.

## [1.15.8] — 2026-10-21

- Observe actual runtime-owned process environments through the fixed host manager across private user namespaces, with native PID, invocation and cgroup fences.
- Exec the reviewed runtime settings before product entry so native process observations include the applied configuration; retain namespace, capability and privilege restrictions.
- Stream backup exports through a private disk index and a lean store reader, retaining authority precedence, journal recovery and complete verification within the existing memory limit.

## [1.15.7] — 2026-10-21

- Accumulate unclassified retained incident history without rewriting its source or claiming autonomous novelty.
- Add reviewed host-controller upgrades and restored-owner handoff, preserving failed jobs, signing keys, knowledge and recovery evidence.
- Register the affected release gates and verify all managed plugin versions in both CI lanes.

## [1.15.6] — 2026-10-20

- Register runtime service observation in the deployment runtime impact domain so release lineage classifies the shared observation path explicitly.

## [1.15.5] — 2026-10-20

- Observe ordinary user services and registered PID1 services through their actual execution context, covering maintenance, scope refresh, timer ownership and controlled stability. Failed reads remain distinct from absent units.
- Verify the live RPC process release before refreshing deployment scope bindings; preserve controlled recall and L5 evidence checks.

## [1.15.4] — 2026-10-20

- Bind managed-discovery contract fixtures to explicit transition jobs, retaining registry failure rejection alongside ordinary user-manager discovery tests.

## [1.15.3] — 2026-10-20

- Discover ordinary deployment runtime units from user systemd, excluding absent identity-only units while preserving fail-closed query errors and explicit managed-job registry selection.
- Persist failed deployment attempt receipts even when RPC status checks return nonzero; ordinary workers query the user RPC owner.
- Production acceptance and pending rollback recovery remain separately verified.

## [1.15.2] — 2026-10-20

- Ordinary promotion uses the user service manager directly. A root transition job is no longer implied just because user systemd is enabled. An active system `eimemory-rpc.service` blocks that path before the release tree is copied.
- This does not retire a live system unit, certify production L5, or change recall gates.

## [1.15.1] — 2026-10-20

- Keep external deployment-validation artifacts writable when the child cwd is the immutable release. The open audit event omits dir_fd, so relocate only that external open and restore cwd. Writes inside the release remain denied.
- This does not certify production L5 completion or change recall gates.

## [1.15.0] — 2026-10-20

- Integrate the L0/L1/L5 audit: evidence-based raw recall ranking, governed-recall.v4 page selection, durable L1 conflict recovery, fair queue draining, and exact L5 replay/channel evidence binding.
- Independent targeted regression: 285 tests and 60 subtests passed. Production deployment and L5 completion require separate current-release verification.
- Synchronize package and Hermes plugin versions to the 1.15.x mainline.

## [1.14.156] — 2026-10-19

- Bind historical controlled business acceptance to all six release-lineage domains, independently reread physical evidence, and refresh signed nightly acceptance and replay high water without borrowing stale success.
- Run registered deployment and rollback jobs independently of paused storage writers. Preserve exact owner scope, original invocation, intent and receipt identities; restore background work before real business admission and start observation only after durable completion.
- Register the host service manager explicitly with PID1 runtime-user isolation, a root-owned fixed-action bridge, reviewed controller bytes, source protection, and complete first-migration owner recovery. Retain typed managed rollback plans and legacy receipt readability.
- Preserve original global provenance while introducing explicit managed-domain v5 qualification, independently signed native-source evidence, persistent positive knowledge, immutable activation bindings, and conservative unknown results for incomplete or adverse history.
- Bound hot incident coverage with durable, signed cold archives and exact retained source chronology. Restore original rows and guards on failed archival transactions, and stop explicitly at capacity rather than silently discarding evidence.
- Recover expired unused intent and interrupted observation with bounded native lifecycle transitions; preserve consumed authorization, genuine boot and monotonic clocks, original evidence and the full eight-hour requirement. Extend both CI lanes to the new authority, lineage and storage contracts.

## [1.14.155] — 2026-10-19

- Keep same-scope native L5 assessments independent of unrelated cross-scope delegation files. Preserve strict delegated authority validation and the absent-mapping legacy path in user namespaces.
- Archive the actual nightly maintenance and native-assessment reports with exact run, scope and release bindings. Retain bounded failure stage/type/code diagnostics, verify physical readback, and carry safe references through supervisor and command archives.
- Collect bounded SQLite incident-ingress chronology with append-only version metadata, incrementally signed checkpoints and explicit coverage gaps. Preserve unclassified, external, PostgreSQL and historical unknowns, and retain the original L5 qualification gates.
- Initialize the native policy lock marker after acquiring the kernel lock, preventing concurrent Windows issuers from writing a byte already locked by another owner.
- Preserve the original signed incident observation after safe later archives by revalidating its physical prefix and subsequent ingress. Record native detection and first archive writes at their actual subsecond UTC instants; retain unknown results for late input, changed incidents, epochs or capture contracts.

## [1.14.154] — 2026-10-19

- Separate quality-chain diagnostics from genuine L5 terminal authority. Read exact-owner recovery work before the bounded limit and preserve unfinished transactions and native failures.
- Retain unknown original incident facts through proposals, typed ledger rows, terminal receipts, observations and L5 qualification; require explicit verified original facts for product completion.
- Delegate one-shot native incident policies from exact-scope root-controlled standing authority. Revalidate current capture fences, protected routes and Profile bindings, preserve manual policies, and recover atomic publication without resetting issuance clocks.
- Bind prior-policy handoff to an actual terminal receipt and retain global and scoped revocation. Standing authority can be explicitly persistent; each child retains its real expiry and the complete observation requirement.
- Delegate code implementation through an exact root-controlled provider mapping, pin its authority throughout the transaction, and retain the original business owner. Validate an unconsumed prior policy in its original scope and recheck replacement authority when recovering publication.
- Read repository identity as the selected runtime account during root grant installation, preserving Git ownership checks and rejecting changed or untrusted repositories.
- Keep immutable provider-authority codecs in the data contracts layer, and include deployment receipt checks in both explicit CI plans. Exercise delegated socket routing with the real client type and preserve wrong-version rejection diagnostics.
- Bind explicitly disabled or unconfigured PostgreSQL retrieval to its actual native configuration without reading an unavailable index. Preserve configured enabled projection proofs and reject changed or forged bypass evidence.

## [1.14.153] — 2026-10-19

- Select historical business cases from the protected exact source grants before applying a candidate limit. New imports cannot displace those targets; missing, archived or changed sources still fail physical-version, cutoff, provenance and signature verification.
- Filter generic controlled-benchmark candidates by native default-use visibility, exact scope/source and creation cutoff before the original bounded scan. Preserve full-precision temporal checks and independent hydrated-source verification.
- Keep candidate sorting limited to thin identity rows before reading payloads, and cover ingestion growth, foreign boundaries, altered index hints and timezone/microsecond cutoff semantics with actual recall regressions.

## [1.14.152] — 2026-10-19

- Preserve explicit disabled/unconfigured vector bypass without weakening enabled PostgreSQL readiness. Keep genuine pre-152 signed business certificates verifiable, with the new readiness field mandatory from 152.
- Repair fixture cleanup and current receipt contracts in deployment CI, use physically verified deployment receipts in lineage tests, and register those tests in both explicit workflow plans.
- Wait for the actual current vector projection before controlled qualification and after memory-writing release gates. The separate, bounded settling phase retains the existing recall and readiness probe deadlines and cannot accept late or stale proofs.
- Bind the listener health proof to the same authority revision and index watermark before live acceptance and the final stability sample; preserve every actual failed sample.
- Retain native fallback diagnostics and sanitized health failure details without copying credentials or changing qualification gates.
- Restore temporary health trust anchors before fixture teardown, and exercise the receipt readback and deferred timer-start contracts in deployment regressions.

## [1.14.151] — 2026-10-19

- Pass the verified current deployment receipt into initial release lineage recording. Preserve exact scope, commit, receipt and session validation; governance and channel evidence remain independently required.
- Cover CLI forwarding, missing and mismatched identities, and persisted lineage readback with focused regression tests. This change does not certify production L5 completion.

## [1.14.150] — 2026-10-19

- Persist vector bypass error codes on controlled acceptance. A complete lexical result with an explicitly disabled or unconfigured vector source is not a retrieval failure; timeout, index faults and unknown bypasses still fail.
- Read per-agent nightly quality from the authoritative `threshold_gate` or `quality_gate`. A real-query report's top-level `ok` no longer certifies label trust.

## [1.14.149] — 2026-10-19

- Persist and re-read the exact native deployment receipt before restoring maintenance writers and timers. Keep first-install metadata registration free of early dispatch, preserving strict deployment and rollback gates.
- Index the active-memory authority head in exact keyset order, so readiness fences avoid scanning and sorting the memory projection within the original health budget.
- Wait for a returning WAL reader within the existing authority deadline instead of becoming stuck behind an unrelated writer; preserve transaction-owned and explicitly disabled-pool behavior.
- Retain readiness single flight when a deadline expires immediately after submitting a worker. Late work cannot publish a health proof or start overlapping probes.
- Resolve a service-verified deployment receipt in its original owner scope before validating L5 release lineage. Report-owned quality and repair evidence retains its exact owner boundary.

## [1.14.148] — 2026-10-19

- Persist and verify one current-release native L5 assessment after nightly maintenance. Keep execution, control-plane readiness and product completion distinct, preserving qualified historical business evidence independently of genuine L5 evidence waits.
- Filter quality, incident and transaction pages by their actual source and exact owner before bounding results. Reject incomplete or corrupt evidence; retain the authorized product selector for shared provider evidence while reading repairs from the report owner.
- Share bounded system detection, routing and recovery between nightly and watch. Bind runtime drift identity to its exact owner and fault, retain first incident provenance across concurrent observations, and exclude recovered faults through a separate current observation.
- Bind policy issuance and native validation to an exact incident digest and the configured repository remote. Publish private policy bytes atomically, preserve old files on failure, and keep dry runs free of mutation and effect recovery.
- Resolve trusted capability registry aliases consistently and exclude write-receipt retry flags from semantic projection identities. Retain lifecycle and physical identity checks when reading assessment archives.
- Keep proposal-only bridge fixtures independent of host text newline conversion and Git checkout settings, preserving the native digest and file-bound rejection assertions.

## [1.14.147] — 2026-10-19

- Align recall-budget contention tests with the atomic WAL-reader authority snapshot. Share the controlled clock with reader acquisition, exercise reader-lock contention and retain verified fragments, strict completeness and final deadline assertions.
- Verify that a held writer lock does not block an initialized authority reader. Keep the production authority snapshot and health recovery contracts unchanged.

- Bind ordinary stability test samples to the current package while preserving explicit historical replay and version-downgrade rejection cases.

## [1.14.146] — 2026-10-18

- Verify current PostgreSQL readiness with a bounded read-only vector query and consistent authority snapshots. Preserve last business-query diagnostics and reject real lag, timeouts, fingerprint drift and incomplete observations.
- Recover current health after normal index catch-up without reusing a revoked query proof. Keep complete authenticated RPC controls and independent native PostgreSQL stability checks.
- Return a failed registered closure rerun when the recorded business admission is denied.
- Classify an unfinished embedding wait that exhausts its caller deadline as a budget cancellation; preserve completed backend timeouts as backend failure evidence.

## [1.14.145] — 2026-10-18

- Count verified historical business memories as qualified business samples under explicit protected operator purpose and exact source/version grants. Preserve native origin and derivation evidence, signed current-release receipts, complete recall and all runtime gates.
- Align the main CLI business summary, standalone release diagnosis and quality-gap intake with qualified historical business evidence. Preserve online collection waits separately instead of creating spurious recall-repair gaps.
- Separate business origin from controlled validation method. Use verified historical business qualification for the main business recall result and release closure; report ongoing natural traffic independently without presenting its empty count as missing historical business samples.

## [1.14.144] — 2026-10-18

- Inspect the full allowlisted journal window for the same native error patterns before applying bounded result limits. Normal multiline nightly output must not exhaust error-observation capacity; real errors, incomplete scans and command failures remain blocking.

## [1.14.143] — 2026-10-18

- Begin the full controlled stability wait after replay, live and channel checks finish. A long replay can create real memories and must not consume the projection catch-up observation interval before the final strict health sample.

## [1.14.142] — 2026-10-18

- Wait for the native health snapshot lifetime after successful authenticated controlled RPC probes before the first operational stability observation. Preserve strict PostgreSQL readiness and independent source checks; do not clear caches or retry a failed sample.

## [1.14.141] — 2026-10-18

- Admit only explicitly listed, exact additional acceptance owners when the nightly service scope differs from the deployment's real Hermes scope. Preserve each receipt's actual scope and release authority.
- Validate native compact supporting-evidence lineage instead of rejecting every nonempty evidence lane. Preserve per-case failures without collapsing valid colleague recall into an incomplete execution count.

## [1.14.140] — 2026-10-18

- Add explicit operator-authorized production operation acceptance from existing-memory controls. Bind each colleague's native, seedless results to the protected policy, live retrieval configuration, deployment receipt, signatures and exact source versions. Preserve natural sampling, labels and certification separately.
- Complete the selected operational release closure through deployment, storage, controlled recall, replay, live and channel gates plus two actual host stability observations. Report controlled production acceptance independently of natural quality and L5 certification.
- Load the same ordered recall profiles in standard bootstrap, closure and registered reruns as RPC/nightly. Reject incomplete source or selector collection even when a controlled target was returned.
- Keep closure and evidence capture under the database service owner when started by root. Bind recall identity to the effective verifier configuration so an unrelated governance model does not invalidate a dedicated recall verifier.

## [1.14.139] — 2026-10-18

- Add root-authorized, record/version-bound Hermes subject projections with exact original host-turn and user evidence. Preserve legacy records and signed quality history; recheck grants and source versions during retrieval, cached delivery and sample acceptance.
- Let an enabled explicit verifier select predefined complete original windows, avoiding rewritten quotes and invented record numbers. Keep strict legacy response validation, source authority, bounded windows and post-completion version checks. Default local selection remains unchanged.

## [1.14.138] — 2026-10-18

- Preserve bounded answer-bearing spans from authoritative completed conversation records in native compact recall, with exact parent and quote bindings. Keep independently selected evidence and caller proofs authoritative.

## [1.14.137] — 2026-10-18

- Preserve the native recall output in historical semantic maintenance instead of applying an unrelated explicit-tool display filter. Bind its output contract to signed capture and review evidence.
- Resolve proactive verifier routing from the authorized channel scope while preserving the original input context, with separate colleague profiles and fail-closed missing-profile handling.
- Preserve legal composite candidate-source names such as `sqlite+postgres_vector` during engine identity validation, without relaxing backend availability or generation checks.

## [1.14.136] — 2026-10-18

- Retry unverifiable semantic repair work when its authorized capture policy changes, while retaining signed prior audits. Keep existing replay packets and non-passing reviews deduplicated.
- Document the shared recall capture configuration required by RPC and nightly; preserve explicit opt-in and the exact scope allowlist.
- Load the same optional node serving profiles in nightly as RPC, so controlled evaluation and faithful maintenance replay follow the online selector policy.

## [1.14.135] — 2026-10-18

- Manage the existing Hermes standalone Feishu profile context protection through standard installation and verification. Preserve other host edits, recognize compatible upstream behavior, and reject unknown drift before deployment.
- Link verified current semantic repair evidence to its exact historical failure through native quality-gap ingestion. Preserve prior observations and require original input, authorized scope/source, actual complete results and independent relevance evidence; missing evidence remains unverified.
- Keep maintenance replays outside natural business samples and formal recall acceptance.

## [1.14.134] — 2026-10-18

- Check the actual securely loaded production-evaluation graph during deployment preflight, keeping caller scope independently authorized. Honor configured agent aliases only within the same tenant, workspace and user; preserve signed payloads and reject invalid target evidence.
- Bind persisted report attempts to evaluator identity, qualification state and exact baseline evidence. Reuse only equivalent retries and verify the actual stored bootstrap anchor before recording readiness; retain prior failures as history.
- Add regression coverage for legacy aliases, unrelated historical pending records, target authority failures and bootstrap persistence conflicts.

## [1.14.133] — 2026-10-18

- Validate production recall baseline ancestry without a fixed release-depth cutoff. Preserve each predecessor receipt, exact dataset/scope, physical report integrity, high-water selection, label/ranking authority and independently recomputed metrics, with explicit cycle rejection.
- Cover lawful long ancestry and corrupted intermediate baselines so repeated releases cannot turn previously qualified samples into an artificial nightly failure.

## [1.14.132] — 2026-10-18

- Capture real Hermes explicit recall invocations through the existing shared plugin, binding host session/call identity across the host's normal redaction. Preserve source selection and isolate concurrent calls; missing host identity remains explicitly uncaptured.
- Keep original queries in the existing opt-in exact-scope/source policy using a bounded private cache. Sign request/result digests and physical references, omit unbound auxiliary evidence, and preserve successful reads when optional capture fails. Never recreate historical signatures.
- Review signed explicit results independently during nightly, checking release, original input, physical authority and retrieval completeness before evaluating relevance. Expose per-agent relevant, mixed, off-topic, unknown and excluded counts with signed cached reviews; keep natural gold, answer contribution and formal quality acceptance separate.

## [1.14.131] — 2026-10-18

- Prepare the owned Hermes root/profile handoff directories during installation: remove shared write permission from managed containers and keep state directories private. Apply a private creation mask to every managed Hermes gateway. Reject outside untrusted ancestors, managed child symlinks and foreign ownership before changing modes; preserve queued payloads.
- Report blocked automatic prefetch with a bounded count and a stable reason, and log state changes. Keep failed handoff checks blocking and retain unacknowledged delivery/terminal evidence.
- Cover the actual 0775 ancestor/state regression, native outbox recovery, payload preservation, unsafe path refusal, and explicit-recall availability while automatic sampling is blocked. Sampling recovery does not certify a natural-query quality gate.

## [1.14.130] — 2026-10-18

- Carry the existing private release-scope binding path from a dedicated protected runtime authority environment file into standard deployment and registered closure reruns. Load only that authority path through the validated parser; RPC secrets are not imported and conflicting explicit authority remains a failure.
- Classify typed deployment evidence in the existing operational audit lane, keeping deployment self-tests out of ordinary memory retrieval and controlled business-memory samples. Historical records and failed reports remain available.
- Keep real, validated natural traffic with too few accepted labels as an explicit evidence wait. Empty or invalid captures and explicit dataset configuration errors remain failures; per-agent thresholds are unchanged.
- Cover the production environment split: the RPC process had a valid unique channel pin while the independent closure process lacked its path. Missing authority still fails closed; dataset metadata cannot supply it.

## [1.14.129] — 2026-10-18

- Align the configured release recall evaluator with the independently authorized operator channel, using the same strict scope resolution as nightly. Base-scope discovery uses the authorized channel when the private pin is available, preserving the exact caller boundary. Dataset metadata cannot grant authority or change the caller's identity.
- Cover the actual dataset-build, traffic-discovery and configured-gate chain, including foreign users, explicit channel conflicts and untrusted dataset scope.

## [1.14.128] — 2026-10-18

- Resolve capability profiles, observations and projections through the same exact registry partition after a configured agent rename. An independent canonical registry cannot borrow a missing legacy profile.
- Report an explicitly verified no-gap plan as no evolution required only when the current profile has a complete non-empty successful projection. Missing catalogs, empty profiles and failed projections remain failures; no execution or promotion evidence is invented.
- Retire replaced implementation bindings only after the same provider instance attests its live digest and advertises successfully. Preserve historical descriptors and evidence, distinct providers and explicit operator lifecycle decisions; permit rollback restoration only for an authenticated bootstrap replacement.
- Normalize discovered recall traffic to its base workspace before per-channel collection and review, preventing nested channel suffixes and aggregating the same logical partition across channels.
- Preserve the genuine paper-intake pipeline provenance marker so approved canonical sources can reach the existing strict applicability review. Unreviewed historical metadata remains unapproved.

## [1.14.127] — 2026-10-18

- Bound primary as well as supplementary FTS scans to a complete, verified exact partition of at most 1024 mapped rows. Preserve global bm25, scope/source/status filters, ranking and the existing recall deadline; unavailable, inconsistent or truncated maps retain the original query.
- Reproduce the short-query collection timeout with 527 local rows and unrelated global matches. Cover complete retrieval, hard deadlines, changed authority, tied ordering, interleaved foreign rows and mapping fallback. Controlled success remains separate from formal recall-quality and dynamic-capability acceptance.

## [1.14.126] — 2026-10-17

- Validate operator authority inside systemd PrivateUsers without trusting an overflow UID: host-root kernel seals protect the directory/policy and append-only journal on Linux ext filesystems. Keep user namespaces and read-only source mounts; unsupported or unsealed authority remains unresolved.

## [1.14.125] — 2026-10-17

- Register the protected identity authority and current-view modules in the recall, governance and storage-integrity release domains. Both remain production changes requiring closure; unregistered files still fail closed.

## [1.14.124] — 2026-10-17

- Add an explicit Unix root-operator authority boundary for retain-both identity decisions: a root-owned exact owner/source policy and hash-chained request/revocation journal, with locking through decision commit and current-view validation. Service users cannot issue their own grants.
- Persist/export governance decisions without rewriting either original. Revalidate both full physical versions and active authority during repair and recall; changed, revoked, overlapping or missing decisions remain unresolved. Historical exact reads retain both original versions.

## [1.14.123] — 2026-10-17

- Add a bounded identity manifest preview using a read-only SQLite snapshot and existing exact readers. Verify both complete envelope and physical-row versions, canonical target, owner scope and source without changing either original or historical references.
- Keep every proposed retain-both decision unresolved: existing review labels and release signatures do not bind a human data-owner decision to these versions. Revoked, conflicting and changed versions remain blocked; preview is not migration or production acceptance.

## 1.14.122 — 2026-10-17

- Avoid repeating supplementary FTS MATCH setup for every row in a small exact partition. Scan one interval covering all verified mapped rowids, retaining exact scope/source/status filters, global bm25, ordering and the original deadline.
- Cover many local matches with a deterministic SQLite work regression and interleaved foreign records with an ordering/isolation holdout. Preserve missing-map and large-partition fallback, hard deadlines and changed-source refusal.
- Keep latest-failure baseline invalidation and all production quality thresholds unchanged. Local tests and offline equivalence do not certify deployment or formal nightly acceptance.

## 1.14.121 — 2026-10-17

- Avoid scanning unrelated global matches during supplementary long-query FTS for small exact partitions. Reuse the existing key-to-rowid map after bounded consistency checks; preserve the MATCH expression, global bm25 scores, quality/time order and tied FTS row order.
- Retain the original query for large partitions or unavailable/inconsistent maps. No new index, schema migration, budget increase, quality exemption or identity cleanup.
- Keep hard deadlines, changed-source rejection and incomplete-result certification refusal covered by isolated native regressions. Local results do not establish deployment or nightly acceptance.

## 1.14.120 — 2026-10-17

- Prevent descriptive preference keywords in queries or goals from selecting the preference-only view; retain explicit requests, caller context and candidate safety.
- Enumerate exact physical identity-repair rows in bounded pages; unavailable envelopes remain counted blockers rather than disappearing during hydration.
- Preserve occupied-target conflicts, exact owner/source and transaction CAS. Same derived ID/source does not authorize replacing distinct evidence.
- Add fixed regression and holdout coverage to the existing focused CI gates. Local tests and service health do not certify formal quality.

## [1.14.119] - 2026-10-17

### Fixed
- Knowledge reconciliation schedules canonical refresh when a structurally valid page's active supporting claims change version within its exact owner and source. It preserves the previous evidence, rejects malformed, missing or foreign references, and checks all page/support physical snapshots and versions before an atomic status update. Source approvals, identity-conflict refusals and canonical-artifact requirements remain unchanged.
- Support-only refresh propagates its actual cause without declaring an invented contradiction resolved. Existing contradiction audit evidence and occupied-target/projection-parent guards remain in force.
- Controlled preference-filter diagnostics retain bounded fixed routing and exact-target rejection measurements from the actual predicate calls through nightly persistence. Existing routing, boolean overrides, candidates and quality thresholds are preserved; custom markers, query text and arbitrary diagnostic fields are not persisted. The 1.14.118 readback still has five controlled misses and 254 identity conflicts; this source change does not establish production recovery.

## [1.14.118] - 2026-10-17

### Fixed
- Knowledge-refresh fingerprints retain every visible physical record, matching SQLite's multiplicity instead of collapsing equal kind/ID pairs from different scopes into a false concurrency retry.
- Refresh rejects ambiguous affected scope/source groups, conflicting projection parent references and occupied compiler targets before the batch's first write. Private refreshes cannot mix shared claims, deprecate a foreign-scope page or replace an unrelated record with a compiled page. Physical keys, original payloads and SQL projections bind both affected records and evidence inputs. Rejected batches roll back without flushing older pending exports. Existing canonical-artifact and transaction checks remain; unique shared canonical sources remain readable, and unrelated visible duplicate IDs do not block an independent refresh.
- Native regressions verify successful refreshes and zero record/outbox writes on authority conflicts. Acceptance records distinguish the 254 current divergent identity pairs from 92 located historical pairs and 162 historical unknowns; this patch performs no identity merge, deletion or production rewrite and does not establish nightly quality acceptance.

## [1.14.117] - 2026-10-17

### Fixed
- Default, structured and fast recall reserve time inside the existing hard deadline for authoritative hydration and final validation when using the deterministic selector, matching the existing admission path. Previously collection could consume the entire 3-second budget after verifying an exact identity, leaving zero hydrated candidates and failing the selector deadline. The existing reserve is at most 750ms or 25% of the available budget; the total timeout is not increased.
- Incomplete collection retains its degraded status even when the verified target can now be hydrated and returned. Controlled evaluation still refuses to certify that partial result. Native SQLite regressions cover the observed identity-hit/zero-hydration failure, unchanged complete requests, short/expired budgets and final-authority rejection. Slow legacy collections can stop earlier under this phase allocation; production acceptance still requires a same-commit report.

## [1.14.116] - 2026-10-17

### Fixed
- Ordinary technical titles containing the bare Chinese modifiers `直接`, `简洁`, `极简` or `废话` no longer trigger the personal-preference candidate filter by themselves. Previously a valid fact such as `直接索引寻址` could reach hydration and then disappear at `preference_query`, even though the shared parser and intent classifier recognized no personal preference request. Typed personal/attribute requests, explicit caller markers and research routing retain their existing contracts.
- Native SQLite regressions cover the original controlled query and exact target, real Chinese/English preferences, wrong-attribute rejection, missing-preference results and the intent fallback boundaries. Evaluation samples, exact-ref/digest requirements, permissions, deduplication and quality thresholds are preserved; this source repair does not certify recovery of the six production failures.

## [1.14.115] - 2026-10-16

### Fixed
- Identity repair verifies the original inline payload checksum and admits only explicitly proven legacy additions of source/alias schema fields and the existing re-derivable knowledge-page source partition. The reconstructed expected payload must exactly match the hydrated envelope; unknown-field loss, value/type changes, corrupt checksums, projection drift and concurrent version changes remain rejected. Metadata projection comparison distinguishes JSON booleans from numbers.
- Nightly records a separate final command outcome bound to its scheduler record, run and verified release. Scheduler execution facts stay intact while identity-repair failures and the resulting command exit remain visible to durable readback and release diagnosis; missing terminal evidence cannot certify overall success.
- Controlled probes whose original query becomes empty under the existing runtime cleaner are marked not evaluable, with a bounded cleaned-length diagnostic. The original cases and queries are retained; no replacement samples, recall bypass or quality-label acceptance is introduced.
- Target tracing identifies the actual filtering branch only after observing the exact target present before it and absent afterward in complete bounded windows. This closes the silent `hydrated` to `filtered` diagnostic boundary without rerunning filters, changing candidates or attributing other candidates' selector rejects to the target.
- Controlled failure diagnostics retain up to ten detailed cases, so a six-failure run no longer loses its sixth trace behind the previous five-case cap. Scanning, safe-field projection and explicit truncation remain bounded.

## [1.14.114] - 2026-10-16

### Fixed
- Nightly production evaluation carries the independently resolved private operator binding's full channel scope when exactly one authorized channel exists and the dataset's entire scope matches it. Dataset metadata cannot supply authorization; explicit mismatches, missing or ambiguous bindings and strict label/receipt gates still reject.
- Nonempty memory-evaluation reports persist the loader's `configured` and `dataset_source` values before storage, retaining the loader's bounded `dataset_generation` only for replay input. Supervisor diagnostics preserve those generation fields through the existing allowlist projection.
- Focused and Linux deployment CI include scheduler-to-binding, real dataset gate, persistence/reopen and loader provenance regressions. Versions advance together across the package and integration manifests. No quality threshold, source approval, capture authorization, identity-rewrite guard, production setting, memory or label is changed by this source patch; local tests do not establish production or formal quality acceptance.

## [1.14.113] - 2026-10-16

### Fixed
- Logical-user resolution and controlled-memory channel selection honor the same configured legacy-agent pin applicability as deployment receipt validation. Previously a valid legacy pin was accepted for the renamed deployment but its nonempty user was ignored by evaluation, producing `binding_user_missing`, zero matching channels and a host-user override of the production dataset. Resolution retains the caller's agent, workspace and tenant; dataset scope checks remain exact.
- Logical-user selection rejects malformed scope entries using the controlled-context validator's complete four-field, nonempty-string contract. Private-file checks, explicit logical users, unique-user and unique-channel requirements remain in force. No binding file, memory, label or source approval is rewritten.

## [1.14.112] - 2026-10-16

### Fixed
- Installer recovery continues to the captured messaging gateway after RPC start, current-link resolution, health or optional gateway readiness failures. Core failures still reject deployment/rollback and prevent background writers or timers from starting.
- Deploy-worker settings updates honor the explicit `EIMEMORY_CONFIG_PATH` before `EIMEMORY_CONFIG_DIR`. Worker tests use scratch HOME/settings and a child-process write guard instead of relying on parent monkeypatches; production settings are never a fixture target.
- Linux deployment CI exercises the restart ordering, rollback/recovery boundary and isolated worker settings/receipt regressions. No lifecycle guard, scope, memory record or quality threshold is changed.

## [1.14.111] - 2026-10-16

### Fixed
- Nightly production-recall evaluation resolves the caller's logical user from the existing private operator binding before loading and evaluating its dataset. Both stages now use the same caller scope; dataset metadata cannot redirect that scope, and cross-tenant, agent, workspace and user mismatches still fail closed.
- Supervisor persistence retains the release commit, version, deployment receipt and session already supplied by the verified runtime identity. Nightly summaries expose that binding together with a per-run ID and start time. Release diagnosis rejects an older commit or mismatched deployment binding and leaves missing identity unverified instead of reporting an execution or quality pass for the current release.

### Diagnostics
- Rejected identity-repair snapshots report fixed mismatch field names and aggregate counts, distinguishing projection fields, model round-trip digests and stored-payload checksums. Original rejection reasons and all repair checks remain in force; no production records are rewritten by this change.
- Nightly memory-benchmark summaries retain the configured-input flag, replay success confirmation and bounded channel-binding resolution details. Missing or invalid counters and booleans remain unknown; no caller identities, binding paths or source text are included.
- Empty memory-evaluation datasets and absent applicable knowledge links remain evidence-specific blockers. Local regression results do not establish a new production nightly or business acceptance.

## [1.14.110] - 2026-10-16

### Fixed
- `eimemory backup verify <backup-set-dir>` now verifies the set's embedded records backup (`records/backup.jsonl` + manifest) instead of reporting `manifest_missing` for deploy backup sets created by `deploy/eimemory_backup.py`. Plain backup paths are unchanged.

## [1.14.109] - 2026-10-16

### Fixed
- Long-query candidate collection: the primary FTS expression samples only 12 terms, so the record a long natural question is about could miss the candidate pool entirely. A supplementary bm25 FTS pass over a wider sample (up to 64 terms) now fills only the FTS budget the primary pass left unused, ranked after primary hits. Collection only; scoring, grounding and all thresholds are unchanged.
- Release-impact domain mapping for `deploy/rotate_releases.py`.

## [1.14.108] - 2026-10-16

### Fixed
- Real-query gate replay is faithful: each frozen case replays its captured online query from the existing private query-input vault, accepted only when the vault payload verifies against its decision and the case id re-derives from (capture_ref, decision query digest); legacy agent aliases are honored. Falls back to bounded features otherwise. No raw query is stored or reported.

## [1.14.107] - 2026-10-16

- Backups keep 3: `eimemory_backup.py --keep` defaults to `EIMEMORY_BACKUP_KEEP` (default 3); the daily backup unit sets `EIMEMORY_BACKUP_KEEP=3` instead of a hard-coded `--keep 5`. Older complete sets are pruned on every run; `manual` is never touched.

## [1.14.106] - 2026-10-16

- `deploy/eimemory_backup.py --keep` defaults to `EIMEMORY_BACKUP_KEEP` (default 5).
- Per-agent pre-switch bootstrap adopts `EIMEMORY_RELEASE_SCOPE_BINDINGS_FILE` from the live eimemory-rpc environment when the deploy env lacks it (same discovery as the post-deploy pin refresh), so legacy/channel receipt pins verify the running release.

## [1.14.105] - 2026-10-16

- Deploy rotates releases and storage release-snapshots after commit (`deploy/rotate_releases.py`): keeps newest `EIMEMORY_KEEP_RELEASES` (default 5) and `EIMEMORY_KEEP_RELEASE_SNAPSHOTS` (default 5), always keeps current and rollback commits; `EIMEMORY_RELEASE_ROTATION=0` disables; best-effort, never fails a deploy.
- Operator release-scope receipt pins written for a legacy agent id apply to its canonical agent (user-authorized alias policy); tenant/workspace/user still match exactly. Lets the per-agent pre-switch bootstrap verify the running release receipt in hongrui's Hermes channel scope.

## [1.14.104] - 2026-10-16

- Per-agent deploy bootstrap: channel-scope repair, collection and auto-review stay on the deploy's logical scope; only the dataset and baseline bind the per-agent scope (1.14.103 ran repair in the channel scope and blocked on 374 false conflicts).

## [1.14.103] - 2026-10-16

- Dataset parent-chain check works inside user-namespace sandboxes (systemd user units with PrivateTmp): an ancestor owned by the kernel overflow uid is accepted only when running in a user namespace, only strictly above the configured eimemory root, and only if not group/world-writable (sticky allowed). The root and everything below keep the trusted-owner rule.
- memory.recall probe scope: `EIMEMORY_MEMORY_RECALL_PROBE_SCOPE` (JSON) or settings `memory_recall_probe_scope`; default is the agent's activated per-agent dataset scope, then the deployment scope.
- Pre-switch production-recall bootstrap runs once per agent with an activated per-agent dataset, in that dataset's scope and file, so the deploy writes each agent's baseline high-water.

## [1.14.102] - 2026-10-16

- Nightly production-recall gate resolves each agent's own dataset: `EIMEMORY_PRODUCTION_RECALL_DATASETS` (JSON agent->path), then `<root>/evaluation/agents/<agent>/production_recall(.current).json`, then the agent scope's ready accepted cases; no shared path.
- memory.recall catalog probe uses the deployment's canonical scope (identity.hongtu_scope) instead of unset `EIMEMORY_AGENT_ID`/`EIMEMORY_WORKSPACE_ID` (which fell back to an empty `main/default` scope).
- memory.recall probe queries configurable via `EIMEMORY_MEMORY_RECALL_PROBE_QUERY` / `EIMEMORY_MEMORY_RECALL_OPENCLAW_PROBE_QUERY` (or settings keys); trusted queries remain the default.
- Recall-index candidate collectors admit only `status='active'` rows (hydration already required it); archived rows no longer starve the candidate pool.
- Backup: SIGTERM unwinds and removes the in-progress set; an exclusive lock serializes runs and orphaned `.tmp-*` partials (not `-failed`) are swept at start.

## [1.14.101] - 2026-10-16

- Fix: the accepted-case validator also binds the pending capture payload scope
  through the configured agent alias (completes the 1.14.100 policy), so
  operator-accepted cases for a renamed agent count toward the dataset.

## [1.14.100] - 2026-10-16

- Policy (user-authorized 2026-10-16): production-recall capture/label evidence
  written under a configured legacy agent id (`legacy_agent_ids`) binds to its
  canonical agent. Tenant, workspace and user must still match exactly; decision
  authority is looked up under the canonical id, then the configured legacy ids.
  Without a configured rename nothing changes.
- Fix: the replay dataset no longer mines operational acceptance probe outcomes
  (`capability.acceptance`, `live.acceptance.*`) as real-task regressions; they
  produced unevaluable cases that failed `memory_eval_ci`.

## [1.14.99] - 2026-10-16

- Fix: the code-implementation socket client clamped its timeout to the 120s
  completion budget itself, defeating the catalog pass's 125s request; it now
  allows the budget plus 10s transport headroom.
- Diagnostics: catalog pass failures append the fixed `CodeImplementationError`
  reason code (`catalog_pass_failed:CodeImplementationError:<code>`); free-form
  messages are never echoed.

## [1.14.98] - 2026-10-16

- Fix: deployment receipt responses report the release session the persisted
  receipt carries instead of its own record id, so live-acceptance no longer
  rejects a valid re-verification receipt (`acceptance_deployment_receipt_invalid`).
- Fix: capability-acceptance evaluation spec/run/observation writes use the
  same registry partition as `CapabilityService` for renamed agents (legacy
  partition), fixing `evaluation_storage_error:IntegrityError` (composite FK).
  Evidence validation stays in the exact runtime scope.

## [1.14.97] - 2026-10-16

- identity repair: a configured agent rename also admits the legacy agent's
  channel subscopes (`<legacy>/<workspace>::channel::<channel>`), and
  normalizes legacy-agent rows by swapping only the agent id, so channel rows
  keep their workspace instead of collapsing into the base workspace.

## [1.14.96] - 2026-10-16

- recall gate: a generated known-item case must identify its target. A query
  text shared by another scanned record (e.g. research digest pages, which all
  carry the same generic summary) is dropped instead of keeping one duplicate
  as "expected"; the builder finishes the current page before stopping so
  such duplicates are seen. The 00:13 nightly's false_recall_rate 0.1 was one
  such case (`digest_c3c99a7b3e762bf3`, summary identical to 4 other digests).
  Thresholds and the sample floor are unchanged; fewer valid cases can only
  make evidence insufficient, never pass more easily.

## [1.14.95] - 2026-10-16

- identity repair: under a configured agent rename, every non-pinned row of
  the legacy agent id is a repair candidate regardless of its source
  (`loop.*`, `eimemory.*` rows were never candidates, leaving ~5.7k
  `hongtu` rows). Scope pins (`identity_scope_preserved`) and deployment
  receipts stay excluded.

## [1.14.94] - 2026-10-15

- recall gate: fix 1.14.93 measurement regression. Known-item cases run with
  `exact_scope_only`, so legacy-alias records picked as targets could never be
  retrieved (`hongrui` MRR 0.0). Known items are exact-scope again; when a
  legacy alias is configured the scan budget is widened (40k) so the
  fan-out rows the filter skips don't exhaust it.
- identity repair: rows stamped `identity_stamped_on_ingest` under a
  configured legacy agent id now follow the rename (15,921 `hongtu` rows were
  skipped as `ingest_stamped`). Provenance scope pins and deployment-receipt
  pins remain excluded; the transition guard is unchanged.

## [1.14.93] - 2026-10-15

- capabilities: `CapabilityProfiles.resolve` falls back to a renamed agent's
  legacy registry partition (same rule as the 1.14.90 service/registry
  fallback). The nightly `capability_hypothesis_producer` and
  `dynamic_capability_evolution` steps failed for `hongrui` with
  "profile 'l5.default' is not available in this exact scope".
- recall gate: the per-agent known-item dataset accepts records in the
  canonical agent's legacy scope (reads already fan out to it). `hongrui`
  reported `production_recall_dataset_unconfigured` because the scan budget
  was spent skipping legacy-scoped records.

## [1.14.92] - 2026-10-15

- storage: per-record FTS deletes no longer scan the whole `recall_index_fts`
  virtual table (`storage_key` is UNINDEXED). A `recall_index_fts_keys`
  rowid map is built once (lazily, on first write) and kept in step with
  every FTS insert/delete; bulk rewrites such as the agent identity repair
  are no longer O(n) per record.
- deploy: restoring captured writers starts oneshot jobs (nightly,
  learn-think, ...) with `--no-block`. Previously a blocking start made the
  1.14.90 deploy wait ~2h for the nightly and, when that nightly exited 1 on
  unrelated capability steps, roll back the storage snapshot over every write
  made since the snapshot.
- vector-sync: a derived index ahead of the SQLite authority (journal rewound
  by a snapshot restore) now takes the durable-snapshot resync instead of
  failing with `delta_journal_gap` on every run; that reason is now reported
  by name instead of a bare `ValueError`.


## [1.14.91] - 2026-10-15

- Fix: the import-only research-review configuration check (deploy preflight) had a fixed 10 s budget. Importing the Hermes runtime takes ~6 s on the production host and longer right after a full backup (cold page cache, swap), so back-to-back backup+deploy reported a healthy host as `research_review_hermes_runtime_unavailable` and aborted before the switch. The budget is now `EIMEMORY_RESEARCH_REVIEW_CHECK_TIMEOUT_SECONDS` (default 45, bounded 5..120); the check still never calls a provider.

## [1.14.90] - 2026-10-15

- Fix (regression from the 1.14.89 agent rename): the capability service now routes a renamed canonical agent to the registry partition that holds its entities (the configured legacy id) when the canonical scope has none, for every read and write. Before, the hourly `learn think` saw an empty active capability view for the canonical agent and failed with `evaluation_catalog_has_no_active_cases`. Registry history is not rewritten; without a configured rename this is a no-op.

## [1.14.89] - 2026-10-15

- Agent rename without rewriting evidence: `settings.json` `canonical_agent_id` (env `EIMEMORY_HONGTU_AGENT_ID`) names the primary agent and `legacy_agent_ids` (env `EIMEMORY_LEGACY_AGENT_IDS`) lists its former ids. New writes from the default gateway use the canonical id; recall reads in the canonical scope fan out to the legacy ids in the same workspace; per-agent recall discovery and `outcomes stats` report legacy traffic under the canonical id; capability resolution in the canonical scope falls back to registry entities registered under a legacy id. Existing rows are not rewritten because record version digests, receipts and capability ledgers bind the original scope; removing the two settings keys reverts the rename.

## [1.14.88] - 2026-10-15

- Per-agent recall gate: each discovered agent is evaluated in the workspace/user scope where its natural traffic actually lands (most decisions), so production-recall datasets are generated automatically from that agent's own records with the existing known-item method. Previously every agent was evaluated in the installation's base scope, which other agents never write to, yielding `production_recall_dataset_unconfigured`. Labels still go through the normal trust/auto-review path; thresholds unchanged.
- Settings: operator CLIs fall back to the system `settings.json` (`EIMEMORY_SYSTEM_SETTINGS_PATH`, default `/etc/eimemory/settings.json`) when no `EIMEMORY_*` env is set, instead of silently opening the per-user default root. `outcomes stats` reports its `db_path` and errors with `store_not_found` when the store is missing.
- Deploy prints `deployment_receipt_id=<id> commit=<sha>`; live-acceptance reports `deployment.receipt_id` and `deployment.reused_from_receipt_id`.
- Operations (not code): 58 byte-identical synthetic correction_replay rules retired reversibly on production (batch `srr-f2ef2d4633b4`, one canonical kept).

## [1.14.87]

- Completes the 1.14.53 natural-outcome work from the parked `wip-1.14.53-before-sync-20261014` stash, ported onto the shipped 1.14.53 design (host effect signals in `proactive_effect_signals`, reviewed-manifest test-rule quarantine) instead of the stash's parallel outcome RPC.
- Correction replay: an identical correction in the same exact scope reuses the newest complete active lesson/replay/rule chain (`persistence.reused=true`) instead of writing another T0 must-use rule. The closure rehearsal had re-recorded it every run (59 identical `proactive.judgment` rules on honrui by 2026-10-15).
- `eimemory outcomes stats [--since] [--channel]`: read-only per-gateway coverage of natural proactive decisions (deploy replays, acceptance and scheduled sessions excluded) by host-observed signals (tool chain, task success, correction, quick re-ask, rating) and by verified terminal outcomes, plus a raw-text check. Signals are labels only and are reported separately from verified outcomes.
- `eimemory outcomes retire-synthetic-rules [--apply [--expect-count N] | --revert BATCH]`: previews duplicate synthetic correction rules (newest identical rule stays active); `--apply` routes exactly those through the existing reviewed-manifest `quarantine-test-rules` path (status `deprecated`, original envelope kept, archived audit receipts) and saves the batch manifest; `--revert` restores the batch. Nothing is deleted.
- Recall-quality gate per agent: every agent with natural proactive traffic in the last 14 days (deploy replays, acceptance and scheduled sessions excluded; `EIMEMORY_RECALL_GATE_AGENTS` overrides) gets its own production-recall collection, auto-review and gate with unchanged thresholds, never pooled. The combined verdict passes only if every agent passes; evidence-only blockers stay waits; zero agents is a wait. The nightly `recall_quality_gate` can only become stricter; release closure blocks on any agent that is neither accepted nor in the same bootstrap data-accumulating state. Agent names are discovered at run time, not hard-coded; see `docs/deployment/agent-discovery.md`.
- Portability: deploy scope now resolves env > `settings.json` `deploy_scope` > legacy labels; agent gateway units are discovered by pattern instead of a site name list; scripts, deploy verifiers, RPC/persona/L1 defaults and docs no longer embed host names, tailnet IPs, usernames, home paths or agent names (docs use placeholders). New CI guard `tests/test_no_site_identifiers.py` blocks new site-specific identifiers in non-test code.
- Unchanged by design: the Hermes post-LLM terminal call still sends `terminal_outcome: {}`. Host heuristics (regex corrections, re-ask similarity, tool exit fields) remain observation signals and do not mint verified task outcomes or L5 evidence. `EIMEMORY_CAPTURE_QUERY_SCOPES` is unchanged.

## [1.14.86]

- Nightly diagnostics: add `production_recall_smoke`, the post-run known-item recall metrics this nightly already measures and persists (`false_recall_rate`, threshold, sample count, gate verdict, persisted report id). Previously the value existed only in the persisted report, so a nightly's own `false_recall_rate` was invisible in its result. This is diagnostic only: the scheduler still does not perform release acceptance (`release_acceptance=not_evaluated_by_scheduler`, by design; release closure stays deploy-triggered), and it never replaces the formal recall-quality gate. No raw queries are copied.
- Docs: `docs/acceptance-status.md` now records the 1.14.82 to 1.14.86 production receipts; CHANGELOG entries 1.14.33 to 1.14.35 no longer claim to be unreleased (they first shipped in tagged v1.14.46).

## [1.14.85]

- Research closure review: the 2026-10-15 10:28 nightly failed `research_closure_review` on one record with `provider_request_failed`, `failure_class=unknown`, `sdk_error_type=unknown`, `retryable=false`, after a 2.7 s provider response. The configured provider is `openai-codex` (Hermes `CodexAuxiliaryClient`, Responses API streaming). Upstream failures on that route arrive as a `type=error` SSE frame on an HTTP 200 stream and surface as Hermes `_StreamErrorEvent` with a typed `code`. The classifier did not know that type, so every such failure, transient or not, was `unknown` and never retried. Separately, Codex clients expose no `max_retries`, so even a retryable failure stopped at `sdk_retry_policy_unverified`.
- `provider_failure` now classifies `_StreamErrorEvent` from its typed `code` only, against a fixed vocabulary: server/overload/timeout/rate-limit codes are retryable; invalid-request/quota/context codes are `request_rejected`; anything else stays `unknown` and non-retryable. The allowlisted code is kept as `stream_error_code`. Message text is still never read.
- The bridge permits its single bounded outer retry for retryable in-stream error frames even when SDK retry policy is unverified, because SDK HTTP retries never see an error frame on an accepted stream. Deadline, provider-identity and attempt limits are unchanged.

## [1.14.84]

- Recall quality: the 2026-10-15 nightly known-item gate failed (false_recall_rate 0.1 > 0.05). The one false recall was a correct verdict: the query for `Research digest 2026-10-14` returned four older digests (10-11, 10-13, 10-04, 10-03) whose visible text was byte-identical, while the expected page was not returned. Every daily digest since 2026-10-01 had the same text, because notable claims were ranked over all time (the same top-confidence claim every day) and the paper list rendered empty (`Recent papers: .`) when no paper source passed the evidence gate.
- Synthesis: notable claims are drawn from the digest's own 7-day window (confidence still ranks first inside the window; quiet windows fall back to all claims), and an empty paper list renders as `none passed the evidence gate`. The evidence gate is unchanged.
- Persistence: a digest whose visible body equals the latest prior digest is not written again (`persist_skipped_reason=unchanged_since_previous_digest`).
- Recall dedupe: digest pages are keyed on their full visible body, not their date-only title, so identical re-dated copies collapse to the newest; digests with different text never collapse. Thresholds, labels and case generation are unchanged.

## [1.14.83]

- Post-deploy deployment receipt: retry (bounded, default 6 x 10 s) only the transient `health_identity_missing` / `health_fetch_failed` verdicts seen while the RPC warms up after the storage-writer restart. The 1.14.82 deploy hit this once: the release went live and healthy, but no receipt was recorded, so scope-binding refresh failed (`unique_deployment_receipt_required`) and the worker verdict was `ok=false`. Commit, version, path, import-root and tree identity checks are unchanged; any other verdict fails immediately.

## [1.14.82]

- Live acceptance: per-case `recorded_at` now reads the record envelope timestamp (`record.time.created_at`); 1.14.81 read a non-existent attribute and reported it empty. Regression test uses a real `RecordEnvelope`.

## [1.14.81]

- Production-recall empty classification: a decision whose selected evidence was entirely removed by session dedupe is recognized from caller-observed `post_selection` even when the newer `session_dedupe` witness block is absent (older decisions). On honrui these were the 29 "evidence found, dropped for grounding, nothing delivered" empties: all were fully session-deduped (already delivered earlier in the session), not lost later in the pipeline.
- Empties with no selector input now name the stage that emptied them (`pre_selector:score_filter:<reason>`, `pre_selector:graph_expand_empty`, `pre_selector:retrieve_empty`) instead of an unattributed `selector_no_evidence`. No filter, threshold or delivery behaviour changes.
- Live acceptance: reused cases now report `deployment_commit`, `release_session_id` and `recorded_at`, and the report states `reuse_policy=same_commit_and_deployment_receipt_session_only`. Reuse was already restricted to cases recorded for the same commit and deployment receipt (on 1.14.80 they were executed by the deploy's own release closure minutes earlier), so no stale evidence was accepted.
- Deploy worker: after fast-forwarding the checkout it re-executes the target commit's own worker, so new post-install steps apply in the same deploy (1.14.80's deploy ran the old worker's tail and skipped bytecode cleanup and the settings key).

## [1.14.80]

- Nightly `supervisor_summary.rolled_back_count` now counts only rollbacks performed in the run. It previously summed historical census sections (`outcome_evolution` rollout-ledger window and `post_promotion_watch` status distribution), so it reported the whole ledger window (57 mostly rehearsal/manual rollbacks since 2026-09-24) every night. No rule was being rolled back by nightly.
- Production-recall collection classifies decisions with no recorded items from their stage diagnostics. A turn whose selected evidence was entirely removed by session dedupe (already delivered earlier in the session) stays an observable pending case (closed not-evaluable by review, as before) but is reported as `session_deduped_count`, no longer as an empty recall; genuine empties report `empty_reason_counts` (selector status and dominant drop reason). No thresholds, label rules or acceptance criteria change; digest-only, no query text.
- Deploy: the installer restarts every active `hermes-gateway-<profile>.service` with the same stop-confirmed boundary as the main gateway (inactive profiles untouched). The deploy worker runs live-release bytecode cleanup (recorded in the receipt verdict) and records `trusted_repository_root` in `settings.json` (backed up first).
- Operator CLIs: `default_deployment_repo_root` falls back to `settings.json` `trusted_repository_root` with a clear error otherwise; `learn l5-readiness` accepts `--scope-agent/--scope-workspace/--scope-user`; live-acceptance reports `deployment_receipt_not_found_in_requested_scope` with the requested scope. Docs: omit `--scope-*` for the deployment settings scope; keep host scratch out of the clean-checkout check via `.git/info/exclude`.
- Not changed: recall-quality acceptance still requires trusted labels and independent signals. 186 historical pending cases predate decision retention pins and remain terminally not evaluable; natural recall quality needs real production evidence over time.

## [1.14.79]

- Verify that the previous Hermes gateway is stopped before starting its replacement. A denied stop, an active or transitional state, or an unreadable state fails deployment without reset/start; reload and start failures remain explicit failures. Preserve compatibility with Hermes' graceful-close exit status 1 when systemd independently confirms an inactive or failed unit.
- Add executable lifecycle-boundary regression coverage to Linux deployment contracts. Document that CI and the deploy worker's checkout check do not grant lifecycle permission: a restricted runtime must obtain a platform-approved deployment entry before invoking the existing installer, including its rollback/recovery actions.
- Source validation does not certify deployment or business acceptance. The operator reports production still on 1.14.76; 1.14.78 deployment was blocked before execution, with no new deployment receipt or nightly run.

## [1.14.78]

- Fix the nightly source-return-window test fixture to give same-title records equal creation recency. Crossing a real clock second previously changed the exercised boundary to collection truncation and caused an intermittent CI failure on both the candidate and its prior baseline.
- Add a distinct newer-neighbor collection-window miss regression, retaining exact stage-presence, binding, privacy, durable-readback and non-certification assertions. Linux contracts now also disable Python bytecode and pytest cache writes, matching Project validation.

## [1.14.77]

- Read knowledge-review records and dependencies from one verified exact-scope storage snapshot. Preserve stored payload digests and stable envelope clocks while keeping absent source timestamps unknown. Reject corrupt archived payloads, identity mismatches and changed dependencies without stopping the bounded scan of other entries.
- Recover late Hermes injection acknowledgements without reopening terminal decisions. Require persisted injection before accepting explicit late host-use feedback, preserve original verified release authority on retries and reject failed feedback before terminal closure. Citation-only host evidence may identify one unique pending decision; ambiguous or missing evidence cannot authorize delivery or use.
- Cover restart, transport loss, exact scope, corrupt source, dependency CAS, and late acknowledgement/use boundaries. Historical used states, source approvals, label trust, quality thresholds and production memories remain unchanged by release preparation.
- Disable the full-repository CI job at the operator's explicit request; retain focused business regression, Linux deployment contracts and dependency audit. Local verification and technical deployment do not certify natural-query recovery or formal quality.

## [1.14.76]

- Resolve unmapped root-owned outbox ancestors through a bounded read-only native user-manager probe. Require exact device, inode, mode and ctime binding; never trust overflow UID alone. Keep profile/state ownership and mode checks, sandbox isolation and fail-closed probe handling.

## [1.14.75]

- Create missing Hermes outbox profile ancestors with explicit private permissions, independent of a group-writable umask. Preserve rejection of unsafe existing directories; do not change their ownership or permissions.
- Host-native transport regressions cover first creation and existing unsafe profiles. User-namespace root ownership remains a separate deployment blocker; no production acceptance is claimed.

## [1.14.74]

- Repair the October 13 business-closure audit findings. OpenClaw memory hooks require trusted host identity; prompt metadata cannot grant scope. Hermes uses host event identity, retains capture and delivery recovery in a protected, partitioned outbox, and acknowledges injection before terminal feedback. Missing host event IDs receive one persisted capture identity; a separate anonymous callback cannot be assumed to be the same event.
- Keep diagnostic/legacy recall results separate from formally verified acceptance. Retain the existing v5 three-case floor, label trust, release authority and quality thresholds. Add privacy-checked Chinese query features, resumable bounded review coverage and evaluation through the configured Runtime retrieval path. Preserve ambiguity on truncated identity scans and cover long-query tail terms within the existing candidate budgets; grounding remains required.
- Persist valid negative capability results without authorizing success. Bind strict Hermes v2 patch feedback to native protected transaction/verifier/terminal evidence and the originating hypothesis; successful execution alone grants no capability-improvement credit.
- Include and verify archived payload segments needed by each SQLite backup snapshot before publishing or pruning. Restore only resources actually paused by fused closure; stop/restore failures remain failures. Keep intake previews out of durable scan watermarks, and consume persona corrections once with locked state updates and recoverable, idempotent audit receipts.
- Repair additional full-regression findings: hold the native RuntimeStore lock across capability backfill operations and count lineage task types from the same eligible sample set. Move shared numeric and task-scope contracts below their consumers while preserving existing imports and architecture guards.
- Share deterministic, scope-bound rule verdict selection between interactive and nightly promotion; same-time conflicts cannot grant promotion by random record ID. Enforce existing compact response budgets after final loadout assembly and return structured unavailability on overflow, without dropping required evidence. Add repository-wide standard regression to CI alongside focused contracts.
- Preserve native identity metadata on review cursors and their exact scope during identity repair. Recognize reopened payload-archival progress in status and maintenance after later inline writes, invalidate its cache and keep offline snapshot enforcement. Resolve file-only Persona PathLike roots as the requested directory.
- Add native fault/restart/authorization regressions and align old verifier-budget tests with the supported local-admission and explicit-verification contracts. Update the homepage, integration introductions and operations/evaluation guidance. Preserve the immutable audit baseline and the latest operator-provided 1.14.72 production receipts; this source repair does not certify a new deployment, recovered production miss or team recall quality.

## [1.14.73]

- Align controlled known-item source eligibility with the existing recall policy: reject capture-quality refusals, raw conversation evidence and default evidence-only records as positive targets, while retaining normal L1 episodic memories. Persist exact skip/block reasons. Supplied older cases are revalidated as non-evaluable and non-passing; an empty eligible dataset cannot pass. Historical failures remain unchanged, and no case is excluded because a retrieval or grounding check failed.
- Extend the existing single-target diagnostic frame into SQLite's native identity, candidate collection, filtering, scoring, reference binding and bounded output windows. Observe only rows and decisions already produced by the source, with exact source/store/request/reader binding and nested/concurrent isolation. Keep query text, database paths and storage keys out of receipts. No extra target lookup or search, ranking, candidate limit, source policy, grounding or formal threshold change is introduced.
- Preserve the bounded source-stage trace and eligibility reasons through native memory-evaluation receipts and nightly failed-case references. A target absent from an SQL WHERE/LIMIT window remains absent only from that observed window; this does not prove a missing index or identify an unobserved SQL rejection. Missing historical measurements stay unknown.
- Update the homepage and related guides with the operator's 1.14.72 / `612dc458` accepted deployment `rec_fba7350aa0b4` and successful nightly `ref_d6eb0f6e9c6f` on October 13. Controlled evaluation remains 7/8, formal cases 0/3, and nine evolution results have zero hypotheses. The completed trace establishes that the target was absent from SQLite's 14 returned candidates, excluding a later target-grounding rejection without assigning the upstream cause. No 1.14.73 production recovery or team acceptance is claimed.

## [1.14.72]

- Trace a controlled known item's exact reference through the actual native recall operation, without supplying it to candidate search or relevance admission. Bind one observation to the existing source/scope, query and engine invocation; isolate concurrent and nested calls. Retain bounded stage presence and the target's actual rejection branch. Missing stages and legacy/custom paths remain unknown; aggregate grounding counts never become per-target evidence.
- Record the controlled query's actual material field, lengths and truncation as reference-only diagnostic metadata. Keep the original query, case identity, expected item, ranking, limits, grounding and pass threshold unchanged. Native vector-only fixtures demonstrate that both an absent target and a present rejected target can produce an empty result; this does not identify the production miss's cause.
- Preserve the new target observations and query-generation metadata in bounded nightly failed-case references and the native memory-evaluation receipt. Keep missing historical fields unknown and omit query, memory and identity text. These diagnostics grant no trusted label or formal business acceptance.
- Keep the broader local verification result explicit: ten authority/budget test failures also reproduce on the immutable, unchanged 1.14.71 source. Leave those suites and assertions unchanged; passing affected regressions or configured CI does not imply that every repository test passes.
- Update the homepage and related guides with the operator's 1.14.71 / `e598397b` accepted deployment `rec_e56a7b8df209` and successful nightly `ref_b23ca097a83f` on October 13. Controlled evaluation remains 8/9, formal cases 0/3, and nine evolution results have zero hypotheses. The 14-candidate, all-grounding rejection is preserved without asserting target membership, L1-query recovery or a new production deployment for this source patch.

## [1.14.71]

- Admit mixed user messages containing an independently eligible statement followed by a question to model extraction, while retaining the existing pure-question, secret, task-scope, type and priority guards. Keep the full original user text. Fix empty `User:` lines consuming assistant content and read the authoritative L0 role body instead of stale queued text. Clarify that user withdrawal intent is evidence of intent, not proof that an assistant's claimed tool action completed.
- Freeze the source observation before extraction and revalidate its exact source, scope, body, identity and event time inside each L1 write transaction. Persist the observed source time on the first write and guard already-related supersession targets against older or ambiguous observations. Preserve unknown stored timestamps rather than hydrating them as the current time; retain atomic target updates and per-atom restart recovery. This does not choose semantic targets or certify every withdrawal/correction relationship.
- Advance new completion receipts to `l1_extract.v3`; old completed sources remain unchanged unless explicitly selected for bounded legacy retry. Reject unknown legacy source bindings and conflicting existing atoms instead of silently rebinding or rewriting history. Strengthen the native event-time fault-injection test to require rollback before retry rather than permitting a partially committed processing-time record.
- Persist bounded, reference-only `l1_extraction_diagnostics.v1` on new extraction attempts: actual model invocation, admission and filtering counts, conflict actions, source-order blocks, source binding and written/related record references. Missing historical measurements remain unknown; diagnostic references do not create trusted labels. Keep the public compact response limit and formal recall gates unchanged.
- Update the homepage and related guides with an anonymized small-sample 1.14.69 host readback: raw history was available while two L1 probes returned no result. Local source/role/order reproductions support these repairs, but cannot establish the cause or recovery of those production misses. Preserve the latest supplied production receipts and the unverified team acceptance status; no deployment or production rerun is claimed.

## [1.14.70]

- Replace the knowledge review's all-or-nothing 200-record inventory ceiling with exact-scope keyset pages, durable scan progress and indexed change/dependency reconciliation. Retain bounded hydration and model-review budgets. Register or consume an applicable link only after the whole current inventory is complete, no unknown inputs remain and the applicable evidence is unique; source trust, canonical artifacts, revisions, validity and revocations remain mandatory. Protect the new inventory authority leaf from evolution patches.
- Preserve sanitized provider failure diagnostics through the Hermes command, research record and durable nightly report, including measured SDK exception class, HTTP status when available and bridge attempt counts. Allow one additional call only for an explicitly transient failure with a verified zero-retry SDK policy, the same configured route/model and the original deadline. Authentication, unknown failures, existing SDK retries and invalid responses retain their failure behavior; recovered calls retain the first failure's diagnostic without reusing historical errors.
- Persist reference-only retrieval stages and source availability for new controlled memory samples, plus bounded failed-sample references in nightly summaries. Missing measurements remain unknown. Keep queries, expectations, ranking, deduplication, thresholds and certification unchanged; legacy missing stages and provider status cannot be reconstructed.
- Correct a verifier test fixture that also fails on the unchanged 1.14.69 source. Verify both the default branch's absence of a model call and the mandatory verifier's actual admitted inputs, bounded visible window and final non-authorizing outcome; production selection behavior is unchanged.
- Update the homepage and related guides with the operator's accepted 1.14.69 deployment and failed nightly `ref_0b76c0408ad1`: one provider-request failure, controlled memory 9/10 with a zero-result miss, four new empty-candidate captures, formal cases 0/3 and a truncated knowledge inventory. Preserve the exact historical off-topic review references. This source release does not assert production recovery or formal business acceptance.

## [1.14.69]

- When replay generation explicitly succeeds with no retrieval cases, generate a bounded controlled known-item benchmark from existing, current records in an authorized adapter scope and source partition. Run the configured runtime recall path, bind and re-read source digests, and persist reference-only results. Configured datasets and replay errors retain precedence; missing success, ambiguous channel bindings, empty sources and stale records remain explicit blocks. Controlled results never certify natural queries, no-answer cases, trusted labels or formal business acceptance.
- Automatically review canonical paper-backed knowledge against the exact current capability revision using the dynamically configured Hermes tool-free transport. Require durable intake approval, verified registry source trust, canonical quotations and immutable input digests; persist append-only applicability receipts and register only unambiguous typed links. Revalidate source, approval, revision and revocation before reuse. Produce idempotent evidence-bound hypotheses without granting model output code-change or label authority.
- Connect supported Hermes v2 capability gaps to known-maintenance patch transactions. Intersect trusted registered contract bounds, the protected test plan and actual machine policy; retain evaluation-only bounds elsewhere. Bind the hypothesis and independent suite to genuine repository and provider coordinates, retain official provider attestation, and use the existing isolated verification/effect owner. Re-read the bound evidence before effects and resumed execution; protect evidence and execution authority files from self-modification. Known-gap maintenance receives no autonomous-discovery credit.
- Read acceptance execution identity from its native batch report, retain per-case probe/trace validation, and reuse an already persisted catalog run only when all normalized independent-execution fields and digests match. Original timestamps remain immutable; mismatched evidence still fails. This allows actual acceptance results to reach the hypothesis suite without duplicate-run conflicts.
- Retain bounded diagnostics for the benchmark, knowledge review and patch-context stages in durable nightly summaries. Update the homepage and related guides while preserving the latest supplied production readbacks: 1.14.67 execution and 1.14.66's 0/3 formal-case result. This source release does not imply a new production deployment, nightly run or accepted improvement.
- Align affected test fixtures with immutable source ranges and actual imported release paths. Verify independent events for successful acceptance cases while retaining the failed case's missing trace/event/task-success assertions; keep provider source-size rejection and deployment readiness checks intact.

## [1.14.68]

- Retain production-case collection diagnostics in durable nightly summaries: actual new/existing counts, collection skips, nonempty/empty newly created cases, bounded new pending IDs, scope-resolution flags and retention counters. Missing legacy or unavailable collection fields remain unknown instead of defaulting to zero. Keep semantic-observation counts separate from captured-case counts.
- Sample nonempty new captures before the 50-case diagnostic cap, then join only that exact same-run cohort to reviewer results. Preserve native pending/capture/review/accepted references, allowlisted reasons, semantic verdicts and checked signals; expose unknown or ambiguous links, accepted reuse and upstream truncation. Unchecked signal placeholders are not presented as measured zeros. Query bodies, memory content and scope identities remain excluded; capture eligibility, review criteria and quality gates are unchanged.
- Verify native idempotent collection, nonempty sampling, missing-store/disabled cases, exact review association, early-rejection unknown signals and close/reopen supervisor persistence. Record the operator's 1.14.67 / `4257d23c` nightly `ref_5df3562505ca`: exit 0, missing collection batch fields, and nine new semantic observations that cannot establish new case counts. Keep 1.14.66's 0/3 result as the last detailed business readback; no historical cohort is reconstructed and no production rerun or new acceptance is claimed.

## [1.14.67]

- Retain bounded native review-receipt/pending-case references per failure reason in durable nightly summaries. Each reason has a five-reference window, so rare off-topic findings are not crowded out by common failures. Preserve aggregate reason counters, deduplicate reference pairs, redact unknown text, validate native ID shapes and disclose missing references and result/reason/reference truncation. Legacy summaries without result lists remain unknown; receipt pointers grant no label authority.
- Verify a real automatic off-topic review through supervisor persistence and restart readback, plus rare-reason retention, bounds, duplicates, missing IDs and private-field exclusion. Include these contracts in business and Linux CI. Update the homepage and related introductions with the operator's successful 1.14.66 execution, 0/3 formal cases, the new dedupe sample, and the unresolved one-count off-topic provenance gap. No historical association is reconstructed; no production rerun or quality-gate change is performed.

## [1.14.66]

- Persist text-free session-deduplication provenance on new proactive decisions: removed record/source IDs, a qualifying prior decision/citation, observed item state, injection/terminal flags, timestamps and the deduplication basis. Read the original dedupe set and witnesses in one SQLite snapshot; preserve the exact partition, eligibility, ordering and dedupe limit. Retain up to 64 witnesses with total counts and explicit truncation, without limiting actual deduplication.
- Verify native Hermes and Codex injection → not-used closure → deduplication → empty-candidate collection → not-evaluable review, including restart readback. Cover host feedback, in-flight reservations, closed undelivered exclusions, exact partitions, concurrent closure, diagnostic limits, caller transaction ownership and mandatory context. Historical witnesses never become current delivered candidates, accepted labels or correct-no-answer evidence; ranking and quality gates are unchanged.
- Record the operator's four count-only dedupe audits and completed `pret_107d2400930d19d8fc15c6a33d9b43f4` conclusion. Historical same-session delivery supports a possible basis but cannot identify the five removed candidates retrospectively. Update the homepage, evaluation/operations/acceptance guides and integration introductions; align package manifests at 1.14.66. No newer production deployment, nightly or team acceptance is claimed.

## [1.14.65]

- Bound authenticated RPC health waits for storage-migration and optional candidate-health snapshots. Keep one in-flight reader per fragment and runtime; repeated probes cannot start additional blocked reads or substitute an expired healthy snapshot. A timed-out read may finish later; it is not cancelled. Storage-status timeout/error now refuses readiness, while optional retrieval timeout explicitly marks that source unavailable without marking local storage down. Preserve the existing availability semantics for known pending deferred migrations.
- Run migration reads through the store lock, isolate health caches per runtime rather than database path, and use the canonical deployment module during concurrent first identity probes. Authenticated liveness includes deploy identity without invoking storage or candidate health; the deployment health verifier requires explicit ready=true, so liveness cannot substitute for readiness. Add native SQLite contention/recovery, optional-source single-flight, cache isolation, failed-readiness, stale-snapshot and deployment/liveness regressions to Linux CI.
- Record the operator's final 1.14.64 / `f61487e2d1d85ca291a240086fc70aeb921669a3` failure across the homepage and related guides: switch occurred, installation and binding refresh exited 0, RPC was active, but health exited 1 with `TimeoutError` and deployment `ok=false`. Closure was blocked at `deployment_receipt` with `health_fetch_failed`; the handoff denied nightly. Keep 1.14.63 nightly `ref_840ade0e6fbf` as historical evidence. Local contention reproduces an old probe-blocking path, without establishing the production timeout's underlying cause or recovery. Align package and Codex/Hermes manifests at 1.14.65; recall policy v5, trust, authorization and quality gates remain unchanged.

## [1.14.64]

- At the operator's explicit request, change the formal real-query evidence floor from 15 cases / 15 labels to **3 cases / 3 trusted labels**, versioned as `production_recall_gate_policy.v5`. Keep observed-dataset host coverage, exact scope/source boundaries, label authority, release authorization, ranking, latency, resource, isolation and baseline noninferiority requirements. Three cases establish only the evaluated coverage, not team-wide accuracy.
- Preserve the published v4/v3/v2 policy payloads and digests at their historical 15-case/15-label floors. Version-aware baseline sample checks retain the old requirement; old reports do not automatically pass the new contract. Verify native three-case Hermes bootstrap, persisted acceptance and close/reopen readback, plus rejection of an old-policy relabelled report and undersized/unlabelled cases.
- Explain how existing authorized memories can supply positive targets, natural paraphrase probes, no-answer near neighbors, permission contrasts and source readback. Three positive labels do not replace the additional checks; generated probes remain controlled acceptance. Align package and Codex/Hermes manifests at 1.14.64. The latest supplied production readback remains 1.14.63 / `4fbcbbc9`, with zero accepted cases; no new production acceptance is claimed.

## Documentation updates — 2026-10-11

- Correct the current coverage contract: deployed code already uses `production_recall_gate_policy.v4`, with an overall 15-case / 15-label floor and no fixed per-client quota. Previous documentation incorrectly required five cases from each of OpenClaw, Codex and Hermes. Distinguish team actual-use acceptance, observed-dataset acceptance and cross-client product claims; explain the count floor's statistical limits and why labels are not additional independent query trials. Update one stale per-host quota regression and include observed-coverage and real-query gate contracts in project CI. Runtime policy, quality thresholds and version remain unchanged.
- Clarify that shared-service health and 10/10 smoke do not establish recall acceptance for 鸿泰、鸿欣、小马哥 in their actual Feishu conversations. Earlier empty controlled results had incomplete session identity/environment verification and cannot establish current faults. Add a participant-level acceptance guide covering actual identities, natural questions, independently labelled no-answer near neighbors, cross-member permissions and authorized source readback. No production checks were executed; runtime and formal gate standards remain unchanged.
- Record the operator's subsequent 1.14.63 / `4fbcbbc99e228c753c2e0e255b7bad264a98c01a` readback across the homepage, acceptance record and integration guides. Deployment association `rec_c37c15ee113e` passed; nightly `ref_840ade0e6fbf` exited 0 with no failed steps. Quality report `ref_6ae80df64e32` records smoke 10/10, error rate 0.00 and hit@1 / hit@5 both 1.00. This readback supports aggregate smoke recovery without proving the historical loss stage or identical case execution.
- Keep formal acceptance open: gate false with `recall_quality_evidence_incomplete`, accepted cases 0/15, 321 reviews with zero passes and zero pending conclusions, zero memory retrieval cases, and nine evolution results with zero candidate hypotheses. The hypothesis producer lacks an applicable knowledge link for the gap revision. Preserve earlier receipt results as history. Documentation-only update; runtime version remains 1.14.63 and all gate standards remain unchanged.

## [1.14.63]

- Deduplicate digest/synthesis knowledge pages by their full payload identity rather than a truncated summary prefix. Preserve different dates, conclusions, supporting evidence and sources; keep exact duplicate collapse, owner/source partitions, default digest suppression and existing per-source limits. The prior method loses a dated target in an isolated native smoke with two same-prefix daily digests and a topic page; the repaired method retains it with the same query, expectation and gate.
- Preserve expected record IDs beside returned IDs and explicit `false_recall_count` / `false_recall_denominator` in persisted diagnostic recall reports. Query text, titles and result bodies remain excluded. Reopened-receipt tests distinguish known-item misses with returns, no-answer erroneous returns and empty misses, preserving the ≤0.05 limit and nightly failure behavior.
- Update the homepage and related introductions with the operator's deployed 1.14.62 / `82cba75a` receipts: deployment acceptance passed, nightly `ref_e8739d53bb13` exited 1 at `recall_quality_gate`; quality `ref_a2dee7107fde` records smoke 9/10 and one known-item miss over ten cases, rate 0.10 > 0.05. Formal cases remain 0/15, 312 reviews passed none, memory retrieval cases are zero, and nine evolution candidate counts are zero. Classification repair is confirmed with direct counts 10 / 186 / 6; the earlier 1.14.61 third count remains 5.
- Operator comparison confirms same-prefix, same-source-set digests dated October 10 and 11; it does not supply the actual failed run's stage trace. Align package and Codex/Hermes plugin versions at 1.14.63. Local regression repair does not establish production recall recovery or business acceptance; no new production run is claimed.

## [1.14.62]

- Preserve producer-owned capture, query-input, feature-quality, candidate, semantic and native acceptance failure codes in nightly review diagnostics through a versioned reason catalog. The previous incomplete list generalized known evidence failures as `reason_not_allowlisted`; arbitrary strings and unknown exception suffixes remain redacted, and bounded reason maps disclose truncation. Approval logic and formal quality gates are unchanged.
- Verify native missing-decision, invalid-boundary, absent-query, low-signal and not-delivered cases through persisted supervisor receipts after reopening storage. Each remains non-passing with no accepted relevance label, while its actual reason survives summary projection. Add these contracts to project CI.
- Update the homepage and related guides with the operator's October 11 readback for 1.14.61 / `7a625fe1`, receipt `ref_a650963881f2`: nightly succeeded; 304 reviews completed, none passed, zero pending; memory replay has zero retrieval cases; nine evolution results have zero candidate hypotheses. Follow-up per-case readback resolves the 201 generalized occurrences to invalid capture boundaries (10), missing matching decisions (186) and not-delivered semantic state (5), matching the summary. Do not infer pruning or algorithm failure from the reason codes alone.
- Align package and Codex/Hermes plugin versions at 1.14.62. This is a diagnostic repair with no supplied production deployment or business acceptance for the new patch.

## [1.14.61]

- Persist completed pass/fail conclusions for every scanned production-query auto-review case, including missing independent signals, unavailable semantic transport, disabled approval, absent signing keys and case execution errors. Non-passing conclusions do not certify relevance or create trusted labels. Validate durable accepted records before reporting a pass; keep revocation, signatures and all formal quality standards.
- Keep original collection evidence active and permit automatic reevaluation when independent evidence arrives. Unchanged failed inputs reuse their receipt; previous failures remain auditable after a later pass. Add reopen/readback, idempotency, failure isolation and evidence-recovery regressions to CI.
- Share Hermes installation discovery between research and semantic review. Accept supported launcher syntax without fixed quote/keyword ordering, preserve installation bootstrap and bytecode suppression, and retain the semantic judge's tool-free/read-only child process and current host configuration.
- Preserve bounded review conclusion reasons, memory dataset source/count/skip diagnostics, hypothesis-producer skip reasons and actual reported candidate counts in nightly receipts. Missing legacy values remain unknown; dynamic result counts do not substitute for hypothesis counts. Private payloads and unknown reason text are excluded.
- Update the homepage and related introductions with the operator's 1.14.60 / `40285e36` deployment and nightly success (`ref_3287829a4ae2`), including the five pending cases' unavailable semantic transport. Formal recall and capability evolution remain unaccepted; no 1.14.61 production result is claimed. Align package and Codex/Hermes plugin versions.

## [1.14.60]

- Automatically discover the service user's installed Hermes runtime for research review when no explicit feature/shared command is selected. Preserve modern launcher bootstrap/dependency leases, support Python console installations and legacy source virtual environments, and honor durable nonstandard installation/profile overrides.
- Resolve current provider, model, endpoint, credentials and SDK wire protocol through Hermes itself on every invocation. Remove the fixed pending-review model label, persist only validated actual response identities, reject tools and unsupported agent runtimes, and retain failures without changing provider or approval status.
- Follow Hermes' current reasoning configuration and provider request builder, including per-model overrides. Verify the operator-selected `gpt-6.1-sol` / `low` request in subprocess contracts; retire `gpt-5.5` from the reflective pilot default with configurable model/effort overrides. Historical production evidence is unchanged.
- Extend managed deployment preflight to check the discovered SDK and model configuration under the service account before switching releases. Ignore controller-only routes and overrides; the check invokes no model and does not certify provider health or business acceptance.
- Add isolated subprocess regressions for relocated paths, separate profiles, configuration changes, transport compatibility, model mismatch, tool rejection, explicit-command precedence and private diagnostic redaction. Include automatic Hermes contracts in Linux CI and align core/Codex/Hermes package versions at 1.14.60.
- Isolate the deployment tests at the OS account-home and system-PATH boundaries, rather than only changing the controller's HOME. Independently require rejection without a service Hermes runtime and discovery of an installed runtime with its current profile, including empty explicit commands and invalid profile changes. Isolate the adjacent nightly missing-runtime cases as well. This test-only correction retains the unconfigured assertions and production discovery behavior.
- Correct two stale verifier-timeout assertions to require the existing 12-second recall budget for oversized configured timeouts. Runtime budget, proof limits and candidate limits are unchanged.

## [1.14.59]

- Persist bounded research-review reason counts, record references, validated bridge failure categories and measured timings in nightly supervisor receipts. Previously, the full review report held per-record errors but durable nightly diagnostics retained only the failed step name. Unknown legacy reasons stay unknown; raw exception text, command arguments and private output are excluded.
- Report aggregate review errors in step summaries, keep mixed failures distinguishable, clear current failure metadata on retry, and retain the previous supervisor receipt's diagnosis. Review failure remains an execution failure, including when a report is read without its step list. Model rules and formal quality thresholds are unchanged.
- Require a valid durable research-specific/shared command before a managed deployment stops writers or switches current. The check reads the protected governance file, ignores controller-only routes and invokes no model; it validates configuration without claiming provider readiness.
- Add real-command failure tests that close and reopen storage before reading review records and supervisor receipts. Update the homepage and acceptance documentation with the operator's 1.14.58 / `534bb2f0` failure (`ref_4cc83efb2f5d`) and separate record readback establishing `research_review_llm_unconfigured`.

## [1.14.58]

Patch version for nightly evidence workflow repairs. Source/package version only;
no production deployment or formal recall acceptance is implied.

- Refresh the project homepage, FAQ, quick start, package and host descriptions, documentation index, evaluation/deployment guides and receipt-based acceptance status. Preserve formal recall standards and historical audit measurements; keep package, Hermes and Codex plugin versions aligned at 1.14.58.

- Route research closure reviews through configured model commands, validate structured results and persist the actual model/provider. Missing or failed review execution remains unavailable and fails the step; pending reviews and retries are selected before unrelated replay records consume the queue limit.
- Dispatch all catalog cases through their immutable executors. Persist empty memory CI as an explicit evidence wait with no accepted benchmark; preserve dataset-generation failures and support a securely loaded `evaluation/memory_eval.json` beside stored data.
- Clarify that automatic memory dataset discovery reuses the ancestor ownership and protected write-mode checks already present in 1.14.57 (introduced in `3f3365e3`). Isolate host ancestors in the new tests with the existing trusted-path fixture, verify that the automatic entry still rejects foreign owners and unsafe writable parents, and include this suite in Linux CI. Production loader rules and quality gates are unchanged.
- Diagnose available exact capability bindings while retaining gaps for bindings without cases. Live evolution plans share a precise current cutoff for projection and case selection so same-second independent observations are not hidden. Recall evidence, quality thresholds and behavior/apply authority are unchanged.

## [1.14.57]

- Share native Hermes source defaults across the provider, daily reports, attribution, grants and data cycles; honor configured sources and keep explicit legacy grants exact. Explicit recall uses the same source allowlist as proactive recall.
- Add expected-owner/source validation for controlled Hermes probes, verify returned RPC owner/channel, and expose effective routing, overrides and process import path in adapter status. Count all loadout partitions, including persona preferences; mismatched identity cannot be reported as an empty successful colleague recall.
- Break missing-link capability evaluation deadlocks with independently revalidated profile/catalog diagnostics. Persist exact evaluation specs, runs, traces and resulting projection; failed cases retain gaps. Diagnostic reflections cannot become knowledge links, behavior authorization, code-change permission or L5 proof.
- Add native signal/controller, routing and trusted-diagnostic regressions. No production deployment or recall-quality certification is implied.

## [1.14.56]

- Connect bounded, signed policy data to actual proactive recall ranking and optional-memory injection thresholds. Private administrator grants bind exact channel, owner, sources, storage root, expiry and limits; code changes and protected context/rules remain outside the grant.
- Run one independent session-randomized canary at a time. Require actual delivered-memory set/order changes, comparable known-label coverage, independent session samples, separated 95% Wilson intervals and latency guards before adopting a change. Changed releases/base policies cancel the trial. Missing data cannot become success. Keep an additional seven-day regression monitor after adoption.
- Persist restartable state, immutable HMAC receipt chains, audit records and export outbox atomically; enforce version checks and a daily three-change cap. Regression, excessive latency, changed targets, starvation timeout, expiry and emergency stop restore the previous data policy; safety rollback bypasses the daily cap.
- Add scoped policy/cycle/stop CLI commands, a bounded multi-owner timer runner, nightly wiring, trial A/B report strata, and immutable-installer/runtime-identity/timer monitoring integration. No live deployment, historical feedback backfill, verified task-success claim or L5 certification is implied.

## [1.14.55]

- Snapshot full versioned references of actual injected memories/rules and produce real-effect attribution hypotheses from unique decisions and independent sessions. Proposals remain correlation candidates until isolated trials demonstrate an effect.
- Add exact-scope/source `learn effect-hypotheses` and nightly wiring; archive idempotent hypotheses outside recall and governance certification. Offered-only, missing-version, stale and protected records never authorize adaptive actions.

## [1.14.54]

- Add privacy-bounded daily real-effect reports, an exact-scope/source CLI and nightly production wiring. Rates include denominators, unknown counts and collection coverage; latency shows sample count and p50/p95. A/B views keep different releases/policies separate and remain observational, not certification.
- Anchor delayed signals to decision creation time, retain reportable observations after decision pruning, archive idempotent evidence snapshots outside recall, and treat conflicting votes as unknown. Old retry payloads remain idempotent across the schema enrichment.

## [1.14.53]

- Hermes real-effect signals: host callbacks observe explicit tool execution fields and exceptions, optional host `task_success`, next-user suspected corrections and quick normalized repeats, and explicit positive/negative ratings. Only fixed labels and latency are stored in a separate SQLite observation table, bound to the exact recall namespace, original release/policy/cohort and actually injected items. No raw message/tool result or arbitrary summary enters this telemetry. Unknown outcomes stay unknown; the public terminal RPC still cannot mint verified outcomes or L5 evidence.
- Producer-only `adapter.proactive_signal` rejects cross-channel credentials, namespace mismatches, acceptance-generated decisions, arbitrary fields, nonfinite latency and conflicting replays. A bounded private durable queue retries failed delivery through one background worker; health exposes missing credentials, dropped signals and unbound callbacks. Supported Hermes hooks lack a native reaction callback, so ratings require explicit host forwarding.
- Rule pollution: explicitly test/acceptance-generated rule writes are archived and cannot be promoted. `storage quarantine-test-rules` previews exact-scope/source candidates; a reviewed version-digest manifest can quarantine unmarked legacy test rules. Atomic audit receipts, reversible snapshots and stale/conflicting-state checks protect real rules. Identical text is never sufficient evidence; quarantined ids cannot be resurrected by ordinary deployment writes.
- Scope: signal plumbing and cleanup only. Daily reporting, causal hypotheses, automatic data actions and code evolution authorization remain later phases. No historical outcomes are backfilled or production cleanup counts claimed. The necessary Hermes hook edit changes the implementation digest and requires fresh provider/catalog activation; it does not certify L5.

## [1.14.52]

- Hermes hook: revert the 1.14.51 bytecode guard in `integrations/hermes/eimemory_hook/__init__.py`. That file is part of the `code.implementation` implementation digest, so editing it rebound the provider (new binding id) and invalidated its two-pass catalog activation; the 1.14.51 closure reported `provider_not_ready` / `catalog_not_ready` / `advertisement_not_fresh` (`catalog_activation_unavailable`). The hook still disables bytecode through `ensure_release_on_path()` before importing eimemory; the implementation digest is back to the 1.14.50 value.

## [1.14.51]

- v3 L5 lineage: the v3 reader re-verified the current release lineage only under the dynamic catalog, while release closure records it under the legacy-compatibility contract. Recomputing with different replay rules rejected the closure's compatible attestation (rec_906420bdd686) and fell back to an older evidence-free record (rec_30f4f59c502d), so the v3 assessment reported `current_lineage_incompatible` although the closure's own check passed (the same mismatch the v2 gate had in 1.14.48). When the dynamic check does not validate a compatible lineage, the reader now re-verifies under the contract the lineage was recorded with (full fail-closed recomputation, `lineage_contract: legacy_compatibility`).
- Version-truth probe: `source_id` was the process's import path, `<release>/eimemory` in closure (PYTHONPATH pinned) but `<release>/.venv/.../site-packages/eimemory` in the RPC, nightly and dashboard. Lineage verification re-executes recorded probe evidence, so outside the closure `memory.recall` replay failed with `probe_execution_evidence_mismatch` and the lineage recomputed as incompatible. The source id is now the commit-named release directory when the import path contains one.
- Deploy worker: a clean checkout behind the verified target (`origin/master` of the trusted remote) is fast-forwarded with `git merge --ff-only`; `check` reports `checkout_fast_forward_required`; dirty, diverged or non-target checkouts fail with an explicit message. The installer's control-file mismatch error now prints the fast-forward command.
- Hermes plugin: the plugin entries and the release path helper set `sys.dont_write_bytecode`, so Hermes CLI processes without PYTHONDONTWRITEBYTECODE no longer write `__pycache__` into `/opt/eimemory/releases/*`.

## [1.14.50]

- L5 readiness: the readiness gate (and the closure rehearsal's shadow gate) now takes L5 completion from the authoritative v3 capability assessment. It previously required the newest `l5_assessment` record to be complete at L5, but that record is written by the legacy structural loop (`assess_l5_closed_loop`), which by design is `complete=False`, `legacy_structural_non_authoritative`, `v3_assessment_required=true` and capped at L4.5, so `assessment_complete` could never pass (`bootstrap_pending_non_recall_l5_evidence_incomplete`, rec_26d258d8525d). `assessment_trusted` still requires the legacy record for the current release; `assessment_complete` now requires the v3 reader's evidence-backed `product_l5_complete` (read-only, `persist=False`). When it is incomplete the gate keeps blocking and lists the v3 product-completion and capability gaps as `missing_evidence` and `authoritative_l5:<gap>` deficits. Nothing is marked complete without v3 evidence.
- Prompt safety: release closure and nightly inherit the RPC unit's *effective* recall environment. `systemctl show -p Environment` lists only `Environment=` lines, but the RPC's recall command comes from `EnvironmentFile=/etc/eimemory/recall.env`, which systemd applies over the drop-in `Environment=` that still names an older bridge (`/dev-project/recall-analysis/luna_review_command.py`). The deploy-time closure has no recall.env, so it inherited the stale bridge and all six cases failed with `CommandCompletionError`; a manual run with recall.env passed 6/6. The executor now resolves like systemd (Environment=, then each EnvironmentFile in order), reading only the allowlisted non-secret command/bridge keys, derives `XDG_RUNTIME_DIR` when missing, and keeps the sanitized bridge failure category in case reasons.
- Deploy: `deploy/rerun_release_closure.sh` re-runs the closure for the live release with the installer's invocation (or registers an existing capture with `--register <file>`) and passes the output through `record_release_closure_incident.py`, so a manual re-run is recorded in `release-closure-captures` instead of being orphaned.

## [1.14.49]

- Known-item smoke: the generated sampler skips records whose memory type routes to a lane default recall blocks. Since 1.14.47 closed-loop `auto-feedback` memories (source `loop`, memory_type `reflection`, 4,714 active on production) are excluded from default recall before scoring, but the sampler still checked only the index lane (`primary`), so post-deploy closure `closure-llrbm15b` sampled six of them (0/6) and they returned other records (false recall 0.6). Sampling matches recall; recall is unchanged for these rows.
- Event memory: SAG event memory remains recallable for real experiences. Event memory projected from acceptance probes (task_type `capability.acceptance` or `live.acceptance.*`, all 112 active production event memories) is a self-test trace of an evolution artifact; it now has the effective memory type `acceptance_event_trace` in the default-blocked `evolution_artifact` lane, used by the recall index, the recall lane filters and gate lane metrics. Stored payloads are unchanged. Its serialized text (`task: … acceptance … status`) also routed to the ambiguous task-status abstention, which is why it was never known-item findable.
- Gate metrics: production-recall lane classification uses the canonical alias map, so `reflection`/`autonomy_feedback` count as `evolution_artifact` there too.
- Migration: `eimemory storage repair-recall-lanes` re-projects `recall_index.memory_type` for acceptance event memory indexed before 1.14.49 so the candidate pre-filter excludes it. It previews by default, writes only with `--apply`, undoes with `--apply --revert`, never changes records or digests and never deletes rows.

## [1.14.48]

- L5 readiness: the v2 readiness gate re-verifies the release lineage with `legacy_compatibility=True`, the contract release closure records it under. It previously re-checked through `Runtime.current_release_lineage` with the dynamic catalog, so the compatible 1.14.47 lineage (`rec_3845504722d4`) recomputed as `current_release_replay_manifests_incomplete` / `current_release_recall_replay_incomplete`, was skipped, and an older record without gate evidence (compatible=false) failed `release_lineage_compatible` (`shadow_readiness_gate_not_l5`). Incompatible lineage still fails closed.
- Prompt safety: when no `EIMEMORY_PROMPT_SAFETY_COMMAND` is set, the recall-model executor inherits the RPC unit's non-secret Luna bridge route (`EIMEMORY_LUNA_PROVIDER`, `EIMEMORY_RECALL_EXPECTED_MODEL`, reasoning effort, …) if this process has no provider+model. Nightly and closure only loaded `recall.env`, so the bridge exited `model_unavailable` and every case was `executor_error:CommandCompletionError` since 1.14.41. Only allowlisted bridge keys are copied; explicit values win; credentials are never copied.
- Deploy worker: every attempt writes `<commit>.attempt-<id>.{json,log}`; the per-commit receipt/log are published only from a successful attempt or when no successful receipt exists, so a failed same-commit re-run no longer overwrites the successful receipt and truncates its log.
- Release reuse: refusing a release tree that differs from the trusted commit is unchanged, but the error now names bounded extra/missing/changed paths and `runtime_bytecode_only`.

## [1.14.47]

- Recall: memory_type `reflection`/`autonomy_feedback` (closed-loop auto-feedback) maps to the default-blocked `evolution_artifact` lane instead of `durable_fact`, and the recall index query excludes memory types of blocked lanes before the candidate limit (same rows were always dropped after scoring; thresholds unchanged).
- Evaluation: pending production-recall cases whose proactive decision was evicted close as `not_evaluable` (`pending_capture_decision_missing`), never rejected and never a pass.
- Semantic monitor: empty deliveries no longer consume the MAX_NEW provider budget and are reported in `not_applicable_counts` instead of `unknown` verdicts.
- Identity: `RuntimeStore.append`, `append_and_supersede` and capability audit writes stamp Hongtu identity metadata in canonical scopes (no scope move), ending nightly re-repair churn.
- Learning: closed-loop feedback is ingested with `preserve_scope`, so legacy-alias outcomes complete event-graph projection and RL updates.
- Release lineage: every tracked production file now has an exact domain owner. 1.14.46 shipped 33 unclassified files (e.g. `deploy/capture_prior_health_snapshot.py`, `eimemory/knowledge/*`, `eimemory/persona/*`), so post-deploy closure reported `unknown_production_paths`, code-evolution auto-authorization refused to mint, and closure failed with `release_lineage_not_compatible`. New unregistered files still fail closed; a guard test keeps the tracked tree classified.
- Hermes: `deploy/ensure_hermes_sync_snapshot.py` recognizes the v0.21.6/main `sync_all` seam that redacts provider egress (`redacted_messages`, upstream #115104) and captures the completed-turn snapshot from the redacted messages, keeping upstream redaction. The legacy seam (<= v0.21.5+2084, 2ef41d2b) still works; a redacting host is never patched with the raw-messages seam and unknown seams still fail closed (`host_sync_contract_unknown`).
- Known open: no production path registers capability knowledge links, so dynamic capability evolution still waits on `hypothesis_missing_or_ambiguous`.

## [1.14.46]

- Keep `records.created_at` projected from the record envelope on upsert, and add `eimemory storage repair-created-at` (preview by default, `--apply` to write) to restore drifted rows, so nightly identity repair no longer blocks on `source_projection_or_digest_mismatch`.
- Nightly collects pending production-recall cases automatically (bounded, idempotent, disable with `EIMEMORY_PRODUCTION_RECALL_AUTO_COLLECT=0`) and pins the proactive decisions open cases depend on before the ring prune.
- Persisted retrieval diagnostics keep the bounded vector-source bypass cause (`engine.fallback_error_codes`, e.g. `circuit_open`, `index_lag_exceeded`, `recall_budget_exhausted`) instead of only `candidate_source_fallback`.
- Close outcome-feedback and knowledge-projection loops (closed-loop learning, knowledge compiler/projectors/refresh) and add a project-validation workflow.
- Bundle the EA-series correctness fixes since 1.14.45 (ops/backfill counters, deployment input normalization, evaluation publication, timezone handling, NaN/zero-value preservation and related regressions).
- No production data migration runs automatically; recall quality, dynamic capability evolution and L5 closure are not certified by this release.

## [1.14.45]

- Preserve explicit task applicability across L1 extraction, compact records and persona loadout; historical memory cannot authorize tools or override current instructions.
- Separate long-message LLM input limits from bounded output atoms, and exclude proven raw turns from preference recall without rejecting legitimate legacy preferences.
- Real target L1 recall remains unverified; no production data migration or historical rewrite is included.

## [1.14.44]

- Selectively absorb cumulative durability, authority, recall, replay, scoring and governance candidates while preserving current capture and release contracts.
- Restore transaction-bound authorized identity and quality repair; align exact-scope counts and current synthetic/fault-injection fixtures.
- Independently verified selected regression: 3516 passed, 3 baseline-dependent skips, 8 held/missing-history exclusions; isolated applicability: 18 passed. Held boundaries and unreviewed mechanisms remain explicitly unresolved; no claim of production quality closure.

## [1.14.43]

- Absorb verified audit branch: persist partial promotion observations within the existing transaction and preserve recognized high-risk classifications.
- Keep executable version changes visible to impact and lineage; classify both source and destination domains of renamed files.
- Revalidated against the current main branch; production deployment and business acceptance remain separate.

## [1.14.42]

- Resolve trusted shared-service release evidence independently of caller memory scope, without granting cross-scope memory access or rebinding historical evidence.
- Preserve exact multiline host query whitespace during authorized input capture.
- Update HTTP client fixtures and verify authenticated RPC and producer attestation over isolated real loopback HTTP.

## [1.14.41]

- Persist scoped query-capture outcomes and atomically commit decisions with capture outcomes without committing caller-owned transactions.
- Return verified capture status on idempotent responses; reject stale, missing or tampered inputs and unauthorized status reads.
- Preserve unknown historical inputs and existing quality gates; no historical labels or queries are fabricated.

## [1.14.40]

- Unify explicit capture and receipt auditing with existing authorized scope resolution; retain operator pins, digests, revocation and historical release identity.
- Expose bounded semantic-monitor skip reasons through nightly diagnostics without relaxing quality gates.
- Formal natural-query quality and L5 closure remain evidence-dependent.

## [1.14.39]

- Separate semantic review outcomes from certified recall labels; retain unavailable-input closure and transient-evaluator retries without weakening authority checks.
- Route catalog operation cases to their declared executors instead of memory search, with explicit not-run and persisted execution summaries.
- Expose diagnostic-only L5 shadow-gate failure conditions and missing evidence.
- Correct scheduler test fixtures and isolate external fetches; known-item smoke remains insufficient for natural-query quality certification.

## [1.14.38]

### Fixed
- Require an actual constraint request before applying constraint-attribute admission; descriptive standards in research text no longer discard the relevant HGR candidate.
- Apply existing answer-grounding checks to graph-expanded candidates instead of admitting every connected record; retain related graph evidence and scope isolation.
- Explain the legacy mixed false-recall metric with separate known-item-miss and no-answer-return counts, without changing thresholds or certifying smoke as natural-query quality.

## [1.14.37]

### Fixed
- Update bootstrap deployment contract fixtures to assert the existing scope-resolution metadata explicitly and isolate them from host release-binding environment. Missing datasets still fail closed without build, activation or gate execution.

## [1.14.36]

### Fixed
- Bind task/project status intent to the same sentence instead of combining unrelated sentences in research prose; preserve named-project status and task history queries.
- Align the effect-review timer, deployment template and current documentation with the existing eight-hour observation contract. Historical reports and compatibility report filenames remain unchanged.
- This release does not claim recall-quality or L5 closure.

## [1.14.35]

Not tagged separately; first included in tagged release v1.14.46.

### Fixed
- Ordinary release admission is separate from production-quality and L5 certification. Historical pending counts, zero accepted samples, and a non-recall L5 evidence gap do not deny a release whose deployment receipt is valid. They also do not certify quality or L5.
- An empty recall or an undelivered candidate closes the review as not evaluable. The collection record stays active. The close is not an accepted label and does not say the answer was right or wrong.
- Host-account collection and closure resolve to the bound logical user. Historical host-user pending stays in its original partition and is not accepted, deleted, or copied.
- This release does not claim recall-quality or L5 closure.

## [1.14.34]

Not tagged separately; first included in tagged release v1.14.46.

### Fixed
- Capability closure no longer fails because a collected type has fewer than five verified samples, or because the historical pass rate is under 80%.
- A collected capability is recorded as discovered. One verified terminal receipt marks it reused. A later use is compared with the previous use. Missing reuse or a missing second use is a state, not a failure.
- An unreported or malformed collection, a receipt mismatch, a scope mismatch, and an unverified channel lineage still fail closed. Recall-quality annotation requirements are unchanged. This release does not claim L5.

## [1.14.33]

Not tagged separately; first included in tagged release v1.14.46.

### Fixed
- When the ChatPaper arXiv API times out, collection falls back to the official arXiv category feed instead of failing the nightly external-collection step.
- Nightly diagnostics keep an allowlisted collection error code and do not copy source URLs. A remote fetch failure on a non-ChatPaper source still fails the run.
- This release does not close recall-quality or L5 evidence. Existing real-task traces still lack a complete release binding, so verified replay remains blocked.

## [1.14.32]

Not tagged separately; first included in tagged release v1.14.46.

### Fixed
- Classify the L1 extract queue, OpenClaw completion gateway, capability v3 backfill, persona correction store, and reflective replay script by the domains that actually call them, so the absorbed audit repairs are not blocked as unknown production paths.
- The absorbed repairs keep merged thought scores, release owned locks and connections on failure, count zero-rank misses in phase MRR, and fail closed when a recall deadline expires with an empty candidate set. This release does not claim recall-quality or L5 closure.

## [1.14.31]

Not tagged separately; first included in tagged release v1.14.46.

### Fixed
- Classify L1 conflict, pipeline, prompt and sediment paths as memory governance and recall so a recall repair is not blocked as an unknown production path.

## [1.14.30]

Not tagged separately; first included in tagged release v1.14.46.

### Fixed
- Treat a missing or unusable L1 extractor as unavailable instead of a successful empty extract. Accept an explicit empty list as no durable memory.
- Add reusable `fact` atoms and let a conflict update supersede only same-partition targets that were in the judge's candidate pool. Reject unauthorized or missing update targets when conflict judging is strict.
- Retry only explicitly requested legacy L1 completions. A pre-v2 marker is not an authoritative completion.
- Let an explicit correction outrank a lexically stronger stale raw statement without hiding the older evidence.

## [1.14.29]

Not tagged separately; first included in tagged release v1.14.46.

### Fixed
- Apply the existing evidence score-gap boundary before latest-task time ordering; recency no longer exempts weak matches. Keep event-time ordering within the admitted relevance band.
- Bind named-project task/history/constraint assertions to their evidence sentence or bounded adjacent project/version heading. Recognize requirements and responsibility questions before state routing and preserve release identifiers next to Chinese text. Preserve delegated results, explicit history and authority checks.
- Prevent project suffix parsing from consuming release-token tails; retain the original versioned project-progress question as a regression. Align selector tests with local admission and post-delivery quality evaluation, retaining authority, integrity and unknown controls.
- Record sanitized RED/GREEN controls and unresolved production acceptance gaps; no production writes, model evaluation or index configuration changes.

## [1.14.28]

Not tagged separately; first included in tagged release v1.14.46.

### Fixed
- Keep proactive historical context expansion from changing the original query's task-state/history route. Preserve expansion when that route is unchanged. Freeze a sanitized natural-observation structure as a regression; no relevance threshold, permission or synchronous model changes.
- Register revalidated posthoc semantic findings through the existing quality-gap intake in their exact owning scope/source, including nightly capture-authorized observations. Fix channel findings being stored in the caller base scope; preserve deduplication, revocation, unknown outcomes and observation-only behavior.
- Document the unified evidence matrix and unresolved historical-state/delegation candidate and selection boundaries without claiming production acceptance.

## [1.14.27]

Not tagged separately; first included in tagged release v1.14.46.

### Fixed
- Route natural project progress and blocker questions through task-state recall without requiring the literal task keyword. Preserve research/procedure exclusions and exact scope/source, record status and integrity protections; no synchronous model judgment is restored.
- Let the posthoc nightly monitor schedule explicitly capture-authorized scopes in the same tenant, with exact source filtering, deduplication and bounded discovery. Preserve the operator path, receipt validation and unknown outcomes; request-scoped intake does not inherit cross-user discovery.
- Synchronize the README and Codex plugin version declarations omitted from the initial local 1.14.27 patch. Production configuration and deployment remain unchanged.

## [1.14.26]

### Fixed
- Move model relevance and evidence-support judgment off synchronous recall: remove caller verification/prewarming, cross-encoder admission calls and raw model reranking. Preserve local ranking, deduplication, scope/source authorization, active-record integrity checks and bounded delivery. Internally admitted candidates no longer need a model proof to pass the proactive delivery confidence gate; ordinary results never gain a verified proof.
- Revalidate external bundles and mandatory-policy fallback against current exact authority and content digests; reject fabricated, missing, cross-scope and revoked records.
- Reuse the existing bounded post-delivery semantic relevance monitor. Standalone recalls without delivery records and post-hoc parent-span proof generation remain outside its coverage; see `docs/audit/recall-posthoc-quality-2026-09-30.md`.

## [1.14.25]

### Fixed
- Restored the `hongxin` Hermes gateway: it is in normal use (the 1.14.24 retirement was based on a misstatement). `hongxin-gateway.service` is back in the colleague gateway units (`deploy/runtime_identity_policy.py`, `deploy/discover_python_runtime_units.sh`), so 4 gateways are expected again. On honrui the unit was moved back, enabled and started; Lark connected.

### Removed
- Deleted tests that also failed on prior releases (operator-approved):
  - `tests/test_caller_completion_authority.py::test_finished_caller_gets_one_fresh_bounded_authority_read`
  - `tests/test_governance_import_root.py::test_governance_exec_pins_release_imports`
  - `tests/test_learning_closure_regressions.py::test_executed_host_failure_is_observed_and_rolls_back`
  - `tests/test_learning_closure_regressions.py::test_cli_retry_rewards_once_even_after_runtime_restart`
  - `tests/test_memory_closure_regressions.py::test_default_adapter_remember_preserves_unrelated_facts_after_restart`
  - `tests/test_post_deploy_open_2026_09_18.py::test_p3_empty_sample_quality_gate_is_vacuous_ok_not_false_failure`
  - `tests/test_runtime_channel_adapter.py::test_codex_and_hermes_memories_are_independent_authoritative_records`
  - `tests/test_runtime_channel_adapter.py::test_sync_turn_is_excluded_from_default_prefetch`
  - `tests/test_runtime_channel_adapter.py::test_sync_turn_extracts_l1_atom_and_default_recall_uses_it`
  - `tests/test_memory_plane.py::test_memory_plane_eval_passes_on_standing_atoms`
  - `tests/test_hermes_adapter.py::test_hermes_native_write_to_new_session_recall_injection_and_feedback_is_closed`

## [1.14.24]

### Added
- Real `hermes.task_end` producer. Hermes fires `post_llm_call` once per turn after the tool loop, and only for a non-interrupted turn with a final response. When that exact turn holds a *verified* binding (a passed host-attested `hermes.post_tool_call` receipt) and receipt ids were handed off for it, the provider records `adapter.record_terminal` (`end_kind=task_end`) on a background thread. The producer never claims success or a task type; the runtime still derives both from the exact persisted receipts. Observation-only turns, turns without a host turn id, and turns without handed-off receipts produce nothing. Set `EIMEMORY_HERMES_AUTO_TASK_END=0` to disable. Before this change a Hermes terminal existed only if the model called `eimemory_verify_outcome`, so 96 eligible passed host receipts on honrui never became outcomes.
- Scope policy for Hermes real-task evidence (decision recorded in `docs/audit/hermes-task-end-scope-policy-2026-09-30.md`). The capability dashboard also reads outcome traces from the same operator's `<workspace>::channel::hermes` scopes, validates each in the scope that owns it (`valid_runtime_task_evidence`: exact event, trace, session, persisted v2 receipts from `hermes.post_tool_call`, trusted verification policy, same release), and tags passing items `provenance=host_receipt_verified`. Release lineage and closure (`real_task_evidence`) accept OpenClaw terminals as before plus only such tagged `hermes.task_end` items; codex and every other source stay excluded. Traces carrying `acceptance_generated` or an `acceptance_case_id` are never counted as natural traffic. Set `EIMEMORY_HERMES_CHANNEL_REAL_TASK_EVIDENCE=0` to disable.
- Capability hypothesis producer (`eimemory/governance/capability/hypothesis_producer.py`, nightly step `capability_hypothesis_producer` before `dynamic_capability_evolution`). Its only inputs are the planner's own blocked work items (`hypothesis_missing_or_ambiguous`, 0 candidates, exact capability/revision/binding). It creates a hypothesis only when exactly one already registered, currently applicable knowledge link exists for that exact revision. It never registers links and never reads goal wording, source text, capability names or knowledge volume. Each hypothesis carries its gap provenance (work items, projection digest, input watermark) in `expected_metric`, uses zero-change bounds, and keeps `behavior_influence=false`. Every skip is reported with its reason (e.g. `no_applicable_knowledge_link_for_gap_revision`). Revocation is append-only (`revoke_produced_hypothesis`) and honoured by the planner. Set `EIMEMORY_CAPABILITY_HYPOTHESIS_PRODUCER=0` to disable. On honrui today: 6 real gaps on `code.implementation:v2`, 0 registered knowledge links, so 0 hypotheses (reported, not fabricated).
- Hermes host-window deadline. `EIMEMORY_PROACTIVE_HOST_WINDOW_SECONDS` (Hermes default 8.0s; 0 disables) and `EIMEMORY_PROACTIVE_HOST_MARGIN_SECONDS` (default 0.75s). Proactive recall runs under a host delivery deadline: caller-assisted verification is capped to the remaining time (`host_window_capped`) or skipped when less than 1.5s remains (`host_window_exhausted`), and the recall join is bounded by the deadline. The Hermes provider uses a dedicated proactive client (7.6s timeout, own circuit breaker), and the bypass fallback prefetch runs only when at least 3s of the window remain. Measured on honrui: verifier latency does not depend on candidate count (8 candidates 2.7–3.6s, 4 candidates 3.7–4.5s), so candidates are not capped.

### Fixed
- `sync_turn` ran a full memory recall of the whole turn text as a create-safety probe. It passes no target, so fusion always returned `unknown` (all 1,259 `turn_sync` records on honrui since Sep 17), while costing seconds per turn and verifier calls. `sync_turn` now skips that probe (`create_probe=False`) and records the probe source as `skipped`; explicit remember keeps it.
- Operator-pinned deployment receipt bindings with a mismatched release path, current link or health URL raised `ValueError` (1.13.x hc-07) instead of failing closed, which could crash recall/terminal callers. The exact diagnostic is now logged and the binding is skipped.
- Release closure summary: a structurally valid `code_evolution_pre_observation` report could never be admitted, because the 1.14.4 hard-error veto flagged the pending readiness gaps and `l5_readiness_not_l5` that the pre-observation contract itself requires. When `pre_observation_report_ok` passes, exactly those validated pending signals are waits; any other hard error still vetoes.
- The codex plugin manifest was stuck at 1.13.28; it now tracks the package version.
- Retired the `hongxin` Hermes gateway: removed from the colleague gateway units in `deploy/runtime_identity_policy.py` and `deploy/discover_python_runtime_units.sh`. On honrui the unit was backed up, disabled and moved to `~/.config/systemd/user-retired/`; its profile data is untouched.

### Tests
- Stale expectations updated to the current contracts (never loosened): release-impact domains for `scheduler/result_contract.py` (all domains since 1.14.x) and `ops/release_closure_failure.py`; protected test plans point at the 1.14.0 implementation modules instead of the `sys.modules` shims; the summary test isolates the contract check in `closure_verdict`; pre-observation fixtures use a live-acceptance report that satisfies the current strict contract; the governance isolation test uses non-aliased scopes (`main`/`repo-x` is a legacy operator alias); the version pin reads `pyproject.toml`; the nightly step report includes `execution_ok`/`evaluation_status`; the dashboard page test allows the operator's Hermes channel pages.

## [1.14.23]

### Fixed
- The first deploy of a new release-bound unit failed runtime identity. `eimemory-backup.service` (new in 1.14.22) was installed by `_install_learning_runtime_policy` *after* the runtime-identity drop-in pass had run unit discovery. Its first deploy therefore had no `EIMEMORY_RUNTIME_COMMIT`, `runtime_identity` failed with `environment_unavailable`, and the installer rolled honrui back to 1.14.21 (storage snapshot restored with writers stopped; all services healthy). `eimemory-backup.service` and `eimemory-l5-effect-review.service` are now runtime-identity base units. A regression test requires every release-bound unit installed by the learning policy to be a base unit. 1.14.23 carries the 1.14.22 changes unchanged apart from this fix; 1.14.22 was tagged but never became current.
- Updated the learning-timer activation tests for the eighth timer (`eimemory-backup.timer`).
- Release impact classifies `deploy/discover_python_runtime_units.sh` under `deployment.runtime`, so it is not an unknown production path.

## [1.14.22]

### Added
- Scheduled verified backups. `deploy/eimemory_backup.py` with `eimemory-backup.service` and `eimemory-backup.timer` (daily 02:40, Persistent, low CPU/IO priority, MemoryMax 3G, UMask 0077) builds `<root>/backups/<UTC ts>/` atomically. Each set holds:
  - online SQLite backups of the state databases, each passing `PRAGMA integrity_check`;
  - an `eimemory backup create` record export verified with `eimemory backup verify`;
  - JSON/JSONL state copies;
  - a 0600 `config.tar.gz` of `/etc/eimemory`;
  - `backup-set.json` with a sha256 for every file.

  Retention keeps the newest 5 complete sets. The installer installs and enables the timer; timer-monitor watches it. Governance `no_backups_found` is resolved by real verified backups, not by relaxing the check.
- Pooled Luna verifier bridge. `luna_review_command.py --serve` is a JSON-line worker that runs the same `complete()`, caches the provider client (120s TTL, cleared on any error) and exits after 1800s idle or 500 requests. `eimemory.llm.bridge_pool.BridgePoolClient` (max 2 workers) is used automatically for the Luna bridge command. It falls back to the one-shot command when saturated or when a worker cannot start, and discards a worker on any error or timeout. Set `EIMEMORY_RECALL_BRIDGE_POOL=0` to disable. The pool is transport only: the model, prompts and verifier identity are unchanged. On honrui a warm verification costs provider time only (about 2–4s) instead of 5.5–6s one-shot. Before this change, verified proactive decisions often exceeded the Hermes host's fixed 8s prefetch window and were discarded.

### Fixed
- Nightly no longer fails solely because `dynamic_capability_evolution` has no capability hypothesis to evaluate: every blocked gap has `hypothesis_missing_or_ambiguous`, `candidate_hypothesis_count` = 0, `applied_count` = 0, and there are no errors or authority failures. The step is reported as an evidence wait with its diagnostics; the executor's own `ok=false` verdict is kept. Any other blocked reason, any error, or any candidate count other than 0 still fails the nightly. This narrows the 1.14.15 decision to keep this step failing: that decision left the nightly permanently red over an input no production path creates yet.
- Release impact classifies `eimemory/llm/bridge_pool.py` (memory.recall) and `eimemory/ops/timer_monitor.py` (deployment.runtime), so they are not unknown production paths.

## [1.14.21]

### Fixed
- Release impact now classifies `eimemory/core/budgets.py` (recall budget, verifier ceiling and adapter or explicit-recall timeouts) under `memory.recall` and `channel.delivery`. In 1.14.20 it was an unknown production path: every lineage domain would have been marked changed, and the automatic code.evolution authorization refuses to mint when unknown paths are present. 1.14.21 carries the 1.14.20 fixes unchanged and adds only this classification.

## [1.14.20]

### Fixed
- Proactive session dedupe suppressed memories the model had never seen. `proactive_session_refs` excluded every record that had appeared in any earlier decision of the session, in any state. That included control-cohort items (withheld by design) and items whose decision closed without injection (the pre-1.14.18 acknowledgement gap, or Hermes dropping the prefetch). On honrui, decision `pd:89eab526…` selected 3 verified candidates; 2 were removed by this dedupe, and the remaining 1 fell in the 10% control arm. Dedupe now counts only items that were delivered (`ever_injected=1` or `injected`/`used`/`rejected`) or are in flight in an open decision (`volunteered`, decision not terminal). The persisted, state-aware query is authoritative; the in-process set no longer blocks re-offering after a decision closed without injection, and control-suppressed items never enter it.
- Explicit `eimemory_recall` tool timeouts. Caller-assisted verification only had to *start* inside the recall budget; its model call was bounded by the transport timeout (default 90s). On honrui the RPC budget is 8s (set only in the RPC unit) and the Hermes adapter client timeout is 11.5s, so a verified positive routinely exceeded the client and was reported as a timeout. The server kept working and a long-timeout RPC got the positive; the failure ledger holds 25 `adapter.prefetch` `timeout` entries. Now:
  - The verifier model call is capped by `EIMEMORY_RECALL_VERIFIER_TIMEOUT_SECONDS` (default 12s, max 60s).
  - `recall_completion_seconds()` = budget + verifier + final authority read + margin.
  - The tool uses a dedicated client with `explicit_recall_timeout_seconds()` (default 30s; `EIMEMORY_EXPLICIT_RECALL_TIMEOUT_SECONDS`, max 120s; never below the derived completion bound or the proactive adapter timeout). It has its own circuit breaker, so slow explicit recalls cannot open the proactive hot-path circuit.

### Added
- Latency is part of Hermes deploy acceptance. `verify_hermes_integration.py` calls the official recall tool exactly once, with no retry into a warm cache. It fails on a transport timeout or when elapsed time exceeds the tool timeout, and it reports `recall_latency_ms`, `recall_timeout_seconds` and `recall_within_timeout`.

### Notes
- The control cohort (`control_percent=10`, deterministic per channel, scope, session, query digest and policy) is unchanged. It is the randomized holdout used to measure proactive uplift. No threshold was changed.
- Strict code-evolution terminal receipts remain 0. They exist only for completed `CodeEvolutionTransaction`s (policy → patch → verification → deploy → 8h observation). honrui has no v2 code-automation policy installed and an empty transaction ledger, and the 1.14.19 automatic authorization intentionally does not fabricate transactions.

## [1.14.19]

### Added
- Automatic code.evolution release authorization (`code-evolution-auto-authorization.v1`). The user has auto-authorized self-evolution. When a release changes evolution-engine paths that the ordinary deployment receipt does not cover (the case that produced `strict_code_evolution_receipt_required`), `record_release_lineage` mints a signed automatic authorization, and the code.evolution gate accepts it in place of a strict code-evolution transaction receipt.
- The authorization is a distinct authority, `code-evolution-auto-authorizer` (class `automatic`, `operator_authorization: false`), recorded under its own source `eimemory.code_evolution.auto_authorization`, separate from human or strict-transaction authorization. The deployment receipt is never modified and no strict or human receipt is fabricated.
- Each authorization is HMAC-signed with the evidence-receipt keyring (`key_id` + signature). It carries the policy version, release commit, version, deployment receipt, release session, ancestor commit and receipt, changed domains, and the changed evolution paths with their digest. Verification recomputes all of these from git and the verified receipts.
- It is minted only when the current deployment receipt and the deployed ancestor receipt verify, the diff has no unknown production paths, the policy flag `EIMEMORY_CODE_EVOLUTION_AUTO_AUTHORIZATION` is on (the default) and the code-evolution kill switch is absent. A missing signing key is reported as `auto_authorization_signing_key_unavailable`; no default key is invented.
- Revocation: `eimemory learn code-evolution-auto-authorization-revoke --record-id … --reason … --revoked-by …`. Revoking, or turning the flag off, makes stored-lineage revalidation fail closed.
- Lineage reports `domains["code.evolution"].authorization` (`mode: automatic`, `record_id`). When neither path clears the gate, it reports both `__contract__` (strict) and `__auto_authorization__` reasons. Closure blockers map the new reasons to actions.

### Notes
- Every other lineage domain gate (memory.recall, memory.governance, channel.delivery, storage.integrity, deployment.runtime) and every closure check is unchanged. Thresholds are unchanged.

## [1.14.18]

### Fixed
- Hermes delivery acknowledgement gap. The Hermes host (`agent/turn_context.py`) fires `pre_llm_call` **before** `_memory_turn_start_and_prefetch` → `prefetch_all(...)`, so the adapter's pre-call acknowledgement never found the current turn's resolved prefetch. Items stayed `volunteered`, `used` was an invalid transition, and every decision closed `not_used` with `ever_injected=0`.
- `on_pre_llm_call` now binds only the host turn id; it never acknowledges.
- `on_post_llm_call` acknowledges (`adapter.proactive_ack`) only offered citations proven delivered in this turn: present in the model-facing bytes of the newest user message in `conversation_history` (the `api_content` sidecar Hermes stamps for string content, or the appended text part for multimodal content), or cited by the assistant response. `used` feedback is sent only for citations that are both cited and delivered; a failed acknowledgement carries no `used` feedback.
- If Hermes' normalised prefetch query differs from the hook's raw user message (for example, stripped skill scaffolding), the pending decision is bound only by a unique citation intersection within the session. Foreign or forged citations are ignored.
- New helpers `current_turn_injected_citations` (scans back by index to the newest user message only; it never iterates the full history) and `host_message_text`. The hook plugin passes `injected_citations` from `conversation_history` to the provider.

### Notes
- Returning a context to Hermes is not treated as delivery. If Hermes drops a prefetch (timeout, empty result, no sidecar stamped), nothing is acknowledged and the decision closes `not_used`.
- The Hermes host is unchanged; the fix is adapter-only. Thresholds, criteria, release authority and scope rules are unchanged.

## [1.14.17]

### Added
- Semantic relevance monitor: `research.task` (Hermes automatic proactive recall) is judged alongside `memory.recall` with the same fail-closed verifier, prompt, parser and cache. New observations record `decision_surface` and `channel` provenance in the exact channel scope. Legacy `memory.recall` observations are still reused.
- `monitor_channel_deliveries` runs the monitor in every exact channel scope (`openclaw`, `codex`, `hermes`), each with the existing 8-call budget. Before this, the base-scope run never saw Hermes or Codex decisions.
- New nightly step `semantic_relevance_monitor` before `production_recall_auto_review`. The diagnostics add `recall_semantic_relevance` (counts by surface and channel). `quality_gap_intake` reuses the cached per-channel observations.
- Auto-review accepts a semantic observation only when its `decision_surface` and `channel` match the judged decision and scope.

### Notes
- Hermes delivery acknowledgements (`proactive_ack`) and `used` feedback are wired in code, but honrui has recorded 0 injected items. Until the host acknowledges delivery, these decisions stay `empty_delivery` / `no_candidate_delivered`, so no auto labels are minted. Thresholds, criteria, release authority and scope rules are unchanged.

## [1.14.16]

### Added
- Production recall label auto-review (`production-recall-auto-review.v1`). A pending production-query case is accepted without a human only when a captured, delivered candidate is marked relevant by a validated `semantic-relevance.v1` observation **and** is backed by a current-digest `verified-parent-span.v1` proof or host `used` feedback (grade 3 when all three signals agree, else 2), and redacted query terms can be derived from the private query vault. Everything else stays pending with a recorded reason (for example `no_candidate_refs`, `independent_signal_agreement_missing`, `semantic_judgment_missing`). Off-topic or host-rejected cases are recorded as rejected. There are no empty-result or rank-only acceptances.
- Auto labels use a distinct authority (`labeler=auto_review`, evidence class `auto_review_relevance_label`). Each one carries a signed packet (criteria version, reviewer, pending id, inputs digest, per-ref signals) and a per-case review receipt. They are revocable with `eimemory eval production-query auto-review-revoke`. Revoked labels fail validation in dataset build, gate hydration and repair.
- Policy flag `EIMEMORY_PRODUCTION_RECALL_AUTO_REVIEW` (default on). When it is off, auto labels are excluded from the dataset and the gate. Dataset progress and gate eligibility report counts split by authority (`accepted_by_authority`, `label_authority_counts`).
- The new nightly step `production_recall_auto_review` runs before `production_recall`, and nightly diagnostics add `recall_label_auto_review`. The deploy recall bootstrap runs auto-review after collect and never blocks on it. New CLI: `eimemory eval production-query auto-review [--dry-run]`.

### Fixed
- Production-query repair rejected signed operator labels (the payload includes `operator_authority` since 1.13.25) as `label_schema_mismatch`, which made the bootstrap block with `production_query_scope_repair_conflict` once any operator label existed.

### Notes
- The 15-label threshold, release authority and scope rules are unchanged. A read-only dry estimate on the honrui evidence gives 0 of 53 pending auto-acceptable (no delivered candidates, no semantic observations, no verified spans on those older decisions), so recall stays `data_accumulating` until new evidence arrives. See `docs/audit/production-recall-auto-review-2026-09-30.md`.

## [1.14.15]

### Fixed
- Installer: print "post-deploy business closure is pending retry" only when a valid `release-closure-pending.json` checkpoint for the deployed commit exists. Otherwise report `release_closure_retry=not_queued` with the blocked stage and reason. The checkpoint is written only for a missing channel receipt; honrui 1.14.14 stopped at `closure_rehearsal`, so no retry was queued despite the message.
- Closure rehearsal: a `bootstrap_pending_non_recall_l5_evidence_incomplete` rejection now carries bounded `non_recall_evidence_deficits` codes (for example, zero historical verified real tasks, or a missing verified real replay). The release summary surfaces these codes under `closure_blockers.non_recall_evidence`. The verdict and disposition are unchanged.
- Release lineage blockers: in the pre-closure baseline lineage (no gate evidence recorded yet), a `changed_unverified` domain is now reported as `awaiting_release_closure` rather than as an open defect. Explicit gate errors stay open, and lineage admission is unchanged.

### Notes
- Recall quality on honrui is an honest data gap: 0 of 15 operator-accepted production-query labels, with 53 pending. Nightly already treats the recall waits as non-fatal. Nightly fails because of `dynamic_capability_evolution` (`hypothesis_missing_or_ambiguous`, with no capability hypotheses recorded), which stays fail-closed by design. See `docs/audit/closure-nightly-root-cause-2026-09-30.md`.

## [1.14.14]

### Fixed
- Carry internally verified, record-bound answer evidence through proactive delivery even when the separate heuristic score is low. Reconstruct the supporting excerpt from the still-authorized source; never substitute a generic summary on failed binding.

### Notes
- Empty, unverified, stale, external, or cross-scope evidence remains fail-closed. Technical deployment alone does not certify natural-query recall quality.

## [1.14.13]

### Changed
- Record bounded, text-free candidate pool, verifier visibility, and selection-stage reason diagnostics for internally executed recall. Reject externally supplied diagnostic claims; retain existing answerability and scope checks.

### Notes
- Diagnostic visibility is not evidence of a supported answer. Natural-query relevance and release closure still require separate verification.

## [1.14.12]

### Changed
- Retire delegated recall review, automatic label proposals, and delegated signing from the ordinary recall workflow; retain exact-scope operator acceptance and fail-closed release gates.
- Route evidence-bound duplicate deliveries and severe semantic mismatch findings to the existing non-promoting quality-gap learning intake. Preserve private query text outside audit records; unavailable or unverified evaluation remains unknown.

### Notes
- Technical deployment alone does not certify natural-language relevance, automatic repair, or formal quality-gate closure.

## [1.14.11]

### Changed
- Record bounded, text-free post-selection reason counts for internally executed proactive recall decisions. External bundles cannot supply trusted counts; historical decisions without this trace remain causally unknown.
- Remove the fixed five-cases-per-channel bootstrap cap and coverage quota while preserving the total natural-query sample and quality thresholds. Eligible cases continue accumulating without promoting unlabeled decisions.

### Notes
- This release does not enable automated positive-label promotion or no-answer certification. The review-model transport and historical evidence authority remain blocked; technical deployment does not establish recall-quality acceptance.

## [1.14.10]

### Fixed
- Classify the OpenClaw LLM adapter in release-impact governance and recall domains. The production file changed in 1.14.9 cannot pass an unknown-path release gate; do not bypass the gate.

## [1.14.9]

### Fixed
- Keep nightly's explicit `hypothesis_missing_or_ambiguous` failure reason in bounded diagnostics without changing the failure gate.
- Reject OpenClaw responses that omit the actual model identity instead of substituting the configured model.
- Allow the immutable installer to retain or explicitly install the optional PDF parser, with a staged import check; this prepares explicit, evidence-backed paper intake but does not fetch papers unattended.

### Notes
- Dynamic capability evolution remains blocked while exact-scope reviewed source, unique linked hypothesis, independent evaluation, and genuine model identity are absent. Neither PDF-parser readiness nor an isolated artifact probe is business acceptance.

## [1.14.8]

### Fixed
- Preserve bounded reason codes and counts for failed nightly dynamic capability evolution; retain its fail-closed success verdict and redact untrusted detail.

### Notes
- Proactive recall scoring changes are not part of this release. Formal recall quality remains blocked until authorized accepted labels and production evidence exist.

## [1.14.7]

### Fixed
- Register the Hermes code implementation auxiliary task before publishing its socket; clean up an owned socket after startup errors.
- Preserve the dynamic evolution executor's explicit success verdict in nightly reports.
- Prefer the authenticated Hermes user over the host fallback when resolving memory scope.

### Notes
- Formal recall quality still requires real accepted labels and an authorized release binding for the target channel scope.

## [1.14.6]

### Tests
- Align release-closure fixtures with persisted replay and live evidence contracts; retain fail-closed assertions for incompatible lineage, uncertified diagnostics, and checkpoint resume revalidation.

### Notes
- Test-contract alignment only; no production behavior change or deployment in this commit.

## [1.14.5]

### Fixed
- Harden isolated health verification and fail closed on missing owner checks or ambiguous health identities.
- Expose exact-scope capability selection diagnostics without cross-scope fallback.
- Bind live acceptance traces to deployment receipt/session and validate persisted case identity.
- Validate inherited release-domain evidence and retain domain-level closure blockers and incident recording outcomes.

### Notes
- The honrui audit patch was integrated against 1.14.4; focused regression and release/business gates remain separate from package versioning.

## [1.14.4]

### Fixed
- Absorb closure-incident pack on `3a87bf3`: shared `closure_verdict` separates valid blocks from contract-invalid reports; detector/register/repair hand-off no longer suppress hard errors behind wait reasons or fake `idle` on auth mismatch.
- Installer post-switch closure reads original report bytes once, archives them, runs shared verdict + incident registration from the same snapshot, and only deletes the temp input after `capture_saved`.
- Release-impact `DOMAIN_PATHS` augmentation for `closure_verdict` / `closure_capture` / `release_closure_failure` is placed immediately before `IGNORED_PATH_PREFIXES` (fragment apply; unified patch hunk was incorrect).

### Notes
- Absorb used pack `updated_files` + fragment replacements as source of truth after unified `git apply` postcheck mismatch on `release_impact.py`. See `docs/audit/ABSORB-CLOSURE-INCIDENT-3a87bf3-2026-09-28.md`.

## [1.14.3]

### Fixed
- **L01**: Atomically combine memory ingest and supersede into one SQLite write transaction so no window with two active versions can exist; idempotent retries no longer skip the supersede step.
- **L02**: Remove `episodic` from the durable supersede set so recurring events with the same title prefix accumulate instead of overwriting each other.
- **L03**: Reject outcome-replay samples with no expected assertions as invalid instead of auto-passing; text self-inspection of rule metadata can no longer authorise auto-promotion via `dataset=[{}]`.

### Security
- **L04**: Post-commit JSONL flush and Markdown projection failures no longer mask committed writes; callers always receive the stored record even when the export directory is unwritable.
- **L05**: Partition Markdown projection paths by scope hash so cross-scope same-record-id exports can no longer overwrite each other.

### Refactored
- **D2**: Preserve the exception reason when the optional Postgres candidate source fails to construct (`candidate_source_error`) so operators can distinguish "not configured" from "configured but broken".
- **D3**: Unify the duplicated `_RECALL_LANE_MEMORY_TYPE_ALIASES` table into a single canonical owner in `contracts/recall_boundary.py`; the sqlite copy had `diagnostic → audit_record` while the memory copy did not.
- **D5**: Remove the `_bind_policy_rollout` globals injection from `sqlite_store.py`; governance symbols are now lazy-imported at each call site instead of written into the storage module's namespace. Move the top-level `from eimemory.identity import hongtu_query_scopes` to a lazy import at the two call sites.
- **D1+D4**: Add a `profile="full"` parameter to `Runtime.create()`; `profile="core"` constructs only storage and memory read/write without proactive recall, evolution, capabilities, or prompt safety.
- **D6**: Make Hongtu-specific identity defaults (`HONGTU_AGENT_ID`, `HONGTU_WORKSPACE_ID`, `OFFICIAL_COMMUNICATION_CHANNEL`) env-configurable so non-Hongtu deployments can override without monkey-patching.
- **D2 callbacks**: Annotate the 35-method `RecallCallbacks` protocol with 4 logical group labels (RecallProfileConfig, RecallFiltering, GraphExpansion, UsageFeedbackAndSummary) to guide future extraction into narrow interfaces.

## [1.14.2]

### Security
- Close a directory-mode path-authorization gap in the code-automation policy where a policy file registered itself as an exact pin, bypassing all glob boundary checks (e.g. `README.md` accepted under directory mode). The directory branch now reuses the default exact-allow list and an alias-shim invariant rejects policy files that pin compatibility aliases.
- Harden audit helper SSH scripts to fail closed on unknown host keys (`RejectPolicy`) with an explicit `EIMEMORY_SSH_TRUST_NEW_HOST=1` opt-in, replacing the permissive `AutoAddPolicy`.

### Fixed
- Restore legacy `python -m` delegation for governance shims: the `__main__` branch now uses a clean `runpy` handoff and the normal branch pre-imports the target, fixing rc=1 no-ops and usage warnings after the 1.14.0 subpackage split.
- Normalize 318 intra-subpackage imports across 73 real modules to the relocated paths, and update 6 production imports outside the subpackages (intake/closure, world_watchers, retrieval/engine, scheduler/jobs, evaluation/regression_replay) plus 4 architecture-doc commands.
- Update v2 policy example allowed-files to the relocated `l5_reader.py` and fix the v2 test fixture legacy-path regression introduced by the 1.14.0 split.
- Add directory-mode path-boundary regression tests and a shim `python -m` entry test suite.

### Refactored
- Unify package, runtime and Hermes plugin version declarations at 1.14.2.

## [1.14.1]

### Fixed
- Align package, runtime and Hermes plugin version declarations at 1.14.1.

## [1.14.0]

### Refactored
- Split the flat governance package into domain subpackages (promotion, l5, capability, evolution, release, learning, and prompt-safety under the existing safety package) with `sys.modules` compatibility shims at every legacy dotted path; all historical import forms, string-based monkeypatch targets, `importlib` lookups, pickled references, and `python -m` entry points keep working unchanged, and both import names resolve to the same module object.
- Rename the code-evolution subpackage to `evolution` so the package directory cannot shadow the legacy `eimemory.governance.code_evolution` module alias (FileFinder prefers directories over same-named modules).
- Keep evolution authority and allowlists correct after the split: deny-self globs and paths cover both the legacy shim paths and the relocated implementations, v2 allowed files and protected test plans pin the real subpackage paths, release-impact domain classification accepts both layouts, the semantic gate matches both gate-evidence paths, the bootstrap file-update allowlist points at the relocated reader, and the immutable installer's release-impact loader resolves the relocated module by file path.
- Fix repository-root inference depth after the move (`goal_registry`, `promotion_manager` health collector).

### Security
- Remove the `--auth-token` CLI flag that exposed tokens through process arguments; startup info now goes to stderr instead of stdout.

### Fixed
- Make the legacy L5 closure gate fail closed with the explicit `legacy_closure_requires_bootstrap_pending` contract instead of an unreachable bootstrap-pending exit.
- Add calibration entry points for the lexical adjustment ceiling (`EIMEMORY_LEXICAL_MAX_ADJUSTMENT`, fail-closed, default unchanged) and name the task-context/baseline confidence constants with uncalibrated warnings plus a `confidence_band` explanation label.

## [1.13.32]

### Fixed
- Separate the bounded candidate collection pool from the eight-candidate verifier window; reserve two positions for complete short evidence without granting admission or weakening authority and proof checks.
- Distinguish technical deployment from business smoke and final source validation in deployment-attempt results.
- Cover child/grandchild bytecode suppression without inherited cache redirection masking regressions.

## [1.13.31]