"""AllocationDecision: typed, serialisable decision record for Phase 5 (no CSV generation here)."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from typing import Optional

from . import allocator, candidates as cand_mod, fixed_options, validator
from .allocation_constraints import AllocationInputError
from .candidates import CandidateSet, ExclusionCode
from .evidence import CaseEvidence
from .question_constraints import Directives, parse_directives


@dataclass(frozen=True)
class AllocationDecision:
    case_id: str
    objective: str
    budget_usd: Decimal
    allocations: tuple[allocator.Allocation, ...]
    unallocated_budget_usd: Decimal
    status: str  # "allocated" | "hold" | "rejected_invalid_plan" | "error"
    reason_codes: tuple[str, ...]
    warnings: tuple[str, ...]
    candidates: CandidateSet
    directives: Directives
    result: Optional[allocator.AllocationResult]
    violations: tuple[validator.Violation, ...]
    proposed_plan: tuple[allocator.Allocation, ...]  # kept when the validator rejected it
    source_ids: tuple[str, ...]

    def to_json(self) -> dict:
        def a(x): return {"ad_id": x.ad_id, "scope_id": x.scope_id, "amount_usd": x.amount_usd, "kind": x.kind,
                          "binding": list(x.binding), "expected_benefit_projected": float(x.expected_benefit)}
        return {
            "case_id": self.case_id, "objective": self.objective, "budget_usd": self.budget_usd, "status": self.status,
            "allocations": [a(x) for x in self.allocations], "unallocated_budget_usd": self.unallocated_budget_usd,
            "reason_codes": list(self.reason_codes), "warnings": list(self.warnings),
            "violations": [x.to_json() for x in self.violations], "proposed_plan": [a(x) for x in self.proposed_plan],
            "optimal_proven": self.result.optimal_proven if self.result else None,
            "method": self.result.method if self.result else None,
            "binding_groups": list(self.result.binding_groups) if self.result else [],
            "directives": self.directives.to_json(),
            "candidates": [{"ad_id": c.ad_id, "scope_id": c.scope_id, "eligible": c.eligible,
                            "exclusions": [{"code": e.code.value, "detail": e.detail, "source_ids": list(e.source_ids)} for e in c.exclusions],
                            "warnings": list(c.warnings), "rate": float(c.score.rate) if c.score else None,
                            "scope_cap_usd": c.scope_cap_usd, "ad_cap_usd": c.ad_cap_usd,
                            "booking_total_usd": c.booking_total_usd} for c in self.candidates.candidates],
            "scope_exclusions": [{"scope_id": s.scope_id, "code": s.code.value} for s in self.candidates.scope_exclusions],
            "source_ids": list(self.source_ids)}


def allocate_case(ev: CaseEvidence, intent=None, directives: Optional[Directives] = None) -> AllocationDecision:
    req = ev.request
    directives = directives or parse_directives(req.question, req.as_of)
    reasons: list[str] = []
    cs = cand_mod.build_candidates(ev, directives)
    fixed_note = None
    try:
        res = None
        opts = fixed_options.parse_options(req.question) if "bundle_or_overlapping_bookings" in directives.unsupported else []
        if opts:
            caps = {c.key: c.ad_cap_usd for c in cs.candidates}
            scope_caps = {c.scope_id: c.scope_cap_usd for c in cs.candidates}
            blocked = {c.key for c in cs.candidates if any(e.code not in (cand_mod.ExclusionCode.SECONDARY_FAILS, cand_mod.ExclusionCode.SECONDARY_PENDING,
                                                                            cand_mod.ExclusionCode.SECONDARY_UNAVAILABLE) for e in c.exclusions)}
            fp = fixed_options.solve(ev, opts, caps, scope_caps, blocked)
            if fp is not None:
                fixed_note = fp
                allocs = tuple(allocator.Allocation(a, sc, amt, "fixed_option", (), Fraction(0)) for a, sc, amt in fp.allocations)
                spent = sum((x.amount_usd for x in allocs), Decimal(0))
                res = allocator.AllocationResult(allocs, spent, req.budget_usd - spent, Fraction(fp.projected_outcomes), True,
                                                 "fixed_options_exhaustive",
                                                 (f"options={list(fp.options)}", f"projected_outcomes={fp.projected_outcomes}"), ())
        if res is None:
            res = allocator.allocate(list(cs.candidates), req.budget_usd, directives, req.objective)
    except AllocationInputError as e:
        return AllocationDecision(req.case_id, req.objective, req.budget_usd, (), req.budget_usd, "error",
                                  ("invalid_budget",), (str(e),), cs, directives, None, (), (), ())
    warnings = [f"{c.ad_id}@{c.scope_id}:{w}" for c in cs.candidates if c.eligible for w in c.warnings]
    warnings += [f"directive_unsupported:{u}" for u in directives.unsupported]
    warnings += [f"closure_hint:{h[:80]}" for h in directives.closure_hints]
    plan = [(a.ad_id, a.scope_id, a.amount_usd) for a in res.allocations]
    viol = validator.validate_allocations(ev, plan, res.unallocated, directives)
    bad = validator.hard(viol)
    if bad:
        return AllocationDecision(req.case_id, req.objective, req.budget_usd, (), req.budget_usd, "rejected_invalid_plan",
                                  ("validator_rejected",), tuple(warnings), cs, directives, res, tuple(viol), res.allocations, ())
    if not res.allocations:
        ex = {e.code.value for c in cs.candidates for e in c.exclusions}
        reasons = ["hold"] + sorted(ex)
        if not cs.candidates:
            reasons.append("no_candidates")
    else:
        if res.unallocated > 0:
            reasons.append("budget_not_fully_allocated")
            eligible_left = [c for c in cs.candidates if c.eligible]
            reasons.append("caps_bind" if res.binding_groups else "no_positive_benefit_or_booking_indivisible")
            if len(eligible_left) == 0:
                reasons.append("no_eligible_candidates")
    src = tuple(dict.fromkeys(s for c in cs.candidates for s in c.source_ids))
    status = "allocated" if res.allocations else "hold"
    return AllocationDecision(req.case_id, req.objective, req.budget_usd, res.allocations, res.unallocated, status,
                              tuple(reasons), tuple(warnings), cs, directives, res, tuple(viol), (), src)
