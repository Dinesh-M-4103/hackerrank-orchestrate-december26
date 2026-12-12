"""Explicit, machine-checkable directives found in a request's free text.

Only wording that states a numeric or structural rule is turned into a HARD directive:
  * minimum confirmed outcomes before funding ("Require at least N confirmed outcomes ...")
  * a cap shared by named ads, with dated amounts ("The shared cap covers ad_A and ad_B together ... effective on D is $N");
    the latest amount effective on/before as_of applies, later-dated amounts are ignored
  * per-ad contribution terms stated in the text ("... $22 per qualifying unit for ad_09 and $25 for ad_11") when
    published/effective on/before as_of
  * at-most-one booking wording ("at most one", "just one", "only one", "choose one of", "full-budget alternatives")
  * a block price ("one more $125 block")
Everything else (closure wording such as "Boston is closed", reference deliveries, bundles ...) is only recorded as a
HINT / unsupported pattern: closure sentences are NOT turned into exclusions because they can refer to an ad or dealer
rather than the whole scope (sample case_35 "the cheaper West Midlands dealer has stopped taking appointments").
Structured request fields stay authoritative.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Optional

from .intent import split_sentences

_AD = r"ad_\d+"
_MIN_OUT = re.compile(r"\bat least (\d+) confirmed outcomes?\b", re.I)
_SHARED_COVERS = re.compile(rf"shared cap covers ({_AD})(?:,? (?:and )?({_AD}))*(?: and ({_AD}))?", re.I)
_SHARED_AMOUNT = re.compile(r"shared cap published and effective on (\d{4}-\d{2}-\d{2}) (?:was|is) \$(\d[\d,]*(?:\.\d+)?)", re.I)
_CONTRIB_DATE = re.compile(r"effective on (\d{4}-\d{2}-\d{2})", re.I)
_CONTRIB_PAIR = re.compile(rf"\$(\d[\d,]*(?:\.\d+)?)(?: per [a-z\- ]+?)? for ({_AD})", re.I)
_ONE_ONLY = re.compile(r"\b(at most one|just one|only one|choose one|use at most one|one of the (?:two|three)|full-budget alternatives|"
                       r"reserve only one|book at most one|can book just one|no partial blocks?|cannot be prorated)\b", re.I)
_BLOCK = re.compile(r"\bone more \$(\d[\d,]*(?:\.\d+)?) block\b", re.I)
_CLOSURE = re.compile(r"\b(is closed|are closed|has ended|have ended|already assigned|run out of|out of [A-Za-z\- ]+ slots|"
                      r"nearly out of|stopped taking|no longer (?:available|taking)|has no remaining)\b", re.I)
_REF = re.compile(r"\b(delivery_\d+)\b[^.]*reference", re.I)
_BUNDLE = re.compile(r"\b(bundle|overlaps both standalone)\b", re.I)


@dataclass(frozen=True)
class SharedCap:
    ad_ids: tuple[str, ...]
    cap_usd: Decimal
    effective_on: date
    superseded_amounts: tuple[tuple[date, Decimal], ...]  # other dated amounts seen (earlier or ignored-future)
    text: str


@dataclass(frozen=True)
class ContributionTerm:
    ad_id: str
    contribution_usd: Decimal
    effective_on: Optional[date]
    text: str


@dataclass(frozen=True)
class Directives:
    min_confirmed_outcomes: Optional[int] = None
    at_most_one_booking: bool = False
    block_budget_usd: Optional[Decimal] = None
    shared_caps: tuple[SharedCap, ...] = ()
    contributions: tuple[ContributionTerm, ...] = ()
    reference_deliveries: tuple[str, ...] = ()
    closure_hints: tuple[str, ...] = ()
    unsupported: tuple[str, ...] = ()  # codes of recognised-but-unsupported patterns
    notes: tuple[str, ...] = ()

    def contribution_for(self, ad_id: str) -> Optional[ContributionTerm]:
        hits = [c for c in self.contributions if c.ad_id == ad_id]
        return hits[-1] if hits else None

    def to_json(self) -> dict:
        return {
            "min_confirmed_outcomes": self.min_confirmed_outcomes, "at_most_one_booking": self.at_most_one_booking,
            "block_budget_usd": self.block_budget_usd,
            "shared_caps": [{"ad_ids": list(s.ad_ids), "cap_usd": s.cap_usd, "effective_on": s.effective_on,
                             "other_amounts": [[d, a] for d, a in s.superseded_amounts]} for s in self.shared_caps],
            "contributions": [{"ad_id": c.ad_id, "contribution_usd": c.contribution_usd, "effective_on": c.effective_on}
                              for c in self.contributions],
            "reference_deliveries": list(self.reference_deliveries), "closure_hints": list(self.closure_hints),
            "unsupported": list(self.unsupported), "notes": list(self.notes)}


def parse_directives(question: str, as_of: date) -> Directives:
    sents = [s for s, _ in split_sentences(question)]
    min_out = None
    one_only = False
    block = None
    shared_ads: list[str] = []
    shared_amounts: list[tuple[date, Decimal, str]] = []
    contribs: list[ContributionTerm] = []
    refs: list[str] = []
    closure: list[str] = []
    unsupported: list[str] = []
    notes: list[str] = []
    for s in sents:
        m = _MIN_OUT.search(s)
        if m:
            n = int(m.group(1))
            min_out = n if min_out is None else max(min_out, n)  # several statements: the stricter one
        if _ONE_ONLY.search(s):
            one_only = True
        b = _BLOCK.search(s)
        if b:
            block = Decimal(b.group(1).replace(",", ""))
        if re.search(r"shared cap", s, re.I):
            if "covers" in s.lower():
                shared_ads = re.findall(_AD, s, re.I)
            am = _SHARED_AMOUNT.search(s)
            if am:
                shared_amounts.append((date.fromisoformat(am.group(1)), Decimal(am.group(2).replace(",", "")), s))
        if re.search(r"contribution", s, re.I) and _CONTRIB_PAIR.search(s):
            d = _CONTRIB_DATE.search(s)
            eff = date.fromisoformat(d.group(1)) if d else None
            for amt, ad in _CONTRIB_PAIR.findall(s):
                contribs.append(ContributionTerm(ad.lower(), Decimal(amt.replace(",", "")), eff, s))
        r = _REF.search(s)
        if r:
            refs.append(r.group(1).lower())
        if _CLOSURE.search(s):
            closure.append(s[:160])
        if _BUNDLE.search(s):
            unsupported.append("bundle_or_overlapping_bookings")
    shared: list[SharedCap] = []
    if shared_ads and shared_amounts:
        usable = sorted([(d, a, t) for d, a, t in shared_amounts if d <= as_of], key=lambda x: x[0])
        if usable:
            d, a, t = usable[-1]
            others = tuple((dd, aa) for dd, aa, _ in sorted(shared_amounts, key=lambda x: x[0]) if (dd, aa) != (d, a))
            shared.append(SharedCap(tuple(sorted(set(x.lower() for x in shared_ads))), a, d, others, t))
            if any(dd > as_of for dd, _, _ in shared_amounts):
                notes.append("a shared-cap amount dated after as_of was ignored")
        else:
            notes.append("shared cap stated but no amount effective on/before as_of")
            unsupported.append("shared_cap_without_effective_amount")
    elif shared_ads and not shared_amounts:
        unsupported.append("shared_cap_without_amount")
    usable_c = [c for c in contribs if c.effective_on is None or c.effective_on <= as_of]
    if len(usable_c) != len(contribs):
        notes.append("contribution terms dated after as_of were ignored")
    return Directives(min_out, one_only, block, tuple(shared), tuple(usable_c), tuple(dict.fromkeys(refs)),
                      tuple(closure), tuple(dict.fromkeys(unsupported)), tuple(notes))
