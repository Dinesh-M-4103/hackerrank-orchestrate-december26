"""Explicit allocation constraints, kept separate from scoring.

A ConstraintGroup bounds the SUM of allocations over a set of candidate keys (ad_id, scope_id):
  budget      all candidates                      cap = request budget          (official)
  scope_cap   all ads in one funding scope        cap = Scope.max_spend_usd     (shared across ads; official data)
  ad_cap      one (ad, scope)                     cap = resolved ad limit       (official data; conservative min on conflict)
  shared_cap  named ads across scopes             cap = amount from the question text (effective <= as_of)
Unknown caps are never treated as unlimited: a candidate with neither a scope cap nor an ad limit is excluded upstream.
Bookings are indivisible: allocation is 0 or exactly booking_total_usd.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN
from typing import Iterable, Optional

from .candidates import Candidate
from .question_constraints import Directives

CENT = Decimal("0.01")


class AllocationInputError(ValueError):
    pass


def to_cents_down(x: Decimal) -> Decimal:
    return x.quantize(CENT, rounding=ROUND_DOWN)


@dataclass(frozen=True)
class ConstraintGroup:
    kind: str
    name: str
    members: frozenset
    cap: Decimal
    source: str

    def to_json(self) -> dict:
        return {"kind": self.kind, "name": self.name, "cap_usd": self.cap, "members": len(self.members), "source": self.source}


def validate_budget(budget) -> Decimal:
    if budget is None or not isinstance(budget, Decimal) or not budget.is_finite():
        raise AllocationInputError(f"budget must be a finite Decimal, got {budget!r}")
    if budget < 0:
        raise AllocationInputError(f"negative budget {budget}")
    return budget


def build_groups(cands: Iterable[Candidate], budget: Decimal, directives: Directives) -> list[ConstraintGroup]:
    cands = list(cands)
    keys = frozenset(c.key for c in cands)
    groups = [ConstraintGroup("budget", "budget", keys, budget, "request.budget_usd")]
    by_scope: dict[str, list[Candidate]] = {}
    for c in cands:
        by_scope.setdefault(c.scope_id, []).append(c)
        if c.ad_cap_usd is not None:
            groups.append(ConstraintGroup("ad_cap", f"ad_cap:{c.ad_id}@{c.scope_id}", frozenset([c.key]), c.ad_cap_usd,
                                          ",".join(c.limit.source_ids)))
    for sid, cs in sorted(by_scope.items()):
        cap = cs[0].scope_cap_usd
        if cap is not None:
            groups.append(ConstraintGroup("scope_cap", f"scope_cap:{sid}", frozenset(c.key for c in cs), cap, f"case_scopes:{sid}"))
    for sc in directives.shared_caps:
        mem = frozenset(c.key for c in cands if c.ad_id in sc.ad_ids)
        if mem:
            groups.append(ConstraintGroup("shared_cap", "shared_cap:" + "+".join(sc.ad_ids), mem, sc.cap_usd, "question_text"))
    return groups


def is_laminar(groups: list[ConstraintGroup]) -> bool:
    gs = [g.members for g in groups]
    for i in range(len(gs)):
        for j in range(i + 1, len(gs)):
            a, b = gs[i], gs[j]
            if a & b and not (a <= b or b <= a):
                return False
    return True
