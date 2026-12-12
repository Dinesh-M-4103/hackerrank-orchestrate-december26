"""Independent allocation validator. Recomputes everything from case evidence; never trusts Candidate flags."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Iterable, Optional

from . import metrics, policy
from .evidence import CaseEvidence
from .question_constraints import Directives
from .records import MetricStatus, ScopeKind

CENT = Decimal("0.01")


@dataclass(frozen=True)
class Violation:
    code: str
    severity: str  # "hard" | "warning"
    detail: str
    scope_id: Optional[str] = None
    ad_id: Optional[str] = None
    source_ids: tuple[str, ...] = ()

    def to_json(self) -> dict:
        return {"code": self.code, "severity": self.severity, "detail": self.detail, "scope_id": self.scope_id,
                "ad_id": self.ad_id, "source_ids": list(self.source_ids)}


def validate_allocations(ev: CaseEvidence, plan: Iterable[tuple[str, str, Decimal]], unallocated: Decimal,
                         directives: Optional[Directives] = None) -> list[Violation]:
    """plan: iterable of (ad_id, scope_id, amount_usd)."""
    req = ev.request
    directives = directives or Directives()
    plan = list(plan)
    v: list[Violation] = []
    seen = set()
    per_scope: dict[str, Decimal] = {}
    per_ad: dict[str, Decimal] = {}
    total = Decimal(0)
    for ad_id, scope_id, amt in plan:
        if not isinstance(amt, Decimal) or not amt.is_finite():
            v.append(Violation("amount_not_finite", "hard", f"{amt!r}", scope_id, ad_id)); continue
        if amt <= 0:
            v.append(Violation("amount_not_positive", "hard", str(amt), scope_id, ad_id)); continue
        if amt != amt.quantize(CENT):
            v.append(Violation("amount_precision", "hard", f"{amt} has sub-cent precision", scope_id, ad_id))
        if (ad_id, scope_id) in seen:
            v.append(Violation("duplicate_pair", "hard", "pair allocated twice", scope_id, ad_id))
        seen.add((ad_id, scope_id))
        total += amt
        per_scope[scope_id] = per_scope.get(scope_id, Decimal(0)) + amt
        per_ad[ad_id] = per_ad.get(ad_id, Decimal(0)) + amt
        # identity and ownership
        try:
            ad = ev.ad(ad_id)
        except Exception as e:
            v.append(Violation("unknown_or_foreign_ad", "hard", f"{type(e).__name__}", scope_id, ad_id)); continue
        if ad.ad_source != "campaign":
            v.append(Violation("not_campaign_ad", "hard", f"ad_source={ad.ad_source}", scope_id, ad_id))
        try:
            view = ev.scope_view(scope_id)
        except Exception as e:
            v.append(Violation("unknown_or_foreign_scope", "hard", f"{type(e).__name__}", scope_id, ad_id)); continue
        if view.kind is ScopeKind.PEER or not view.fundable:
            v.append(Violation("scope_not_fundable", "hard", f"kind={view.kind.value} eligible={view.scope.eligible}", scope_id, ad_id)); continue
        if not any(d.ad_id == ad_id for d in ev.deliveries(scope_id=scope_id)):
            v.append(Violation("no_delivery_evidence", "hard", "ad has no visible delivery in this scope", scope_id, ad_id))
            continue
        fb = {c.ad_id: (c.contribution_usd, "question_text") for c in directives.contributions}
        g = metrics.evaluate_group(ev, ad_id=ad_id, scope_id=scope_id, fallback_value_by_ad=fb)
        if g.primary.status is not MetricStatus.CONFIRMED:
            v.append(Violation("primary_not_confirmed", "hard", g.primary.status.value, scope_id, ad_id, tuple(g.primary.source_ids)))
        if g.secondary.status is not MetricStatus.CONFIRMED or g.secondary.meets_limit is not True:
            v.append(Violation("secondary_limit_not_met", "hard",
                               f"status={g.secondary.status.value} meets={g.secondary.meets_limit}", scope_id, ad_id,
                               tuple(g.secondary.source_ids)))
        rl = policy.resolve_limit(ev, scope_id, ad_id)
        if rl.status is policy.LimitStatus.ZERO_CAP:
            v.append(Violation("zero_cap", "hard", "resolved ad limit is 0", scope_id, ad_id, rl.source_ids))
        cap = rl.cap_usd if rl.status is policy.LimitStatus.RESOLVED else rl.conservative_cap_usd
        if cap is not None and amt > cap:
            v.append(Violation("ad_cap_exceeded", "hard", f"{amt} > {cap}", scope_id, ad_id, rl.source_ids))
        if rl.remaining_capacity == 0:
            v.append(Violation("no_remaining_capacity", "hard", "remaining_capacity 0", scope_id, ad_id, rl.source_ids))
        if cap is None and view.scope.max_spend_usd is None:
            v.append(Violation("no_cap_evidence", "hard", "capacity unknown", scope_id, ad_id))
        for br in (r for r in rl.active if r.booking_total_usd is not None):
            if amt != br.booking_total_usd:
                v.append(Violation("booking_not_whole", "hard", f"{amt} != indivisible booking {br.booking_total_usd}",
                                   scope_id, ad_id, (br.source_id,)))
        if rl.status is policy.LimitStatus.CONFLICT:
            v.append(Violation("limit_conflict_conservative", "warning", "; ".join(rl.conflicts), scope_id, ad_id, rl.source_ids))
        if rl.qualitative:
            v.append(Violation("qualitative_restriction_unverified", "warning", "creative/test/capacity text on limits",
                               scope_id, ad_id, tuple(r.source_id for r in rl.qualitative)))
        if directives.min_confirmed_outcomes is not None and g.primary.inputs["outcomes_confirmed"] < directives.min_confirmed_outcomes:
            v.append(Violation("below_min_confirmed_outcomes", "hard", "question directive", scope_id, ad_id))
        if req.objective == "net_value" and g.primary.status is MetricStatus.CONFIRMED:
            val = g.primary.inputs.get("outcome_value_usd")
            if val is None:
                v.append(Violation("net_value_without_value", "hard", "no per-outcome value", scope_id, ad_id))
    for sid, s in per_scope.items():
        try:
            cap = ev.scope_view(sid).scope.max_spend_usd
        except Exception:
            continue
        if cap is not None and s > cap:
            v.append(Violation("scope_cap_exceeded", "hard", f"{s} > {cap}", sid))
    for sc in directives.shared_caps:
        s = sum((a for k, a in per_ad.items() if k in sc.ad_ids), Decimal(0))
        if s > sc.cap_usd:
            v.append(Violation("shared_cap_exceeded", "hard", f"{s} > {sc.cap_usd} for {sc.ad_ids}"))
    if directives.at_most_one_booking and len(plan) > 1 and directives.block_budget_usd is not None:
        v.append(Violation("more_than_one_booking", "hard", f"{len(plan)} allocations"))
    if total > req.budget_usd:
        v.append(Violation("over_budget", "hard", f"{total} > {req.budget_usd}"))
    if unallocated != req.budget_usd - total:
        v.append(Violation("unallocated_mismatch", "hard", f"{unallocated} != {req.budget_usd - total}"))
    return v


def hard(violations: Iterable[Violation]) -> list[Violation]:
    return [x for x in violations if x.severity == "hard"]
