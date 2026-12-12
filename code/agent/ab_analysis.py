"""Completed A/B comparison analysis (as_of-safe: every delivery, outcome and report comes through CaseEvidence).

Design text in ab_tests (changed_element, held_fixed) is free text; it is parsed with regexes into element tags. A creative element
is credited ONLY when exactly one element tag differs and no sentence signals an additional difference ("also", "both ... and",
"different languages" combined with other changes). Otherwise the finding describes the full-variant difference and says so.
Arms spanning several deliveries are pooled by summing spend/outcomes and secondary numerators/denominators (never averaging).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from typing import Optional

from . import metrics, stats
from .evidence import AbComparisonView, CaseEvidence
from .metrics import GroupMetrics, round_output
from .records import AbRow, MetricStatus, ScopeKind

_TAGS = (
    ("CTA label", r"\bCTA changed\b|\bCTA difference\b"),
    ("media attachment", r"attachment changed|video to text|video attached"),
    ("product image", r"image changed"),
    ("ad copy language", r"copy language from|written in different languages"),
    ("destination or advertised edition", r"different advertised PDF edition|destination"),
    ("primary copy (opening line)", r"caption adds|Added an opening line|added .{0,20}opening line"),
    ("presentation (unspecified)", r"changed the presentation"),
)
_CONFOUND = re.compile(r"\balso reports\b|\bin both\b.{0,40}\band\b|\bdifferent advertised PDF edition\b", re.I)


@dataclass(frozen=True)
class ArmResult:
    arm_id: str
    delivery_ids: tuple[str, ...]
    ad_ids: tuple[str, ...]
    scope_ids: tuple[str, ...]
    metrics: GroupMetrics

    def to_json(self) -> dict:
        m = self.metrics
        return {"arm_id": self.arm_id, "delivery_ids": list(self.delivery_ids), "ad_ids": list(self.ad_ids),
                "scope_ids": list(self.scope_ids), "primary": m.primary.to_json(), "secondary": m.secondary.to_json(),
                "spend_usd": m.spend_usd}


@dataclass(frozen=True)
class ComparisonAnalysis:
    comparison_id: str
    status: str  # "analyzed" | "inconclusive_pending" | "incomplete" | "unavailable"
    arms: tuple[ArmResult, ...]
    varied: tuple[str, ...]
    held_fixed: tuple[str, ...]
    isolated_element: Optional[str]
    attribution: str  # "isolated_element" | "full_variant_only"
    finding: str
    peer: bool
    warnings: tuple[str, ...]
    source_ids: tuple[str, ...]
    uncertainty: dict

    def submission(self) -> dict:
        return {"status": "analyzed" if self.status == "analyzed" else self.status, "comparison_id": self.comparison_id,
                "arms": [a.arm_id for a in self.arms], "varied": list(self.varied), "held_fixed": list(self.held_fixed),
                "finding": self.finding}

    def to_json(self) -> dict:
        return {**self.submission(), "isolated_element": self.isolated_element, "attribution": self.attribution,
                "peer": self.peer, "warnings": list(self.warnings), "source_ids": list(self.source_ids),
                "uncertainty": self.uncertainty, "arm_results": [a.to_json() for a in self.arms]}


def parse_varied(rows: list[AbRow]) -> tuple[list[str], list[str], bool]:
    """(element tags, verbatim change sentences, confounded flag) from the treatment-side design text."""
    text = " ".join(dict.fromkeys(r.changed_element for r in rows))
    tags = [name for name, pat in _TAGS if re.search(pat, text, re.I)]
    if "ad copy language" in tags and "primary copy (opening line)" in tags:
        tags.remove("primary copy (opening line)")  # the caption text differs only because the language differs
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text)
                 if re.search(r"changed|adds|added|language|different|also|presentation", s, re.I)
                 and not re.match(r"This is the|Use the|Arm B contains", s)]
    return tags, list(dict.fromkeys(sentences)), bool(_CONFOUND.search(text))


def parse_held_fixed(rows: list[AbRow]) -> list[str]:
    for r in rows:
        t = r.held_fixed
        m = re.search(r"(?:shared|controls and observed settings:)\s*(.+?)(?:\.\s|\.$)", t, re.I)
        if m:
            items = re.split(r",\s*(?:and\s+)?|\s+and\s+", m.group(1))
            return [i.strip() for i in items if i.strip()]
        m = re.match(r"Same\s+(.+?)(?:\.\s|\.$|$)", t)
        if m:
            return [i.strip() for i in re.split(r",\s*(?:and\s+)?|\s+and\s+", m.group(1)) if i.strip()]
    return []


def _fmt_money(x: Optional[Decimal]) -> str:
    return "n/a" if x is None else f"${x:,.2f}".replace(".00", "")


def _arm_sentence(a: ArmResult, req) -> str:
    m = a.metrics
    p, s = m.primary, m.secondary
    bits = []
    inp = p.inputs
    if p.status is MetricStatus.CONFIRMED and p.value is not None:
        if req.objective == "cost_per_outcome":
            bits.append(f"{inp['outcomes_confirmed']} {req.success_event} at {_fmt_money(round_output(p.value))} each on {_fmt_money(round_output(inp['spend_confirmed_usd']))} spend")
        else:
            bits.append(f"{p.name} {round_output(p.value)} ({inp['outcomes_confirmed']} outcomes on {_fmt_money(round_output(inp['spend_confirmed_usd']))})")
    else:
        bits.append(f"{p.name} {p.status.value}")
    if s.status is MetricStatus.CONFIRMED and s.value is not None:
        verdict = "meets" if s.meets_limit else "misses"
        bits.append(f"{s.name} {round_output(s.value)}% ({s.numerator}/{s.denominator}) {verdict} {s.operator} {s.limit}%")
    else:
        bits.append(f"{s.name} {s.status.value} (limit check null)")
    return f"{a.arm_id}: " + "; ".join(bits)


def analyze_comparison(ev: CaseEvidence, view: AbComparisonView) -> ComparisonAnalysis:
    req = ev.request
    arms_ids = list(view.arm_ids)
    arms: list[ArmResult] = []
    warn: list[str] = []
    peer = False
    for arm in arms_ids:
        rows = [r for r in view.rows if r.arm_id == arm]
        dids = tuple(sorted({r.delivery_id for r in rows}))
        dels = [ev.delivery(d) for d in dids]
        for d in dels:
            if ev.scope_view(d.scope_id).kind is ScopeKind.PEER:
                peer = True
        ads = tuple(sorted({d.ad_id for d in dels}))
        scopes = tuple(sorted({d.scope_id for d in dels}))
        g = metrics.evaluate_group(ev, delivery_ids=dids)
        arms.append(ArmResult(arm, dids, ads, scopes, g))
    tags, sentences, confounded = parse_varied([r for r in view.rows])
    held = parse_held_fixed(list(view.rows))
    if not view.complete:
        warn.append("INCOMPLETE_COMPARISON: some rows are not visible at as_of or not in this case")
    if len(arms) < 2:
        warn.append("MISSING_ARM")
    isolated = tags[0] if (len(tags) == 1 and not confounded and "unspecified" not in tags[0]) else None
    attribution = "isolated_element" if isolated else "full_variant_only"
    if not tags:
        warn.append("VARIED_ELEMENT_NOT_PARSED")
    statuses = {a.metrics.primary.status for a in arms} | {a.metrics.secondary.status for a in arms}
    if len(arms) < 2 or not view.complete:
        status = "incomplete"
    elif MetricStatus.PENDING in statuses:
        status = "inconclusive_pending"
    elif all(a.metrics.primary.status is MetricStatus.CONFIRMED for a in arms):
        status = "analyzed"
    else:
        status = "unavailable"
    unc: dict = {}
    if len(arms) == 2 and all(a.metrics.secondary.denominator is not None for a in arms):
        sa, sb = arms[0].metrics.secondary, arms[1].metrics.secondary
        if sa.status is MetricStatus.CONFIRMED and sb.status is MetricStatus.CONFIRMED:
            unc["secondary_rate"] = stats.describe(stats.Proportion(sa.numerator, sa.denominator),
                                                   stats.Proportion(sb.numerator, sb.denominator))
    sent = [f"{_arm_sentence(a, req)}." for a in arms]
    if status != "analyzed":
        sent.append(f"Comparison is {status.replace('_', ' ')}: pending or missing reports are not treated as zero.")
    if isolated:
        sent.append(f"Only {isolated} differs, so the result can be credited to it for this audience and placement.")
    elif tags:
        sent.append("Several elements differ (" + ", ".join(tags) + "), so this compares the full variants and does not credit one element.")
    else:
        sent.append("The design text does not isolate one element, so the result is a full-variant comparison.")
    srcs = tuple(dict.fromkeys(
        [view.comparison_id] + [s for a in arms for s in (a.metrics.primary.source_ids + a.metrics.secondary.source_ids)]
        + [d for a in arms for d in a.delivery_ids]))
    return ComparisonAnalysis(view.comparison_id, status, tuple(arms), tuple(tags or sentences), tuple(held), isolated,
                              attribution, " ".join(sent), peer, tuple(warn), srcs, unc)


def analyze_all(ev: CaseEvidence, comparison_ids: Optional[list[str]] = None) -> list[ComparisonAnalysis]:
    out = []
    for v in ev.ab_comparisons():
        if comparison_ids is not None and v.comparison_id not in comparison_ids:
            continue
        out.append(analyze_comparison(ev, v))
    return out
