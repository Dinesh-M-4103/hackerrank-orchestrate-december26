# DATA AUDIT (read-only, 2026-12-12)

All SQLite opened with `mode=ro`. Scripts were temporary (scratchpad), nothing in dataset modified. Git working tree was clean at start (branch `feature/hackathon`, HEAD 44cc3a7). No .gitignore exists.

## Requests
- marketing_requests.csv: 500 rows, 30 campaigns, as_of 2026-01-13..2026-12-20, decision_deadline = as_of + 2/3/4 days (98/290/112), budget 120-215 USD.
- sample_marketing_requests.csv: 37 rows; sample_output.csv: 37 worked plans. IDs disjoint from scored (sample ids e.g. case_01..case_637 range; scored e.g. case_100..). Same case_id never appears in both.
- Objectives: cost_per_outcome 418, net_value 52 (uses outcome_value_usd / incentive_cost_usd, mostly blank), max_confirmed_outcomes 30. Operators: `<=` 490, `>=` 10 (share metrics, e.g. approved_poster_share_of_qr_entries >= 88).
- Question keywords (scored): "completed" 76, "propose" 68, "timestamp" 30, peer 19, test price/fee/per arm 14, brief 5, pending 3, language 2. Questions are bespoke natural language per case (they carry the key instruction: e.g. which cohort counts, which market is closed, whether to propose a test).
- Samples include budget 0 (cases already assigned; expected allocations `[]`, unallocated 0) and cases where nothing is supported (case_13: hold, unallocated 200).

## Tables (rows)
| DB.table | rows | key |
|---|---|---|
| ads.ads | 221 (207 campaign, 14 peer; 30 campaigns + 10 peer campaign ids) | ad_id PK |
| case_scopes.case_scopes | 1239 (45 with case_id NULL = peer/benchmark scopes; 468 eligible=0, 726 eligible=1) | scope_id PK; case_id covers 537 = 500 scored + 37 sample, nothing extra |
| delivery_report.delivery_report | 2155, dates 2025-02-18..2026-12-09, 221 ads, 1236 scopes | delivery_id PK; FK scope_id, ad_id |
| outcome_reports.outcome_reports | 4571 (stage funnel/outcome) | report_id PK; UNIQUE(delivery_id,event,reported_on) |
| secondary_reports.secondary_reports | 2193 | UNIQUE(delivery_id,metric,reported_on) |
| ad_limits.ad_limits | 792 | limit_id PK; FK scope_id, ad_id |
| ab_tests.ab_tests | 210 rows, 98 comparisons, exactly 2 arms each | PK(comparison_id,arm_id,delivery_id) |
| video_segment_metrics | 594 rows, 270 deliveries, max end 35800 ms | segment_report_id PK |

Join chain: request.case_id -> case_scopes.scope_id -> delivery_report.scope_id -> delivery_id -> outcome_reports / secondary_reports / video_segment_metrics / ab_tests; delivery.ad_id -> ads; ad_limits by (scope_id, ad_id). Brief via campaign_id -> campaign_briefs/<brand>.md (campaign_id inside the md; filename is brand slug, so a campaign_id->file map must be parsed from the md header, e.g. stripe.md = campaign_23).

Referential integrity: 0 orphans (delivery->scope, delivery->ad, outcome/secondary/video/ab -> delivery, limits -> scope/ad). All 500 scored cases have deliveries (1584 deliveries across scored cases). 14 peer ads all have deliveries; every ad has a delivery.
Indexes: only autoindexes (PK/UNIQUE). Tables are small; load to memory, no perf problem.

## Column semantics / metric definitions
- delivery: impressions, clicks, interactions (non-null for all rows), video_starts (null for 903 rows without video), spend_usd. No zero-impression rows, no clicks>impressions, no zero-spend rows. 10 duplicate (ad,scope,date) groups to inspect.
- outcome_reports: `stage=funnel` (e.g. outbound_click, guide_form_submitted, featured_units_ordered) vs `stage=outcome` (qualifying events; event string equals request.success_event, verified all 500 map). `count` NULL with `settles_on` set = pending (62 rows); count 0 = measured zero (40 rows). `measurement_definition` text states what is counted (e.g. "Qualification review still open for this cohort."; peer rows say e.g. "One paid Garmin unit fulfilled before the promised date.") -> must compare to the case's success_event before using peer data as a benchmark. 167 (delivery,event) pairs have multiple reports on different reported_on (revisions/maturation): use latest with reported_on <= as_of.
- secondary_reports: numerator/denominator/window_days (2-7) per delivery & metric; rate = num/den*100. numerator NULL with settles_on = pending (77 rows); 25 rows with denominator < 10 (small sample caution); denominator 0 never occurs. Every request.secondary_metric exists in this table.
- ad_limits: `max_spend_usd` and/or `remaining_capacity` (all 792 have max_spend, capacity mostly NULL), `effective_on`, `reported_on`, free-text `reason`. Reasons include supersession ("Earlier provisional ... The signed quote supersedes it", "Revised placement clearance after next inventory check"), zero caps for creative naming another market's parlour, creative constraints ("only cleared render is top 76% of image height", "Seattle mobile video clearance. Keep the app order-ahead message ..."), "Motion inventory is paused" (text-only). Reasons are policy text the agent must read, not only numbers.
- case_scopes: country/region/audience/platform/channel/device/os/language/age_band; `eligible` 0/1 and `max_spend_usd` (NULL for ineligible and NULL-case scopes; 593 NULL).
- ab_tests: per row assignment_method, changed_element, held_fixed text, reported_on; arm_id arm_01/arm_02 inside each comparison; arms may span several deliveries (pool). Text identifies treatment vs control.
- video_segment_metrics: segment_start_ms/end_ms measured from start of the linked original video, playbacks_at_start/end, cta_clicks; CTA clicks per 100 playbacks derivable (sample case_34: 29 clicks/549 starts = 5.28 vs 0.71).

## Temporal leakage (critical)
Over scored cases: deliveries after as_of: 0. Outcome report rows with reported_on > as_of: 54 of 3429; outcome rows pending at as_of (settles_on set and reported_on <= as_of): 62; secondary reports after as_of: 11 of 1578; ad_limits reported_on > as_of: 116 of 782, effective_on > as_of: 184. So filtering by reported_on/effective_on <= as_of is mandatory and non-trivial. Pending items settle after as_of; samples show "report lands Jan 20 / Jan 23, a day after the deadline" (settles_on vs decision_deadline).

## Media
- 60 jpg + 28 mp4 under dataset/media (39 brand dirs, including peer brands without a campaign brief, e.g. anker-soundcore, best-buy, dunkin). [Phase 2 correction: Phase 1 said 33 dirs; actual count is 39.]
- `ads.media_path`: a single path, OR multiple newline-separated paths (carousel: chagee x6, dailyobjects ..., up to 8 images), OR empty (8 campaign ads: ad_12,58,59,60,61,62,162,163 => text-only). A naive existence check reports 6 false "missing" files; split on newline first. [Phase 2: verified after splitting: every referenced file exists (`Store.missing_media() == []`) and all paths stay inside the dataset root.]
- 3 ads have null/empty copy (ad_36, ad_115, ad_116).
- No ffmpeg/ffprobe on PATH. Pillow 13.0.0 present. Video frame extraction would need opencv-python/imageio-ffmpeg or similar (needs approval to install).
- Creative-file details for video timestamps are mostly obtainable from video_segment_metrics plus ad_limits text and A/B text; actual visual inspection is only needed for cited moments.

## Quality issues / edge cases
1. Pending data (NULL counts) must map to status `pending` and meets_limit null; never impute.
2. Revised/superseded limits and quotes; choose the one effective/reported by as_of and honour supersession text.
3. Scopes with eligible=0 and scope caps; creative that names another market's location (zero cap).
4. "City name alone gives wrong answer" (audience/language/device mismatch between delivery scope and request).
5. Different measurement definitions across peer/own events.
6. Budget 0 cases; net_value objective with blank value/incentive.
7. 25 secondary reports with denominator < 10 (rate noise).
8. Dup (ad,scope,date) deliveries; multiple outcome revisions.
9. Currency: all USD (spend_usd, allocation_usd). Rates are percent.
10. Text encoding: data has non-ASCII (smart quotes, emoji, en-dash in age band "25–44"); open files as UTF-8 (cp1252 console crashes on print; use `-X utf8`).


## Phase 2 additions and corrections (verified with code, see PHASE_02_VALIDATION.md)
- Correction: `ad_limits.remaining_capacity` is non-NULL in only 18 of 792 rows (Phase 1 wrote "mostly NULL"; precise figure added). 263 distinct reason strings; every record also carries `max_spend_usd` (0 allowed, 29 zero).
- Correction: 80 of 726 eligible scopes have NULL `max_spend_usd` (scope cap unknown); no ineligible scope carries a cap.
- Correction: Phase 1's 11 late secondary rows counted funding scopes only. Peer scopes are shared by all cases of a campaign and add 44 more case-level counts; peer outcome rows after as_of: 0.
- New: peer scopes (case_id NULL, 45 of them) each deliver only peer-source ads of ONE campaign; they are attached to a case by campaign_id and are benchmark-only. No funding scope contains an ad from another campaign (0 cross-campaign deliveries).
- New: pending reports may carry a denominator (secondary numerator NULL, denominator non-NULL, e.g. 28).
- New: 16 of 54 net_value requests have a blank `outcome_value_usd`; their per-order value is published as "Signed account finance terms ... Contribution is $X per qualifying order ... before the per-order incentive" inside ad_limits.reason for specific (scope, ad) pairs (20 records), next to decoy "Next-cycle finance revision ... Not approved for the current booking" records. 10 requests state an `incentive_cost_usd` (all net_value).
- New: reason texts also carry indivisible block bookings ("$131 total ... No partial placement"), test terms (media floor per arm, one-time readout setup, roster availability), creative clearance rules, local non-transferable capacity, and forward-looking "next release" records.
- New: briefs share a fixed layout (title, `**Campaign ID**`, goal, Primary metric, Qualifying outcome, Total budget, Testing allowance, Decision deadline); all 30 parse and all request campaign ids resolve.
- New: 62 (P,M) and 69 (P,M) outcome/secondary revision chains show pending reports being replaced by later measured reports; one secondary chain is (M,P,M).
