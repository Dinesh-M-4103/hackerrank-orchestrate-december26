"""Case-level analysis: creative recommendations, completed comparisons, proposed experiment, peer benchmarks.

Returns a structured, serialisable CaseAnalysis. `submission_*` fields follow dataset/output_json.md; `diagnostics` is internal.
No final CSV is written here (Phase 5). Offline, deterministic, no LLM.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Optional

from . import ab_analysis, benchmarks, creative, experiment_planner as planner
from .decision import AllocationDecision
from .evidence import CaseEvidence
from .intent import parse_intent
from .records import ScopeKind

_NEG = re.compile(r"\b(do not|don't|does not|without|no need to|not)\b.{0,40}\b(propose|recommend|suggest|design|test|creative|edit)\b", re.I)
WANT = {
    "creative": {"creative_edit", "propose_change", "cite_creative_detail", "inspect_creative", "creative_hypothesis",
                 "creative_question", "asset_observation"},
    "test": {"propose_test", "test_cost_terms"},
    "completed": {"completed_comparison", "compare_metrics", "language_arms"},
    "peer": {"peer_benchmark"},
    "new_brief": {"new_creative_brief"},
}


@dataclass(frozen=True)
class CaseAnalysis:
    case_id: str
    wants: dict
    focus_ad_ids: tuple[str, ...]
    creative_recommendations: tuple[dict, ...]
    comparisons: tuple[dict, ...]
    evidence_refs: tuple[dict, ...]
    warnings: tuple[str, ...]
    unsupported: tuple[str, ...]
    diagnostics: dict

    def to_json(self) -> dict:
        return {"case_id": self.case_id, "wants": self.wants, "focus_ad_ids": list(self.focus_ad_ids),
                "creative_recommendations_json": list(self.creative_recommendations),
                "comparisons_json": list(self.comparisons), "evidence_refs": list(self.evidence_refs),
                "warnings": list(self.warnings), "unsupported": list(self.unsupported), "diagnostics": self.diagnostics}


_VERB = r"(?:propose|recommend|draft|sketch|specify|design|suggest|write|outline|price|plan|set up|give|state|describe|rebuild|choose)"
_TEST_NOUN = (r"(?:a/b|experiment|follow-up(?: test)?|future test|controlled test|two-arm|(?:[\w-]+\s){0,3}test\b(?!-mode)|"
              r"\btest (?:with|of|design|sentence|plan)|\btestable\b|\bA/B\b|\bthe test\b|\ba test\b)(?!-mode)")
_RE_TEST = re.compile(r"\b" + _VERB + r"\b[^.?!]{0,90}?" + _TEST_NOUN + r"|" + _TEST_NOUN + r"[^.?!]{0,60}\b(?:isolate|justify|would change)\b|"
                      r"\bhow (?:you|we) would evaluate\b|\bprice the\b[^.?!]{0,40}\b(?:test|experiment)\b|"
                      r"\bA/B design\b|\brun an? [\w -]{0,40}\btest\b|\bresult deadline\b|\bsigned (?:test inventory|production note)\b|"
                      r"\bsigned quote\b[^.?!]{0,60}\b(?:price|setup|settlement)\b|\bhave a result by\b|"
                      r"\b(?:recommend|design|specify|assess|propose)\b[^.?!]{0,40}\b(?:a |the )?(?:comparison|test slot)\b|"
                      r"\bhow (?:would|should) (?:you|we) test\b", re.I)
_RE_EDIT = re.compile(r"\b(?:propose|recommend|draft|sketch|specify|suggest|write|rewrite|edit|change|give|state)\b[^.?!]{0,70}?"
                      r"\b(?:opening (?:edit|shot|scene|line)|edit|headline|caption|copy line|creative (?:edit|change|idea|brief)|sentence|timestamp|still)\b", re.I)
_RE_BRIEF = re.compile(r"\bneeds? a brief for\b[^.?!]{0,30}\bnew\b|\bbrief for (?:one|a) new\b|\bnew (?:still-image|image|video|creative) (?:ad|brief)\b|"
                       r"\bcreative brief\b", re.I)
_RE_COMPLETED = re.compile(r"\b(?:completed|finished|historical|existing)\b[^.?!]{0,30}\b(?:comparison|test|arms?|experiment|trial)\b(?!-mode)|"
                           r"\b(?:both|two) (?:completed )?arms\b|\bwhat actually changed\b|\bobserved difference\b[^.?!]{0,60}\b(?:test|arms?)\b|"
                           r"\bab-test_\d+\b|\bcredits (?:a|the) (?:single )?(?:creative )?(?:edit|change)\b", re.I)
_RE_PEER = re.compile(r"\bpeer\b|\bbenchmark\b|\bcompetitor\b", re.I)


def detect_wants(question: str) -> dict:
    """Strict explicit-request detector (an instruction verb + a creative/test noun in a non-negated sentence).
    Background mentions of tests, creatives or completed comparisons do not trigger output."""
    from .intent import split_sentences
    sents = [s for s, _ in split_sentences(question)]
    kept = [s for s in sents if not _NEG.search(s)]
    txt = " ".join(kept)
    test = bool(_RE_TEST.search(txt))
    edit = bool(_RE_EDIT.search(txt))
    return {"creative": edit or test, "test": test, "completed": bool(_RE_COMPLETED.search(txt)),
            "peer": bool(_RE_PEER.search(txt)), "new_brief": bool(_RE_BRIEF.search(txt)),
            "negated_sentences": len(sents) - len(kept)}


def _focus_ads(ev: CaseEvidence, decision: Optional[AllocationDecision]) -> list[str]:
    campaign_ads = {a.ad_id for a in ev.ads("campaign")}
    mentioned = [m for m in re.findall(r"\bad_\d+\b", ev.request.question) if m in campaign_ads]
    if mentioned:
        return list(dict.fromkeys(mentioned))[:2]
    if decision and decision.allocations:
        best = sorted(decision.allocations, key=lambda a: (-a.amount_usd, a.ad_id))[0]
        return [best.ad_id]
    if decision:
        el = [c for c in decision.candidates.candidates if c.eligible]
        if el:
            return [sorted(el, key=lambda c: (-(c.score.rate if c.score else 0), c.ad_id))[0].ad_id]
    # no allocation or eligible candidate: use a campaign ad with visible segment metrics, else the highest-spend campaign ad
    seg_ads = sorted({ev.delivery(sg.delivery_id).ad_id for sg in ev.video_segments()} & campaign_ads)
    if seg_ads:
        return seg_ads[:1]
    spend: dict[str, Decimal] = {}
    for d in ev.deliveries():
        if d.ad_id in campaign_ads:
            spend[d.ad_id] = spend.get(d.ad_id, Decimal(0)) + d.spend_usd
    return [sorted(spend, key=lambda a: (-spend[a], a))[0]] if spend else []


def _scope_for_ad(ev: CaseEvidence, ad_id: str, decision: Optional[AllocationDecision]) -> Optional[str]:
    if decision:
        for a in decision.allocations:
            if a.ad_id == ad_id:
                return a.scope_id
        for c in decision.candidates.candidates:
            if c.ad_id == ad_id and c.eligible:
                return c.scope_id
    for d in ev.deliveries(ad_id=ad_id):
        if ev.scope_view(d.scope_id).kind is ScopeKind.FUNDING:
            return d.scope_id
    return None


_STOP = {"the", "and", "for", "with", "that", "this", "from", "into", "your", "you", "are", "its", "has", "have", "will",
         "ad", "test", "copy", "sentence", "line", "about", "which", "what", "then", "when", "before", "after"}


def _stems(text: str) -> set[str]:
    return {w[:5] for w in re.findall(r"[a-z]{4,}", text.lower()) if w not in _STOP}


def _concrete_line(lines: list[str], question: str = "") -> Optional[str]:
    """Prefer the line the question points at (stem overlap), then the line with concrete detail (numbers, offers)."""
    q = _stems(question)
    scored = sorted((-len(_stems(l) & q), 0 if re.search(r"[\d$%]|free|today|now|save", l, re.I) else 1, i, l)
                    for i, l in enumerate(lines))
    return scored[0][3] if scored else None


def recommend(ev: CaseEvidence, ad_id: str, scope_id: Optional[str]) -> tuple[Optional[dict], Optional[dict], list[str]]:
    """(submission recommendation, internal test design hint, warnings) for one ad. Never describes unseen visuals."""
    lang = ev.scope_view(scope_id).scope.language if scope_id else None
    prof = creative.profile_ad(ev, ad_id, lang)
    warn = [f"{ad_id}:{w}" for w in prof.warnings if w != "VISUAL_CONTENT_NOT_ANALYZED"]
    segs = [s for s in prof.segments if s.cta_per_100_starts is not None]
    if scope_id:
        sd = {d.delivery_id for d in ev.deliveries(scope_id=scope_id, ad_id=ad_id)}
        scoped = [s for s in segs if s.delivery_id in sd]
        segs = scoped or segs
    if segs:
        later = [s for s in segs if s.start_ms > 0]
        top = sorted(later, key=lambda s: (-s.cta_per_100_starts, s.start_ms))[0] if later else None
        first = sorted([s for s in segs if s.start_ms == 0], key=lambda s: s.delivery_id)[:1]
        if top and (not first or top.cta_per_100_starts > first[0].cta_per_100_starts):
            rec = {"ad_variant_id": ad_id, "element": "video opening", "reference": top.window,
                   "proposed_change": f"Test opening on the part of the video that currently runs {top.window}, instead of the current start.",
                   "reason": (f"That segment drew {top.cta_clicks} CTA clicks from {top.playbacks_at_start} playbacks at its start "
                              f"({float(top.cta_per_100_starts):.1f} per 100), the highest among later segments"
                              + (f" versus {float(first[0].cta_per_100_starts):.1f} per 100 for the opening." if first else ".")
                              + " This is measured engagement, not proof that the opening change causes more outcomes."),
                   "source_id": top.segment_id}
            hint = {"control": "Current video opening", "treatment": f"Segment at {top.window} first",
                    "varied": ["opening shot"], "held_fixed": ["copy", "audience", "offer", "placement"]}
            return rec, hint, warn
        if first:
            rec = {"ad_variant_id": ad_id, "element": "video opening", "reference": first[0].window,
                   "proposed_change": "Keep the current opening.",
                   "reason": f"The opening already has the highest CTA rate ({float(first[0].cta_per_100_starts):.1f} per 100 starts).",
                   "source_id": first[0].segment_id}
            return rec, None, warn
    line = _concrete_line(list(prof.copy_lines), ev.request.question)
    if line and len(prof.copy_lines) > 1:
        rec = {"ad_variant_id": ad_id, "element": "primary copy", "reference": line,
               "proposed_change": f"Test leading with “{line}” ahead of the current first line.",
               "reason": "This line best matches what the request asks about (otherwise the most concrete detail in the copy). This is a hypothesis to test, not a result.",
               "source_id": ad_id}
        hint = {"control": f"Current {ad_id} copy", "treatment": f"{ad_id} with the concrete line first",
                "varied": ["order of copy lines"], "held_fixed": ["audience", "offer", "CTA", "placement", "media"]}
        return rec, hint, warn
    if len(prof.copy_lines) == 1:
        only = prof.copy_lines[0]
        rec = {"ad_variant_id": ad_id, "element": "primary copy", "reference": only,
               "proposed_change": f"Test adding one short opening line ahead of “{only}”, keeping that line, the CTA and the media unchanged.",
               "reason": "The copy is a single line, so an added opening line is a one-element change that a controlled test can isolate. This is a hypothesis, not a result.",
               "source_id": ad_id}
        return rec, {"control": f"Current {ad_id} copy", "treatment": f"{ad_id} with an added opening line", "varied": ["opening line"],
                     "held_fixed": ["existing copy line", "CTA", "media", "audience", "placement"]}, warn
    if prof.language["status"] in ("latin_copy_vs_non_english_audience_possible_mismatch", "script_differs_from_audience_language"):
        rec = {"ad_variant_id": ad_id, "element": "copy language", "reference": prof.copy_lines[0] if prof.copy_lines else None,
               "proposed_change": "Test a version written in the audience's language setting.",
               "reason": f"Copy script {prof.language['scripts']} versus audience language {prof.language['scope_language']}.",
               "source_id": ad_id}
        return rec, {"control": "Current copy", "treatment": "Localised copy", "varied": ["copy language"],
                     "held_fixed": ["audience", "offer", "CTA", "placement"]}, warn
    warn.append(f"{ad_id}:NO_SUPPORTED_CREATIVE_RECOMMENDATION")
    return None, None, warn


def new_creative_brief(ev: CaseEvidence, decision: Optional[AllocationDecision], focus: list[str]) -> tuple[Optional[dict], list[dict]]:
    """Prospective brief built only from observed text: base ad copy/CTA, the campaign brief's goal and the audience scope.
    The scene is explicitly a proposal; peer pixels are not inspected, so only peer COPY may be borrowed."""
    if not focus:
        return None, []
    base = ev.ad(focus[0])
    lines = creative.copy_lines(base.ad_copy)
    if not lines:
        return None, []
    sid = _scope_for_ad(ev, focus[0], decision)
    sc = ev.scope_view(sid).scope if sid else None
    audience = f"{sc.audience} in {sc.region or sc.country}" if sc else "the target audience"
    brief = ev.brief()
    peers = [a for a in ev.ads("peer") if a.ad_copy]
    peer_line = creative.copy_lines(peers[0].ad_copy)[0] if peers else None
    goal = brief.goal.rstrip(".") if brief.goal else brief.title
    scene = (f"Proposed scene (not an observed one): one clear still that shows the product in the everyday setting of {audience}, "
             f"so the viewer can see how it fits their work. Goal: {goal}.")
    text = (f"{scene} Headline: “{lines[0]}” (existing line from {base.ad_id}). "
            + (f"Second line: “{lines[1]}”. " if len(lines) > 1 else "")
            + f"Call to action: “{base.cta}” as in {base.ad_id}. "
            + (f"Borrow from peer {peers[0].ad_id}: its opening line “{peer_line}” as an idea only, because peer results are not a comparable benchmark."
               if peer_line else "No peer copy was available to borrow from."))
    rec = {"ad_variant_id": None, "element": "new still-image ad brief", "proposed_change": text,
           "reference": lines[0], "reason": "Built from the best-supported ad's copy, the campaign goal and the audience scope; the scene is a hypothesis to test.",
           "source_id": base.ad_id}
    refs = [{"source_id": base.ad_id, "detail": "Existing copy and CTA reused for the new brief"}]
    if peers:
        refs.append({"source_id": peers[0].ad_id, "detail": "Peer copy line shown as an idea only (peer image not inspected)"})
    return rec, refs


def _decision_rule(ev: CaseEvidence) -> str:
    r = ev.request
    word = {"<=": "stay at or below", ">=": "stay at or above"}[r.secondary_operator]
    sec = r.secondary_metric.replace("_", " ")
    prim = {"cost_per_outcome": f"lowers cost per {r.success_event.replace('_', ' ')}",
            "max_confirmed_outcomes": f"raises confirmed {r.success_event.replace('_', ' ')}",
            "net_value": "raises net value"}[r.objective]
    return (f"Switch if the treatment {prim} and {sec} {word}s {r.secondary_limit_pct.normalize():f}% after both arms settle."
            .replace("stay at or belows", "stays at or below").replace("stay at or aboves", "stays at or above"))


_RE_COND_TEST = re.compile(r"\b(?:recommend|propose|specify|design)\b[^.?!]{0,60}\btest for (ad_\d+) only if (?:the )?(?:current )?cohort has a settled count of zero", re.I)


def conditional_test_gate(ev: CaseEvidence) -> Optional[dict]:
    """A request such as "recommend a follow-up test for ad_X only if the current cohort has a settled count of zero" is a CONDITIONAL
    test request. The condition holds only when every visible delivery of that ad has a CONFIRMED count of 0: a pending count is not
    zero, and a positive count is not zero. Returns None when the question has no such condition."""
    m = _RE_COND_TEST.search(ev.request.question)
    if not m:
        return None
    from . import metrics as metrics_mod
    ad = m.group(1)
    zero_scopes, pending_scopes, nonzero_scopes = [], [], []
    for v in ev.scope_views(ScopeKind.FUNDING):
        if v.fundable and any(d.ad_id == ad for d in ev.deliveries(scope_id=v.scope.scope_id)):
            i = metrics_mod.evaluate_group(ev, ad_id=ad, scope_id=v.scope.scope_id).primary.inputs
            if i["n_pending"]:
                pending_scopes.append(v.scope.scope_id)
            elif i["n_confirmed"] == i["n_deliveries"] and i["n_missing"] == 0:
                (zero_scopes if i["outcomes_confirmed"] == 0 else nonzero_scopes).append(v.scope.scope_id)
    # "current cohort": true when the ad has a scope whose every delivery is CONFIRMED with a count of 0 (pending is not zero)
    met = bool(zero_scopes)
    state = ("settled count is zero in " + ", ".join(zero_scopes) if met else
             "settled count is still pending" if pending_scopes else
             "settled count is not zero" if nonzero_scopes else "no visible deliveries")
    return {"ad_id": ad, "met": met, "state": state}


def analyze_case(ev: CaseEvidence, decision: Optional[AllocationDecision] = None) -> CaseAnalysis:
    req = ev.request
    wants = detect_wants(req.question)
    gate = conditional_test_gate(ev)
    if gate is not None and not gate["met"]:
        # the conditional sentence is not an active request: re-detect without it
        wants = detect_wants(re.sub(r"[^.?!]*\btest for ad_\d+ only if[^.?!]*[.?!]?", " ", req.question, flags=re.I))
    focus = _focus_ads(ev, decision)
    warnings: list[str] = []
    unsupported: list[str] = []
    recs: list[dict] = []
    comps: list[dict] = []
    refs: list[dict] = []
    diag: dict = {}
    hints: dict[str, dict] = {}
    if wants["creative"] or wants["test"] or wants["new_brief"]:
        for ad_id in focus[:1]:
            sid = _scope_for_ad(ev, ad_id, decision)
            rec, hint, w = recommend(ev, ad_id, sid)
            warnings += w
            if rec:
                recs.append(rec)
                refs.append({"source_id": rec["source_id"], "detail": rec["reason"].split(". ")[0][:200]})
                if hint:
                    hints[ad_id] = hint
        if not focus:
            warnings.append("NO_FOCUS_AD: no allocated or eligible campaign ad to attach a creative recommendation to")
    if wants["new_brief"]:
        brief_rec, brief_refs = new_creative_brief(ev, decision, focus)
        if brief_rec:
            recs.append(brief_rec)
            refs += brief_refs
        else:
            unsupported.append("new_creative_brief: no base ad copy available to build a brief from")
        warnings.append("NEW_BRIEF_SCENE_IS_PROPOSED: no image or video pixels were inspected; the scene is a proposal, not an observation")
    if wants["completed"] or re.search(r"\bab-test_\d+\b", req.question):
        ids = re.findall(r"\bab-test_\d+\b", req.question) or None
        for a in ab_analysis.analyze_all(ev, ids):
            if a.peer:
                continue
            comps.append(a.submission())
            refs.append({"source_id": a.comparison_id, "detail": f"Completed comparison; {a.attribution.replace('_', ' ')}"})
            for s in a.source_ids[1:4]:
                refs.append({"source_id": s, "detail": "Report behind an arm result in the comparison"})
        if not comps:
            warnings.append("NO_VISIBLE_COMPLETED_COMPARISON")
    feas = None
    if wants["test"] and hints and decision is not None:
        h = next(iter(hints.values()))
        sid = _scope_for_ad(ev, focus[0], decision)
        scope = ev.scope_view(sid).scope if sid else None
        held = list(h["held_fixed"]) + ([f"{scope.region or scope.country} {scope.audience}".strip()] if scope else [])
        prop = {"status": "proposed", "comparison_id": None, "arms": [h["control"], h["treatment"]], "varied": h["varied"],
                "held_fixed": held, "decision_rule": _decision_rule(ev)}
        best, allv, w = planner.choose(ev, decision.unallocated_budget_usd, req.question)
        warnings += w
        if best:
            prop.update(best.submission_fields())
            feas = best
            sid0 = best.source_ids[0]
            refs.append({"source_id": req.case_id if sid0 == "request.question" else sid0,
                         "detail": "Test price and timing terms used for feasibility"})
        comps.append(prop)
    elif wants["test"] and not hints:
        unsupported.append("propose_test: no supported isolated change could be derived from visible evidence")
    if wants["peer"]:
        bms = benchmarks.peer_benchmarks(ev)
        diag["peer_benchmarks"] = [b.to_json() for b in bms]
        for b in bms[:2]:
            refs.append({"source_id": b.peer_ad_id, "detail": ("Comparable peer benchmark" if b.comparable else
                         "Peer ad shown as an idea only; not comparable on " + ", ".join(b.mismatches))})
    if wants["peer"] and focus and re.search(r"\b(?:idea|borrow\w*|inspired|angle|take from|worth (?:testing|borrowing))\b", req.question, re.I):
        pids = list(dict.fromkeys(b.peer_ad_id for b in benchmarks.peer_benchmarks(ev)))
        for pid in pids:
            pad = ev.ad(pid)
            plines = creative.copy_lines(pad.ad_copy)
            if not plines:
                continue
            pline = _concrete_line(list(plines), req.question) or plines[0]
            comparable = any(b.comparable for b in benchmarks.peer_benchmarks(ev) if b.peer_ad_id == pid)
            recs.append({"ad_variant_id": focus[0], "element": "peer-inspired copy idea", "reference": pline,
                         "proposed_change": (f"Test a line for {focus[0]} that borrows the idea in peer ad {pid} (“{pline}”), adapted to what the client can actually offer, "
                                             f"with audience, price, offer, CTA and media held fixed."),
                         "reason": ("Peer ad shown as an idea only: its results are " + ("comparable on the checked criteria." if comparable else "not a fair benchmark, so the idea is a hypothesis to test, not a result.")),
                         "source_id": pid})
            refs.append({"source_id": pid, "detail": "Peer copy line the idea comes from (copy text only; peer image/video not inspected)"})
            break
    if gate is not None:
        diag["conditional_test"] = gate
        if not gate["met"]:
            warnings.append(f"CONDITIONAL_TEST_NOT_TRIGGERED:{gate['ad_id']}:{gate['state']}")
    diag["feasibility"] = None if feas is None else {k: (str(v) if v is not None else None) for k, v in feas.__dict__.items() if k != "source_ids"}
    diag["hints"] = hints
    return CaseAnalysis(req.case_id, {k: v for k, v in wants.items()}, tuple(focus), tuple(recs), tuple(comps),
                        tuple(refs), tuple(dict.fromkeys(warnings)), tuple(unsupported), diag)
