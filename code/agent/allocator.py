"""Deterministic allocator.

Problem: maximise a linear benefit over candidates subject to sum-constraints (ConstraintGroup) and indivisible bookings.
* Divisible part: greedy best-first by rate (rank_key). For a LAMINAR family of sum-constraints and a linear objective this is
  optimal (matroid-like / polymatroid argument). If the families are not laminar (e.g. a shared ad cap crossing scope caps),
  the plan is still feasible but flagged optimality_not_proven.
* Bookings: all-or-nothing amounts. All subsets (<=1 if the question says at most one) are enumerated (bounded by
  MAX_BOOKING_SUBSETS); for every subset the booking amounts are reserved, then the divisible greedy runs on the remainder.
  The best total benefit wins; ties -> lower total spend -> fewer bookings -> rank order. Beyond the bound a greedy fallback
  is used and flagged.
Amounts are Decimals rounded DOWN to cents, so rounding never creates a cap violation.
"""
from __future__ import annotations

import itertools
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from typing import Optional

from .allocation_constraints import ConstraintGroup, build_groups, is_laminar, to_cents_down, validate_budget
from .candidates import Candidate, ExclusionCode, natural_key, projected_outcomes_for_price, rank_key
from .question_constraints import Directives

MAX_BOOKING_SUBSETS = 1 << 14
ZERO = Decimal(0)


@dataclass(frozen=True)
class Allocation:
    ad_id: str
    scope_id: str
    amount_usd: Decimal
    kind: str  # "divisible" | "booking"
    binding: tuple[str, ...]  # names of constraint groups that limited this amount
    expected_benefit: Fraction  # planning estimate (projected), not observed

    @property
    def key(self):
        return (self.ad_id, self.scope_id)


@dataclass(frozen=True)
class AllocationResult:
    allocations: tuple[Allocation, ...]
    spent: Decimal
    unallocated: Decimal
    total_benefit: Fraction
    optimal_proven: bool
    method: str
    notes: tuple[str, ...]
    binding_groups: tuple[str, ...]


def _fill(cands: list[Candidate], groups: list[ConstraintGroup], used: dict[str, Decimal]):
    """Greedy on divisible candidates; `used` holds already-reserved spend per group name."""
    by_key: dict[tuple, list[ConstraintGroup]] = {}
    for g in groups:
        for k in g.members:
            by_key.setdefault(k, []).append(g)
    out = []
    for c in sorted(cands, key=rank_key):
        gs = by_key.get(c.key, [])
        room = min((g.cap - used[g.name] for g in gs), default=ZERO)
        amt = to_cents_down(max(room, ZERO))
        if amt <= 0 or c.score is None or c.score.rate <= 0:
            continue
        binding = tuple(g.name for g in gs if to_cents_down(g.cap - used[g.name]) == amt)
        for g in gs:
            used[g.name] += amt
        out.append(Allocation(c.ad_id, c.scope_id, amt, "divisible", binding, c.score.rate * Fraction(amt)))
    return out


def _booking_benefit(c: Candidate, objective: str) -> Fraction:
    sc = c.score
    po = projected_outcomes_for_price(c.booking_total_usd, sc.inputs["confirmed_spend_usd"], c.outcomes)
    if objective == "net_value":
        return Fraction(po) * (Fraction(sc.inputs["value_usd"]) - Fraction(sc.inputs["incentive_usd"])) - Fraction(c.booking_total_usd)
    return Fraction(po)


def allocate(cands: list[Candidate], budget: Decimal, directives: Directives, objective: str) -> AllocationResult:
    budget = validate_budget(budget)
    elig = [c for c in cands if c.eligible and c.score is not None]
    if budget == 0 or not elig:
        return AllocationResult((), ZERO, budget, Fraction(0), True, "none", ("zero_budget" if budget == 0 else "no_eligible_candidates",), ())
    groups = build_groups(elig, budget, directives)
    laminar = is_laminar(groups)
    divisible = [c for c in elig if c.booking_total_usd is None]
    bookings = sorted((c for c in elig if c.booking_total_usd is not None), key=rank_key)
    notes: list[str] = []
    proven = laminar
    if not laminar:
        notes.append("optimality_not_proven: constraint groups are not laminar (greedy is feasible but may be suboptimal)")
    max_sel = 1 if directives.at_most_one_booking else len(bookings)
    n = len(bookings)
    subsets: list[tuple[int, ...]] = []
    for r in range(0, max_sel + 1):
        subsets.extend(itertools.combinations(range(n), r))
        if len(subsets) > MAX_BOOKING_SUBSETS:
            subsets = subsets[:MAX_BOOKING_SUBSETS]
            proven = False
            notes.append("optimality_not_proven: booking subset enumeration truncated")
            break
    best = None
    for sub in subsets:
        used = {g.name: ZERO for g in groups}
        ok = True
        picks = []
        for i in sub:
            c = bookings[i]
            amt = c.booking_total_usd
            for g in groups:
                if c.key in g.members:
                    if used[g.name] + amt > g.cap:
                        ok = False
                    used[g.name] += amt
            picks.append(Allocation(c.ad_id, c.scope_id, amt, "booking", (), _booking_benefit(c, objective)))
        if not ok:
            continue
        picks_f = picks + _fill(divisible, groups, used)
        benefit = sum((a.expected_benefit for a in picks_f), Fraction(0))
        spend = sum((a.amount_usd for a in picks_f), ZERO)
        # bookings with non-positive projected benefit are never worthwhile
        if any(a.kind == "booking" and a.expected_benefit <= 0 for a in picks_f):
            continue
        key = (-benefit, spend, len(sub), tuple(sub))
        if best is None or key < best[0]:
            best = (key, picks_f, benefit, spend)
    if best is None:
        return AllocationResult((), ZERO, budget, Fraction(0), proven, "none", tuple(notes) + ("no_feasible_plan",), ())
    _, picks, benefit, spend = best
    picks = sorted(picks, key=lambda a: (natural_key(a.ad_id), natural_key(a.scope_id)))
    bind = tuple(sorted({b for a in picks for b in a.binding}))
    method = "booking_enumeration+greedy" if bookings else "greedy"
    return AllocationResult(tuple(picks), spend, budget - spend, benefit, proven, method, tuple(notes), bind)
