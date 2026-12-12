# Phase 3 Validation — allocation and decision engine

## Commands (from repo root) and results
| Command | Result |
|---|---|
| `python -I -X utf8 -m unittest discover -s code/tests -t code` | 125 tests, OK (96 Phase 2 + 29 new), exit 0 |
| `python -I -X utf8 code/scripts/phase2_validate.py` | sample metric reconciliation unchanged: 0 mismatches, 0 unverifiable (re-run after the `metrics.py` edit) |
| `python -I -X utf8 code/scripts/phase3_validate.py` | below |

## Sample comparison (validation only; `sample_output.csv` is never read at runtime)
37/37 exact: same (ad, scope) pairs, same amounts, same `unallocated_budget_usd`. Nothing was tuned per case; the rules were derived from the
data and the official wording, and the first full run was already 37/37. This shows the rules reproduce the 37 fixtures, NOT hidden-score success.

## 500 scored cases (invariants only)
allocated 483, hold 17, rejected by validator 0, errors 0. Candidates 1107 (898 eligible). Deterministic (two runs, canonical JSON equal). Elapsed ≈0.3 s per pass.
Hold reasons: no_cap_evidence (11 cases), not_approved (1), secondary_fails_limit (1 alone), no_positive_expected_value (1, net_value), mixed with failures.
Candidate exclusions: secondary_fails_limit 67, no_cap_evidence 58, zero_cap 55, primary_pending 31, no_remaining_capacity 17, secondary_pending 12,
primary_unavailable 10, not_approved 2, no_positive_expected_value 2. Scope-level: 760 peer, 408 ineligible.
Objective x status: cost_per_outcome 404 alloc / 14 hold; max_confirmed_outcomes 28 / 2; net_value 51 / 1. Full spend 339 cases, full hold 17.
Policy conflicts handled conservatively (case_236 style, min cap + warning). 50 cases carry shared-cap / booking / block directives; 2 carry the unsupported
`bundle_or_overlapping_bookings` flag (warning only). Non-laminar plans: 0 in the scored data (all constraint families were laminar), so greedy is provably optimal there.

## Semantics
* Candidates: campaign ads with visible deliveries in funding scopes (eligible=1, case-owned). Peer scopes and ineligible scopes get ScopeExclusion records only.
* Gates (default exclude): primary not CONFIRMED, secondary not CONFIRMED or limit failed (equality passes), < required confirmed outcomes (question directive),
  zero cap, remaining_capacity == 0, not-approved-only, no cap evidence (neither scope cap nor ad limit: unknown capacity is NOT unlimited), non-positive net value.
* Caps: ad limit (or conservative min on conflict) per pair; scope cap shared over all ads in the scope; question shared caps (latest amount effective <= as_of)
  across named ads; budget. Amounts rounded DOWN to cents. `remaining_capacity > 0` only warns (unit unverified). Qualitative restrictions (clearance, test terms, local
  capacity) produce warnings and validator warnings; they are never treated as cleared.
* Objectives (all rates are planning estimates, labelled projected): cost_per_outcome and max_confirmed_outcomes rank by confirmed outcomes per USD (identical ordering to
  cost ascending); net_value ranks by `yield*(value-incentive)-1` and only funds rate > 0. Bookings: projected outcomes = floor(price*yield); net = outcomes*(value-incentive)-price.
  Tie-break: rate, confirmed outcomes, lower confirmed spend, natural ad_id, scope_id.
* OFFICIAL vs INFERRED: budget/caps/eligibility/secondary/pending rules are official. Inferred and labelled: greedy-by-yield ordering, ROUND_DOWN to cents, incentive subtraction,
  treating no_cap_evidence as ineligible (no sample exercises it; conservative choice), floor for booking projections (stated in the requests).

## Optimizer
Greedy best-first for divisible candidates (optimal for laminar sum-constraints with linear benefit; laminarity is checked and, if violated, the plan is flagged
`optimality_not_proven`). Booking candidates: enumerate subsets (<=1 when the question says at most one; bound 16384), reserve prices, greedy on the remainder, pick max benefit, ties lower spend.
Tests include a counterexample where naive rate-first greedy loses to a booking combination (14 vs 18 projected outcomes) and a 40-instance exhaustive comparison (integer grid).

## Validator
`validator.validate_allocations` recomputes from evidence (ownership, fundable scope, delivery evidence, confirmed metrics, secondary limit, caps, bookings, shared caps, min-outcomes,
precision, duplicates, totals, reconciliation). Hard violations reject the plan (`status="rejected_invalid_plan"`, empty plan, proposed plan preserved); never repaired silently.
Seven rejection classes are tested adversarially.

## Intent
Added rules (capacity_note, selection_instruction, decision_context, creative_question). 536/537 questions now have every sentence matched by a specific rule (was 510); the rest is 1 weak sentence.
Regex coverage is not semantic accuracy: several new matches are only labelled context. Closure wording ("out of slots", "stopped taking appointments") is a hint only, because case_35
funds the scope anyway. Unresolved: bundle/overlapping bookings (2 cases), cohort/audience subsetting of deliveries (not implemented: pooled over all visible deliveries of the pair).

## Known limitations
* Questions that restrict to a cohort or time window are still evaluated on all visible deliveries of the (ad, scope) pair.
* no_cap_evidence holds (11 cases) rest on a conservative inference; confirm in Phase 6 if an evaluator surfaces.
* Mixed confirmed+pending groups are excluded as pending.
* Test budgets and A/B recommendations are not allocated (Phase 4).
