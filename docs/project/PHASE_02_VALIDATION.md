# PHASE 2 VALIDATION (2026-12-12)

Everything below was produced by commands run from the repo root on Windows 11 / Python 3.12.10 (stdlib only; no new dependencies). Data is opened read-only; no tracked file was modified (`git ls-files -m` = 0 lines; only new untracked: `.gitignore`, `code/agent/`, `code/scripts/`, `code/tests/`, `docs/`).

## Commands (from repo root)
| Purpose | Command | Result |
|---|---|---|
| Full test suite | `python -I -X utf8 -m unittest discover -s code/tests -t code -v` | exit 0, `Ran 96 tests`, OK, 0 failures/errors |
| Per module | add `-p test_<name>.py` | evidence_temporal 19, metrics 24, policy 18, store_real 13, tools 15, intent 7 (=96) |
| Validation report + batch smoke | `python -I -X utf8 code/scripts/phase2_validate.py` | exit 0; JSON saved to `build/phase2/validation.json` (git-ignored) |

(`-I` isolates from user site/env; `-X utf8` avoids Windows cp1252 print errors. Running a test module directly with `-I` from inside `code/` cannot import `agent`; always use `discover -t code`.)

## 1. Temporal audit
Rule: `as_of` is INCLUSIVE; deliveries by `delivery_date`; outcome/secondary/video/A-B by `reported_on`; limits need `reported_on <= as_of AND effective_on <= as_of`; latest visible revision per (delivery, event|metric); NULL count/numerator = pending (never promoted, never 0); `decision_deadline` unused for access.

Evidence for the inclusive boundary: re-running the sample reconciliation with an exclusive boundary (as_of - 1 day) gives 78 mismatches of 2152 fields; inclusive gives 0. 67 of 1072 current outcome/secondary reports used by sample cases are dated exactly `as_of`. Sample `ad-limit_01` (case_01) has effective_on == reported_on == as_of and is cited by the worked plan.

Exclusions over the 500 scored requests (funding scopes; reproduces Phase 1 exactly):
| Item | Excluded rows |
|---|---|
| deliveries after as_of | 0 |
| outcome rows reported after as_of | 54 |
| secondary rows reported after as_of | 11 |
| limits reported after as_of | 116 |
| limits effective after as_of | 184 |
| video / A-B rows after as_of | 0 / 0 |
| peer-scope secondary rows after as_of | 44 (peer scopes are shared by all cases of a campaign, so these are counted once per case; Phase 1's "11" excluded them) |
| cross-campaign deliveries inside case scopes | 0 |

Tests: same-day boundary, next-day exclusion, multiple revisions (latest wins, not summed), future revision hidden, null vs measured zero, pending after `settles_on` passed (flagged `settle_date_passed_unreported`, still pending), missing report (absent), future limits, limits reported-later, A-B/video future rows, deadline irrelevance, date windows only narrow, injected synthetic future rows never appear in any tool payload/source_ids/`all_visible_dates`, and all 537 real cases + all tools contain no `reported_on`/`delivery_date`/`effective_on` later than `as_of`.
Exception by design: `settles_on` (a pending report's expected date) may be after `as_of`; it is information carried by a visible pending report. Not-yet-effective policies are excluded from every tool result (spec); `CaseEvidence.announced_limits()` / `resolve_limit(include_announced=True)` exist for internal audits only.

## 2. Sample metric reconciliation (validation fixtures only)
All 37 sample plans' `decision_metrics_json` items (270 ad/scope items) were recomputed from raw evidence at each sample's `as_of` by pooling ALL visible deliveries of that (ad, scope).
- Fields compared: primary.value, primary.status, secondary.value/status/meets_limit/limit, spend_usd, qualifying_outcomes.
- Result: **2152 match / 0 mismatch / 0 unverifiable** (by field: 270 each for primary.value/status and secondary.*; 266 each for spend_usd and qualifying_outcomes where present).
- Investigated discrepancy: the first run had 10 mismatches, all exact-half values (e.g. 41/8 = 5.125, fixture 5.12, mine 5.13). All 10 round half-to-even; switched output rounding to ROUND_HALF_EVEN (limit checks stay exact). Rounding rule is therefore INFERRED from fixtures (10/10 discriminating cases), not stated officially.
- Limits of this check: it validates the formula and the (ad, scope) pooling choice against the plans' reported numbers; it does not validate which ads a plan should fund, creative claims, comparisons or evidence_refs. net_value value-from-request is verified (case_12, case_27); incentive handling is not (no sample has an incentive, see below).

## 3. Smoke test (read-only, no decisions generated)
500 scored cases; every tool called per case (`get_request, get_brief, get_scopes, get_deliveries, get_outcomes(*), get_secondary(*), get_limits, get_ab_test, get_video_segments`) plus `get_metrics` for each visible (ad, scope) group: **6834 tool calls, 2334 metric groups, 1.0 s, 0 errors**; dataset load 0.09 s. Every response serialised with `allow_nan=False`.
Group statuses: primary confirmed 1605 / pending 31 / unavailable 698; secondary confirmed 1538 / pending 12 / unavailable 784. Breakdown (explained, not bugs): 624 primary-unavailable are PEER groups (peer outcome events differ from the case's success_event; peer scopes recur per case); funding-scope unavailable = 42 no visible outcome report, 10 zero confirmed outcomes, 22 net_value groups with no signed finance term and no request outcome value.

## 4. Policy resolution over scored requests
424 (scope, ad) keys with an applicable limit across all 537 cases (414 in the 500 scored requests, of which: resolved 394, zero_cap 17, no_visible_limit 2 (only a "Not approved" record is visible), conflict 1 (case_236, scope_1179/ad_13: caps 130 vs 105 from different texts reported 2026-05-31 and 2026-06-03, neither supersedes the other by text)); 112 inferred supersessions flagged. See ARCHITECTURE.md for the rule set. Reasons matching no classification pattern (9 distinct strings, e.g. "Placement approval for this variant and segment.") are plain caps with no extra restriction.

## 5. Intent coverage (recognised patterns, NOT semantic accuracy)
537 questions, 2347 sentences, 43 rules (42 specific categories + one generic background rule; 42 fired at least once): 510 questions fully recognised (every sentence matches a specific rule); 18 sentences match nothing and 12 only the generic background rule, spread over 27 questions. Top categories: count_definition 419, allocate_budget 412, eligibility_audience 384, creative_edit 278, which_ad_where 231, hold_or_keep 211, cap_or_limit 197, test_cost_terms 187, timing_deadline 145, propose_test 133, explain 128, peer_benchmark 58, cite_creative_detail 51, completed_comparison 50, closed_or_assigned 3. Unsupported/unknown examples (from public samples): "Amazon Grocery is out of Chicago delivery slots.", "CHAGEE has run out of Los Angeles pickup slots." (inventory exhausted, not recognised as closure), "Rebuild the comparison around first verified workflow completions for the two funded cohorts.", "Meesho's first-order ad mentions free delivery alongside several incentives.". Closed-market wording is only reported as a hint plus ambiguity flag; Phase 3 must reconcile it with eligibility data.

## 6. Original data integrity
`git status --short` shows only new untracked paths; `git diff --quiet -- dataset code/main.py code/evaluation` passes; DBs opened `mode=ro` (a DELETE raises `OperationalError`, tested). Phase 1 scratch scripts live outside the repo.

## 7. Known limitations
1. Rounding rule (half-even) and as_of inclusivity are inferred from fixtures, not documented officially (strongly supported).
2. net_value incentive handling `outcomes*(value - incentive) - spend` is inferred (no sample with an incentive; 10 scored requests have one; limit text says contribution is "before the per-order incentive").
3. `partial_window` / `projected` statuses are never emitted: no source field defines the full measurement window.
4. Group metrics pool every visible delivery of an (ad, scope); A/B arm-level or cohort-level metrics (e.g. "30 requests came from an ineligible audience") need Phase 3/4 selection of deliveries (delivery-level evidence is available via tools).
5. Peer outcome events differ from the success_event; comparability must be judged from `measurement_definition` (exposed by `get_outcomes(event='*')`).
6. Supersession/classification is text-pattern based over 263 reason strings; unseen phrasing in other data would fall back to conflict/min-cap or no-limit handling. 9 reason strings match no classification pattern (they are treated as plain caps).
7. 80 eligible scopes have NULL `max_spend_usd` (scope cap unknown); ad limit caps may be absent (unknown, not unrestricted).
8. Intent parser is regex baseline; 27 questions still contain at least one unrecognised/weakly recognised sentence.
