# PROJECT STATUS (resume here)

Last updated: 2026-12-12. Repo: hackerrank-orchestrate-december26, branch feature/hackathon (HEAD 44cc3a7, working tree: only new untracked files). Tool: Claude Code in the Antigravity IDE extension, model claude-sonnet-5-5.

## Current phase
Phase 2 (data and evidence engine): COMPLETE (acceptance gate met, see PHASE_02_VALIDATION.md). Phase 3 not started.

## Completed
- Phase 1: audit, docs, log (see earlier entries in log.txt / docs).
- Phase 2: `.gitignore`; `code/agent/{config,records,store,evidence,metrics,policy,tools,intent,reconcile}.py`; `code/tests/` (96 unittest tests, all pass); `code/scripts/phase2_validate.py`; docs updated; `PHASE_02_VALIDATION.md`.
- Verified: temporal isolation (as_of inclusive), revisions, pending vs zero, peer isolation, join cardinality, limit policy resolver, tools (11) with trace hooks, intent baseline (510/537 questions fully recognised), sample metric reconciliation 2152/2152 field checks, smoke test 6834 tool calls / 0 errors / 1.0 s.

## Run commands (repo root)
- Tests: `python -I -X utf8 -m unittest discover -s code/tests -t code -v`
- Validation + smoke: `python -I -X utf8 code/scripts/phase2_validate.py` (writes git-ignored `build/phase2/validation.json`)
- Dependencies actually required: Python 3.12 standard library only (sqlite3, csv, decimal, fractions, dataclasses, unittest). numpy/pandas/scipy are installed but unused. No installs were made.

## Decisions (Phase 2)
as_of inclusive; output rounding half-even (inferred); exact limit checks; peer scopes benchmark-only, attached by campaign; not-yet-effective policies excluded from tools; ad limit absent = unknown; caps never summed, newest not assumed to win; net_value value from request else signed finance term for (scope, ad), incentive subtracted per outcome (inferred); tools never raise.

## Known issues / limitations
See PHASE_02_VALIDATION.md section 7. Key: inferred semantics (rounding, incentive), no partial_window/projected status, group metrics pool all deliveries of an (ad, scope), regex intent baseline, 1 real policy conflict (case_236), 80 eligible scopes with unknown scope cap, no official evaluator/scoring weights, `code/main.py` and `code/evaluation/*` still 0-byte placeholders.

## Blockers / needed from user (none block Phase 3)
1. Before Phase 5: decide whether the runtime agent may call an LLM (provider/model, key via env var) or run deterministic-only.
2. Approval to install optional deps (pytest, anthropic SDK, a video-frame tool) only when needed.
3. At the end: export session traces (Claude Code jsonl under %USERPROFILE%\.claude\projects\c--Users-dm240-Desktop-hackathon\ and any Antigravity brain transcript) after the sessions close. Export has NOT been done or verified.

## Next phase objective
Phase 3: decision and allocation engine on top of `CaseEvidence`, `metrics`, `policy`, `tools` (see IMPLEMENTATION_PLAN.md).

## Phase 3 — Allocation and decision engine: COMPLETE (2026-12-12)
New: code/agent/{question_constraints,candidates,allocation_constraints,allocator,validator,decision}.py, code/tests/test_allocation.py, code/scripts/phase3_validate.py,
docs/project/PHASE_03_VALIDATION.md. Changed: metrics.evaluate_group (optional fallback_value_by_ad), intent.py (4 rules). 125 tests OK; 37/37 samples exact; 500 scored: 483 allocated, 17 hold, 0 invalid.
Entry point: `allocate_case(ev) -> AllocationDecision`. Next: Phase 4 (creative, A/B, statistics). Open: cohort-window subsetting, bundle bookings, transcript export.

## Phase 4 — Creative evidence, experiments, statistics: COMPLETE (2026-12-12)
New modules: stats, creative, ab_analysis, experiment_planner, benchmarks, fixed_options, analysis; 4 new CaseTools tools; metrics.evaluate_group(delivery_ids=). 161 tests OK.
Samples 37/37 allocation exact (unchanged); bundle cases 293/442 now solved. 500 scored: 0 errors, 0 invalid citations, deterministic. See PHASE_04_VALIDATION.md.
Note: git now tracks earlier-phase files (modified: decision.py, metrics.py, tools.py, test_tools.py); no dataset file changed. Next: Phase 5 integration and output schema.
