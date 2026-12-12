"""Deterministic, fact-driven rationale text. Every number comes from the decision record; nothing is generated freely."""
from __future__ import annotations

import re

from decimal import Decimal
from typing import Optional

from .analysis import CaseAnalysis
from .candidates import Candidate, ExclusionCode
from .decision import AllocationDecision
from .evidence import CaseEvidence
from .metrics import round_output
from .records import MetricStatus

MAX_CHARS = 1100


def money(x: Optional[Decimal]) -> str:
    if x is None:
        return "n/a"
    r = round_output(Decimal(x), 2)
    s = f"{r:,.2f}"
    return "$" + (s[:-3] if s.endswith(".00") else s)


def pct(x: Optional[Decimal]) -> str:
    if x is None:
        return "n/a"
    s = f"{round_output(Decimal(x), 2):f}"
    s = s.rstrip("0").rstrip(".") if "." in s else s
    return s + "%"


def _words(s: str) -> str:
    return s.replace("_", " ")


def scope_name(ev: CaseEvidence, sid: str) -> str:
    sc = ev.scope_view(sid).scope
    return sc.region or sc.country or sid


def settles(ev: CaseEvidence, c: Candidate) -> Optional[str]:
    for o in ev.secondary(scope_id=c.scope_id, ad_id=c.ad_id, metric=ev.request.secondary_metric):
        if o.report.numerator is None and o.report.settles_on:
            return o.report.settles_on.isoformat()
    return None


def primary_phrase(ev: CaseEvidence, c: Candidate) -> str:
    req = ev.request
    p = c.metrics.primary
    ev_name = _words(req.success_event)
    if p.status is not MetricStatus.CONFIRMED or p.value is None:
        return f"{_words(p.name)} {p.status.value}"
    n, sp = p.inputs["outcomes_confirmed"], p.inputs["spend_confirmed_usd"]
    if req.objective == "cost_per_outcome":
        return f"{money(p.value)} per {ev_name} ({n} on {money(sp)})"
    if req.objective == "max_confirmed_outcomes":
        return f"{n} confirmed {ev_name} on {money(sp)}"
    val = p.inputs.get("outcome_value_usd")
    inc = req.incentive_cost_usd
    parts = f"{n} × {money(val)}" + (f" less {money(inc)} incentive each" if inc else "") + f" less {money(sp)} spend"
    per = f", {money(p.value / sp)} per dollar of spend" if sp else ""
    return f"net value {money(p.value)} ({parts}{per})"


def secondary_phrase(c: Candidate) -> str:
    s = c.metrics.secondary
    name = _words(s.name)
    if s.status is MetricStatus.CONFIRMED and s.value is not None:
        return f"{name} {pct(s.value)} ({s.numerator}/{s.denominator}) {'meets' if s.meets_limit else 'misses'} {s.operator} {pct(s.limit)}"
    return f"{name} {s.status.value}"


def _cap_note(c: Candidate, amount: Decimal) -> Optional[str]:
    if c.ad_cap_usd is not None and amount == c.ad_cap_usd:
        return f"ad cap {money(c.ad_cap_usd)} ({', '.join(c.limit.source_ids[:1])})"
    if c.scope_cap_usd is not None and amount == c.scope_cap_usd:
        return f"scope cap {money(c.scope_cap_usd)}"
    return None


def _exclusion_sentence(ev: CaseEvidence, c: Candidate, funded_costs: list[Decimal]) -> Optional[str]:
    code = c.exclusions[0].code
    where = f"{c.ad_id} in {scope_name(ev, c.scope_id)}"
    p = c.metrics.primary
    cheaper = (ev.request.objective == "cost_per_outcome" and p.status is MetricStatus.CONFIRMED and p.value is not None
               and funded_costs and p.value < min(funded_costs))
    if code is ExclusionCode.SECONDARY_FAILS:
        return f"{where} {'is cheaper (' + money(p.value) + ') but ' if cheaper else ''}{secondary_phrase(c)}"
    if code is ExclusionCode.SECONDARY_PENDING:
        d = settles(ev, c)
        return (f"{where}: the {_words(c.metrics.secondary.name)} report is still pending"
                + (f" (settles {d})" if d else "") + ", so the limit check is null and it cannot be funded yet")
    if code is ExclusionCode.PRIMARY_PENDING:
        return f"{where}: outcome report still pending, nothing to rank"
    if code is ExclusionCode.PRIMARY_UNAVAILABLE:
        return f"{where}: no usable primary value ({c.exclusions[0].detail[:80]})"
    if code is ExclusionCode.ZERO_CAP:
        return f"{where} has a $0 cap"
    if code is ExclusionCode.NO_CAPACITY:
        return f"{where} has no remaining capacity"
    if code is ExclusionCode.NOT_APPROVED:
        return f"{where} only has a not-approved limit record"
    if code is ExclusionCode.NO_CAP_EVIDENCE:
        return f"{where} has no visible spend cap, so its capacity is unknown"
    if code is ExclusionCode.BELOW_MIN_OUTCOMES:
        return f"{where} has too few confirmed outcomes for the request's minimum"
    if code is ExclusionCode.NO_POSITIVE_VALUE:
        return f"{where} would not return positive net value"
    return None


def _would_change(decision: AllocationDecision) -> str:
    codes = {e.code for c in decision.candidates.candidates for e in c.exclusions}
    bits = []
    if ExclusionCode.SECONDARY_PENDING in codes or ExclusionCode.PRIMARY_PENDING in codes:
        bits.append("a settled report that meets the limit")
    if ExclusionCode.NO_CAP_EVIDENCE in codes:
        bits.append("a visible spend cap for the placement")
    if ExclusionCode.SECONDARY_FAILS in codes:
        bits.append("a variant that stays within the secondary limit")
    if ExclusionCode.ZERO_CAP in codes or ExclusionCode.NOT_APPROVED in codes or ExclusionCode.NO_CAPACITY in codes:
        bits.append("an approved, non-zero limit")
    if ExclusionCode.NO_POSITIVE_VALUE in codes:
        bits.append("a positive net value per dollar")
    return "; ".join(bits)


def _fixed_sentence(ev: CaseEvidence, d: AllocationDecision) -> str:
    """Readable description of the chosen fixed booking options; every figure is a planned (projected) one stated in the request."""
    from . import fixed_options
    opts = {o.label: o for o in fixed_options.parse_options(ev.request.question)}
    chosen = [opts[l] for l in (d.result.notes[0][len("options=["):-1].replace("'", "").split(", ") if d.result.notes else []) if l in opts]
    if not chosen:
        return "Chosen from the signed fixed booking options. Counts are projected from those options, not observed."
    comps = [c for o in chosen for c in o.components]
    spend = sum(c.spend for c in comps)
    out = sum(c.outcomes for c in comps)
    txt = f"Book {' and '.join(o.label for o in chosen)} ({money(spend)}): planned {out} qualifying outcomes"
    if all(c.installs for c in comps):
        un, ins = sum(c.uninstalls for c in comps), sum(c.installs for c in comps)
        txt += f" and a combined planned secondary rate of {un}/{ins} = {pct(Decimal(un) * 100 / Decimal(ins))}"
        lim = ev.request.secondary_limit_pct
        if lim is not None:
            txt += f", which {'meets' if ((Decimal(un) * 100 / Decimal(ins) <= lim) if ev.request.secondary_operator == '<=' else (Decimal(un) * 100 / Decimal(ins) >= lim)) else 'misses'} {ev.request.secondary_operator} {pct(lim)}"
    return txt + ". These are projected from the signed options, not observed."


def compose(ev: CaseEvidence, d: AllocationDecision, a: Optional[CaseAnalysis]) -> str:
    req = ev.request
    S: list[tuple[int, str]] = []  # (priority, sentence); lower priority number = more important
    cands = {c.key: c for c in d.candidates.candidates}
    funded_costs: list[Decimal] = []
    if d.status == "allocated":
        fixed = bool(d.result and d.result.method == "fixed_options_exhaustive")
        parts = []
        for al in d.allocations:
            c = cands.get(al.key)
            where = f"{al.ad_id} in {scope_name(ev, al.scope_id)} ({money(al.amount_usd)})"
            if c is not None and not fixed:
                if c.metrics.primary.status is MetricStatus.CONFIRMED and c.metrics.primary.value is not None and req.objective == "cost_per_outcome":
                    funded_costs.append(c.metrics.primary.value)
                note = _cap_note(c, al.amount_usd)
                parts.append(f"{where}: {primary_phrase(ev, c)}; {secondary_phrase(c)}" + (f"; held to the {note}" if note else ""))
            else:
                parts.append(where)
        S.append((0, "Fund " + "; ".join(parts) + "."))
        if fixed and d.result:
            S.append((1, _fixed_sentence(ev, d)))
        if d.unallocated_budget_usd > 0:
            why = []
            if "caps_bind" in d.reason_codes:
                why.append("the ad and scope caps bind")
            if any(not c.eligible for c in cands.values()):
                why.append("the other placements fail an evidence, limit or cap check")
            if fixed:
                why = ["no further fixed option fits without overlapping"]
            S.append((2, f"{money(d.unallocated_budget_usd)} of {money(d.budget_usd)} stays unallocated because " + (" and ".join(why) or "no other placement qualifies") + "."))
    elif d.status == "hold" and d.budget_usd == 0:
        S.append((0, "The budget is $0, so nothing is allocated; any test is a plan for later and is priced separately."))
    elif d.status == "hold":
        ex = [s for c in d.candidates.candidates for s in [_exclusion_sentence(ev, c, [])] if s]
        S.append((0, f"Hold the full {money(d.budget_usd)}: no placement is eligible with confirmed evidence within its limits."))
        for k, s in enumerate(ex[:4]):
            S.append((1 + k * 0, s.capitalize() if False else s[0].upper() + s[1:] + "."))
        w = _would_change(d)
        if w:
            S.append((2, f"The plan would change with {w}."))
    else:
        S.append((0, f"No decision: {d.status} ({'; '.join(d.reason_codes)})."))
    if d.status == "allocated" and d.budget_usd > 0:
        ex = [(c, _exclusion_sentence(ev, c, funded_costs)) for c in d.candidates.candidates if not c.eligible]
        ex = [(c, s) for c, s in ex if s]
        pri = {ExclusionCode.SECONDARY_FAILS: 0, ExclusionCode.SECONDARY_PENDING: 1, ExclusionCode.ZERO_CAP: 2}
        ex.sort(key=lambda t: (pri.get(t[0].exclusions[0].code, 3), t[0].ad_id, t[0].scope_id))
        if ex:
            S.append((3, "Not funded: " + "; ".join(s for _, s in ex[:3]) + "."))
        w = _would_change(d)
        if w:
            S.append((6, f"The plan would change with {w}."))
    if a is not None:
        for cp in a.comparisons:
            if cp["status"] == "analyzed":
                f = cp["finding"]
                cut = f.find(". ", 160)
                short = f if cut < 0 else f[:cut + 1]
                S.append((4, f"Completed comparison {cp['comparison_id']} (varied: {', '.join(cp['varied'])}): {short}"))
            else:
                bit = f"Proposed test: {' vs '.join(cp['arms'])}."
                if "estimated_cost_usd" in cp:
                    bit += (f" It costs {money(Decimal(str(cp['estimated_cost_usd'])))} against {money(Decimal(str(cp['available_for_test_usd'])))} left after rollout, so it "
                            + ("fits" if cp["fits_budget"] else "does not fit") + " the budget"
                            + (f" (shortfall {money(Decimal(str(cp['shortfall_usd'])))})" if cp.get("shortfall_usd") is not None else ""))
                    if "fits_deadline" in cp:
                        bit += f" and {'meets' if cp['fits_deadline'] else 'misses'} the deadline (results {cp.get('result_date')})"
                    bit += "."
                S.append((5, bit))
        for rec in a.creative_recommendations:
            ref = f" ({rec['reference']})" if rec.get("reference") else ""
            S.append((5, f"Creative idea for {rec.get('ad_variant_id') or 'a new ad'}: {rec['element']}{ref}."))
        bms = a.diagnostics.get("peer_benchmarks") or []
        if bms:
            bad = [b for b in bms if not b["comparable"]]
            if bad:
                S.append((5, f"Peer ad {bad[0]['peer_ad_id']} is an idea only, not a benchmark: it differs on {', '.join(bad[0]['mismatches'])}."))
        cg = (a.diagnostics or {}).get("conditional_test") if hasattr(a, "diagnostics") else None
        if cg and not cg["met"]:
            S.append((3, f"No follow-up test is recommended for {cg['ad_id']}: the request asks for one only if the cohort's settled count is zero, and it is not ({cg['state']})."))
        elif cg:
            S.append((3, f"The settled count for {cg['ad_id']} is zero, which is the condition for a follow-up test."))
        for u in a.unsupported:
            S.append((7, f"Not provided: {u.split(':')[0].replace('_', ' ')} (needs visual analysis that was not performed)."))
    if d.status == "allocated":
        funded = {f"{al.ad_id}@{al.scope_id}" for al in d.allocations}
        restricted = any(w.split(":", 1)[0] in funded and w.endswith("creative_restriction") or (w.split(":", 1)[0] in funded and "creative_restriction" in w) for w in d.warnings)
        visual_q = bool(re.search(r"visible in the asset|actually visible|first seconds|on-screen|image detail|shows? the correct|storefront image|\bthe footage\b|\bcrop\b", req.question, re.I))
        if restricted or visual_q:
            S.append((4, "Not verified: what the image or video actually shows or whether a placement content restriction is met, because no pixels, frames, OCR or audio were analysed; this plan rests on copy, measured results and policy records."))
    out, total = [], 0
    for pr, s in sorted(S, key=lambda t: t[0]):
        if total + len(s) > MAX_CHARS and out:
            continue
        out.append(s)
        total += len(s) + 1
    # keep original narrative order: priority order is already narrative order
    return " ".join(out)
