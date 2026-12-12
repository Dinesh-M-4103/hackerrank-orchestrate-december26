# REQUIREMENTS (Phase 1 audit, 2026-12-12)

Sources: problem_statement.md (PS), README.md (RM), AGENTS.md (AG), SUBMISSION.md (SU), agent_trace_instructions.md (AT), dataset/output_json.md (OJ). Only stated rules are listed; nothing is invented.

## Task
Agent that, for each of 500 requests in `dataset/marketing_requests.csv`, recommends which ads to fund, in which scopes (placements), and how much; leaves unsupported budget unallocated; may recommend creative edits or A/B tests; explains what would change the plan (PS). 30 campaigns, 221 ads.

## Required components (PS "What You Need to Build")
1. Agent with tools to retrieve the brief, query performance, inspect creatives (copy/image/video), use completed comparisons or propose tests.
2. Evaluator: evals for the whole agent: evidence retrieved, whether comparisons support claims, whether the decision stays within client limits. One verdict per scored case_id.

## Input (request columns)
case_id, campaign_id, question (free text with case-specific instructions), as_of, decision_deadline, budget_usd (120-215 in scored set; sample has 0), objective (cost_per_outcome 418 / net_value 52 / max_confirmed_outcomes 30), success_event, outcome_value_usd (blank in 464), incentive_cost_usd (blank in 490), secondary_metric, secondary_operator (<= 490, >= 10), secondary_limit_pct. Join: case_id -> case_scopes; scope_id -> delivery_report; campaign_id -> campaign_briefs/<brand>.md and ads.

## Output: dataset/output.csv header (exact)
`case_id,allocations_json,unallocated_budget_usd,decision_metrics_json,creative_recommendations_json,comparisons_json,evidence_refs_json,rationale`
- Exactly 500 data rows, one per scored case_id (RM, SU).
- Each _json cell is an array of objects; `[]` empty; `null` pending/undefined; `0` measured zero (RM, SU).
- UTF-8, LF line endings, compact single-line JSON (SU).
- Shapes per OJ: allocations `{ad_variant_id, scope:{scope_id}, allocation_usd}`; decision_metrics `{ad_variant_id, scope, primary{name,value,unit,status}, secondary{name,value,unit,status,operator,limit,meets_limit}}` with status in confirmed/pending/unavailable/partial_window/projected, meets_limit true/false/null; creative_recommendations `{ad_variant_id|null, element, proposed_change, reference}` (+ reason/source_id seen in samples); comparisons analyzed `{status,comparison_id,arms,varied,held_fixed,finding}` or proposed `{status,comparison_id:null,arms,varied,held_fixed,decision_rule}` + optional estimated_cost_usd, available_for_test_usd, fits_budget, fits_deadline; evidence_refs `{source_id, detail}`.
- `unallocated_budget_usd` = budget - sum(allocations); test cost excluded (PS). Verified on all 37 sample rows (0 mismatches).
- Extra fields (forecasts, uncertainty, feasibility) allowed "when the request calls for them" (PS).

## Semantics stated in PS / AG
- Evidence limited to what is available at `as_of` (also AG). Confirmed vs pending status by cutoff.
- Respect eligibility, scope caps, ad-specific limits, budget, secondary limit.
- Delivery dimensions drive where to invest; creative tags drive keep/edit/test. Credit a creative element only if an A/B comparison isolates it. Language comparisons: check ad-copy language AND audience language setting.
- Completed A/B: use both arms; report both metrics; pool multi-delivery arms when supported.
- Proposed A/B: arms, what changes, what is held fixed, decision rule on primary+secondary. With test prices: add both arms + one-time fees; compare to budget left after rollout; with a result-use date: include delivery + reporting time.
- Creative claims cite exact timestamp (measured from start of original video), image detail, or copy line; windows bounded when relevant.
- New-creative requests need a brief (scene, headline/copy, CTA) citing evidence.
- Peer ads are benchmarks only if goal, audience, measurement window comparable.

## Submission artifacts (SU)
- `code.zip` (from `code/` contents; no nested archive; excludes dataset, .git, venv, caches, secrets): runnable agent, evaluator, tools, prompts, config templates, dependency manifest, solution README (setup, ONE reproduce command, how comparisons are used, how evaluator reviews decisions, model cost/nondeterminism), scored agent traces, `evaluation/evaluation.md` (one verdict per scored case with reason and steps), `evaluation/usage_report.md` (providers, models, calls, input/output tokens, totals, per-request averages, est. cost; for the run that produced submitted CSV).
- `output.csv` at repo root: must come from the actual run; no hand edits/patching/post-processing.
- `chat_transcript.zip` = `log.txt` + `agent-trace.zip` at root, no enclosing dir.
- No API keys/.env/private keys in any file.
- Keep log, traces and generated submission files out of version control (AG, SU).

## Development transcript (AG)
Append-only `log.txt` beside AGENTS.md; UTF-8 LF; session-start entry then one entry per user turn with labels User Prompt / Agent Response Summary / Actions / Context; mark summaries, omissions, redactions.

## Not stated anywhere (do NOT assume)
- Scoring weights or any numeric rubric (RM lists only qualitative considerations: eligible ads/placements, reconciles to budget, supports objective + secondary limit, metrics/creative/comparison/citations/rationale follow from evidence by as_of).
- Whether scoring is deterministic or LLM-judged (unknown; RM implies both structural checks and content checks).
- Disqualification conditions beyond hand-editing CSV, secrets, missing artifacts.
- Allowed/prohibited models or APIs; whether a runtime LLM is required. usage_report implies model calls are expected but a zero-LLM run is not prohibited by any text.
- Runtime/resource limits; deadlines (none in repo; live challenge page is login-walled).
- Official evaluator: none shipped (`code/evaluation/*` are 0-byte placeholders, `code/main.py` is 0 bytes).

## Conflicts / ambiguities
1. AG/SU: "generate output.csv by running the solution through its API" vs RM: `python3 code/main.py`. Treat as: single CLI entry point; no hosted API is defined. Open question.
2. RM says write to repo-root `output.csv`; SU says stage in repo root; dataset/output.csv is only the blank template (do not overwrite).
3. Challenge page not fetchable (login wall); repo docs used as source of truth.
4. Sample IDs (case_01..case_637 range) and scored IDs (e.g. case_100..) are interleaved in one ID space but the 37 sample and 500 scored sets are disjoint (verified). Sample rows can therefore be used for development without touching scored labels; no hidden labels exist in the repo.
