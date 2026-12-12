"""Candidate construction: every (campaign ad, funding scope) pair with visible delivery evidence, classified as
eligible or excluded with explicit reason codes. Scoring is kept separate from constraints (allocation_constraints.py).

Objective scoring (planning estimates, NOT observed results; all labelled projected=True):
  cost_per_outcome        rate = confirmed outcomes / confirmed spend           [outcomes per USD, higher is better;
                          ranking by it is identical to ranking by cost per outcome ascending]
  max_confirmed_outcomes  same yield per USD (maximising total outcomes for a divisible budget = funding the highest
                          marginal yield first); observed count is kept as a tie-break (more evidence first)
  net_value               rate = yield * (value - incentive) - 1                [net USD per USD of media]; a candidate
                          with rate <= 0 is excluded (no positive expected marginal value); `value` = request
                          outcome_value_usd, else signed approved finance term for the (scope, ad), else a term stated
                          in the question
Whole-booking candidates (indivisible) are scored on projected whole outcomes = floor(price * yield), and for
net_value projected_net = projected_outcomes * (value - incentive) - price (the rule stated in the requests).
Tie-break (deterministic): higher rate, more confirmed outcomes, lower confirmed spend, then natural order of ad_id and
scope_id.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from fractions import Fraction
from typing import Optional

from . import metrics, policy
from .evidence import CaseEvidence
from .metrics import GroupMetrics
from .question_constraints import Directives
from .records import MetricStatus, ScopeKind

ZERO = Decimal(0)


class ExclusionCode(str, Enum):
    PRIMARY_PENDING = "primary_pending"
    PRIMARY_UNAVAILABLE = "primary_unavailable"
    ZERO_SPEND_HISTORY = "zero_spend_history"
    SECONDARY_FAILS = "secondary_fails_limit"
    SECONDARY_PENDING = "secondary_pending"
    SECONDARY_UNAVAILABLE = "secondary_unavailable"
    BELOW_MIN_OUTCOMES = "below_min_confirmed_outcomes"
    ZERO_CAP = "zero_cap"
    NO_CAPACITY = "no_remaining_capacity"
    NOT_APPROVED = "not_approved"
    NO_CAP_EVIDENCE = "no_cap_evidence"
    NO_POSITIVE_VALUE = "no_positive_expected_value"
    VALUE_UNAVAILABLE = "value_unavailable"
    BLOCK_EXCEEDS_CAP = "block_exceeds_cap"
    SCOPE_INELIGIBLE = "scope_ineligible"
    PEER_REFERENCE_ONLY = "peer_reference_only"


@dataclass(frozen=True)
class Exclusion:
    code: ExclusionCode
    detail: str
    source_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class ObjectiveScore:
    objective: str
    rate: Fraction  # exact; higher is better
    unit: str
    formula: str
    inputs: dict
    projected: bool = True  # always a planning estimate

    @property
    def rate_decimal(self) -> Decimal:
        return Decimal(self.rate.numerator) / Decimal(self.rate.denominator)


@dataclass(frozen=True)
class Candidate:
    ad_id: str
    scope_id: str
    metrics: GroupMetrics
    limit: policy.ResolvedLimit
    scope_cap_usd: Optional[Decimal]
    ad_cap_usd: Optional[Decimal]  # effective ad-specific cap (conservative bound if conflicting), None if no ad limit
    booking_total_usd: Optional[Decimal]  # indivisible booking price (from limit text or question block), else None
    booking_source: Optional[str]
    score: Optional[ObjectiveScore]
    exclusions: tuple[Exclusion, ...]
    warnings: tuple[str, ...]
    source_ids: tuple[str, ...]

    @property
    def key(self) -> tuple[str, str]:
        return (self.ad_id, self.scope_id)

    @property
    def eligible(self) -> bool:
        return not self.exclusions

    @property
    def outcomes(self) -> int:
        return self.metrics.primary.inputs["outcomes_confirmed"]

    @property
    def spend_confirmed(self) -> Decimal:
        return self.metrics.primary.inputs["spend_confirmed_usd"]

    def own_cap(self) -> Optional[Decimal]:
        """Smallest cap that applies to this candidate alone (ad cap and/or scope cap)."""
        caps = [c for c in (self.ad_cap_usd, self.scope_cap_usd) if c is not None]
        return min(caps) if caps else None


@dataclass(frozen=True)
class ScopeExclusion:
    scope_id: str
    code: ExclusionCode
    detail: str


@dataclass(frozen=True)
class CandidateSet:
    candidates: tuple[Candidate, ...]
    scope_exclusions: tuple[ScopeExclusion, ...]

    def eligible(self) -> list[Candidate]:
        return [c for c in self.candidates if c.eligible]


def natural_key(s: str) -> tuple:
    return tuple(int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s))


def rank_key(c: Candidate) -> tuple:
    """Sort ascending = best first."""
    rate = c.score.rate if c.score else Fraction(0)
    return (-rate, -c.outcomes, c.spend_confirmed, natural_key(c.ad_id), natural_key(c.scope_id))


def projected_outcomes_for_price(price: Decimal, spend: Decimal, outcomes: int) -> int:
    """Whole outcomes projected for a booking: floor(price / historical spend * historical outcomes)."""
    if spend <= 0:
        return 0
    return math.floor(Fraction(price) / Fraction(spend) * outcomes)


def _booking_rule(rl: policy.ResolvedLimit) -> Optional[policy.LimitRule]:
    rules = [r for r in rl.active if r.booking_total_usd is not None]
    return sorted(rules, key=lambda r: (r.reported_on, r.source_id))[-1] if rules else None


def build_candidates(ev: CaseEvidence, directives: Directives) -> CandidateSet:
    req = ev.request
    fallback = {c.ad_id: (c.contribution_usd, "question_text") for c in directives.contributions}
    scope_ex: list[ScopeExclusion] = []
    cands: list[Candidate] = []
    for view in ev.scope_views():
        sc = view.scope
        if view.kind is ScopeKind.PEER:
            scope_ex.append(ScopeExclusion(sc.scope_id, ExclusionCode.PEER_REFERENCE_ONLY, "peer scope: benchmark only"))
            continue
        if not view.fundable:
            scope_ex.append(ScopeExclusion(sc.scope_id, ExclusionCode.SCOPE_INELIGIBLE, f"eligible={sc.eligible}"))
            continue
        ad_ids = sorted({d.ad_id for d in ev.deliveries(scope_id=sc.scope_id)
                         if ev.ad(d.ad_id).ad_source == "campaign"}, key=natural_key)
        for ad_id in ad_ids:
            g = metrics.evaluate_group(ev, ad_id=ad_id, scope_id=sc.scope_id, fallback_value_by_ad=fallback)
            rl = policy.resolve_limit(ev, sc.scope_id, ad_id)
            cands.append(_make_candidate(ev, directives, g, rl, sc.max_spend_usd))
    return CandidateSet(tuple(cands), tuple(scope_ex))


def _make_candidate(ev: CaseEvidence, directives: Directives, g: GroupMetrics, rl: policy.ResolvedLimit,
                    scope_cap: Optional[Decimal]) -> Candidate:
    req = ev.request
    p, s = g.primary, g.secondary
    ex: list[Exclusion] = []
    warn: list[str] = []
    src = tuple(dict.fromkeys(list(g.delivery_ids) + list(p.source_ids) + list(s.source_ids) + list(rl.source_ids)))

    # ---- evidence status
    if p.status is MetricStatus.PENDING:
        ex.append(Exclusion(ExclusionCode.PRIMARY_PENDING, "primary outcome report(s) still pending", tuple(p.source_ids)))
    elif p.status is not MetricStatus.CONFIRMED:
        code = ExclusionCode.VALUE_UNAVAILABLE if (req.objective == "net_value" and p.inputs.get("outcomes_confirmed")
                                                   and p.inputs.get("n_missing", 0) == 0) else ExclusionCode.PRIMARY_UNAVAILABLE
        ex.append(Exclusion(code, "; ".join(p.warnings) or "primary metric unavailable", tuple(p.source_ids)))
    if s.status is MetricStatus.PENDING:
        ex.append(Exclusion(ExclusionCode.SECONDARY_PENDING, "secondary report pending: limit check is null", tuple(s.source_ids)))
    elif s.status is not MetricStatus.CONFIRMED:
        ex.append(Exclusion(ExclusionCode.SECONDARY_UNAVAILABLE, "; ".join(s.warnings) or "secondary unavailable", tuple(s.source_ids)))
    elif s.meets_limit is False:
        ex.append(Exclusion(ExclusionCode.SECONDARY_FAILS,
                            f"{s.name} {s.value:.4f}% fails {s.operator} {s.limit}", tuple(s.source_ids)))
    warn.extend(f"secondary: {w}" for w in s.warnings if "small sample" in w)
    outcomes = p.inputs["outcomes_confirmed"]
    if directives.min_confirmed_outcomes is not None and p.status is MetricStatus.CONFIRMED \
            and outcomes < directives.min_confirmed_outcomes:
        ex.append(Exclusion(ExclusionCode.BELOW_MIN_OUTCOMES,
                            f"{outcomes} confirmed outcomes < required {directives.min_confirmed_outcomes} (question)", ()))

    # ---- limits and caps
    ad_cap: Optional[Decimal] = None
    if rl.status is policy.LimitStatus.ZERO_CAP:
        ex.append(Exclusion(ExclusionCode.ZERO_CAP, "ad limit is 0", rl.source_ids))
    elif rl.status in (policy.LimitStatus.RESOLVED,):
        ad_cap = rl.cap_usd
    elif rl.status is policy.LimitStatus.CONFLICT:
        ad_cap = rl.conservative_cap_usd
        warn.append(f"LIMIT_CONFLICT_CONSERVATIVE_CAP:{ad_cap}: " + "; ".join(rl.conflicts))
    elif any(sup.basis == "not_approved_text" for sup in rl.superseded):
        ex.append(Exclusion(ExclusionCode.NOT_APPROVED, "only a not-approved limit record is visible",
                            tuple(sup.rule.source_id for sup in rl.superseded)))
    if rl.remaining_capacity == 0:
        ex.append(Exclusion(ExclusionCode.NO_CAPACITY, "remaining_capacity is 0", rl.source_ids))
    elif rl.remaining_capacity is not None:
        warn.append(f"REMAINING_CAPACITY_UNIT_UNVERIFIED:{rl.remaining_capacity}")
    if scope_cap is not None and scope_cap <= 0:
        ex.append(Exclusion(ExclusionCode.ZERO_CAP, "scope cap is 0", ()))
    if ad_cap is None and scope_cap is None and not any(e.code in (ExclusionCode.ZERO_CAP, ExclusionCode.NOT_APPROVED) for e in ex):
        ex.append(Exclusion(ExclusionCode.NO_CAP_EVIDENCE, "neither a scope cap nor an ad limit is visible: capacity unknown, not unlimited", ()))
    for flag in rl.flags:
        if flag in ("provisional_only", "explicit_supersession_unresolved", "inferred_supersession"):
            warn.append(f"POLICY_{flag.upper()}")
    if rl.qualitative:
        kinds = sorted({c.value for q in rl.qualitative for c in q.categories
                        if c.value in ("creative_restriction", "test_terms", "local_capacity", "market_mismatch")})
        if kinds:
            warn.append("QUALITATIVE_RESTRICTION_NOT_VERIFIED:" + ",".join(kinds))

    # ---- booking (indivisible) detection
    booking_total = None
    booking_source = None
    br = _booking_rule(rl)
    if br is not None:
        booking_total, booking_source = br.booking_total_usd, br.source_id
    elif directives.block_budget_usd is not None:
        booking_total, booking_source = directives.block_budget_usd, "question_block"
        cap = min([c for c in (ad_cap, scope_cap) if c is not None], default=None)
        if cap is not None and cap < booking_total:
            ex.append(Exclusion(ExclusionCode.BLOCK_EXCEEDS_CAP, f"block {booking_total} > cap {cap}", ()))

    # ---- objective score
    score = None
    if p.status is MetricStatus.CONFIRMED and outcomes > 0 and p.inputs["spend_confirmed_usd"] > 0:
        spend_c = p.inputs["spend_confirmed_usd"]
        yld = Fraction(outcomes) / Fraction(spend_c)
        if req.objective in ("cost_per_outcome", "max_confirmed_outcomes"):
            score = ObjectiveScore(req.objective, yld, "confirmed outcomes per USD (planning estimate)",
                                   "rate = confirmed_outcomes / confirmed_spend",
                                   {"confirmed_outcomes": outcomes, "confirmed_spend_usd": spend_c,
                                    "observed_cost_per_outcome": p.value if req.objective == "cost_per_outcome" else None})
        else:
            val = p.inputs.get("outcome_value_usd")
            if val is None:
                ex.append(Exclusion(ExclusionCode.VALUE_UNAVAILABLE, "no per-outcome value for net_value", ()))
            else:
                inc = req.incentive_cost_usd or ZERO
                rate = yld * (Fraction(val) - Fraction(inc)) - 1
                score = ObjectiveScore(req.objective, rate, "net USD per USD of media (planning estimate)",
                                       "rate = outcomes/spend * (value - incentive) - 1",
                                       {"confirmed_outcomes": outcomes, "confirmed_spend_usd": spend_c, "value_usd": val,
                                        "value_source": p.inputs.get("outcome_value_source"), "incentive_usd": inc})
                if booking_total is None and rate <= 0:
                    ex.append(Exclusion(ExclusionCode.NO_POSITIVE_VALUE, f"expected net value per USD {float(rate):.4f} <= 0", ()))
    elif p.status is MetricStatus.CONFIRMED and not any(e.code is ExclusionCode.PRIMARY_UNAVAILABLE for e in ex):
        ex.append(Exclusion(ExclusionCode.ZERO_SPEND_HISTORY, "no confirmed outcomes or zero confirmed spend", ()))
    if booking_total is not None and score is not None and req.objective == "net_value":
        po = projected_outcomes_for_price(booking_total, score.inputs["confirmed_spend_usd"], outcomes)
        net = po * (Fraction(score.inputs["value_usd"]) - Fraction(score.inputs["incentive_usd"])) - Fraction(booking_total)
        if net <= 0 and not any(e.code is ExclusionCode.NO_POSITIVE_VALUE for e in ex):
            ex.append(Exclusion(ExclusionCode.NO_POSITIVE_VALUE, f"projected net of booking {float(net):.2f} <= 0", ()))
    return Candidate(g.ad_id, g.scope_id, g, rl, scope_cap, ad_cap, booking_total, booking_source, score,
                     tuple(ex), tuple(warn), src)
