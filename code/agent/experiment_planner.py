"""Proposed-experiment feasibility: cost, fees, capacity and timing from VISIBLE terms only.

Terms are read from (a) active, visible ad-limit text (after the policy resolver has dropped superseded / provisional / future
records) and (b) the request question. Nothing is invented: if no price is stated, cost fields are omitted (not assumed free).
Formulas (stated in the quote texts themselves):
  estimated_cost = 2 * media_per_arm + one-time setup fee          (or the slot's stated total for multi-slot quotes)
  available_for_test = budget - sum(rollout allocations)           (= unallocated_budget_usd; the test never changes the rollout)
  delivery_days = ceil(required_per_arm / per_arm_per_day); result_date = start + delivery_days + review_days (start = day 0)
  fits_budget = estimated_cost <= available_for_test;  fits_deadline only when the question states a result date.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Optional

from . import policy
from .evidence import CaseEvidence

_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7}
MONEY = r"\$\s*([0-9][0-9,]*(?:\.[0-9]+)?)"


def parse_date(text: str, year: int) -> Optional[date]:
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", text)
    if m:
        return date(int(m[1]), int(m[2]), int(m[3]))
    m = re.search(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})\b", text, re.I)
    if m:
        return date(year, _MONTHS[m[1].lower()], int(m[2]))
    return None


def _d(x: str) -> Decimal:
    return Decimal(x.replace(",", ""))


@dataclass(frozen=True)
class TestQuote:
    label: str
    source_id: str
    media_per_arm: Optional[Decimal] = None
    setup_fee: Decimal = Decimal(0)
    total_cost: Optional[Decimal] = None  # stated slot total (overrides arms formula)
    required_per_arm: Optional[int] = None
    available_per_arm: Optional[int] = None
    per_day_per_arm: Optional[int] = None
    review_days: Optional[int] = None
    start: Optional[date] = None
    text: str = ""

    def cost(self) -> Optional[Decimal]:
        if self.total_cost is not None:
            return self.total_cost
        if self.media_per_arm is not None:
            return 2 * self.media_per_arm + self.setup_fee
        return None

    def delivery_days(self) -> Optional[int]:
        if self.required_per_arm is None or not self.per_day_per_arm:
            return None
        return math.ceil(self.required_per_arm / self.per_day_per_arm)

    def result_date(self) -> Optional[date]:
        dd, rd = self.delivery_days(), self.review_days
        if self.start is None or dd is None or rd is None:
            return None
        return self.start + timedelta(days=dd + rd)

    def capacity_ok(self) -> Optional[bool]:
        if self.required_per_arm is None or self.available_per_arm is None:
            return None
        return self.available_per_arm >= self.required_per_arm


def _words_or_int(s: str) -> int:
    return int(s) if s.isdigit() else _NUM_WORDS[s.lower()]


def parse_quote_text(text: str, source_id: str, year: int) -> list[TestQuote]:
    """Parse the three quote families found in ad_limits.reason and the question-stated per-arm terms."""
    out: list[TestQuote] = []
    review = None
    m = re.search(r"allow (\d+|one|two|three|four|five|six|seven) (?:more )?days? after delivery", text, re.I)
    if m:
        review = _words_or_int(m[1])
    start = None
    m = re.search(r"test slot is ([A-Za-z]+ \d+)", text, re.I) or re.search(r"clearance .{0,60}?begins (\d{4}-\d\d-\d\d)", text, re.I) \
        or re.search(r"\bStart ([A-Za-z]+ \d+)", text)
    if m:
        start = parse_date(m[1], year)
    slots = re.split(r"(?=\b(?:Standard|Accelerated) costs\b)", text)
    if len(slots) > 1:
        for chunk in slots[1:]:
            lab = chunk.split()[0].lower()
            tot = re.search(r"costs " + MONEY + r" total", chunk)
            req = re.search(r"needs (\d+)(?: assigned| unique)?(?: users| people)? per arm", chunk)
            av = (re.search(r"has (\d+) available per arm", chunk) or re.search(r"has (\d+) approved unique users per arm", chunk)
                  or re.search(r"(\d+)(?: approved unique users)? per arm in total", chunk))
            pd = re.search(r"(?:delivers|can deliver) (\d+) per arm per day", chunk)
            out.append(TestQuote(lab, source_id, total_cost=_d(tot[1]) if tot else None,
                                 required_per_arm=int(req[1]) if req else None,
                                 available_per_arm=int(av[1]) if av else None, per_day_per_arm=int(pd[1]) if pd else None,
                                 review_days=review, start=start, text=chunk.strip()[:240]))
        return out
    media = re.search(r"media floor is " + MONEY + r" for each arm", text, re.I) or re.search(r"Media is " + MONEY + r" per arm", text, re.I)
    if media:
        setup = re.search(r"readout setup is " + MONEY, text, re.I)
        req = re.search(r"(?:must book|takes) (\d+)(?: distinct| unique)? (?:eligible )?(?:recipients|people|users)?(?: per arm)?", text, re.I)
        av = re.search(r"(\d+) available per arm", text, re.I) or re.search(r"has (\d+) available per arm", text, re.I)
        pd = re.search(r"(?:assigned per arm per day|(\d+) per arm each day)", text, re.I)
        pdn = re.search(r"(\d+) assigned per arm per day", text, re.I) or re.search(r"assign (\d+) per arm each day", text, re.I)
        out.append(TestQuote("quote", source_id, media_per_arm=_d(media[1]), setup_fee=_d(setup[1]) if setup else Decimal(0),
                             required_per_arm=int(req[1]) if req else None, available_per_arm=int(av[1]) if av else None,
                             per_day_per_arm=int(pdn[1]) if pdn else None, review_days=review, start=start, text=text[:240]))
    return out


def parse_question_terms(question: str) -> Optional[TestQuote]:
    m = re.search(r"at least " + MONEY + r" of media per arm(?: plus a one-time " + MONEY + r" setup fee)?", question, re.I) \
        or re.search(r"(?:experiment at|the) " + MONEY + r"(?: of media)?[- ]?(?:for each arm|per[- ]arm)", question, re.I)
    if not m:
        return None
    setup = Decimal(0)
    if m.lastindex and m.lastindex >= 2 and m.group(2):
        setup = _d(m.group(2))
    return TestQuote("question", "request.question", media_per_arm=_d(m.group(1)), setup_fee=setup, text=m.group(0))


_DATE = r"((?:\d{4}-\d\d-\d\d)|(?:(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2}))"
_DL = [re.compile(r"\b(?:by|before|until)\s+(?:the\s+)?" + _DATE + r"\b", re.I),
       re.compile(_DATE + r"\s+(?:result\s+)?(?:deadline|readout|review)\b", re.I),
       re.compile(r"\b(?:review|readout|deadline)\s+(?:is\s+)?(?:on\s+|falls on\s+)?" + _DATE, re.I)]
_RESULT_WORDS = re.compile(r"\b(report|settle|result|readout|review|deadline)\b", re.I)


def question_deadline(question: str, year: int) -> Optional[date]:
    """Result/readout deadline stated in the question (month-day resolved against the as_of year). The decision_deadline
    column is NOT used here; only a date the text ties to results, readouts, reviews or deadlines."""
    for sent in re.split(r"(?<=[.?!])\s+", question):
        if not _RESULT_WORDS.search(sent):
            continue
        for rx in _DL:
            m = rx.search(sent)
            if m:
                d = parse_date(m.group(1), year)
                if d:
                    return d
    return None


def visible_quotes(ev: CaseEvidence, scope_ids: Optional[list[str]] = None) -> list[TestQuote]:
    """Quotes from ACTIVE (visible, non-superseded, non-provisional) limit texts of the case's funding scopes."""
    quotes: list[TestQuote] = []
    seen: set[str] = set()
    year = ev.request.as_of.year
    for sv in ev.scope_views():
        if not sv.fundable or (scope_ids is not None and sv.scope.scope_id not in scope_ids):
            continue
        for ad_id in sorted({d.ad_id for d in ev.deliveries(scope_id=sv.scope.scope_id)}):
            rl = policy.resolve_limit(ev, sv.scope.scope_id, ad_id)
            for r in rl.active:
                if r.source_id in seen:
                    continue
                seen.add(r.source_id)
                text = next((l.reason for l in ev.limits(sv.scope.scope_id, ad_id) if l.limit_id == r.source_id), "")
                quotes.extend(parse_quote_text(text, r.source_id, year))
    return quotes


@dataclass(frozen=True)
class Feasibility:
    quote_label: Optional[str]
    estimated_cost_usd: Optional[Decimal]
    available_for_test_usd: Decimal
    fits_budget: Optional[bool]
    shortfall_usd: Optional[Decimal]
    result_date: Optional[date]
    deadline: Optional[date]
    fits_deadline: Optional[bool]
    capacity_ok: Optional[bool]
    required_per_arm: Optional[int]
    available_per_arm: Optional[int]
    delivery_days: Optional[int]
    review_days: Optional[int]
    feasible: Optional[bool]
    source_ids: tuple[str, ...]
    notes: tuple[str, ...]

    def submission_fields(self) -> dict:
        d: dict = {}
        if self.estimated_cost_usd is not None:
            d["estimated_cost_usd"] = self.estimated_cost_usd
            d["available_for_test_usd"] = self.available_for_test_usd
            d["fits_budget"] = self.fits_budget
            if self.fits_budget is False:
                d["shortfall_usd"] = self.shortfall_usd
        if self.deadline is not None and self.fits_deadline is not None:
            d["fits_deadline"] = self.fits_deadline
            d["result_date"] = self.result_date.isoformat() if self.result_date else None
        if self.required_per_arm is not None:
            d["required_per_arm"] = self.required_per_arm
            d["available_per_arm"] = self.available_per_arm
        return d


def assess(quote: TestQuote, available: Decimal, deadline: Optional[date]) -> Feasibility:
    cost = quote.cost()
    notes: list[str] = []
    fits_b = (cost <= available) if cost is not None else None
    short = (cost - available) if (cost is not None and cost > available) else None
    rd = quote.result_date()
    fits_d = None
    if deadline is not None:
        if rd is None:
            notes.append("deadline stated but result date cannot be computed from visible terms")
        else:
            fits_d = rd <= deadline
    cap = quote.capacity_ok()
    checks = [x for x in (fits_b, fits_d, cap) if x is not None]
    return Feasibility(quote.label, cost, available, fits_b, short, rd, deadline, fits_d, cap, quote.required_per_arm,
                       quote.available_per_arm, quote.delivery_days(), quote.review_days,
                       all(checks) if checks else None, (quote.source_id,), tuple(notes))


def choose(ev: CaseEvidence, available: Decimal, question: str, scope_ids: Optional[list[str]] = None) -> tuple[Optional[Feasibility], list[Feasibility], list[str]]:
    """Return (chosen, all assessed, warnings). With several mutually exclusive slots, pick the feasible slot with the largest
    required sample per arm; if none is feasible, report the cheapest-shortfall slot as infeasible (never silently feasible)."""
    year = ev.request.as_of.year
    deadline = question_deadline(question, year)
    quotes = visible_quotes(ev, scope_ids)
    q = parse_question_terms(question)
    warnings: list[str] = []
    if q is not None:
        if quotes:
            warnings.append("question-stated per-arm terms ignored because a visible signed quote exists")
        else:
            quotes = [q]
    if not quotes:
        return None, [], ["NO_VISIBLE_TEST_PRICE: cost, fee and timing fields are omitted (a test is not assumed free)"]
    assessed = [assess(x, available, deadline) for x in quotes]
    feas = [a for a in assessed if a.feasible]
    if feas:
        best = sorted(feas, key=lambda a: (-(a.required_per_arm or 0), a.estimated_cost_usd or Decimal(0), a.quote_label or ""))[0]
    else:
        best = sorted(assessed, key=lambda a: ((a.shortfall_usd or Decimal(0)), a.quote_label or ""))[0]
    return best, assessed, warnings
