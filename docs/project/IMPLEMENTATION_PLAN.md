# IMPLEMENTATION PLAN

Phase boundaries kept as proposed, with two adjustments: Phase 2 also builds the question-intent parser skeleton (needed to read closed markets/count rules), and Phase 4 starts with a sample-based diff against sample_output.csv.

## Phase 1: Repository audit and plan (this phase)
Objectives: full audit, docs, logging. Files: docs/project/*, log.txt. Acceptance: see PROJECT_STATUS. Status: complete except items needing user input (listed there).

## Phase 2: Data access, evidence retrieval, metric engine: COMPLETE (2026-12-12)
Delivered: `code/agent/{config,records,store,evidence,metrics,policy,tools,intent,reconcile}.py`, 96 unittest tests, `code/scripts/phase2_validate.py`, `.gitignore`. Acceptance met: sample metric reconciliation 2152/2152 field checks; no reads past as_of in any tool for all 537 cases; all 537 cases load; every success_event / secondary_metric resolves; smoke 6834 tool calls, 0 errors. Details: PHASE_02_VALIDATION.md; interfaces: ARCHITECTURE.md (Phase 2 section).

## Phase 3: Decision and allocation engine (next)
Inputs available: `CaseEvidence`, `metrics.evaluate_group / evaluate_all_groups`, `policy.resolve_limit / resolve_all_limits`, `CaseTools`, `intent_for_case`.
Tasks: (1) candidate generation = (ad, scope) with scope `fundable` (FUNDING kind, eligible==1) and campaign ad; peer groups never candidates; (2) eligibility gates: ad limit status (ZERO_CAP / NO_VISIBLE_LIMIT / CONFLICT handling), secondary `meets_limit is True` required (False or None excluded), primary status confirmed; (3) per-candidate cap = min(scope cap if known, ad cap or conservative cap, remaining_capacity if relevant to spend, remaining budget); indivisible bookings (`qualitative` rules with `booking_total_usd`) as all-or-nothing; (4) objective ranking: cost_per_outcome ascending, net_value (also per dollar when asked), max_confirmed_outcomes descending; (5) fill best-first, leave rest unallocated, hold when nothing qualifies, budget 0 -> `[]`; (6) use question intent (closed markets, cohorts, test slots) as flagged hints reconciled with data; (7) emit allocations_json and decision_metrics_json items (use `GroupMetrics.to_json()`), `unallocated_budget_usd = budget - sum`.
Acceptance: all 37 samples: report exact allocation-set / amount agreement and explain each difference (do not tune blindly); 100% budget reconciliation; zero allocations to ineligible/peer/over-cap/failing-secondary candidates across all 500 scored cases (invariant test); deterministic output.
Risks: ambiguity of expected splits; delivery-level cohort selection (e.g. audience-specific deliveries) not captured by (ad, scope) pooling; one policy conflict (case_236) needs conservative handling.

## Phase 4: Creative, statistical, A/B
Tasks: analyzed-comparison builder from ab_tests (arms, deltas, both metrics, pooled); proposed-test builder (arms/varied/held_fixed/decision_rule, cost/timing feasibility); video segment analyzer (CTA clicks per 100 playbacks, timestamps from ms); copy/image inspection; peer benchmark comparability check; creative briefs.
Acceptance: samples' comparisons_json content-equivalent on status/ids/arms/finding numbers; feasibility flags correct for priced cases.
Dependencies: possibly frame extractor and LLM approval.

## Phase 5: Integration and structured output
Tasks: main.py pipeline, OutputBuilder, validator (schema, UTF-8/LF/compact JSON, 500 rows, case_id coverage, evidence source_id existence), narrative writer, trace JSONL, usage accounting, README draft.
Acceptance: `python code/main.py` produces valid output.csv for the 37 samples and the 500 scored requests; validator passes.

## Phase 6: Evaluator, testing, optimisation
Tasks: evaluation/main.py re-derives metrics independently from raw SQL, checks evidence (records cited exist, time <= as_of, right scope), reasoning (numbers match, claims isolated by A/B only, test design/costs), decision (eligibility, caps, budget, limit), emits one verdict per case into evaluation.md with reasons/steps; run on samples vs sample_output; fix defects.
Acceptance: evaluator flags injected faults (unit tests with deliberately broken plans), 0 invalid rows on full run.

## Phase 7: Full run and QA
Tasks: final full-dataset run (the run that produces submitted CSV and usage_report), spot-audit by category, leakage and budget sweeps, runtime measure, determinism rerun diff.
Acceptance: 500 valid rows, evaluator verdict per case, usage_report from that same run.

## Phase 8: Packaging and compliance
Tasks: stage code.zip (no dataset, no secrets, no nested zip, includes README, requirements, traces, both reports), output.csv at root, chat_transcript.zip (log.txt + agent-trace.zip exported from ~/.claude/projects and/or antigravity brain, reviewed/redacted), extract-and-rerun check.
Acceptance: SUBMISSION.md checklist fully ticked. No upload to HackerRank without explicit user confirmation.

## Phase 3 status
Done: candidates, constraints, greedy+booking optimizer, validator, decision record. See PHASE_03_VALIDATION.md. Phase 4 should consume `AllocationDecision` and the ab/video tools.

## Phase 4 status
Done. Phase 5 inputs: `allocate_case(ev)` + `analyze_case(ev, decision)`; submission-shaped lists in `CaseAnalysis.creative_recommendations/comparisons/evidence_refs`.

## Phase 5 status
Done (PHASE_05_VALIDATION.md). Phase 6 scope: evaluator in `code/evaluation/main.py` built on `verify.verify_csv`, per-case verdicts to `evaluation/evaluation.md`, `usage_report.md`; review rationale/creative quality across all three objectives; decide `no_cap_evidence` and frame extraction; unpriced-proposal audit.

## Phase 6 status
Done (PHASE_06_VALIDATION.md). Phase 7 scope: generate root `output.csv` via `python3 code/main.py` with traces and usage JSON; run the evaluator with those traces/usage into `code/evaluation/evaluation.md` and `usage_report.md`; rerun twice for byte-identical output; verify 500 rows; no hand edits. Phase 8: stage `code.zip` (code/ contents so reports land at `evaluation/...`), `chat_transcript.zip` (log.txt + agent-trace.zip), compliance audit.

## Phase 7 status
Done (PHASE_07_VALIDATION.md). Phase 8: stage `code.zip` (archive the CONTENTS of `code/` so reports are `evaluation/evaluation.md` and `evaluation/usage_report.md`; add runtime traces; exclude `__pycache__`, `build/`, dataset, output.csv, .git, secrets), a README one-command reproduction check from the extracted ZIP, `chat_transcript.zip` (`log.txt` + `agent-trace.zip`), submission checklist audit.

## Phase 8 status
8A complete (code.zip, extraction test, handoff scripts, docs, log). 8B = user runs stage + finalize after closing the session; Phase 8 is not complete until that output is verified.
