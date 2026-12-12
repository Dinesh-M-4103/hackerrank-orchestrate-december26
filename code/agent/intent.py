"""Conservative rules-based question-intent baseline.

Structured request fields stay authoritative; this module only tags what the free-text question *asks for* and
extracts explicit entities. Nothing is guessed: sentences matching no rule are returned in `unknown_sentences`, and
instructions that need data to interpret (e.g. which market is closed) are reported as hints with `ambiguous` flags.
"Coverage" = recognised patterns, NOT proven semantic accuracy. Advanced interpretation is deferred to later phases.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Iterable, Optional, Sequence

_RULES: tuple[tuple[str, str], ...] = (
    # ---- what is being asked for
    ("allocate_budget", r"\b(how much|commit|divide|allocat\w*|book|fund|spend|split|reserve|buy|invest|rollout|placement|"
                        r"go live|backed)\b"),
    ("explain", r"\b(explain|why|show why|show|justify|account for|state)\b"),
    ("completed_comparison", r"\bcompleted (\w+ ){0,2}(arms?|comparison|trial|test|experiment)\b|\b(both|two) (completed )?arms\b|"
                             r"\bwhat the (completed|historical)\b|\bcompleted\b.{0,40}\b(shows?|supports?|establish)\b|"
                             r"\bwhat actually changed\b|\bhistorical arms?\b"),
    ("propose_test", r"\b(propose|recommend|design|specify|suggest)\b.{0,80}\b(a/b|test|comparison|experiment)\b|"
                     r"\bfollow-up (a/b )?(test|creative test|comparison)\b|\b(test|comparison) (next|slot)\b|"
                     r"\bwhat (to|would you) test\b|\bhow would you test\b|\bsingle (creative )?edit\b"),
    ("creative_edit", r"\b(creative|opening|edit|cut|caption|image|headline|copy|artwork|first frame|opener)\b"),
    ("cite_creative_detail", r"\bcite\b.{0,60}\b(timestamp|image detail|line of copy|detail)\b|\btimestamp\b"),
    ("new_creative_brief", r"\b(brief|new creative|creative brief)\b"),
    ("peer_benchmark", r"\b(peer|benchmark|past campaign|competitor|similar compan\w+)\b"),
    ("pending_evidence", r"\b(pending|arrives?|tomorrow|lands?|still coming|not yet|settles?|unsettled|report (is )?due)\b"),
    ("closed_or_assigned", r"\b(closed|has ended|have ended|ended|already assigned|no longer|not available|is off the table|"
                           r"off the booking|unavailable|paused)\b"),
    ("count_definition", r"^\s*(count|a [a-z\- ]+ counts?|an? [a-z\- ]+ counts?|each [a-z\- ]+ counts?)\b|\bcounts? (once|after|only)\b|"
                         r"\bone [a-z\- ,’']+ per\b|\bcount each\b|\bcounts one\b"),
    ("count_definition_use", r"^\s*(use|credit)\b.{0,60}\b(orders?|checkouts?|units?|installs?|publications?|purchases?|opens?|"
                             r"downloads?|attendees?|demos?|claims?)\b"),
    ("count_definition_credit", r"^\s*(credit|billing will credit|the [a-z&.\- ]+ counts?)\b"),
    ("revision_rule", r"\b(replaces?|supersede[sd]?|latest signed|reconciliation|snapshots?|reconcil\w+)\b"),
    ("cutoff_assumption", r"\b(assume no new|after the request cutoff|at the cutoff|available at the cutoff|as of the cutoff)\b"),
    ("fixed_options", r"\b(fixed booking options|booking options|bundle|standalone|from the \$?\d+ available|three fixed|"
                      r"alternatives)\b"),
    ("audit_definition", r"\b(audit|adjudicated|denominator|misroutes?|zero live|floor|requirement|apply separately)\b"),
    ("language_arms", r"\b(english|spanish|hindi|korean|language|bilingual)\b"),
    ("directive_other", r"^\s*(approve|find|give|reconcile|which of|decide|look|match|review|check)\b"),
    ("asset_observation", r"\b(thumbnails?|assets?|masters?|footage|archive|near-identical|look almost|video|deck)\b"),
    ("indivisible_booking", r"\bno partial\b|\bfull-budget\b|\bfull block\b|\bone more \$?\d+ block\b|\bblocks?\b.{0,30}\b(alternatives?|price)\b|"
                            r"\breservations? (are|is)\b"),
    ("projection_rule", r"\bproject(ed|ion)?\b|\bmultiplying\b|\bround(ed)?\b.{0,30}\b(down|up)\b|\bforecast\b"),
    ("net_adjustment_note", r"\balready reflect\b|\bafter accounting for\b|\bafter returns\b|\boffer credits\b"),
    ("creative_hypothesis", r"^\s*(would|does|do|should|can|could|is|are|will)\b.{5,}\?\s*$"),
    ("inspect_creative", r"\b(look at|match|review|inspect|check)\b.{0,60}\b(clips?|still|shoe|portion|handoff|framing|a/b report|"
                         r"report|creative|ran)\b"),
    ("propose_change", r"\b(propose|recommend|suggest)\b"),
    ("client_goal", r"\b(wants?|asks?|needs?|is considering|is looking)\b"),
    ("reference_delivery", r"\bdelivery_\d+\b.{0,30}\breference\b|\breference extract\b"),
    ("shared_cap", r"\bshared cap\b"),
    ("cap_or_limit", r"\b(cap|caps|limit|ceiling|room|capacity|stock|clearance|approved)\b"),
    ("test_cost_terms", r"\b(per arm|each arm|media floor|setup|set-up|fee|test price|one-time|once)\b|\btest slot\b"),
    ("timing_deadline", r"\b(deadline|review date|by (jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\w*|before the|"
                        r"within \d+ (hours?|days?)|reporting|readout|after delivery|turnaround)\b"),
    ("min_evidence_rule", r"\bat least \d+ confirmed outcomes?\b|\bminimum\b|\bmature\b|\bunproven\b"),
    ("remaining_budget", r"\b(balance|left|remaining|leftover|last \$?\d+|has \$?\d+|have \$?\d+|on hand|unallocated)\b"),
    ("secondary_limit_check", r"\b(limit|ceiling|threshold|rate|tolerate|cushion|percentage-point|pass(es)?|fail(s|ed)?|"
                              r"meets?)\b"),
    ("calculation_request", r"\b(calculate|work out|largest number|how many|cushion|per dollar|net contribution|"
                            r"reversed|tolerate|percentage-point|net value)\b"),
    ("eligibility_audience", r"\b(eligible|eligibility|audience|language|age|market|region|city|device|ios|android|"
                             r"placement|channel|segment|cohort)\b"),
    ("which_ad_where", r"\b(which|what) (version|ad|creative|existing ad|product|market|breakdown)\b|\bwhere (should|could|can)\b|"
                      r"\bwhich breakdown\b"),
    ("claim_or_transfer", r"\b(can we claim|repeat it|usable benchmark|transfer|generaliz\w*|carry over)\b"),
    ("compare_metrics", r"\b(compare|versus|vs\.?|difference|how .{0,30} moved|primary and secondary)\b"),
    ("objective_statement", r"\b(maximi[sz]e|lower|cheaper|cost per|lowest|best|most efficient|more confirmed|"
                            r"contribution|net)\b"),
    ("capacity_note", r"\b(out of|run out of|has run out|nearly out of|stopped taking|slots? (open|left|available)|availability note)\b"),
    ("selection_instruction", r"\b(choose|pick|select|use the|place today|count one|rebuild|estimate the)\b"),
    ("decision_context", r"\b(is (deciding|choosing)|has (reserved|sent|asked)|(signed|finance signed)|is measured on|review is on|"
                         r"report ranks?|ranks? ads?|mentions?|says? (the|that)|looks better|strong .{0,30} result|lost customers|"
                         r"proposed change|apparent winner|copied)\b"),
    ("creative_question", r"\b(visual cue|framing|refresh|survive)\b"),
    ("hold_or_keep", r"\b(hold|keep|leave|do not|don't|only if|unless|should (we|the team))\b"),
    ("background_context", r"\b(client|campaign|team|reviewer|buyer|ops|finance|agency|wants?|asks?|needs?|looks stronger|"
                           r"is (looking|considering)|has a|have a|there is|there are|was|were)\b"),
)
_COMPILED = tuple((name, re.compile(pat, re.I)) for name, pat in _RULES)

_MONEY = re.compile(r"\$\s?(\d[\d,]*(?:\.\d+)?)")
_PCT = re.compile(r"(\d+(?:\.\d+)?)\s?%")
_ID = re.compile(r"\b(ad|delivery|scope|case|campaign|ab-test|outcome-report|secondary-report|ad-limit)[_-]\d+\b", re.I)
_DATE_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_DATE_TEXT = re.compile(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+(\d{1,2})\b")
_WINDOW = re.compile(r"\b(\d+)[- ](hour|day|week)s?\b", re.I)
_TIMESTAMP = re.compile(r"\b(\d{1,2}:\d{2}(?:[–-]\d{1,2}:\d{2})?)\b")
_SENT_SPLIT = re.compile(r"(?<=[.?!])\s+(?=[A-Z$“\"'])")


@dataclass(frozen=True)
class Match:
    category: str
    sentence_index: int
    start: int  # offsets in the ORIGINAL question
    end: int
    text: str


@dataclass(frozen=True)
class MoneyMention:
    amount: Decimal
    sentence_index: int
    context: str  # up to 30 chars after the amount


@dataclass(frozen=True)
class Intent:
    question: str
    sentences: tuple[str, ...]
    matches: tuple[Match, ...]
    categories: tuple[str, ...]  # sorted unique categories excluding background_context
    unknown_sentences: tuple[int, ...]  # indices of sentences with no rule match
    weak_sentences: tuple[int, ...]  # sentences matched only by the generic background_context rule
    money: tuple[MoneyMention, ...]
    percents: tuple[Decimal, ...]
    ids: tuple[str, ...]
    dates: tuple[date, ...]  # ISO dates, plus "Mon DD" resolved against as_of's year when provided
    windows: tuple[str, ...]
    timestamps: tuple[str, ...]
    regions_mentioned: tuple[str, ...]  # scope regions of THIS case that the text names
    closed_hints: tuple[str, ...]  # sentences with closed/ended wording + the region(s) they name (UNVERIFIED hints)
    ambiguous: tuple[str, ...]  # explicit ambiguity / unsupported flags

    @property
    def fully_recognised(self) -> bool:
        """Every sentence matched at least one SPECIFIC rule (not unknown, not only the generic background rule)."""
        return not self.unknown_sentences and not self.weak_sentences


def split_sentences(q: str) -> list[tuple[str, int]]:
    out, pos = [], 0
    for part in _SENT_SPLIT.split(q.strip()):
        start = q.find(part, pos)
        out.append((part, start))
        pos = start + len(part)
    return out


def parse_intent(question: str, *, as_of: Optional[date] = None, regions: Sequence[str] = ()) -> Intent:
    sents = split_sentences(question)
    matches: list[Match] = []
    unknown: list[int] = []
    for i, (s, off) in enumerate(sents):
        hit = False
        for name, pat in _COMPILED:
            for m in pat.finditer(s):
                matches.append(Match(name, i, off + m.start(), off + m.end(), m.group(0)))
                hit = True
                break  # one span per category per sentence is enough
        if not hit:
            unknown.append(i)
    by_sentence: dict[int, set[str]] = {}
    for m in matches:
        by_sentence.setdefault(m.sentence_index, set()).add(m.category)
    weak = [i for i, c in by_sentence.items() if c == {"background_context"}]
    cats = sorted({m.category for m in matches if m.category != "background_context"})
    money = tuple(MoneyMention(Decimal(m.group(1).replace(",", "")), i, s[m.end():m.end() + 30])
                  for i, (s, _) in enumerate(sents) for m in _MONEY.finditer(s))
    dates: list[date] = []
    for m in _DATE_ISO.finditer(question):
        try:
            dates.append(date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
        except ValueError:
            pass
    if as_of:
        for m in _DATE_TEXT.finditer(question):
            try:
                dates.append(date(as_of.year, _MONTHS.index(m.group(1).lower()[:3]) + 1, int(m.group(2))))
            except ValueError:
                pass
    low = question.lower()
    reg = tuple(sorted({r for r in regions if r and re.search(rf"\b{re.escape(r.lower())}\b", low)}))
    closed_hints = []
    for i, (s, _) in enumerate(sents):
        if _COMPILED_BY_NAME["closed_or_assigned"].search(s):
            named = [r for r in reg if re.search(rf"\b{re.escape(r.lower())}\b", s.lower())]
            closed_hints.append(f"s{i}: {', '.join(named) if named else '(no region named)'}")
    ambiguous: list[str] = []
    if any("(no region named)" in h for h in closed_hints):
        ambiguous.append("closed_or_assigned wording without a named region: scope of the restriction unclear")
    if "test_cost_terms" in cats and not money:
        ambiguous.append("test cost terms mentioned but no explicit amount in the question (see limits text)")
    if "peer_benchmark" in cats:
        ambiguous.append("peer benchmark requested: comparability (goal, audience, window) must be checked from data")
    return Intent(
        question=question, sentences=tuple(s for s, _ in sents), matches=tuple(matches), categories=tuple(cats),
        unknown_sentences=tuple(unknown), weak_sentences=tuple(sorted(weak)), money=money,
        percents=tuple(Decimal(m.group(1)) for m in _PCT.finditer(question)),
        ids=tuple(sorted({m.group(0).lower() for m in _ID.finditer(question)})), dates=tuple(sorted(set(dates))),
        windows=tuple(sorted({f"{m.group(1)} {m.group(2).lower()}" for m in _WINDOW.finditer(question)})),
        timestamps=tuple(sorted({m.group(1) for m in _TIMESTAMP.finditer(question)})), regions_mentioned=reg,
        closed_hints=tuple(closed_hints), ambiguous=tuple(ambiguous))


_COMPILED_BY_NAME = dict(_COMPILED)


def intent_for_case(ev) -> Intent:
    """Parse the question of a CaseEvidence's request using the regions of its own scopes."""
    regions = sorted({v.scope.region for v in ev.scope_views() if v.scope.region})
    return parse_intent(ev.request.question, as_of=ev.request.as_of, regions=regions)
