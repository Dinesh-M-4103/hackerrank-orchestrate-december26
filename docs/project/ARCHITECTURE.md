# ARCHITECTURE (proposed, Phase 1)

## Decision summary
Hybrid, deterministic-first agent: a Python rule/optimisation core computes every number, applies every constraint and builds the structured JSON; an LLM (optional, behind an interface) only (a) classifies the free-text `question` into a structured "intent" when regex rules are uncertain, (b) reads creative media/limit-text for qualitative facts, (c) drafts rationale / creative brief text from verified facts. A pure-deterministic fallback template path must exist so the full 500-row run works offline and reproducibly.

Why: scoring (RM) checks eligibility, budget reconciliation, objective/limit support, metric correctness and citations. These are arithmetic and filtering problems where an LLM adds error. Language models add value for per-case instructions in prose (which cohort counts, which market is closed, what to test) and creative text. Explainable in interview: "numbers from code, words from model, every claim cited by record ID".

Alternatives considered
1. LLM-only agent with SQL tools: highest flexibility, but numeric errors, 500 x multi-step tool loops (cost, nondeterminism), hard to evaluate. Rejected as primary.
2. Pure rules/regex: reproducible and free, but the 500 bespoke questions contain many instruction variants (closed market, pending report, test price, deadline); rules will miss some. Used as base; LLM covers the gap only if approved.
3. Hybrid (chosen). Runtime model optional; decision logic must not depend on it for correctness of numbers.

## Components / data flow
```
request row
 -> RequestParser (structured fields + QuestionIntent: flags like wants_test, wants_video_timestamp,
                   closed_markets, count_rule, test_price, review_date; regex first, LLM fallback)
 -> EvidenceStore (loads all SQLite once; as_of filter applied at read time)  [Phase 2]
      scopes(case), deliveries, latest outcome/secondary per (delivery,metric) with reported_on<=as_of,
      pending detection (count NULL + settles_on), ad_limits effective & reported <= as_of (+supersession),
      ab arms, video segments, ads, brief
 -> MetricEngine (cost_per_outcome, rate = num/den, status confirmed/pending/partial_window/unavailable,
                  secondary check with operator, net_value, pooling of multi-delivery arms)  [Phase 2]
 -> Allocator (eligible scope x ad candidates; keep only primary-best that meets limit; cap by min(scope cap,
               ad limit, remaining budget); greedy/LP by marginal cost-per-outcome; leave rest unallocated;
               sum<=budget exactly; integer-dollar or cent rounding)  [Phase 3]
 -> ComparisonAnalyzer (analyzed A/B from ab_tests; proposed test with arms/varied/held_fixed/decision_rule,
                        cost = media per arm + fees vs budget left, timing = delivery + report windows)  [Phase 4]
 -> CreativeAnalyzer (copy lines, image details, video timestamps from video_segment_metrics; multimodal LLM
                      only when a visual fact is required and cited)  [Phase 4]
 -> NarrativeWriter (rationale, briefs; templated fallback; LLM optional)  [Phase 5]
 -> OutputBuilder + Validator (schema, budget sum, source_id existence, as_of leakage check, compact JSON) [Phase 5]
 -> output.csv + per-case trace JSONL (tool calls, records retrieved) 
 -> Evaluator (independent re-derivation + checks) -> evaluation.md, usage_report.md [Phase 6]
```

## Proposed layout (inside `code/`, zip root)
```
code/main.py                 # CLI: python code/main.py [--requests ..] [--out output.csv] [--no-llm]
code/agent/{store.py,metrics.py,allocator.py,compare.py,creative.py,intent.py,narrative.py,output.py,llm.py,tools.py}
code/prompts/                # prompt templates
code/evaluation/{main.py,evaluation.md,usage_report.md}
code/traces/                 # scored agent traces (one JSONL per run)
code/tests/                  # sample-based unit tests
code/requirements.txt, README.md, .env.example
```
Dependencies: stdlib (sqlite3, csv, json) + optional anthropic SDK; pandas/numpy not required. Pillow already installed.

## Algorithms
- Evidence time filter: latest report per key with reported_on <= as_of; ad_limits: effective_on <= as_of and reported_on <= as_of, later reported supersedes earlier for the same (scope, ad); NULL counts => pending.
- Metrics: cost_per_outcome = spend / outcomes (pool by summing spend and counts across deliveries of same ad+scope); rate % = num/den*100; limit test with operator (<= or >=); net_value = outcomes*outcome_value - spend - outcomes*incentive; max_confirmed_outcomes = maximise outcomes subject to constraints.
- Allocation: candidates = (ad, scope) pairs with eligible scope, ad limit > 0, secondary meets_limit == true (not null), status confirmed. Rank by objective; fill best first up to cap (min of scope cap, ad_limit cap), then next; budget remainder unallocated; hold everything if nothing qualifies. Small n so exact enumeration/LP via scipy (already installed) is feasible; greedy is likely sufficient. Validate against the 37 sample plans (not hardcoding).
- Tolerances: "max tolerable late orders under the limit" = floor(limit*den/100) type calculations done in code.
- Tests: required media per arm x 2 + fees vs (budget - rollout allocations); settle date = start + delivery days + report window <= deadline/review date.

## Model usage strategy
- Runtime model not yet chosen; none is provided or required by the repo and no credential is present (ANTHROPIC/OPENAI env vars unset). Needs user decision before Phase 5 (see PROJECT_STATUS open questions).
- Calls batched per case with deterministic facts passed in; temperature 0; response cache keyed on prompt hash (on disk) so reruns are reproducible and cheap; every call logged for usage_report (calls, input/output tokens, cost). If no LLM: usage_report states 0 calls honestly.
- Multimodal: only for cases whose question demands a visual/timestamp fact; frames sampled around timestamps from video_segment_metrics. Needs a frame extractor (opencv or imageio-ffmpeg; not installed).

## Error handling / reproducibility
- Fail loudly on schema or integrity problems; per-case exceptions produce a logged error and a conservative "hold" plan flagged in the trace (never silent drop); the run summary lists them.
- Deterministic sort orders, fixed seeds, no wall-clock in outputs; relative paths; read-only DB; `--no-llm` run bit-identical.
- Secrets only via env vars; `.env.example` with no values.
- Reproducibility outside Antigravity: plain Python 3.12 + requirements.txt, single command.

## Trade-offs
- Fidelity vs coverage of question variants (rules vs LLM intent); mitigated by intent flags tested on all 537 questions for unparsed leftovers.
- Heuristic rationale quality vs cost; use templates with fact slots, LLM polishing only if approved.
- Without scoring weights we optimise broadly: validity > metric correctness > allocation > citations > narrative.


---
# Phase 2 public interfaces (implemented, `code/agent/`)

Import root is `code/` (`from agent.store import Store`). Python 3.12, stdlib only. Modules: `config.py` (paths; dataset dir = explicit arg > env `ORCHESTRATE_DATASET_DIR` > `<repo>/dataset`, never cwd), `records.py` (frozen dataclasses, `MetricStatus`, `ScopeKind`, `ScopeView`, errors), `store.py`, `evidence.py`, `metrics.py`, `policy.py`, `tools.py`, `intent.py`, `reconcile.py` (fixture comparison only). Tests: `code/tests/` (unittest). Report: `code/scripts/phase2_validate.py`.

## Store (no case / as_of semantics)
- `Store.from_dataset(dataset_directory: str|Path|None = None, *, load_requests_csv: bool = True) -> Store` (opens each DB `mode=ro`, validates required columns, parses briefs by embedded campaign id, loads sample then scored requests into `store.requests: dict[case_id, Request]`; `Request.source` is "sample"|"scored").
- `Store(tables: Tables, dataset: Path|None)` for synthetic fixtures. Indexes: `ads, scopes, deliveries, briefs, requests, scopes_by_case, deliveries_by_scope, outcomes_by_delivery, secondary_by_delivery, limits_by_scope, ab_by_comparison, video_by_delivery, ads_by_campaign, peer_scopes_by_campaign`.
- `store.case(case_id | Request) -> CaseEvidence`; `store.request(case_id)`; `store.resolve_media(ad) -> list[Path]` (rejects paths leaving the dataset root); `store.missing_media() -> list[(ad_id, rel_path)]`.
- Helpers: `inspect_schema(dataset)`, `load_requests(csv, source)`, `parse_brief(path, dataset)`, `parse_media_paths(raw)`.

## CaseEvidence (the only place as_of / campaign rules are enforced)
`ev.request, ev.as_of, ev.case_id, ev.campaign_id`; `ev.brief() -> Brief`; `ev.ads(source=None)`, `ev.ad(ad_id)`; `ev.scope_views(kind=None) -> list[ScopeView]` (`.scope`, `.kind` FUNDING|PEER, `.fundable` = FUNDING and eligible==1); `ev.scope_view(id)`, `ev.fundable_scope_ids()`; `ev.deliveries(scope_id=None, ad_id=None, date_from=None, date_to=None)`; `ev.delivery(id)`; `ev.outcomes(delivery_id=None, scope_id=None, ad_id=None, event=None, stage=None) -> list[OutcomeObservation]`; `ev.success_outcomes(...)`; `ev.secondary(..., metric=None) -> list[SecondaryObservation]`; `ev.request_secondary(...)`; `ev.limits(scope_id=None, ad_id=None) -> list[AdLimit]` (applicable only); `ev.announced_limits(...)` (internal audit only); `ev.ab_comparisons(comparison_id=None) -> list[AbComparisonView]` (`.rows`, `.complete`); `ev.video_segments(delivery_id=None, ad_id=None)`; `ev.temporal_exclusions() -> dict[str,int]` (counts only); `ev.all_visible_dates()` (leakage audit).
Observation fields: `status: MetricStatus` (CONFIRMED / PENDING / UNAVAILABLE), `count` or `numerator`/`denominator`/`window_days`, `report` (current revision), `revisions` (all visible, ascending), `settle_date_passed_unreported`, `source_id`.
Errors (all `EvidenceError`): `UnknownRecordError` (no such id), `CrossCaseAccessError` (id exists but outside this case/campaign), `NotVisibleError` (delivery after as_of; deliberately uninformative).

## Metrics (`metrics.py`, exact Decimal/Fraction)
`pool_outcomes(deliveries, observations_for_one_event) -> PooledOutcomes`; `primary_metric(objective, pooled, *, outcome_value_usd=None, incentive_cost_usd=None) -> MetricResult`; `secondary_metric(name, observations, operator, limit_pct, *, expected_deliveries=None, small_sample_threshold=20) -> SecondaryResult`; `evaluate_group(ev, *, ad_id=None, scope_id=None, date_from=None, date_to=None) -> GroupMetrics`; `evaluate_all_groups(ev) -> list[GroupMetrics]` (every visible (ad, scope), includes peer groups); helpers `rate_meets_limit(num, den, op, limit_pct) -> bool|None`, `compare_limit`, `max_tolerable_events(den, limit_pct)`, `margin_pp(value_pct, op, limit_pct)`, `round_output` (half-even, 2dp), `as_json_number`.
`MetricResult`: `name, unit, value (Decimal|None), status, inputs (formula inputs), source_ids, warnings, sample_size; to_json()` -> `{"name","value","unit","status"}`. `SecondaryResult`: adds `operator, limit, meets_limit, numerator, denominator, n_deliveries, window_days; to_json()`. `GroupMetrics.to_json()` -> `{spend_usd, qualifying_outcomes, primary, secondary}` (the decision_metrics_json item minus the ad/scope envelope).
Statuses: group CONFIRMED only if every delivery has a confirmed report; any PENDING -> PENDING with value None (provisional value kept in `inputs`); no report / zero outcomes / zero denominator / missing net_value value -> UNAVAILABLE (value None, meets_limit None). Formulas: cost_per_outcome = spend/outcomes; max_confirmed_outcomes = outcomes (unit "count"); net_value = outcomes*(value - incentive or 0) - spend where value = request.outcome_value_usd, else the signed approved finance term for that (scope, ad); rate % = 100*sum(num)/sum(den); limit checks exact, equality passes for <= and >=.

## Policy (`policy.py`)
`resolve_limit(ev, scope_id, ad_id, *, include_announced=False) -> ResolvedLimit`; `resolve_all_limits(ev) -> dict[(scope, ad), ResolvedLimit]`; `resolve_rules(scope, ad, visible, announced=())` (pure). `ResolvedLimit`: `status` (RESOLVED | ZERO_CAP | CONFLICT | NO_VISIBLE_LIMIT), `cap_usd` (effective cap), `conservative_cap_usd` (min of active caps), `remaining_capacity`, `active`, `superseded` (rule, superseded_by, basis, inferred), `qualitative` (rules with creative/test/booking/capacity/market text), `flags`, `conflicts`, `needs_conservative_handling`, `source_ids`. Rules: (0) text "not approved" -> never applicable; (1) explicit "supersed*" text is superseded only if a visible signed non-provisional record reported on/after exists, else flagged `explicit_supersession_unresolved` and kept active; (2) provisional/preliminary/earlier/unsigned labels are dropped (flag `inferred_supersession`) only when a strictly later non-provisional record exists, else flagged `provisional_only`; (3) remaining active caps that disagree -> CONFLICT (cap None, `conservative_cap_usd` = min); equal caps are not summed; newest is NOT assumed to win. Absence of any applicable ad limit = NO_VISIBLE_LIMIT = UNKNOWN (not unrestricted). The ad cap is separate from the scope cap (`Scope.max_spend_usd`, NULL for 80 eligible scopes); Phase 3 must apply the minimum of all known caps. Finance terms: `finance_terms(ev, scope, ad)`, `applicable_finance_term(ev, scope, ad) -> (FinanceTerm|None, reasons)`.

## Tools (`tools.py`)
`CaseTools(store, case_id, trace: TraceRecorder|None)`; `tools.call(name, **kwargs)` or direct methods `get_request, get_brief, get_scopes(kind), get_deliveries(scope_id, ad_id, date_from, date_to), get_outcomes(delivery_id, scope_id, ad_id, event, include_revisions)` (event defaults to request.success_event, `"*"` = all), `get_secondary(..., metric)` (defaults to request.secondary_metric, `"*"` = all), `get_limits(scope_id, ad_id)`, `get_ab_test(comparison_id)`, `get_video_segments(delivery_id, ad_id)` (adds `cta_clicks_per_100_playbacks_at_start`), `get_ad(ad_id)`, `get_metrics(ad_id, scope_id)`. `CaseTools.specs()` / `TOOL_SPECS` list name, description, parameters for Phase 5 registration. Envelope: `{"tool","case_id","as_of","status":"ok|empty|error","count","source_ids":[sorted],"data","error"}`; tools never raise (bad ids/args -> status error + trace). `TraceRecorder.events` / `.write_jsonl(path)`: `{seq, case_id, tool, args(sanitised; secret-like keys redacted), status, result_count, source_ids, error}`; no payloads. `dumps(obj)` = compact sorted-key JSON with `allow_nan=False`; `jsonable` rejects NaN/Infinity.
Example: `t = CaseTools(Store.from_dataset(), "case_01"); t.get_metrics(ad_id="ad_13", scope_id="scope_110")["data"]["primary"] -> {"name":"cost_per_outcome","value":6.0,"unit":"USD","status":"confirmed",...}`.

## Intent (`intent.py`)
`parse_intent(question, *, as_of=None, regions=()) -> Intent`, `intent_for_case(ev)`. Fields: `sentences, matches (category, sentence_index, start, end, text), categories, unknown_sentences, weak_sentences, money (amount, sentence_index, context), percents, ids, dates, windows, timestamps, regions_mentioned, closed_hints, ambiguous, fully_recognised`. Structured request fields remain authoritative.

## Phase 3 interfaces
`question_constraints.parse_directives(question, as_of) -> Directives`; `candidates.build_candidates(ev, directives) -> CandidateSet`;
`allocation_constraints.build_groups/is_laminar`; `allocator.allocate(cands, budget, directives, objective) -> AllocationResult`;
`validator.validate_allocations(ev, [(ad, scope, Decimal)], unallocated, directives) -> list[Violation]`; `decision.allocate_case(ev) -> AllocationDecision` (`.to_json()`).

## Phase 4 interfaces
`stats.{Proportion,wilson,newcombe_diff_ci,describe}`; `creative.{profile_ad,observe_asset,segment_observations,language_compatibility}`;
`ab_analysis.{analyze_all,analyze_comparison}` -> `ComparisonAnalysis.submission()`; `experiment_planner.{choose,assess,visible_quotes,question_deadline}` -> `Feasibility.submission_fields()`;
`benchmarks.peer_benchmarks(ev)`; `fixed_options.{parse_options,solve}` (used by decision.allocate_case); `analysis.analyze_case(ev, decision) -> CaseAnalysis`.
Tools added: get_creative_profile, get_ab_analysis, get_test_terms, get_peer_benchmarks.

## Phase 5 status
Done. `runner.run_case(store, case_id, prose=None, usage=None) -> CaseResult` (tools -> allocate -> independent validate -> analyze -> rationale -> serialize -> schema/citation/reconcile checks; failures are visible, never empty rows). `run_batch` loads the store once, writes JSONL traces. `serialize.build_row/write_csv(rows, path)` (atomic), `schema.check_row/check_file`, `verify.verify_csv(path, store)`, `rationale.compose`, `prose.refine` (optional, validated, falls back). CLI: `code/main.py` (see `code/README.md`).

## Phase 6 status
Evaluator (`code/evaluation/`): `raw.Raw` reads the 8 SQLite files independently of `agent/`; `checks.check_case(raw, case_id, row, trace_events, engine_problems)` returns `Finding(severity fail|warn|unverified, code, detail)`; `main.evaluate(...)` yields one verdict per expected case plus file-level findings; reports `evaluation.md`, `usage_report.md`, optional JSON. `agent/media_facts.probe(path)` gives geometry/container facts only. Peer-idea creative recs and readable fixed-option rationale were added in `analysis.py` / `rationale.py`.
