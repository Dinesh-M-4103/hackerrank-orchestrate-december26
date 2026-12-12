# RISK REGISTER

| # | Risk | Sev | Lik | Mitigation | Verification |
|---|---|---|---|---|---|
| 1 | Temporal leakage (54 outcome, 11 secondary rows reported after as_of; 116 limits reported / 184 effective after as_of in scored cases) | High | High | All reads go through as_of-filtered store; no raw SQL in agent | Assertion in store + evaluator re-check of every cited record date |
| 2 | Pending data treated as zero or confirmed (NULL count + settles_on) | High | Med | Status model; null values; meets_limit null | Unit tests on pending rows; evaluator compares status |
| 3 | Wrong metric math (pooling, revisions, window, denominators) | High | Med | Pure functions with tests vs 37 sample outputs | Independent recomputation in evaluator |
| 4 | Invalid allocation (ineligible scope, over cap/ad limit, over budget, failing secondary) | High | Med | Allocator hard constraints + post-validator | Evaluator rule checks over all 500 |
| 5 | Superseded/provisional limits used; creative-specific limit text ignored | High | Med | Supersession logic; read reason text; intent flags | Sample diff, manual review of limit-reason categories |
| 6 | Hallucinated campaign facts or creative details | High | Med (if LLM) | Facts passed to LLM only from records; cite source_id; claims require reference | Evaluator checks every source_id exists and supports number |
| 7 | Credit to creative element without isolating A/B | Med | Med | Rule: element credit only when held_fixed covers rest | Evaluator wording/logic check |
| 8 | Question-intent misparse (closed market, count rule, test price, deadline) | High | High | Regex + coverage report over 537 questions; LLM fallback if approved | Count unparsed; manual sampling per intent class |
| 9 | Invalid CSV format (header, 500 rows, compact JSON, UTF-8, LF, null vs 0) | High | Low | Validator; write with newline='\n' | Re-parse file in validator and in evaluator |
| 10 | Missing/incorrectly resolved media (multi-path, empty paths, no ffmpeg) | Med | High | Split newline-separated paths; text-only ads flagged; install frame tool only with approval | Media resolver test over 221 ads |
| 11 | LLM/API dependency: no key, cost, rate limits, nondeterminism | Med | High | Deterministic `--no-llm` path; temperature 0; disk cache; usage logging | Rerun diff; usage_report from real run |
| 12 | No official evaluator or weights; optimising for wrong signal | Med | High | Optimise all stated criteria; use 37 samples as proxy; document inferred vs confirmed | Sample agreement metrics |
| 13 | Overfitting/hardcoding to samples or leaking labels | High | Low | Generic logic only; samples for development checks; no label lookups | Code review; no case_id literals |
| 14 | Runtime excess | Low | Low | Data tiny; in-memory | Time full run |
| 15 | Incomplete/inauthentic dev transcript | High | Med | log.txt appended every turn; export traces from ~/.claude/projects (and Antigravity brain) at end | Checklist in Phase 8; secrets scan |
| 16 | Submission rule violations (hand-edited CSV, secrets in zip, nested zip, dataset in zip) | High | Low | Packaging script with checks | Extract and rerun; zip listing review |
| 17 | Test cost/timing estimates wrong (fees, per-arm minimum, settle windows) | Med | Med | Dedicated calculators, tests on priced samples | Evaluator recomputation |
| 18 | Windows console encoding crash (cp1252) | Low | High | UTF-8 everywhere, `-X utf8`, explicit encoding | Run with non-ASCII ads |
| 19 | Ambiguity of "run through its API" | Low | Med | Single CLI entry point; ask user/clarify | Open question |
| 20 | Inferred semantics treated as official (half-even rounding, inclusive as_of, incentive subtraction) | Med | Med | Documented as INFERRED; rounding/boundary backed by sample fixtures (10/10, 78-mismatch experiment); incentive flagged by warning in every net_value result with an incentive | Re-run reconcile after any change; revisit if new fixtures appear |
| 21 | Policy text misclassified (263 reason strings, regex rules) | High | Med | Conservative defaults: CONFLICT -> min cap, unresolved supersession stays active + flag, absent limit = unknown | Policy tests; distribution check over all cases; Phase 3 invariant tests |
| 22 | (ad, scope) pooling hides cohort/audience-specific deliveries the question asks about | Med | Med | Delivery-level evidence exposed by tools; group metrics keep `delivery_ids` | Phase 3/4 cohort selection tests against samples |
| 23 | Not-yet-effective policies excluded from tools could hide information the plan should mention ("what would change the plan") | Low | Med | `announced_limits()` kept for internal audits; revisit explicitly in Phase 4 | Decide with user before exposing |
| 24 | Peer evidence misused as funding inventory or as a benchmark with a different measurement definition | High | Low | Peer scopes `fundable=False`; `measurement_definition` exposed; peer groups mostly unavailable for the case event | Invariant tests in Phase 3; comparability check in Phase 4 |

## Phase 3 risks
* R-P3-1 (medium/medium): no_cap_evidence treated as ineligible; 11 holds depend on it. Verify with any evaluator feedback.
* R-P3-2 (medium/medium): cohort/window-restricted questions pooled over all deliveries.
* R-P3-3 (low/low): non-laminar shared caps only flagged; none occur in scored data.
* R-P3-4 (low/medium): greedy ordering by yield is inferred from 37 fixtures, not an official statement.

## Phase 4 risks
* R-P4-1 (medium/high): creative recs are not visually grounded (no vision at runtime); fixture references citing visuals cannot be matched. Mitigation: only cite copy lines and measured segment windows; disclose not_analyzed.
* R-P4-2 (medium/medium): A/B `varied`/isolation parsed by regex from free text; confounds wrongly judged isolated is possible. Mitigation: conservative confound patterns; full-variant wording default.
* R-P4-3 (low/medium): proposed-test intent detector is regex; 37/37 sample agreement but untested on hidden phrasing.
* R-P4-4 (medium/low): no_cap_evidence holds (sensitivity in PHASE_04_VALIDATION.md).

## Phase 5 risks
* R-P5-1 (medium/medium): rationale and creative text quality unmeasured (no official scorer); mitigated by fact-driven composer and citation checks.
* R-P5-2 (medium/low): "run through its API" ambiguity; offline deterministic path chosen, not claimed compliant.
* R-P5-3 (low/medium): optional prose provider could add unsupported claims; mitigated by number/id validation and deterministic fallback (not enabled by default).
* R-P5-4 (medium/medium): 91 proposed tests carry no cost because no price is visible; omitted rather than invented.
* R-P5-5 (low/low): trace format is our own (official format undefined).

## Phase 6 risks
* R-P6-1 (medium/medium): evaluator shares the problem interpretation (cap supersession, zero-outcome status, net-value incentive) with the agent; raw recomputation catches arithmetic/evidence defects but not shared misreadings. Mitigation: ambiguous items are warnings, documented.
* R-P6-2 (medium/medium): no semantic visual analysis; creative text for video/image-specific questions is generic. Mitigation: honest limitation, copy/segment-grounded claims only.
* R-P6-3 (low/medium): REVIEW count (158) is dominated by unpriced tests and capped-budget flags, not defects; do not read as failures.
* R-P6-4 (medium/low): transcript export is manual and not done.

## Phase 7 risks
* R-P7-1 (medium/low): other free-text conditional requests (like "only if ...") may exist that the gate does not recognise; only the settled-count-zero pattern (20 cases) is handled and tested.
* R-P7-2 (low/medium): the scored traces in code.zip must come from the same run as output.csv; regenerate all three together if code changes (hash changes with any rationale/creative change).
* R-P7-3 (medium/medium): transcript export is manual and depends on closing the session; the Claude Code project folder covers the parent `hackathon` directory.

## Phase 8 additions
- R-P8-1 Transcript incomplete or contains private data (medium): copies made after the session closes; e-mail-like strings left in copies; user reviews before `--reviewed`. Verified only by script checks, not by completeness proof.
- R-P8-2 Dataset-path assumption in zip (low): evaluator CLI default and one test ignore `ORCHESTRATE_DATASET_DIR`; README documents `--dataset`.
- R-P8-3 log.txt heading format (low/medium): early entries not strict `## [ISO-8601 timestamp]`; correction entry appended, history not rewritten.
- R-P8-4 Unknown deadline/size limits/API wording (unresolved): user to check portal.
