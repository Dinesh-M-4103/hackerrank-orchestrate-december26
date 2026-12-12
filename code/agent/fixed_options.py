"""Fixed, indivisible booking options stated in the question (e.g. two standalone buys plus an overlapping bundle).

Semantics (taken from the question text itself): each option is bought at most once, amounts cannot be prorated, options that
share an (ad, market) component overlap and are mutually exclusive, SQLite scope caps and current ad caps still apply, and the
secondary limit is applied to the rollout using the COMBINED projected counts. All counts are PROJECTIONS (labelled projected),
never observed results. Exhaustive subset search is exact for the small option counts seen (<= 12 options).
"""
from __future__ import annotations

import itertools
import re
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from typing import Optional

from .evidence import CaseEvidence
from .metrics import compare_limit
from .records import ScopeKind

MAX_OPTIONS = 12


@dataclass(frozen=True)
class Component:
    ad_id: str
    region: str
    spend: Decimal
    outcomes: int
    installs: Optional[int]
    uninstalls: Optional[int]


@dataclass(frozen=True)
class Option:
    label: str
    components: tuple[Component, ...]


@dataclass(frozen=True)
class FixedPlan:
    options: tuple[str, ...]
    allocations: tuple[tuple[str, str, Decimal], ...]  # (ad_id, scope_id, amount)
    projected_outcomes: int
    projected_rate_pct: Optional[Fraction]
    meets_limit: Optional[bool]
    notes: tuple[str, ...]


def parse_options(question: str) -> list[Option]:
    if not re.search(r"fixed booking options?", question, re.I):
        return []
    opts: list[Option] = []
    for m in re.finditer(r"([A-Z][A-Za-z\- ]{2,30}): spend \$(\d+(?:\.\d+)?) on (ad_\d+) in ([A-Z][A-Za-z ]+?) for (\d+) qualifying \w+ "
                         r"from (\d+) installs with (\d+) expected uninstalls?", question):
        opts.append(Option(m[1].strip(), (Component(m[3], m[4].strip(), Decimal(m[2]), int(m[5]), int(m[6]), int(m[7])),)))
    b = re.search(r"([A-Z][A-Za-z\- ]{2,30}): spend \$(\d+(?:\.\d+)?) on ([A-Z][a-z]+) (ad_\d+) for (\d+) qualifying \w+ and "
                  r"\$(\d+(?:\.\d+)?) on ([A-Z][a-z]+) (ad_\d+) for (\d+)", question)
    if b:
        proj = re.search(r"projects (\d+) uninstalls? from (\d+) ([A-Z][a-z]+) installs and (\d+) from (\d+) ([A-Z][a-z]+) installs", question)
        u = {}
        if proj:
            u = {proj[3]: (int(proj[1]), int(proj[2])), proj[6]: (int(proj[4]), int(proj[5]))}
        c1 = Component(b[4], b[3], Decimal(b[2]), int(b[5]), *(reversed(u[b[3]]) if b[3] in u else (None, None)))
        c2 = Component(b[8], b[7], Decimal(b[6]), int(b[9]), *(reversed(u[b[7]]) if b[7] in u else (None, None)))
        opts.append(Option(b[1].strip(), (c1, c2)))
    return opts if len(opts) >= 2 else []


def _scope_for(ev: CaseEvidence, comp: Component) -> Optional[str]:
    hits = []
    for sv in ev.scope_views(ScopeKind.FUNDING):
        if sv.fundable and (sv.scope.region or "").lower() == comp.region.lower():
            if any(d.ad_id == comp.ad_id for d in ev.deliveries(scope_id=sv.scope.scope_id)):
                hits.append(sv.scope.scope_id)
    return hits[0] if len(hits) == 1 else None


def solve(ev: CaseEvidence, options: list[Option], caps: dict[tuple[str, str], Optional[Decimal]],
          scope_caps: dict[str, Optional[Decimal]], blocked: set[tuple[str, str]]) -> Optional[FixedPlan]:
    """caps[(ad, scope)] = ad cap or None; scope_caps[scope] = scope cap or None; blocked = (ad, scope) pairs not fundable."""
    req = ev.request
    if len(options) > MAX_OPTIONS:
        return None
    resolved = []
    for o in options:
        pairs = []
        for c in o.components:
            sid = _scope_for(ev, c)
            if sid is None:
                pairs = None
                break
            pairs.append((c, sid))
        resolved.append(pairs)
    best = None
    for r in range(0, len(options) + 1):
        for sub in itertools.combinations(range(len(options)), r):
            if any(resolved[i] is None for i in sub):
                continue
            used: dict[tuple[str, str], Decimal] = {}
            ok = True
            for i in sub:
                for c, sid in resolved[i]:
                    if (c.ad_id, sid) in blocked or (c.ad_id, sid) in used:
                        ok = False  # blocked pair, or two chosen options overlap on the same component
                        break
                    used[(c.ad_id, sid)] = c.spend
                if not ok:
                    break
            if not ok:
                continue
            if sum(used.values(), Decimal(0)) > req.budget_usd:
                continue
            per_scope: dict[str, Decimal] = {}
            for (ad, sid), amt in used.items():
                cap = caps.get((ad, sid))
                if cap is not None and amt > cap:
                    ok = False
                per_scope[sid] = per_scope.get(sid, Decimal(0)) + amt
            for sid, amt in per_scope.items():
                cap = scope_caps.get(sid)
                if cap is not None and amt > cap:
                    ok = False
            if not ok:
                continue
            comps = [c for i in sub for c, _ in resolved[i]]
            outs = sum(c.outcomes for c in comps)
            inst = sum(c.installs or 0 for c in comps)
            uninst = sum(c.uninstalls or 0 for c in comps)
            have = all(c.installs is not None for c in comps)
            rate = Fraction(100 * uninst, inst) if (have and inst > 0) else None
            meets = compare_limit(req.secondary_operator, rate, Fraction(req.secondary_limit_pct)) if rate is not None else None
            if sub and meets is False:
                continue
            if sub and meets is None:
                continue  # an unknown projected limit check cannot be assumed to pass
            spend = sum(used.values(), Decimal(0))
            key = (-outs, spend, len(sub), sub)
            if best is None or key < best[0]:
                best = (key, sub, used, outs, rate, meets)
    if best is None:
        return None
    _, sub, used, outs, rate, meets = best
    allocs = tuple(sorted(((ad, sid, amt) for (ad, sid), amt in used.items())))
    return FixedPlan(tuple(options[i].label for i in sub), allocs, outs, rate, meets,
                     ("projected counts come from the question's fixed options; they are plans, not observations",))


def check_plan(ev: CaseEvidence, options: list[Option], allocations: list[tuple[str, str, Decimal]]) -> list[str]:
    """Independent check of a fixed-option plan: the allocations must equal the components of a set of NON-overlapping options
    whose total fits the budget and whose combined projected secondary rate meets the request's limit."""
    req = ev.request
    got = {(a, sid): amt for a, sid, amt in allocations}
    res = []
    for o in options:
        pairs = []
        for c in o.components:
            sid = _scope_for(ev, c)
            pairs.append(None if sid is None else (c, sid))
        res.append(pairs)
    for r in range(len(options) + 1):
        for sub in itertools.combinations(range(len(options)), r):
            if any(res[i] is None for i in sub):
                continue
            comp = {}
            overlap = False
            for i in sub:
                for c, sid in res[i]:
                    if (c.ad_id, sid) in comp:
                        overlap = True
                    comp[(c.ad_id, sid)] = c
            if overlap or {k: v.spend for k, v in comp.items()} != got:
                continue
            problems = []
            if sum(got.values(), Decimal(0)) > req.budget_usd:
                problems.append("fixed plan exceeds budget")
            inst = sum(c.installs or 0 for c in comp.values())
            if any(c.installs is None for c in comp.values()) or inst == 0:
                problems.append("projected installs missing: secondary limit cannot be checked")
            else:
                rate = Fraction(100 * sum(c.uninstalls or 0 for c in comp.values()), inst)
                if not compare_limit(req.secondary_operator, rate, Fraction(req.secondary_limit_pct)):
                    problems.append(f"combined projected rate {float(rate):.2f}% fails the limit")
            return problems
    return ["allocations do not equal a set of non-overlapping fixed options"]
