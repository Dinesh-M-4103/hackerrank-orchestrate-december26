# Phase 4 Validation — creative evidence, experiments, statistics

## Commands and results (from repo root)
| Command | Result |
|---|---|
| `python -I -X utf8 -m unittest discover -s code/tests -t code` | 161 tests OK (125 earlier + 36 new), exit 0 |
| `python -I -X utf8 code/scripts/phase2_validate.py` | sample metric reconciliation: 0 mismatches, 0 unverifiable (unchanged) |
| `python -I -X utf8 code/scripts/phase3_validate.py` | samples 37/37 exact allocations; 500 scored: 483 allocated, 17 hold, 0 invalid; deterministic |
| `python -I -X utf8 code/scripts/phase4_validate.py` | below |

## Modules
stats.py (Wilson, Newcombe, pooled counts, descriptive only), creative.py (asset facts, copy/language, video-segment CTA rates), ab_analysis.py (98 comparisons),
experiment_planner.py (test price/timing/capacity from visible quotes), benchmarks.py (peer comparability), fixed_options.py (overlapping fixed bookings),
analysis.py (`analyze_case(ev, decision) -> CaseAnalysis`), 4 new CaseTools tools. metrics.evaluate_group gained `delivery_ids`.

## Findings that corrected earlier assumptions
* ab_tests: 98 comparisons / 210 rows = 84 two-row comparisons + 14 three-row comparisons (one arm spans two deliveries, pooled). Each comparison belongs to exactly one case; none is a peer comparison.
* ab_tests design text is free text (`changed_element`, `held_fixed`); element tags are regex-parsed. Isolated element credit: 38 isolated vs 48 full-variant (with 12 pending) across all 98.
* No scored question restricts to a cohort or date window (regex audit of 537 questions: only "reference delivery" analysis-only mentions, 57). The reusable delivery-selection interface is `evaluate_group(delivery_ids=, date_from=, date_to=)`, used by A/B arms. Allocator/validator keep pooling all visible deliveries of an (ad, scope) pair because no question demands otherwise.
* Test price/timing terms live in 3 quote families in ad_limits text (media floor + setup + capacity + delivery/review days; clearance-start quote; Standard/Accelerated slots) plus question-stated "$X per arm [+ setup fee]". Result date = start + ceil(required/per_day) + review days, start = day 0 (stated in the quote text).

## Assets (actual inspection)
88 unique files referenced (60 JPG, 28 MP4; 84 distinct SHA-256; 23.4 MB), 0 missing, 0 unreadable. 8 text-only ads, 6 multi-media ads, 3 ads with no copy. Method: filesystem, SHA-256, Pillow size, MP4 `mvhd` duration (stdlib). No ffmpeg/OpenCV. **No visual interpretation, OCR or audio analysis is performed**; `visual_content` is "not_analyzed" for every asset. No assistant-written annotations stored.

## Sample diagnostics (fixtures are never read at runtime)
Intent: our strict explicit-request detector agrees with the fixtures on all 37 for proposed-test (7/7) and analyzed-comparison (2/2); creative recs generated only where fixtures have them (7/7 ad IDs match).
Creative `reference`: 2 exact (case_01 "00:03–00:04", case_34 "00:04–00:07.8" derived from segment data), 3 differ (case_32/636/637: fixtures cite a specific copy sentence or still description; we cite a different copy line or no visual detail — semantic difference, not a bug; image details are unavailable to us).
Priced proposals: 2/2 match on estimated_cost_usd, available_for_test_usd, fits_budget. Analyzed comparisons ab-test_01 / ab-test_32: arm metrics reproduce the fixture numbers ($6 vs $9, 12% vs 4%; $2 vs $3 each).
Not generated: the fixtures' rich `decision_rule`/`finding` prose differs in wording; evidence_refs detail text differs.

## 500 scored cases
No errors, no validator rejections, deterministic (two runs equal), ~0.8 s per pass. wants: test 77, creative 79, completed 36, peer 57. Generated: 79 creative recs, 34 analyzed comparisons (0 invalid), 77 proposed tests (16 priced: 10 fit budget, 6 do not; 6 deadline-checked: 5 fit, 1 not). 0 unsupported proposals after the single-line-copy fallback.
Warnings: NO_VISIBLE_TEST_PRICE 44 (cost fields omitted, never assumed free), VIDEO_WITHOUT_VISIBLE_SEGMENT_METRICS 10, NO_SUPPORTED_CREATIVE_RECOMMENDATION 9→0 after fallback, NO_VISIBLE_COMPLETED_COMPARISON 2.
Citation check: every evidence_ref/creative source_id resolves to an id visible to its case at as_of (0 invalid; the first run's 126 were a script bug using event="*", and 12 were the pseudo-id `request.question`, now the case_id). Budget/test checks: fits_budget == cost <= unallocated and available == unallocated for all priced proposals (0 violations). 14 completed-comparison rows pooled; 12 comparisons inconclusive-pending in the full set.

## Phase 3 risks revisited
* no_cap_evidence: no official statement that a missing cap means unrestricted; the problem statement says client scopes "carry eligibility and spend limits", so NULL is treated as unknown. Sensitivity (not applied): 22 scored cases / 30 pairs are excluded only for this reason; 14 holds would change, 5 allocated cases would absorb leftover budget. Conservative default kept (11 holds before; unchanged).
* Bundle cases (case_293, case_442): previously a divisible-allocation fallback (58/62) contradicted the fixed options. Now solved exactly by `fixed_options.solve`: Seattle video + Boston text ($60+$60, projected 20 orders, combined projected uninstall rate 4/40 = 10% passes `<=10` on equality); the overlapping bundle (17) loses. All projections are labelled projected.
* remaining_capacity: positive values are still warnings (unit unverified); zero excludes (17 pairs).
* Qualitative restrictions: 9 funded pairs carry placement-content requirements (cropped render, one image, footage content). These cannot be verified without visual analysis; they stay warnings. Official docs state no rule that withholds funding for them. case_236's "motion inventory paused" pair is a text-only ad, so it satisfies the text placement.
* `no_cap_evidence` and restriction handling are NOT changed to spend more money.

## Known limitations
Creative edits are hypotheses derived from copy lines and measured segment CTA rates, not visual understanding. Fixture creative references that cite visuals cannot be matched. A/B `varied` strings are parsed tags, not prose. Peer comparability requires exact audience text equality, so almost no peer is "comparable" (reported as idea-only). Cohort/window restricted allocation is not needed by any scored question but not exercised. `new_creative_brief` (5 cases) gives no scene/visual brief.
