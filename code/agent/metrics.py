"""Pure, typed metric functions (exact Decimal / Fraction arithmetic) plus thin glue to evidence views.

Formulas (verification status in docs/project/PHASE_02_VALIDATION.md):
* cost_per_outcome = spend / qualifying outcomes             [verified on samples, USD]
* net_value        = outcomes * (outcome_value_usd - incentive_cost_usd or 0) - spend    [outcome_value part
                     verified on samples case_12 / case_27; incentive term is INFERRED - no sample has an incentive]
* max_confirmed_outcomes = count of confirmed qualifying outcomes          [verified on sample case_03]
* secondary rate (percent) = 100 * pooled numerator / pooled denominator  [verified on samples]
Counts and denominators are pooled (summed) before any rate is formed; spend is summed once per delivery row.
Limit checks are exact (Fraction) - boundary equality passes for both <= and >=; no rounding before comparing.
Display rounding: ROUND_HALF_EVEN to 2 decimals (matches all 10 exact-half cases in the sample fixtures, e.g.
41/8 = 5.125 -> 5.12; half-up would give 5.13), applied only in `as_json_number`.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal
from fractions import Fraction
from typing import Any, Iterable, Optional, Sequence

from . import config
from .records import Delivery, MetricStatus, Request
from .evidence import CaseEvidence, OutcomeObservation, SecondaryObservation
from .policy import applicable_finance_term

ZERO = Decimal(0)
HUNDRED = Decimal(100)
_CENTS = Decimal("0.01")


# --------------------------------------------------------------------------- number helpers
def round_output(value: Decimal, places: int = 2) -> Decimal:
    """Output rounding: half-to-even on the exact Decimal (inferred from the sample fixtures, see module doc)."""
    return value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_EVEN)


def as_json_number(value: Optional[Decimal], *, integer: bool = False) -> Optional[float | int]:
    """JSON-safe number: None stays None (JSON null); Decimal -> int (count metrics) or float rounded half-up to 2dp.
    Never returns NaN/Infinity."""
    if value is None:
        return None
    if integer and value == value.to_integral_value():
        return int(value)
    r = round_output(value, 2)
    return float(r)


def _frac(d: Decimal) -> Fraction:
    return Fraction(d)


def compare_limit(operator: str, value: Fraction, limit: Fraction) -> bool:
    if operator == "<=":
        return value <= limit
    if operator == ">=":
        return value >= limit
    raise ValueError(f"unsupported operator {operator!r}")


def rate_meets_limit(numerator: int, denominator: int, operator: str, limit_pct: Decimal) -> Optional[bool]:
    """Exact check of 100*num/den <op> limit. None when the denominator is 0 (rate undefined)."""
    if denominator <= 0:
        return None
    return compare_limit(operator, Fraction(100 * numerator, denominator), _frac(limit_pct))


def max_tolerable_events(denominator: int, limit_pct: Decimal) -> int:
    """Largest numerator n with 100*n/denominator <= limit_pct (for a '<=' limit)."""
    if denominator < 0:
        raise ValueError("denominator must be >= 0")
    return math.floor(_frac(limit_pct) * denominator / 100)


def margin_pp(value_pct: Decimal, operator: str, limit_pct: Decimal) -> Decimal:
    """Percentage-point cushion to the limit: positive = inside the limit. (limit - value) for <=, (value - limit) for >=."""
    return (limit_pct - value_pct) if operator == "<=" else (value_pct - limit_pct)


# --------------------------------------------------------------------------- result types
@dataclass(frozen=True)
class MetricResult:
    name: str
    unit: str
    value: Optional[Decimal]  # exact; None when pending / unavailable
    status: MetricStatus
    inputs: dict[str, Any]
    source_ids: tuple[str, ...]
    warnings: tuple[str, ...] = ()
    sample_size: Optional[int] = None  # qualifying outcomes pooled

    def to_json(self) -> dict[str, Any]:
        return {"name": self.name, "value": as_json_number(self.value, integer=(self.unit == "count")),
                "unit": self.unit, "status": self.status.value}


@dataclass(frozen=True)
class SecondaryResult:
    name: str
    unit: str  # "percent"
    value: Optional[Decimal]
    status: MetricStatus
    operator: str
    limit: Decimal
    meets_limit: Optional[bool]
    numerator: Optional[int]  # pooled over confirmed deliveries (None when none confirmed)
    denominator: Optional[int]
    n_deliveries: int
    source_ids: tuple[str, ...]
    window_days: tuple[int, ...]
    warnings: tuple[str, ...] = ()

    @property
    def sample_size(self) -> Optional[int]:
        return self.denominator

    def to_json(self) -> dict[str, Any]:
        return {"name": self.name, "value": as_json_number(self.value), "unit": self.unit,
                "status": self.status.value, "operator": self.operator, "limit": as_json_number(self.limit),
                "meets_limit": self.meets_limit}


# --------------------------------------------------------------------------- pooling
def _pool_status(n_total: int, n_confirmed: int, n_pending: int) -> MetricStatus:
    if n_total == 0:
        return MetricStatus.UNAVAILABLE
    if n_confirmed == n_total:
        return MetricStatus.CONFIRMED
    if n_pending > 0:
        return MetricStatus.PENDING  # includes mixes of confirmed + pending: value withheld, provisional kept in inputs
    return MetricStatus.UNAVAILABLE


@dataclass(frozen=True)
class PooledOutcomes:
    n_deliveries: int
    spend_total: Decimal  # every delivery row counted exactly once
    spend_confirmed: Decimal  # spend of deliveries whose outcome report is confirmed
    outcomes_confirmed: int
    n_confirmed: int
    n_pending: int
    n_missing: int  # deliveries with no visible report for the event
    status: MetricStatus
    source_ids: tuple[str, ...]
    settle_passed_unreported: int


def pool_outcomes(deliveries: Sequence[Delivery], observations: Iterable[OutcomeObservation]) -> PooledOutcomes:
    """`observations` must be for ONE event. Each delivery contributes its spend once, regardless of how many
    observations / revisions exist."""
    by_delivery: dict[str, OutcomeObservation] = {}
    for o in observations:
        if o.delivery_id in by_delivery:
            raise ValueError(f"multiple observations for delivery {o.delivery_id}; pass one event only")
        by_delivery[o.delivery_id] = o
    seen: set[str] = set()
    spend_total = spend_conf = ZERO
    outcomes = n_conf = n_pend = n_missing = passed = 0
    sources: list[str] = []
    for d in deliveries:
        if d.delivery_id in seen:
            raise ValueError(f"delivery {d.delivery_id} passed twice")
        seen.add(d.delivery_id)
        spend_total += d.spend_usd
        o = by_delivery.get(d.delivery_id)
        if o is None:
            n_missing += 1
            continue
        sources.append(o.source_id)
        if o.status is MetricStatus.CONFIRMED:
            n_conf += 1
            spend_conf += d.spend_usd
            outcomes += o.count or 0
        elif o.status is MetricStatus.PENDING:
            n_pend += 1
        else:
            n_missing += 1
        passed += o.settle_date_passed_unreported
    return PooledOutcomes(len(deliveries), spend_total, spend_conf, outcomes, n_conf, n_pend, n_missing,
                          _pool_status(len(deliveries), n_conf, n_pend), tuple(sources), passed)


def primary_metric(objective: str, pooled: PooledOutcomes, *, outcome_value_usd: Optional[Decimal] = None,
                   incentive_cost_usd: Optional[Decimal] = None) -> MetricResult:
    inputs: dict[str, Any] = {
        "objective": objective, "n_deliveries": pooled.n_deliveries, "spend_usd": pooled.spend_total,
        "spend_confirmed_usd": pooled.spend_confirmed, "outcomes_confirmed": pooled.outcomes_confirmed,
        "n_confirmed": pooled.n_confirmed, "n_pending": pooled.n_pending, "n_missing": pooled.n_missing,
    }
    warnings: list[str] = []
    if pooled.n_missing:
        warnings.append(f"{pooled.n_missing} delivery(ies) have no visible outcome report")
    if pooled.settle_passed_unreported:
        warnings.append("settles_on has passed but no measured report is visible; still pending")
    status = pooled.status
    if status is MetricStatus.CONFIRMED and pooled.n_missing:  # defensive; pool status excludes this
        status = MetricStatus.UNAVAILABLE

    if objective == "cost_per_outcome":
        name, unit = "cost_per_outcome", "USD"
        if status is MetricStatus.CONFIRMED:
            if pooled.outcomes_confirmed == 0:
                status = MetricStatus.UNAVAILABLE
                warnings.append("zero confirmed outcomes: cost per outcome is undefined")
                value = None
            else:
                value = pooled.spend_confirmed / Decimal(pooled.outcomes_confirmed)
        else:
            value = None
            if pooled.outcomes_confirmed:
                inputs["provisional_value"] = pooled.spend_confirmed / Decimal(pooled.outcomes_confirmed)
    elif objective == "max_confirmed_outcomes":
        name, unit = "max_confirmed_outcomes", "count"
        value = Decimal(pooled.outcomes_confirmed) if status is MetricStatus.CONFIRMED else None
        if value is None:
            inputs["confirmed_lower_bound"] = pooled.outcomes_confirmed
    elif objective == "net_value":
        name, unit = "net_value", "USD"
        if outcome_value_usd is None:
            status, value = MetricStatus.UNAVAILABLE, None
            warnings.append("net_value requires outcome_value_usd, which the request does not state")
        else:
            inc = incentive_cost_usd or ZERO
            inputs.update(outcome_value_usd=outcome_value_usd, incentive_cost_usd=incentive_cost_usd)
            if incentive_cost_usd is not None:
                warnings.append("net_value subtracts incentive_cost_usd per outcome (inferred, unverified)")
            if status is MetricStatus.CONFIRMED:
                value = Decimal(pooled.outcomes_confirmed) * (outcome_value_usd - inc) - pooled.spend_total
            else:
                value = None
    else:
        raise ValueError(f"unsupported objective {objective!r}")
    return MetricResult(name, unit, value, status, inputs, pooled.source_ids, tuple(warnings),
                        sample_size=pooled.outcomes_confirmed)


def secondary_metric(name: str, observations: Sequence[SecondaryObservation], operator: str, limit_pct: Decimal, *,
                     expected_deliveries: Optional[int] = None,
                     small_sample_threshold: int = config.SMALL_SAMPLE_HEURISTIC) -> SecondaryResult:
    """Pool numerators and denominators of CONFIRMED observations, then form the rate once.
    `expected_deliveries` (number of deliveries in the group) lets missing reports downgrade the status."""
    n_total = expected_deliveries if expected_deliveries is not None else len(observations)
    conf = [o for o in observations if o.status is MetricStatus.CONFIRMED]
    pend = [o for o in observations if o.status is MetricStatus.PENDING]
    status = _pool_status(n_total, len(conf), len(pend))
    if len(observations) < n_total and status is MetricStatus.CONFIRMED:
        status = MetricStatus.UNAVAILABLE  # at least one delivery has no visible report
    warnings: list[str] = []
    num = sum(o.numerator or 0 for o in conf) if conf else None
    den = sum(o.denominator or 0 for o in conf) if conf else None
    windows = tuple(sorted({o.window_days for o in observations}))
    if len(windows) > 1:
        warnings.append(f"mixed review windows (days): {list(windows)}")
    if any(o.settle_date_passed_unreported for o in observations):
        warnings.append("settles_on has passed but no measured report is visible; still pending")
    value: Optional[Decimal] = None
    meets: Optional[bool] = None
    if status is MetricStatus.CONFIRMED:
        if not den:
            status = MetricStatus.UNAVAILABLE
            warnings.append("zero denominator: rate undefined")
        else:
            value = HUNDRED * Decimal(num) / Decimal(den)
            meets = rate_meets_limit(num, den, operator, limit_pct)
            if den < small_sample_threshold:
                warnings.append(f"small sample: denominator {den} < heuristic {small_sample_threshold} (not an official threshold)")
    return SecondaryResult(name, "percent", value, status, operator, limit_pct, meets, num, den, n_total,
                           tuple(o.source_id for o in observations), windows, tuple(warnings))


# --------------------------------------------------------------------------- group evaluation (glue)
@dataclass(frozen=True)
class GroupMetrics:
    ad_id: Optional[str]
    scope_id: Optional[str]
    delivery_ids: tuple[str, ...]
    date_from: Optional[date]
    date_to: Optional[date]
    spend_usd: Decimal
    primary: MetricResult
    secondary: SecondaryResult

    def to_json(self) -> dict[str, Any]:
        """Shape of one decision_metrics_json item (without the ad/scope envelope) plus provenance."""
        return {"spend_usd": as_json_number(self.spend_usd), "qualifying_outcomes": self.primary.inputs["outcomes_confirmed"],
                "primary": self.primary.to_json(), "secondary": self.secondary.to_json()}


def evaluate_group(ev: CaseEvidence, *, ad_id: Optional[str] = None, scope_id: Optional[str] = None,
                   date_from: Optional[date] = None, date_to: Optional[date] = None,
                   delivery_ids: Optional[Sequence[str]] = None,
                   fallback_value_by_ad: Optional[dict[str, tuple[Decimal, str]]] = None) -> GroupMetrics:
    """Primary + secondary metrics for the case's request over a group of deliveries (by ad, scope, or both).
    `fallback_value_by_ad` ({ad_id: (value_usd, source_label)}) supplies a per-outcome value for net_value ONLY when
    neither the request nor a signed finance term for the (scope, ad) provides one (e.g. terms stated in the question)."""
    req: Request = ev.request
    dels = ev.deliveries(scope_id=scope_id, ad_id=ad_id, date_from=date_from, date_to=date_to)
    if delivery_ids is not None:  # explicit delivery subset (case-bound: ids outside the visible set are ignored)
        wanted = set(delivery_ids)
        dels = [d for d in dels if d.delivery_id in wanted]
    ids = {d.delivery_id for d in dels}
    outs = [o for o in ev.outcomes(scope_id=scope_id, ad_id=ad_id, event=req.success_event) if o.delivery_id in ids]
    secs = [o for o in ev.secondary(scope_id=scope_id, ad_id=ad_id, metric=req.secondary_metric) if o.delivery_id in ids]
    pooled = pool_outcomes(dels, outs)
    value_usd, value_src, value_notes = req.outcome_value_usd, "request.outcome_value_usd" if req.outcome_value_usd is not None else None, []
    if req.objective == "net_value" and value_usd is None:
        if scope_id is not None and ad_id is not None:
            term, value_notes = applicable_finance_term(ev, scope_id, ad_id)
            if term is not None:
                value_usd, value_src = term.contribution_usd, term.source_id
        else:
            value_notes = ["finance terms are per (scope, ad); group by both to use them"]
        if value_usd is None and fallback_value_by_ad and ad_id in fallback_value_by_ad:
            value_usd, value_src = fallback_value_by_ad[ad_id]
            value_notes = list(value_notes) + ["value taken from the question text"]
    primary = primary_metric(req.objective, pooled, outcome_value_usd=value_usd,
                             incentive_cost_usd=req.incentive_cost_usd)
    if req.objective == "net_value":
        extra = {"outcome_value_source": value_src, "outcome_value_notes": value_notes}
        primary = MetricResult(primary.name, primary.unit, primary.value, primary.status, {**primary.inputs, **extra},
                               primary.source_ids + ((value_src,) if value_src and value_src.startswith("ad-limit") else ()),
                               primary.warnings, primary.sample_size)
    secondary = secondary_metric(req.secondary_metric, secs, req.secondary_operator, req.secondary_limit_pct,
                                 expected_deliveries=len(dels))
    return GroupMetrics(ad_id, scope_id, tuple(d.delivery_id for d in dels), date_from, date_to, pooled.spend_total,
                        primary, secondary)


def evaluate_all_groups(ev: CaseEvidence) -> list[GroupMetrics]:
    """One GroupMetrics per (ad, scope) pair that has at least one visible delivery, in deterministic order.
    Includes peer-scope groups (kind is visible through ev.scope_view); peer groups are benchmark-only."""
    pairs = sorted({(d.ad_id, d.scope_id) for d in ev.deliveries()})
    return [evaluate_group(ev, ad_id=a, scope_id=s) for a, s in pairs]
