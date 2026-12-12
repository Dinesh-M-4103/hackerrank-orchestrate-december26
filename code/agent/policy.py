"""Typed resolver for ad-specific limit records (`ad_limits`).

Facts about the source (docs/project/DATA_AUDIT.md): every record carries `max_spend_usd` (0 allowed) and an
`effective_on` / `reported_on` pair; `remaining_capacity` is NULL in most rows; `reason` is free policy text with 263
distinct strings. Supersession is expressed only in text, so it is applied ONLY where the text supports it:

1. EXPLICIT: a record whose text says it is superseded ("... superseded by the signed handoff", "The signed quote
   supersedes it") is superseded when a visible, signed, non-provisional record for the same (scope, ad) exists that was
   reported on/after it. If that signed record is not visible the record stays active and is flagged unresolved.
2. INFERRED (flagged): a record labelled provisional / preliminary / earlier / unsigned / initial is dropped when a
   LATER-reported non-provisional record exists for the same (scope, ad). If it is the only one it stays active,
   flagged `provisional_only`.
3. Nothing else is superseded. "Newest wins" is NOT assumed: if several non-superseded records disagree on the cap the
   result is CONFLICT with the MIN cap as a conservative bound.

Caps are per (scope, ad) and are never summed. They are separate from the scope-level cap in case_scopes
(`Scope.max_spend_usd`), which is a different hard limit that Phase 3 must also respect (use the minimum).
Absence of any visible ad limit = UNKNOWN, not unrestricted.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import Enum
from typing import Optional

from .evidence import CaseEvidence
from .records import AdLimit


class LimitStatus(str, Enum):
    RESOLVED = "resolved"  # one effective cap value
    ZERO_CAP = "zero_cap"  # effective cap is 0: not bookable
    CONFLICT = "conflict"  # active records disagree; conservative_cap_usd = min
    NO_VISIBLE_LIMIT = "no_visible_limit"  # unknown, NOT unrestricted


class Category(str, Enum):
    PROVISIONAL_LABEL = "provisional_label"
    EXPLICIT_SUPERSEDED_TEXT = "explicit_superseded_text"
    SIGNED = "signed"
    FORWARD_LOOKING = "forward_looking"
    CREATIVE_RESTRICTION = "creative_restriction"
    TEST_TERMS = "test_terms"
    INDIVISIBLE_BOOKING = "indivisible_booking"
    LOCAL_CAPACITY = "local_capacity"
    MARKET_MISMATCH = "market_mismatch"
    NO_CAPACITY = "no_capacity"
    FINANCE_TERMS = "finance_terms"  # contribution per qualifying order (net_value input)
    NOT_APPROVED = "not_approved"  # text says it is not approved for the current booking: never applicable


_PATTERNS: tuple[tuple[Category, re.Pattern[str]], ...] = (
    (Category.EXPLICIT_SUPERSEDED_TEXT, re.compile(r"supersed", re.I)),
    (Category.PROVISIONAL_LABEL, re.compile(
        r"\b(provisional|preliminary|unsigned|earlier|initial(ly)?|working draft|first quote|mock-up initially|"
        r"preliminary art|provisional layout|assumed)\b", re.I)),
    (Category.SIGNED, re.compile(r"(?<!un)\bsigned\b", re.I)),
    (Category.FORWARD_LOOKING, re.compile(
        r"\b(next (release|booking|allocation|review|placement|flight|week|schedule|pickup|roster)|later "
        r"(assignment|creative)|resumes at the next|after the next|will be handed|switches to)\b", re.I)),
    (Category.CREATIVE_RESTRICTION, re.compile(
        r"\b(creative|artwork|render|caption|video|image|photo|tile|gallery|cover|cut|slot spec|presentation|"
        r"must show|excluded|require[sd]?|keep the|show a)\b", re.I)),
    (Category.TEST_TERMS, re.compile(r"(media floor|per arm|each arm|readout setup|accelerated|standard costs)", re.I)),
    (Category.INDIVISIBLE_BOOKING, re.compile(r"(indivisible|no partial placement|full block price|full \$[\d.,]+ booking)", re.I)),
    (Category.LOCAL_CAPACITY, re.compile(r"cannot be transferred", re.I)),
    (Category.MARKET_MISMATCH, re.compile(r"names the other market", re.I)),
    (Category.NO_CAPACITY, re.compile(r"no remaining eligible", re.I)),
    (Category.FINANCE_TERMS, re.compile(r"contribution (?:is )?\$[\d,]+(?:\.\d+)?", re.I)),
    (Category.NOT_APPROVED, re.compile(r"not approved", re.I)),
)
_CONTRIBUTION = re.compile(r"contribution (?:is )?\$([\d,]+(?:\.\d+)?)", re.I)
_BOOKING_TOTAL = re.compile(r"(?:\$([\d,]+(?:\.\d+)?) total|full \$([\d,]+(?:\.\d+)?) booking|\$([\d,]+(?:\.\d+)?) total, one market)", re.I)


def classify_reason(reason: str) -> tuple[Category, ...]:
    return tuple(cat for cat, pat in _PATTERNS if pat.search(reason))


@dataclass(frozen=True)
class LimitRule:
    source_id: str  # ad_limits.limit_id
    table: str
    scope_id: str
    ad_id: str
    cap_usd: Optional[Decimal]
    remaining_capacity: Optional[int]
    effective_on: date
    reported_on: date
    reason: str
    categories: tuple[Category, ...]
    booking_total_usd: Optional[Decimal] = None  # parsed from indivisible-booking text (unverified)

    @property
    def is_provisional(self) -> bool:
        return Category.PROVISIONAL_LABEL in self.categories or Category.EXPLICIT_SUPERSEDED_TEXT in self.categories

    @property
    def is_signed_authoritative(self) -> bool:
        return Category.SIGNED in self.categories and not self.is_provisional


def make_rule(lim: AdLimit) -> LimitRule:
    cats = classify_reason(lim.reason)
    total = None
    m = _BOOKING_TOTAL.search(lim.reason)
    if m and Category.INDIVISIBLE_BOOKING in cats:
        total = Decimal(next(g for g in m.groups() if g).replace(",", ""))
    return LimitRule(lim.limit_id, "ad_limits", lim.scope_id, lim.ad_id, lim.max_spend_usd, lim.remaining_capacity,
                     lim.effective_on, lim.reported_on, lim.reason, cats, total)


@dataclass(frozen=True)
class Supersession:
    rule: LimitRule
    superseded_by: Optional[str]  # source_id of the superseding record
    basis: str  # "explicit_text" | "provisional_label_and_later_record"
    inferred: bool


@dataclass(frozen=True)
class ResolvedLimit:
    scope_id: str
    ad_id: str
    status: LimitStatus
    cap_usd: Optional[Decimal]  # effective cap (RESOLVED / ZERO_CAP); None for CONFLICT / NO_VISIBLE_LIMIT
    conservative_cap_usd: Optional[Decimal]  # always the safest bound available (min of active caps), else None
    remaining_capacity: Optional[int]  # min over active non-null values
    active: tuple[LimitRule, ...]
    superseded: tuple[Supersession, ...]
    announced: tuple[LimitRule, ...]  # reported by as_of, effective later: informational, NOT applicable
    qualitative: tuple[LimitRule, ...]  # active rules carrying creative / test / booking / capacity restrictions
    flags: tuple[str, ...]
    conflicts: tuple[str, ...]

    @property
    def needs_conservative_handling(self) -> bool:
        return self.status in (LimitStatus.CONFLICT, LimitStatus.NO_VISIBLE_LIMIT) or any(
            f in ("provisional_only", "explicit_supersession_unresolved") for f in self.flags)

    @property
    def source_ids(self) -> tuple[str, ...]:
        return tuple(r.source_id for r in self.active) + tuple(s.rule.source_id for s in self.superseded)


_QUALITATIVE = {Category.CREATIVE_RESTRICTION, Category.TEST_TERMS, Category.INDIVISIBLE_BOOKING,
                Category.LOCAL_CAPACITY, Category.MARKET_MISMATCH, Category.NO_CAPACITY}


def resolve_rules(scope_id: str, ad_id: str, visible: list[AdLimit], announced: list[AdLimit] = ()) -> ResolvedLimit:
    """Resolve already-visible limits for one (scope, ad). Pure: no I/O, no as_of logic (visibility is the caller's)."""
    rules = sorted((make_rule(l) for l in visible), key=lambda r: (r.reported_on, r.source_id))
    ann = tuple(sorted((make_rule(l) for l in announced), key=lambda r: (r.effective_on, r.source_id)))
    flags: list[str] = []
    conflicts: list[str] = []
    if ann:
        flags.append("announced_not_effective")
    if not rules:
        return ResolvedLimit(scope_id, ad_id, LimitStatus.NO_VISIBLE_LIMIT, None, None, None, (), (), ann, (),
                             tuple(flags), ())

    superseded: dict[str, Supersession] = {}
    # 0. text that says "not approved" is never applicable (e.g. "Next-cycle finance revision ... Not approved for
    #    the current booking")
    for r in rules:
        if Category.NOT_APPROVED in r.categories:
            superseded[r.source_id] = Supersession(r, None, "not_approved_text", False)
    # 1. explicit supersession (text says "superseded"/"supersedes") needs a visible signed authoritative successor
    for r in rules:
        if Category.EXPLICIT_SUPERSEDED_TEXT in r.categories and r.source_id not in superseded:
            succ = [s for s in rules if s.source_id != r.source_id and s.is_signed_authoritative
                    and s.reported_on >= r.reported_on and Category.EXPLICIT_SUPERSEDED_TEXT not in s.categories]
            if succ:
                superseded[r.source_id] = Supersession(r, succ[-1].source_id, "explicit_text", False)
            else:
                flags.append("explicit_supersession_unresolved")
                conflicts.append(f"{r.source_id} says it is superseded but no signed successor is visible")
    # 2. provisional label + a strictly later-reported non-provisional record (inferred)
    for r in rules:
        if r.source_id in superseded or Category.EXPLICIT_SUPERSEDED_TEXT in r.categories:
            continue
        if Category.PROVISIONAL_LABEL in r.categories:
            later = [s for s in rules if s.reported_on > r.reported_on and not s.is_provisional
                     and s.source_id not in superseded]
            if later:
                superseded[r.source_id] = Supersession(r, later[-1].source_id, "provisional_label_and_later_record", True)
                flags.append("inferred_supersession")
    active = tuple(r for r in rules if r.source_id not in superseded)
    if active and all(r.is_provisional for r in active):
        flags.append("provisional_only")

    caps = sorted({r.cap_usd for r in active if r.cap_usd is not None})
    caps_all = [r.cap_usd for r in active if r.cap_usd is not None]
    cap_min = min(caps_all) if caps_all else None
    capacity_vals = [r.remaining_capacity for r in active if r.remaining_capacity is not None]
    remaining = min(capacity_vals) if capacity_vals else None
    if len(caps) > 1:
        status, cap = LimitStatus.CONFLICT, None
        conflicts.append("active records disagree on cap: " + ", ".join(
            f"{r.source_id}={r.cap_usd}" for r in active if r.cap_usd is not None))
    elif len(caps) == 1:
        cap = caps[0]
        status = LimitStatus.ZERO_CAP if cap == 0 else LimitStatus.RESOLVED
    else:
        status, cap = LimitStatus.NO_VISIBLE_LIMIT, None
    qualitative = tuple(r for r in active if _QUALITATIVE & set(r.categories))
    return ResolvedLimit(scope_id, ad_id, status, cap, cap_min, remaining, active, tuple(superseded.values()), ann,
                         qualitative, tuple(dict.fromkeys(flags)), tuple(conflicts))


def resolve_limit(ev: CaseEvidence, scope_id: str, ad_id: str, *, include_announced: bool = False) -> ResolvedLimit:
    """Resolve the applicable (reported AND effective by as_of) limit records of one (scope, ad) of the case.
    Not-yet-effective policies are excluded unless `include_announced=True` (internal audits only; tools never set it)."""
    ann = ev.announced_limits(scope_id=scope_id, ad_id=ad_id) if include_announced else []
    return resolve_rules(scope_id, ad_id, ev.limits(scope_id=scope_id, ad_id=ad_id), ann)


def resolve_all_limits(ev: CaseEvidence) -> dict[tuple[str, str], ResolvedLimit]:
    """Every (scope, ad) with at least one applicable limit record, deterministic order."""
    keys = sorted({(l.scope_id, l.ad_id) for l in ev.limits()})
    return {k: resolve_limit(ev, *k) for k in keys}


@dataclass(frozen=True)
class FinanceTerm:
    """Per-order contribution published in limit text (net_value input when the request has no outcome_value_usd)."""
    source_id: str
    scope_id: str
    ad_id: str
    contribution_usd: Decimal
    signed: bool
    approved: bool
    reported_on: date
    effective_on: date
    booking_total_usd: Optional[Decimal]


def finance_terms(ev: CaseEvidence, scope_id: str, ad_id: str) -> list[FinanceTerm]:
    """All visible finance-term records for a (scope, ad), including unsigned / not-approved ones (flagged)."""
    out = []
    for lim in ev.limits(scope_id=scope_id, ad_id=ad_id):
        m = _CONTRIBUTION.search(lim.reason)
        if not m:
            continue
        rule = make_rule(lim)
        total = re.search(r"full \$([\d,]+(?:\.\d+)?) booking", lim.reason)
        out.append(FinanceTerm(lim.limit_id, lim.scope_id, lim.ad_id, Decimal(m.group(1).replace(",", "")),
                               Category.SIGNED in rule.categories, Category.NOT_APPROVED not in rule.categories,
                               lim.reported_on, lim.effective_on,
                               Decimal(total.group(1).replace(",", "")) if total else None))
    return sorted(out, key=lambda t: (t.reported_on, t.source_id))


def applicable_finance_term(ev: CaseEvidence, scope_id: str, ad_id: str) -> tuple[Optional[FinanceTerm], list[str]]:
    """The single signed + approved term, or (None, reasons) when absent or ambiguous (several differing values)."""
    terms = [t for t in finance_terms(ev, scope_id, ad_id) if t.signed and t.approved]
    if not terms:
        return None, ["no signed approved finance term visible"]
    values = {t.contribution_usd for t in terms}
    if len(values) > 1:
        return None, ["signed approved finance terms disagree: " + ", ".join(f"{t.source_id}={t.contribution_usd}" for t in terms)]
    return terms[-1], []
