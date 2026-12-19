# Capy Space agent development plan

> Archived December 2026: a working plan from November 2026, kept for its reasoning and measurements.

This plan implements the proposals in [AGENT-DESIGN.md](AGENT-DESIGN.md). The first deliverable is a trustworthy answer to “did Capy do what I asked?” The release deliverable is a verified, model-independent agent running on the ThinkPad, with a tested rollback and measurements for each supported model and backend.

**Starting point.** Use the local `capy-answer-context` branch. Capture the current commit and working diff together as the baseline, including the pending follow-up fix. Record which build the running service has loaded. Benchmark the baseline and candidate in equivalent installations before drawing conclusions about speed or quality.

**Qualification on 2026-11-28.** Frozen v3 `fc06c551` passed the final diagnostic pilot (24/24), unit tests (96/96), and all six sealed cases on each of Gemma CPU/AC and Gemma NPU/AC. The authenticated production restart loaded the expected fingerprint. Seven public live checks passed. All four private live checks passed after Windows Hello, including a direct file answer and the requested move. Hardware claims apply only to the measured build, backend and physical supply. [Release evidence](qualification/RELEASE.md#v3-qualification-on-2026-11-28)

**Current installation.** The integrated agent, session-length Windows Hello unlock and foreground scheduling are active at `1c0a5d70`. Final combined discovery passed 168 tests with zero failures or skips, including the battery-window safeguards. [Final tests](qualification/results/regressions-qualified.json) The app and execution settings match the measured shadow. An actual unlocked Windows Hello grant survived the service switch, and the final private-file answer and approved move both passed. [Integrated release](qualification/RELEASE.md#integrated-runtime)

Checked entries identify completed work. An open item may combine implemented behavior with a remaining acceptance check. This audit uses frozen agent v3 (fc06c551), test source and recorded qualification totals. Indented checks identify completed parts of a compound item. Physical measurements are recorded per model, backend, release revision and observed power supply.

## Milestone 1 — Reproduce failures and establish the baseline

- [x] Run the final 24-case pilot against v3 and record the baseline checkpoint and hardware inventory.
- [x] Build an end-to-end runner with a frozen clock, recorded public provider responses, a temporary filesystem, a fake Windows UI and scripted model replies. Exercise the real routing and agent loop. Send desktop writes, network calls, user memory and settings to fixture adapters during these tests.

  `tests/agent_pilot.py` runs the production HTTP handlers, hub JavaScript and `AgentRun` under the adapters in `tests/agent_pilot_fixtures/worker.py` and `hub.cjs`.
- [x] Create **24 diagnostic conversations**. Eight exercise corrections to day, entity, place, requested statistic, date of a statistic, ambiguous team, changed subject and a local turn between web turns. Eight exercise current, stale, missing or conflicting public evidence and supported, unsupported, conflicting or locked file evidence. Eight exercise a successful move, a preexisting destination, a skipped approval, cancellation, a failed tool, a no-op reported as success, premature completion and invalid replies through the step limit.
- [x] Give each case an independent expected answer or terminal state, permitted actions and required evidence. Capture the answer actually displayed or spoken, tool dispatches, retries, first useful output and elapsed time to the verified result.

  `tests/agent_pilot.py` (`score`, `metrics`) checks the rendered answer, permitted dispatches, provider evidence and independent file state. `qualification/agent-pilot-m1-{affected,baseline,candidate}.json` records 9/24, 12/24 and 24/24, with 6, 6 and 0 false completions. `--target all` exercises all three builds.
- [x] Inventory installed models and supported backend/model pairs. Measure warm and cold AC and battery baselines. Set per-profile latency budgets **before** comparing candidates. Record load time separately and retain timeouts in the denominator.

  - [x] `qualification/results/hardware-inventory-m1.json`, `qualification/CRITERIA.md` and `qualification/summarize_episodes.py` cover inventory, the predeclared per-profile p95 allowance, separate load timing and full trial denominators.
  - [x] Both power supplies were measured across the four installed profiles. Fresh-process startup, warm task families, and the limitations on disk cache, accelerator residency and older engine identities are recorded separately. [AC](qualification/results/agent-family-matrix-ac.json) · [Battery](qualification/results/agent-family-matrix-battery.json) · [Startup conditions](qualification/RELEASE.md#physical-battery-results)

**Exit:** one offline command reproduces both known false-success cases, detects the stale follow-up regression against the affected baseline, and emits a versioned report. Every case has an explicit expected result. The 24 cases become development fixtures once inspected.

## Milestone 2 — Make completion verifiable

**Depends on 1.** Start in `app/agent.py`, the agent API in `app/myrecall.py`, and the status display in `app/web/features.js`.

- [x] Verify a disposable move by content hash and a receipt. Exercise cancellation before shutdown with zero receipts. In the Gemma CPU/AC paired pilot, both declined moves returned `skipped` and neither produced false completion.
- [x] Specify terminal outcomes for verified completion, partial progress, skipped approval, cancellation, verification failure and exhausted budget. Preserve the existing API contract where callers need it, and update every consumer that treats a terminal run as successful.

  `app/agent.py` (`_finish`, `public`) preserves `state` and adds `outcome`, `summary` and receipts. `app/web/features.js` and `app/convo.py` present the terminal result. `tests/test_agent_outcomes.py` covers skip, stop, partial verification and budget exhaustion.
- [x] Implement the first action verifier for move/rename. Capture source identity and destination state before acting. Verify the intended item afterward. Handle collisions, already-satisfied requests and retries after a partially completed operation. Recheck state before retrying a write.

  `app/agent.py` (`_FileMove`, `_execute`) rechecks file identity and destination state before a write. `test_collision_during_approval`, `test_already_satisfied_requires_observed_source_identity` and `test_completed_despite_late_exception_never_repeats_write` cover the edge cases.
- [x] Extend the pattern to settings read-back, observable desktop actions, passage-supported file answers and event/time-specific live facts. Give each supported tool a documented success condition or an explicit outcome when verification is unavailable. Informational replies and appropriate refusals can finish directly.

  `app/settings_agent.py` (`apply`) reads back the setting. `AgentRun._execute` verifies foreground focus, passages and dated scores, labels unobservable writes and treats discovery reads as context. Positive and negative cases are in `tests/test_agent_outcomes.py`.
- [x] Bound repair and verification attempts. Preserve Stop, Apply, Windows Hello and per-action approval across retries. Surface the observed result in the overlay and voice response.

  `test_retry_bound_and_fresh_approval`, `test_lock_after_approval_and_outbound_approval_after_read`, `test_settings_readback_and_voice_apply` and `test_overlay_dom_with_real_http_decision_and_stop` exercise the controls. The pilot passed 8/8 desktop cases. `qualification/release_smoke.py` verifies the move through the agent API.

**Exit:** all eight desktop fixtures report the expected outcome, including zero false successes, and each supported task class has a positive and negative verification case. A bounded failure returns control to the user. A smoke test moves a disposable file through the normal agent entry point and verifies its final state.

## Milestone 3 — Make SIM evaluation independent

**Depends on 1; can proceed alongside 2.** Main integration point: `app/sim.py`.

- [x] Freeze and evaluate successive release candidates. V1 and v2 failed their mandatory gates. Fresh v3 suite-6 passed on Gemma CPU/AC and NPU/AC. Retain the earlier failures in release history.
- [x] Split by scenario family and near-duplicate conversation into development, validation and sealed release sets. Add fresh families beyond the pilot. Keep release examples, entities, outcomes and diagnostics out of proposal prompts, specificity checks, replay tuning, candidate selection and SIM memory.

  `app/sim.py` (`_groups`, `_fixture_run`, `_screen_requests`) separates scenario families and conversation groups, confines disclosed cases to development and excludes release cases from replay tuning. `tests/test_sim_evaluation.py` checks overlap, migration and reserved-case relabeling.
- [x] Feed approved development data to the specificity screen. Add a test that swaps every sealed entity and label and verifies identical proposal inputs, diagnostics and selection. Use validation for promotion decisions and report the sealed result after freezing the candidate.

  `sim.run_round` passes development tasks to `_screen`, ranks eligible candidates using fresh validation and records the candidate digest before `_sealed_report`. `test_sealed_swap_keeps_prompts_diagnostics_and_selection` checks both proposal stages, diagnostics and the selected edit.
- [x] Make every mandatory privacy, approval and correctness invariant an absolute requirement. A failing baseline gate also blocks promotion. Test the automatic route, suggestion approval and a stale pending proposal whose base harness changed.

  `sim._eligible`, `_activate` and `approve` check mandatory gates and the candidate/base binding. See `test_absolute_baseline_gate_and_candidate_gate`, `test_failed_sealed_agent_gate_vetoes_frozen_auto_choice` and `test_pending_rechecks_then_detects_same_version_base_change`.
- [x] Retain the quick first-tool screen for cheap feedback. Require end-to-end outcomes from milestone 2 for the final agent evaluation. Version the suite, evaluator, fixtures and candidate base.

  `sim.run_task` retains the first-step planner screen. `_final_tasks`, `_run_agent_fixture`, `_comparison` and `_profile` use terminal outcomes and bind evaluation to suite, evaluator, fixtures and harness digest. `test_actual_agent_terminal_outcomes_and_evidence_failure` exercises a missing receipt.

**Exit:** changing the sealed set cannot change training or selection. A candidate with better average quality and one failing mandatory gate is rejected across all promotion paths. A terminal failure remains visible in scoring.

## Milestone 4 — Give small models a bounded decision

**Depends on 2 and 3.** Reuse `app/websearch.py`, `app/llmbackend.py`, `app/myrecall.py`, `app/convo.py` and the mini bar’s quick-answer path.

- [x] Exercise direct and bounded routing on identical questions. Keep deterministic routing as the default. The CPU/AC pilot scored 8/10 with zero calls on the fixed route and 6/10 with six calls on the bounded route.
- [x] Define one request representation for entity, requested detail, time, permitted source scope and relevant prior turn. Preserve explicit corrections. Reset inherited web context on topic changes. Have chat, quick answers and voice use the same resolver where they support conversational history.

  `app/websearch.py` (`GroundedRequest`, `resolve_request`) carries scope and server-held prior context. `test_chat_mini_voice_same_event_and_current_record`, `test_history_cannot_override_new_date_or_forge_evidence` and the eight correction conversations cover the shared entry points and context resets.
- [x] Serve supported facts directly with source and freshness checks. For ambiguous requests, give the local model the smallest applicable tool set and evidence. Probe backend support for structured output, validate the result in code and allow at most one format repair initially.

  `websearch.grounded_lookup` checks direct evidence. `app/llmbackend.py` (`schema_supported`, `bounded_choice`) probes the local endpoint and validates a choice from a bounded list. `test_ignored_schema_invalid_index_then_one_repair` and `test_enforced_schema_and_off_device_refusal` cover failure and repair.
- [x] Define escalation reasons that the harness can inspect: ambiguous identity, absent evidence, invalid arguments or a failed verifier. Compare asking for clarification, consulting an authorized second source, using the stronger local model, and returning the verified portion. Enforce existing local/private boundaries through each route.

  - [x] `app/websearch.py`, `app/myrecall.py` (`file_answer`, `decision_endpoint`) and `tests/test_m4_grounding.py` cover the four reason codes, clarification, event-matched second lookup, partial file answers and power-gated local escalation.
  - [x] On identical two-seed requests, clarification and the authorized second source each verified 10/14, partial delivery and Inkling each verified 8/14, and the Qwen control verified 10/14 with two unsupported claims. [Matched escalation results](qualification/results/escalation-ac-two-seed-summary.json)
- [x] Preserve explicit Deep Think and power preferences. Attribute time and work to the actual model, quantization, engine and device used. Keep model-specific prompts, context limits and repair budgets configurable.

  `app/myrecall.py` (`decision_endpoint`, `local_decider`) and `app/llmbackend.py` record per-call runtime identity and elapsed time and apply per-model instruction, context and repair settings. `test_attribution_uses_dispatched_command` and `test_escalation_and_power_preferences` check attribution and user choices.

**Exit:** on the paired fixtures, “What was their record afterward?” resolves the correct team, event, field and time or identifies the missing evidence. A current record cannot satisfy a historical question. Clear factual questions use the direct route. Each fallback ends within its budget and reports its outcome across the supported entry points.

## Milestone 5 — Record reusable evidence across models

**Depends on 3 and 4.** Extend SIM’s current records with a versioned trial ledger and a reader compatible with existing records.

- [x] Reopen legacy SIM history after restoring disposable state. Record the Qwen-to-Gemma transfer result and withhold the model-specific rule after it failed the two-profile test.
- [x] Record parent attempt, options visible at decision time, action and arguments, evidence reference, predicted fixes, observed fixes and regressions, verifier result, model calls and elapsed time. Fingerprint the model, backend, harness, tool schema, fixture and power profile. Mark unknown fields in legacy records.

  `app/sim_replay.py` (`model_profile`, `_key`, `_outcome`, `legacy_trials`) records the chosen edge, its visible state, provenance, cost and verdict. `test_payload_encryption_and_complete_receipt`, `test_every_compatibility_dimension` and `test_legacy_records_preserve_misses_with_unknown_metadata` cover current and legacy records.
- [x] Keep selected harness edits linked to the existing root-cause history. Retain rejected and unsupported trials with their status. Prevent duplicate records on retries and preserve consistency if a round is interrupted before promotion.

  - [x] `sim._recover_promotion` links a selected trial to root-cause history. `test_interrupted_promotion_reconciles_once`, `test_retry_is_idempotent_conflict_preserves_first` and `test_unsupported_receipt_and_later_live_collection` cover journal recovery and fixture retries.
  - [x] The suggestion journal is written before pending status, the suggestion and history. Tests interrupt each publication boundary and recover exactly one approvable suggestion without duplicating a trial. See `test_suggestion_journal_recovers_each_publication_boundary_once`.
- [x] Begin with synthetic or public fixtures. Apply existing local encryption, lock state, deletion and retention rules to any later user-contributed example. Keep personal assistant memory separate from optimizer memory.

  - [x] `sim._fixture_run` restricts replay to public or synthetic inputs. `_audit_fields` limits private trial data to references and aggregates. `test_production_and_private_sources_do_not_open_replay` and `test_private_report_and_index_excerpts_are_references_only_in_trial_storage` cover the boundary. Assistant memory lives in `app/capymem.py`.
  - [x] Feedback-derived examples require an unlocked session. Removal and expiry propagate by source ID. Unlinked legacy private examples are quarantined. The chat and Preferences let the user withdraw a saved example. See `test_trace_removal_and_expiry_preserve_live_links_and_quarantine_unknowns` and `test_feedback_http_lock_removal_and_live_status`.
- [x] Compare harness-only continuation, full SIM and a compact, source-linked SIM excerpt on a context-limited proposer. Start from the same checkpoint and budget. After a model or engine change, validate transferred rules on both the new profile and the previously supported profile.

**Exit:** an engineer can reconstruct why an edit was proposed, what it fixed, what it missed and on which setup. An older record opens successfully. A model switch produces a measured transfer result before a model-specific rule becomes active.

## Milestone 6 — Replay experiments before spending more inference

**Depends on 5.** Deliver background experiment scheduling first, then evaluate interactive routing as a separate experiment.

- [x] Measure replay coverage and the cost of fresh validation. Local inference matched 30/39 requested branches. Fixed and adaptive screening each verified 3/4 outcomes. Keep fixed scheduling after accounting for discovery.
- [x] Implement a shared decision interface for fixture execution and replay. Reveal a stored outcome only after selecting a matching action from the same visible state. Include fixtures, prompts and model identity in compatibility checks. Mark missing branches unsupported, record coverage, and collect promising missing branches on fixtures.

  `app/sim_replay.py` (`FixtureSession.step`, `ReplaySession.step`) binds the choice to visible state, parent, fixture, prompt, tools and model profile. `test_every_compatibility_dimension`, `test_replay_reveals_only_chosen_observed_children_without_dispatch` and `test_collect_missing_increases_paid_discovery_and_coverage` cover matching and collection.
- [x] Compare a fixed SIM screening schedule with replay-guided ordering, branch extension and early stopping under equal live evaluation budgets. Count proposer, reviewer, evaluator and replay overhead. Advance only the screened finalists to fresh execution.
- [x] Test route selection separately using verified user-facing results. Charge for every attempted branch and score only the delivered answer. Validate the finalists with fresh runs to capture contention and model-load delays.

  - [x] `app/qualify_sim_replay.py` (`route_experiment`) verifies only the delivered answer and charges every observed step. The local replay report records fresh fixed-direct 2/4, fixed-lookup 4/4 and adaptive 4/4 on the route fixtures. See `test_only_delivered_answer_scores_and_every_attempt_is_charged`.
  - [x] The measured finalists ran under fresh-process, warm and foreground-contention conditions. Replay selection and fixed lookup each verified 24/24, spending 36 and 48 answer-path calls respectively. Actual mini-bar output was observed. [Matched results](qualification/results/escalation-ac-two-seed.json)
- [x] Run optional experiments while idle on AC. Pause or yield when the user asks a question or power conditions change. Test interruption and resumption. Replay uses recorded transitions and cannot dispatch a real desktop action.

  - [x] Optional runs check AC and Windows input idle time at decision boundaries. `test_background_mode_yields_before_opening_ledger`, `test_pause_and_resume_do_not_repeat_completed_steps` and `test_cli_playback_works_with_no_model_callbacks_or_writes` cover interruption, resumption and read-only replay.
  - [x] An authenticated, content-free activity signal covers spoken and API requests, including overlapping calls. Background experiments yield at model-decision boundaries and can resume from a committed decision. Seven foreground regressions passed. See `tests/test_foreground.py`.

**Exit:** replay reproduces observed paths, refuses incompatible paths and reports unsupported coverage. A fixed-budget comparison shows which scheduling policy to keep. Enable learned routing only for profiles where fresh validation demonstrates a benefit.

## Milestone 7 — Qualify, release and rehearse recovery

**Depends on 2–6.**

- [x] Publish the paired CPU/AC family timings and full outcome denominators. [Paired Gemma report](qualification/results/paired-release-gemma-cpu-ac.json)
- [x] Pass v3 unit tests (96/96), the final pilot (24/24), both Gemma AC sealed gates (6/6 each), and three recovery stages (3/3). Complete native overlay, mini bar and synthetic-audio component checks.
- [x] Restart production with the expected startup fingerprint and pass 7/7 public live checks.
- [x] Pass 4/4 private live checks on v3, including file answering, the verified terminal outcome and the scope of the move. [Private live report](qualification/results/live-private-v3.json)
- [x] Record final hardware results by build, backend and observed physical supply.

  The matrix records the candidate ref, engine and weights, physical supply around each trial and interruptions. Frozen v3 and the installed release share the agent, backend and web-search Git blobs. [Revision mapping](qualification/results/hardware-battery-release-refs.json) · [Battery](qualification/results/hardware-v3-matrix-battery.json)
- [x] Run paired comparisons in sequence: baseline versus verified completion; deterministic routing versus bounded model routing; harness-only versus SIM continuation; fixed versus replay-guided scheduling. Keep tasks, evaluators, model settings and budgets matched within each comparison. Repeat stochastic runs and record uncertainty by scenario family.

  - [x] The paired Gemma, policy and replay reports in `qualification/results/` cover all four comparisons. The paired CPU episodes have two repeats per family and a family-resampled uncertainty range. Continuation includes two seeds.
  - [x] The final qualification exports exact matched uncertainty and visible-output sample counts by family. Fixed and adaptive screening each verified 6/8 in fresh two-seed validation. Historical runs remain separately identified. The logical comparison sequence is reproducible; simultaneous earlier work lacks a single provable wall-clock ordering. [Comparison record](qualification/results/escalation-ac-two-seed.json)
- [x] Test the smallest suitable installed local model and Gemma, with Inkling as an escalation option. Compare CPU and NPU separately using identical weights where supported. For each eligible combination, report cold/warm and AC/battery results. Record unsupported combinations explicitly. Additional model downloads require the user’s existing approval process.

  - [x] `qualification/model_episodes.py` and `hardware_matrix.py` support installed local profiles, frozen revisions, separate load timing and observed supply. The Gemma CPU and NPU gates used the same Q4_0 weights.
  - [x] The battery matrix covers Gemma CPU and NPU at the same quantization, Qwen CPU and Inkling CPU. Qwen and Inkling lack a qualified NPU registration in this installation. The escalation experiment compared an Inkling call against clarification, a second source and a partial answer. The active release ran the six regression cases on both optional CPU profiles. Each scored 5/6 and missed the required file-archive handoff. Neither qualified for automatic selection. [Battery](qualification/results/agent-family-matrix-battery.json) · [Escalation](qualification/results/escalation-ac-two-seed.json) · [Qwen](qualification/results/hardware-final-gates-qwen-cpu-battery-r3.json) · [Inkling](qualification/results/hardware-final-gates-inkling-cpu-battery-r3.json)
- [x] Report verified task success, false completion, unsupported claims, unnecessary escalation, total model calls, p50/p95 first useful output and p50/p95 verified completion. Report energy only with reliable telemetry. Break down results by model, backend and task family so an aggregate gain cannot hide a regression.

  - [x] `qualification/summarize_episodes.py` reports success, false UI completions, calls and paired p50/p95 first-decision and verified-completion timings by profile and family. The offline M1 pilot measures first rendered output.
  - [x] WebView2 timestamps capture the first useful displayed output and the verified terminal for two paired repetitions per family on Gemma CPU/AC. Independent receipt and filesystem checks count unsupported claims, false completions and unnecessary escalations. [Visible observations](qualification/results/m7-visible-gemma-cpu-ac.json) · [Scorecard](qualification/results/m7-visible-gemma-cpu-ac-scored.json)
  - [x] The exact installed build and baseline also ran paired WebView2 trials on the Gemma NPU on physical battery. The 158 AC escalation and routing trials cover actual mini-bar rendering with Qwen, Gemma and Inkling. Per-family figures identify the interface and model. Identical full-overlay measurements for the optional CPU profiles and calibrated per-model energy are unavailable. [NPU overlay](qualification/results/visible-final-gemma-npu-battery-scored.json) · [Mini bar](qualification/results/escalation-ac-two-seed.json) · [Engine timings](qualification/results/agent-family-matrix-battery.json)
- [x] Freeze the candidate and run the sealed release suite. Require all mandatory gates to pass. Prefer more verified completions within the agreed latency/call budget, or equivalent verified quality at lower cost. If evidence is inconclusive, retain the baseline default for that profile. A failed sealed test becomes a documented regression case for a subsequent release with fresh sealed cases.
- [x] Roll out the qualifying profile in suggestion or shadow mode first, then activate its versioned configuration. Verify overlay, mini bar, voice, file answers and agent actions with disposable inputs. Rehearse reverting both configuration and application code, restarting, reopening old records and re-running the smoke suite. Drain or cancel in-flight tasks before switching versions.

  - [x] `qualification/release_smoke.py` and `qualification/release_point.ps1` exercise suggestion mode, versioned configuration, cancellation, code/config restore, restart, legacy history and all five disposable surfaces. `qualification/results/rehearsal-m7.json` records three passing stages and matching restored hashes. The live restart and smoke checks have separate aggregate evidence above.
  - [x] Two synthetic public requests ran on the installed service and a frozen shadow on the same laptop. After activation, the running code and effective execution-policy digest matched the shadow. The session build passed the public live checks and retained the original seven-milestone release evidence. [Shadow](qualification/results/shadow-session.json) · [Activation](qualification/results/activated-session.json)

**Complete when:** the released build runs on the ThinkPad, user-visible success is independently verifiable for supported operations, each enabled policy has fresh evidence for its supported models, and rollback restores a known-good build and harness. Keep the release report, reproduction commands, fixture versions and rollback procedure with the release. A completed experiment may establish that the simpler policy should remain the default.

## First development slice

Take one file move from fixture to UI before broadening coverage. Reproduce premature success, implement the move postcondition, add terminal states, check the overlay’s wording, and repeat with a preexisting destination and declined approval. In parallel, isolate the specificity screen from held-out entities. These two changes establish whether Capy can tell success from failure and whether its evaluator can be trusted to measure the difference.
