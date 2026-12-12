"""Per-case evaluator checks. Severity: fail (mandatory violation) | warn (quality warning) | unverified (not mechanically checkable)."""
from __future__ import annotations

import hashlib
import itertools
import json
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Optional

from .raw import Raw

HEADER = ["case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json", "creative_recommendations_json",
          "comparisons_json", "evidence_refs_json", "rationale"]
STATUSES = {"confirmed", "pending", "unavailable", "partial_window", "projected"}
NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")
ID_RE = re.compile(r"\b(?:ad|scope|delivery|case|campaign|arm|ab-test|ad-limit|outcome-report|secondary-report|video-segment)[_-]\d+\b")
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"]


@dataclass
class Finding:
    severity: str
    code: str
    detail: str

    def to_json(self) -> dict:
        return {"severity": self.severity, "code": self.code, "detail": self.detail}


class Strict(Exception):
    pass


def strict_loads(s: str) -> Any:
    def pairs(p):
        keys = [k for k, _ in p]
        if len(keys) != len(set(keys)):
            raise Strict(f"duplicate key in {keys}")
        return dict(p)

    def const(c):
        raise Strict(f"non-finite constant {c}")
    return json.loads(s, object_pairs_hook=pairs, parse_constant=const)


def _d(x: Any) -> Optional[Decimal]:
    if isinstance(x, bool):
        return None
    try:
        v = Decimal(str(x))
        return v if v.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def _nums(text: str) -> set[str]:
    out = set()
    for m in NUM.findall(text):
        m = m.replace(",", "")
        out.add(m)
        try:
            out.add(format(Decimal(m).normalize(), "f"))
        except InvalidOperation:
            pass
    return out


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("\u201c", '"').replace("\u201d", '"').replace("\u2019", "'")).strip().lower()


def parse_row(row: dict[str, str]) -> tuple[Optional[dict], list["Finding"]]:
    f: list[Finding] = []
    p: dict[str, Any] = {}
    for col in ("allocations_json", "decision_metrics_json", "creative_recommendations_json", "comparisons_json", "evidence_refs_json"):
        raw = row.get(col)
        if raw is None:
            return None, [Finding("fail", "missing_column", col)]
        try:
            v = strict_loads(raw)
        except (Strict, ValueError) as e:
            return None, [Finding("fail", "invalid_json", f"{col}: {e}")]
        if not isinstance(v, list):
            return None, [Finding("fail", "not_array", col)]
        if "\n" in raw or "\r" in raw or raw not in (json.dumps(v, separators=(",", ":"), ensure_ascii=False), json.dumps(v, separators=(",", ":"))):
            f.append(Finding("warn", "not_compact_json", col))
        p[col] = v
    u = _d(row.get("unallocated_budget_usd", ""))
    if u is None or u < 0:
        return None, [Finding("fail", "bad_unallocated", repr(row.get("unallocated_budget_usd")))]
    p["unallocated"] = u
    p["rationale"] = row.get("rationale") or ""
    if not p["rationale"].strip():
        f.append(Finding("fail", "empty_rationale", ""))
    return p, f


def _limit_numbers(raw: Raw, scopes: set, as_of: str) -> set[str]:
    out: set[str] = set()
    for r in raw.limits:
        if r["scope_id"] in scopes and r["reported_on"] <= as_of and r["effective_on"] <= as_of:
            out |= _nums(r["reason"])
            for k in ("max_spend_usd", "remaining_capacity"):
                if r[k] is not None:
                    out |= _nums(str(r[k]))
    return out


def resolve(raw: Raw, sid: str, case_id: str, campaign: str, as_of: str, case_scopes: set, peer_scopes: set, camp_ads: set) -> Optional[str]:
    """None if `sid` is a legitimate visible citation for this case; otherwise the reason it is not."""
    if sid == case_id:
        return None
    if sid.startswith("case_"):
        return "belongs to another case"
    if sid.startswith("campaign_"):
        return None if sid == campaign else "another campaign"
    if sid in raw.ab_by_id:
        for r in raw.ab_by_id[sid]:
            d = raw.deliveries.get(r["delivery_id"])
            if d is None or d["ad_id"] not in camp_ads or d["scope_id"] not in case_scopes:
                return "comparison is not in this case/campaign"
            if r["reported_on"] > as_of or d["delivery_date"] > as_of:
                return "comparison data is dated after as_of"
        return None
    t = raw.ids.get(sid)
    if t is None:
        return "unknown id"
    table, r = t
    if table == "ads":
        return None if r["campaign_id"] == campaign else "ad of another campaign"
    if table == "case_scopes":
        return None if sid in case_scopes | peer_scopes else "scope of another case"
    if table == "ad_limits":
        if r["scope_id"] not in case_scopes or r["ad_id"] not in camp_ads:
            return "limit for another case/campaign"
        if r["reported_on"] > as_of or r["effective_on"] > as_of:
            return "limit reported or effective after as_of"
        return None
    if table == "delivery_report":
        d = r
    elif table in ("outcome_reports", "secondary_reports", "video_segment_metrics"):
        d = raw.deliveries.get(r["delivery_id"])
        if r["reported_on"] > as_of:
            return "reported after as_of"
    else:
        return "unsupported table"
    if d is None or d["scope_id"] not in case_scopes | peer_scopes or d["ad_id"] not in camp_ads:
        return "record of another case/campaign"
    if d["delivery_date"] > as_of:
        return "delivery dated after as_of"
    return None


def _detail_matches(raw: Raw, sid: str, detail: str) -> list[Finding]:
    t = raw.ids.get(sid)
    if t is None:
        return []
    table, r = t
    dn = _nums(detail)
    if table == "outcome_reports" and r["count"] is not None and str(r["count"]) not in dn:
        return [Finding("warn", "citation_detail_mismatch", f"{sid}: record count {r['count']} not in detail")]
    if table == "secondary_reports" and r["numerator"] is not None and not (str(r["numerator"]) in dn and str(r["denominator"]) in dn):
        return [Finding("warn", "citation_detail_mismatch", f"{sid}: record {r['numerator']}/{r['denominator']} not in detail")]
    if table == "ad_limits":
        vals = {format(Decimal(str(r[k])).normalize(), "f") for k in ("max_spend_usd", "remaining_capacity") if r[k] is not None}
        if vals and not (vals & dn):
            return [Finding("warn", "citation_detail_mismatch", f"{sid}: cap {sorted(vals)} not in detail")]
    return []


def _video_duration_ms(raw: Raw, ad: str) -> Optional[int]:
    """Container-stated duration of the ad's first video (geometry/metadata only; see agent/media_facts.py)."""
    try:
        from agent.media_facts import probe
    except ImportError:
        return None
    for m in (raw.ads[ad]["media_path"] or "").split("\n"):
        if m.lower().endswith((".mp4", ".mov")):
            p = raw.dataset / m.strip()
            if p.is_file():
                return probe(p).duration_ms
    return None


_TS = re.compile(r"(\d\d):(\d\d(?:\.\d+)?)\s*[\u2013\-]\s*(\d\d):(\d\d(?:\.\d+)?)")


def _check_creative(raw, c, case_id, campaign, as_of, camp_ads, case_scopes, peer_scopes) -> list[Finding]:
    keys = {"ad_variant_id", "element", "proposed_change", "reference", "reason", "source_id"}
    if not isinstance(c, dict) or not {"ad_variant_id", "element", "proposed_change"} <= set(c) or set(c) - keys:
        return [Finding("fail", "creative_shape", json.dumps(c)[:100])]
    F: list[Finding] = []
    for k in ("element", "proposed_change"):
        if not isinstance(c[k], str) or not c[k].strip():
            F.append(Finding("fail", "creative_empty_field", k))
    ad = c["ad_variant_id"]
    if ad is not None and ad not in camp_ads:
        return F + [Finding("fail", "creative_wrong_campaign_ad", str(ad))]
    sid = c.get("source_id")
    if sid:
        why = resolve(raw, sid, case_id, campaign, as_of, case_scopes, peer_scopes, camp_ads)
        if why:
            F.append(Finding("fail", "creative_source_invalid", f"{sid}: {why}"))
    ref = c.get("reference")
    if ref and ad:
        m = _TS.search(ref)
        if m:
            s, e = int(m[1]) * 60 + float(m[2]), int(m[3]) * 60 + float(m[4])
            dids = {d["delivery_id"] for (sc, a), L in raw.by_delivery.items() if a == ad for d in L}
            ok = any(sg["delivery_id"] in dids and sg["reported_on"] <= as_of
                     and (abs(sg["segment_start_ms"] / 1000 - s) < 0.06 and abs(sg["segment_end_ms"] / 1000 - e) < 0.06
                          or int(sg["segment_start_ms"] // 1000) == int(s) and -(-sg["segment_end_ms"] // 1000) == int(round(e)))
                     for sg in raw.segments)
            if not ok:
                F.append(Finding("fail", "creative_timestamp_unsupported", f"{ad}: {ref} matches no visible segment"))
            else:
                dur = _video_duration_ms(raw, ad)
                if dur is None:
                    F.append(Finding("unverified", "video_duration_unknown", f"{ad}: could not read the video duration"))
                elif e * 1000 > dur + 500:
                    F.append(Finding("fail", "creative_timestamp_beyond_video", f"{ad}: {ref} ends after the {dur} ms video"))
        else:
            src = c.get("source_id") if c.get("source_id") in raw.ads else ad
            hay = _norm((raw.ads[ad]["ad_copy"] or "") + " " + (raw.ads[ad]["cta"] or "") + " " + (raw.ads[src]["ad_copy"] or "") + " " + (raw.ads[src]["cta"] or ""))
            if _norm(ref).rstrip(".") not in hay:
                F.append(Finding("warn", "creative_reference_not_in_copy", f"{ad}: {ref[:60]!r} is neither a copy line nor a timestamp"))
    txt = f"{c.get('proposed_change', '')} {c.get('reason', '') or ''}"
    if re.search(r"\b(ocr|voice-?over|narrat\w+|soundtrack|spoken|audio|music)\b", txt, re.I):
        F.append(Finding("fail", "unsupported_media_claim", "mentions audio/OCR/spoken content; none is analysed"))
    if re.search(r"\b(the (image|photo|video|footage) (shows|depicts|features)|on-screen text|we can see)\b", txt, re.I):
        F.append(Finding("warn", "possible_visual_claim", "text may assert an observed visual that was not verified from pixels"))
    if re.search(r"\b(caused|proves|proved|because of the)\b", txt, re.I) and not re.search(r"\bnot proof\b|\bhypothesis\b", txt, re.I):
        F.append(Finding("warn", "causal_claim", "causal wording without a hypothesis label"))
    return F


def _arm_numbers(raw: Raw, comparison_id: str, req: dict) -> set[str]:
    out: set[str] = set()
    as_of = req["as_of"]
    by_arm: dict[str, list[str]] = {}
    for r in raw.ab_by_id.get(comparison_id, []):
        by_arm.setdefault(r["arm_id"], []).append(r["delivery_id"])
    for dids in by_arm.values():
        spend, cnt, nm, dn = Decimal(0), 0, 0, 0
        for d in dids:
            spend += Decimal(str(raw.deliveries[d]["spend_usd"]))
            o = raw.latest_outcome(d, req["success_event"], as_of)
            if o and o["count"] is not None:
                cnt += o["count"]
            s = raw.latest_secondary(d, req["secondary_metric"], as_of)
            if s and s["numerator"] is not None:
                nm += s["numerator"]; dn += s["denominator"]
        out |= _nums(f"{spend} {cnt} {nm} {dn}")
        if cnt:
            q = spend / cnt
            out |= _nums(f"{q:.2f} {q:.1f} {q:.0f} {q.normalize():f}")
        if dn:
            r = Decimal(nm) * 100 / Decimal(dn)
            out |= _nums(f"{r:.2f} {r:.1f} {r:.0f} {r.normalize():f}")
    return out


def _deadline(req: dict) -> Optional[date]:
    m = re.search(r"(?:by|before|no later than|on or before|deadline (?:is|of))\s+(?:the\s+)?(" + "|".join(MONTHS) + r")\s+(\d{1,2})", req["question"], re.I)
    if not m:
        return None
    as_of = date.fromisoformat(req["as_of"])
    d = date(as_of.year, MONTHS.index(m[1].lower()) + 1, int(m[2]))
    return d if d >= as_of else date(as_of.year + 1, d.month, d.day)


def _check_comparison(raw, c, req, case_scopes, camp_ads, unallocated, pool) -> list[Finding]:
    F: list[Finding] = []
    as_of = req["as_of"]
    if not isinstance(c, dict) or c.get("status") not in ("analyzed", "proposed"):
        return [Finding("fail", "comparison_status", "bad or missing status")]
    for k in ("arms", "varied", "held_fixed"):
        if not isinstance(c.get(k), list) or not c[k]:
            F.append(Finding("fail", "comparison_field_empty", k))
    if c["status"] == "analyzed":
        cid = c.get("comparison_id")
        if cid not in raw.ab_by_id:
            return F + [Finding("fail", "comparison_unknown", str(cid))]
        rows = raw.ab_by_id[cid]
        for r in rows:
            d = raw.deliveries[r["delivery_id"]]
            if d["ad_id"] not in camp_ads or d["scope_id"] not in case_scopes:
                F.append(Finding("fail", "comparison_wrong_case", cid)); break
            if r["reported_on"] > as_of or d["delivery_date"] > as_of:
                F.append(Finding("fail", "comparison_future_data", cid)); break
        arm_ids = {r["arm_id"] for r in rows}
        if set(c.get("arms") or []) != arm_ids and len(c.get("arms") or []) != len(arm_ids):
            F.append(Finding("warn", "comparison_arms_differ", f"{cid}: {c.get('arms')} vs {sorted(arm_ids)}"))
        finding = c.get("finding") or ""
        if not finding.strip():
            F.append(Finding("fail", "comparison_no_finding", cid))
        else:
            allowed = _arm_numbers(raw, cid, req) | _nums(req["question"]) | _nums(str(req.get("secondary_limit_pct") or "")) | _nums(json.dumps(c.get("arms", []))) | _nums(cid)
            extra = sorted(n for n in _nums(finding) if n not in allowed and format(Decimal(n).normalize(), "f") not in allowed and not re.fullmatch(r"0+|\d{4}", n))
            if extra:
                F.append(Finding("warn", "finding_number_unverified", f"{cid}: {extra[:5]} not derivable from the arms' raw records"))
        changed = {r["changed_element"] for r in rows}
        if len(c.get("varied") or []) == 1 and len(changed) > 1 and re.search(r"\b(caused|because of|due to)\b", finding, re.I):
            F.append(Finding("warn", "isolation_claim_with_multiple_changes", f"{cid}: arms differ in several elements but one cause is claimed"))
    else:
        if c.get("comparison_id") is not None:
            F.append(Finding("fail", "proposed_has_id", str(c.get("comparison_id"))))
        if not (c.get("decision_rule") or "").strip():
            F.append(Finding("fail", "proposed_no_decision_rule", ""))
        if len(c.get("arms") or []) < 2:
            F.append(Finding("warn", "proposed_single_arm", ""))
        est = c.get("estimated_cost_usd")
        av = c.get("available_for_test_usd")
        if est is not None:
            ev = _d(est)
            if ev is None or ev < 0:
                F.append(Finding("fail", "estimated_cost_invalid", str(est)))
            else:
                nums = sorted({Decimal(n) for n in pool if re.fullmatch(r"\d+(?:\.\d+)?", n)})
                ok = ev == 0 or ev in nums
                if not ok and len(nums) <= 80:
                    ok = any(ev in (a + b, a * b, 2 * a + b, 2 * a) for a, b in itertools.product(nums, nums))
                if not ok and len(nums) <= 80:
                    ok = any(ev == a * b + cc for a, b in itertools.product(nums, nums) for cc in nums)
                if not ok:
                    F.append(Finding("fail", "invented_test_price", f"estimated cost {est} is neither stated nor derivable from the question or visible policy terms"))
                if av is not None and _d(av) is not None and "fits_budget" in c and c["fits_budget"] is not (ev <= _d(av)):
                    F.append(Finding("fail", "fits_budget_wrong", f"cost {est} vs available {av}: reported {c['fits_budget']}"))
        else:
            F.append(Finding("unverified", "test_unpriced", "no price stated or visible; cost omitted (not assumed zero)"))
            if c.get("fits_budget") is True:
                F.append(Finding("fail", "fits_budget_without_price", "fits_budget=true although no cost is given"))
        if av is not None and _d(av) != unallocated:
            F.append(Finding("warn", "available_for_test_not_unallocated", f"available {av} vs unallocated {unallocated}"))
        if c.get("fits_deadline") is not None and c.get("result_date"):
            dl = _deadline(req)
            if dl:
                try:
                    if (date.fromisoformat(c["result_date"]) <= dl) is not c["fits_deadline"]:
                        F.append(Finding("fail", "fits_deadline_wrong", f"result {c['result_date']} vs deadline {dl}: reported {c['fits_deadline']}"))
                except ValueError:
                    F.append(Finding("fail", "result_date_invalid", str(c.get("result_date"))))
    for k in ("estimated_cost_usd", "available_for_test_usd", "shortfall_usd", "required_per_arm", "available_per_arm"):
        if c.get(k) is not None and _d(c[k]) is None:
            F.append(Finding("fail", "comparison_number_invalid", f"{k}={c[k]}"))
    return F


def _derived_numbers(raw: Raw, req: dict, pairs) -> set[str]:
    """Numbers a rationale may quote that are computed from raw records (n/d, pooled spend, per-unit values, request terms)."""
    out: set[str] = set()
    for k in ("budget_usd", "outcome_value_usd", "incentive_cost_usd", "secondary_limit_pct"):
        if req.get(k) not in (None, ""):
            out |= _nums(str(req[k]))
    ov, ic = _d(req.get("outcome_value_usd") or ""), _d(req.get("incentive_cost_usd") or "")
    if ov is not None:
        out |= _nums(str(ov)) | _nums(str(ov - (ic or 0)))
    for ad, sc in pairs:
        m = raw.pair_metrics(sc, ad, req)
        out |= _nums(f"{m['spend']} {m['count'] if m['count'] is not None else ''} {m['num'] if m['num'] is not None else ''} {m['den'] or ''}")
        if m["count"]:
            q = m["spend"] / m["count"]
            out |= _nums(f"{q:.2f} {q:.1f} {q:.0f}")
            if ov is not None:
                v = m["count"] * (ov - (ic or 0)) - m["spend"]
                out |= _nums(f"{v:.2f} {v:.0f}")
        if m.get("rate_pct") is not None:
            r = Decimal(m["rate_pct"].numerator) / Decimal(m["rate_pct"].denominator)
            out |= _nums(f"{r:.2f} {r:.1f} {r:.0f} {r.normalize():f}")
    return out


def _copy_numbers(raw: Raw, camp_ads: set) -> set[str]:
    """Numbers inside the campaign's own and peer ad copy (a rationale may quote a copy line verbatim)."""
    out: set[str] = set()
    for a in camp_ads:
        out |= _nums((raw.ads[a]["ad_copy"] or "") + " " + (raw.ads[a]["cta"] or ""))
    return out


def _subset_sums(text: str) -> set[str]:
    """Planned totals for fixed-option bundles: sums of up to 3 numbers stated in the request (e.g. installs 20 + 20)."""
    vals = sorted({Decimal(n) for n in _nums(text) if re.fullmatch(r"\d+(?:\.\d+)?", n)})
    out: set[str] = set()
    if len(vals) <= 60:
        for k in (2, 3):
            for combo in itertools.combinations_with_replacement(vals, k):
                out.add(format(sum(combo, Decimal(0)).normalize(), "f"))
    return out


def _check_rationale(parsed, allocs, question, raw, case_scopes, as_of, extra_pool=frozenset()) -> list[Finding]:
    F: list[Finding] = []
    text = parsed["rationale"]
    pool = _nums(json.dumps({k: v for k, v in parsed.items() if k != "rationale"}, default=str)) | _nums(question) | _limit_numbers(raw, case_scopes, as_of)
    for s in case_scopes:
        if raw.scopes[s]["max_spend_usd"] is not None:
            pool |= _nums(str(raw.scopes[s]["max_spend_usd"]))
    pool |= {str(len(allocs))} | set(extra_pool)
    for c in parsed["comparisons_json"]:  # derived: shortfall = estimated cost - available for the test
        try:
            if c.get("estimated_cost_usd") is not None and c.get("available_for_test_usd") is not None:
                diff = _d(c["estimated_cost_usd"]) - _d(c["available_for_test_usd"])
                pool |= _nums(f"{abs(diff)}")
        except (TypeError, AttributeError):
            pass
    for e in parsed["decision_metrics_json"]:
        try:
            v, sp = _d(e["primary"].get("value")), _d(e.get("spend_usd"))
            if v is not None and sp:
                pool |= _nums(f"{v / sp:.2f} {v / sp:.1f}")
        except (KeyError, TypeError, ArithmeticError):
            pass
    stripped = ID_RE.sub(" ", text)
    stripped = re.sub(r"\b\d{4}-\d{2}-\d{2}\b|\b(?:" + "|".join(MONTHS) + r") \d{1,2}\b|\b\d\d:\d\d(?:\.\d+)?\b", " ", stripped, flags=re.I)
    extra = sorted({n for n in _nums(stripped) if format(Decimal(n).normalize(), "f") not in pool and n not in pool and n not in {"0", "1", "2", "3", "4", "5"}})
    if extra:
        F.append(Finding("fail", "rationale_number_unsupported", f"rationale cites {extra[:6]}, found nowhere in the row, request or visible policy text"))
    for ad, sc, amt in allocs:
        if ad not in text:
            F.append(Finding("warn", "rationale_omits_funded_ad", ad))
    if not allocs and not re.search(r"hold|not allocated|nothing|no allocation|cannot|unallocated|no placement", text, re.I):
        F.append(Finding("warn", "hold_not_explained", "no allocations but the rationale does not say so"))
    if len(text) > 2000:
        F.append(Finding("warn", "rationale_long", f"{len(text)} chars"))
    return F


def _check_trace(raw, row, events, case_id, campaign, as_of, case_scopes, peer_scopes, camp_ads) -> list[Finding]:
    F: list[Finding] = []
    if not events or events[0].get("type") != "meta":
        return [Finding("fail", "trace_no_meta", "")]
    if [e.get("seq") for e in events] != list(range(len(events))):
        F.append(Finding("fail", "trace_seq", "event sequence is not 0..n-1"))
    if any(e.get("case_id") not in (None, case_id) for e in events):
        F.append(Finding("fail", "trace_cross_case", "an event names another case"))
    tools = [e["tool"] for e in events if e.get("type") == "tool_call"]
    for need in ("get_request", "get_brief", "get_scopes"):
        if need not in tools:
            F.append(Finding("fail", "trace_missing_tool", need))
    for e in events:
        if e.get("type") == "tool_call":
            if e.get("status") == "error":
                F.append(Finding("warn", "trace_tool_error", f"{e['tool']}: {e.get('error')}"))
            for sid in e.get("source_ids", []):
                why = resolve(raw, sid, case_id, campaign, as_of, case_scopes, peer_scopes, camp_ads)
                if why:
                    F.append(Finding("fail", "trace_source_not_visible", f"{e['tool']}: {sid}: {why}"))
    ser = [e for e in events if e.get("type") == "serialization"]
    if not ser:
        F.append(Finding("fail", "trace_no_serialization", ""))
    else:
        want = hashlib.sha256(json.dumps({k: row[k] for k in HEADER}, sort_keys=True).encode()).hexdigest()
        if ser[-1].get("row_sha256") != want:
            F.append(Finding("fail", "trace_row_hash_mismatch", "the submitted row differs from the row the trace recorded"))
    if not any(e.get("type") == "usage" for e in events):
        F.append(Finding("warn", "trace_no_usage", ""))
    return F


def check_case(raw: Raw, case_id: str, row: dict[str, str], trace_events: Optional[list[dict]] = None,
               engine_problems: Optional[list[str]] = None) -> list[Finding]:
    req = raw.requests.get(case_id)
    if req is None:
        return [Finding("fail", "unknown_case", case_id)]
    parsed, F = parse_row(row)
    if parsed is None:
        return F
    as_of, budget, campaign, question = req["as_of"], Decimal(req["budget_usd"]), req["campaign_id"], req["question"]
    camp_ads, case_scopes = raw.campaign_ads(campaign), raw.case_scope_ids(case_id)
    peer_scopes = raw.peer_scope_ids(campaign)

    allocs: list[tuple[str, str, Decimal]] = []
    seen = set()
    for a in parsed["allocations_json"]:
        try:
            ad, sc, amt = a["ad_variant_id"], a["scope"]["scope_id"], _d(a["allocation_usd"])
            if set(a) != {"ad_variant_id", "scope", "allocation_usd"} or set(a["scope"]) != {"scope_id"}:
                F.append(Finding("fail", "allocation_keys", json.dumps(a)[:120]))
        except (KeyError, TypeError):
            F.append(Finding("fail", "allocation_shape", json.dumps(a)[:120])); continue
        if amt is None or amt <= 0:
            F.append(Finding("fail", "allocation_amount", f"{ad}/{sc}: {a.get('allocation_usd')!r}")); continue
        if amt != amt.quantize(Decimal("0.01")):
            F.append(Finding("fail", "allocation_precision", f"{ad}/{sc}: {amt}"))
        if (ad, sc) in seen:
            F.append(Finding("fail", "duplicate_allocation", f"{ad}/{sc}"))
        seen.add((ad, sc))
        if ad not in camp_ads:
            F.append(Finding("fail", "wrong_campaign_ad", f"{ad} is not an ad of {campaign}"))
        elif raw.ads[ad]["ad_source"] != "campaign":
            F.append(Finding("fail", "peer_ad_funded", ad))
        s = raw.scopes.get(sc)
        if s is None:
            F.append(Finding("fail", "unknown_scope", sc))
        elif s["case_id"] != case_id:
            F.append(Finding("fail", "peer_scope_funded" if sc in peer_scopes else "scope_not_in_case", sc))
        elif s["eligible"] != 1:
            F.append(Finding("fail", "ineligible_scope_funded", sc))
        allocs.append((ad, sc, amt))
    total = sum((x[2] for x in allocs), Decimal(0))
    if total > budget:
        F.append(Finding("fail", "overspend", f"allocated {total} > budget {budget}"))
    if parsed["unallocated"] != budget - total:
        F.append(Finding("fail", "unallocated_mismatch", f"reported {parsed['unallocated']} vs budget-allocated {budget - total}"))
    by_scope: dict[str, Decimal] = {}
    for ad, sc, amt in allocs:
        by_scope[sc] = by_scope.get(sc, Decimal(0)) + amt
    for sc, amt in by_scope.items():
        cap = raw.scopes.get(sc, {}).get("max_spend_usd")
        if cap is not None and amt > Decimal(str(cap)):
            F.append(Finding("fail", "scope_cap_exceeded", f"{sc}: {amt} > {cap}"))
    for ad, sc, amt in allocs:
        L = raw.visible_limits(sc, ad, as_of)
        mx = [Decimal(str(r["max_spend_usd"])) for r in L if r["max_spend_usd"] is not None]
        if not mx and any(r["remaining_capacity"] == 0 for r in L):
            F.append(Finding("fail", "zero_capacity_funded", f"{ad}/{sc}"))
        if mx and all(m == 0 for m in mx):
            F.append(Finding("fail", "zero_cap_funded", f"{ad}/{sc}"))
        elif mx and amt > max(mx):
            F.append(Finding("fail", "ad_cap_exceeded", f"{ad}/{sc}: {amt} > largest visible cap {max(mx)}"))
        elif mx and amt > min(mx):
            F.append(Finding("warn", "ad_cap_depends_on_supersession", f"{ad}/{sc}: {amt} > smallest visible cap {min(mx)}; a later policy may supersede it"))
        if not mx and raw.scopes.get(sc, {}).get("max_spend_usd") is None:
            F.append(Finding("warn", "funded_without_cap_evidence", f"{ad}/{sc}"))

    entries: dict[tuple[str, str], dict] = {}
    for e in parsed["decision_metrics_json"]:
        try:
            ad, sc = e["ad_variant_id"], e["scope"]["scope_id"]
            e["primary"]["status"], e["secondary"]["status"]
        except (KeyError, TypeError):
            F.append(Finding("fail", "metric_shape", json.dumps(e)[:100])); continue
        if (ad, sc) in entries:
            F.append(Finding("fail", "duplicate_metric_entry", f"{ad}/{sc}"))
        entries[(ad, sc)] = e
    objective = req["objective"]
    ov_, ic_ = _d(req.get("outcome_value_usd") or ""), _d(req.get("incentive_cost_usd") or "")
    cpool = _nums(question) | _limit_numbers(raw, case_scopes, as_of)
    if ov_ is not None:
        cpool |= _nums(str(ov_)) | _nums(str(ov_ - (ic_ or 0)))
    if ic_ is not None:  # per-ad contribution values stated in the question/policy text, net of the per-outcome incentive
        cpool |= {format((Decimal(n) - ic_).normalize(), "f") for n in list(cpool) if re.fullmatch(r"\d+(?:\.\d+)?", n)}
    bundle = any("projected" in (e["primary"]["status"], e["secondary"]["status"]) for e in entries.values())
    for (ad, sc), e in sorted(entries.items()):
        if ad not in camp_ads or sc not in case_scopes | peer_scopes:
            F.append(Finding("fail", "metric_entity_not_in_case", f"{ad}/{sc}")); continue
        if "projected" in (e["primary"]["status"], e["secondary"]["status"]):
            F.append(Finding("unverified", "projected_values", f"{ad}/{sc}: labelled projected; not recomputed from observations"))
            continue
        for part in ("primary", "secondary"):
            if e[part]["status"] not in STATUSES:
                F.append(Finding("fail", "bad_status", f"{ad}/{sc} {part}: {e[part]['status']}"))
            if e[part]["status"] in ("pending", "unavailable") and e[part].get("value") is not None:
                F.append(Finding("fail", "pending_has_value", f"{ad}/{sc} {part}"))
        m = raw.pair_metrics(sc, ad, req)
        if (objective == "cost_per_outcome" and m["primary_status"] == "confirmed" and m["count"] == 0 and e["primary"]["status"] == "unavailable"
                and e["primary"].get("value") is None):
            F.append(Finding("warn", "zero_outcomes_cost_undefined", f"{ad}/{sc}: settled count is 0 so cost per outcome is undefined; reported unavailable (official status for this case is not specified)"))
        elif e["primary"]["status"] != m["primary_status"]:
            F.append(Finding("fail", "primary_status_wrong", f"{ad}/{sc}: reported {e['primary']['status']}, raw {m['primary_status']}"))
        if e["secondary"]["status"] != m["secondary_status"]:
            F.append(Finding("fail", "secondary_status_wrong", f"{ad}/{sc}: reported {e['secondary']['status']}, raw {m['secondary_status']}"))
        if "spend_usd" in e and _d(e["spend_usd"]) is not None and abs(_d(e["spend_usd"]) - m["spend"]) > Decimal("0.006"):
            F.append(Finding("fail", "spend_wrong", f"{ad}/{sc}: {e['spend_usd']} vs raw {m['spend']}"))
        if m["primary_status"] == "confirmed" and e["primary"]["status"] == "confirmed":
            q = e.get("qualifying_outcomes")
            if q is not None and q != m["count"]:
                F.append(Finding("fail", "outcome_count_wrong", f"{ad}/{sc}: {q} vs raw {m['count']}"))
            v = _d(e["primary"].get("value"))
            if v is None:
                F.append(Finding("fail", "primary_value_missing", f"{ad}/{sc}"))
            elif e["primary"].get("name") != objective:
                F.append(Finding("fail", "primary_name_wrong", f"{ad}/{sc}: {e['primary'].get('name')} vs objective {objective}"))
            elif objective == "cost_per_outcome":
                if m["count"]:
                    exp = m["spend"] / m["count"]
                    if abs(v - exp) > Decimal("0.006"):
                        F.append(Finding("fail", "primary_value_wrong", f"{ad}/{sc}: {v} vs spend/count {exp:.4f}"))
                else:
                    F.append(Finding("fail", "primary_zero_outcomes_valued", f"{ad}/{sc}: value {v} with 0 outcomes"))
            elif objective == "max_confirmed_outcomes":
                if v != m["count"]:
                    F.append(Finding("fail", "primary_value_wrong", f"{ad}/{sc}: {v} vs count {m['count']}"))
            elif objective == "net_value" and m["count"]:
                implied = (v + m["spend"]) / m["count"]
                if not any(abs(implied - Decimal(n)) <= Decimal("0.006") for n in cpool if re.fullmatch(r"\d+(?:\.\d+)?", n)):
                    F.append(Finding("warn", "net_value_contribution_unverified", f"{ad}/{sc}: implied contribution {implied:.4f}/unit not in question or visible policy text"))
        s = e["secondary"]
        if m["secondary_status"] == "confirmed" and s["status"] == "confirmed" and m["den"]:
            rate = m["rate_pct"]
            sv = _d(s.get("value"))
            if sv is None or abs(sv - Decimal(rate.numerator) / Decimal(rate.denominator)) > Decimal("0.006"):
                F.append(Finding("fail", "secondary_value_wrong", f"{ad}/{sc}: {s.get('value')} vs pooled {float(rate):.4f}"))
            if s.get("meets_limit") is not m["meets"]:
                F.append(Finding("fail", "meets_limit_wrong", f"{ad}/{sc}: reported {s.get('meets_limit')}, exact {m['meets']}"))
            if s.get("operator") != req["secondary_operator"] or _d(s.get("limit")) != _d(req["secondary_limit_pct"]):
                F.append(Finding("fail", "secondary_limit_wrong", f"{ad}/{sc}: {s.get('operator')} {s.get('limit')}"))
        elif s["status"] != "confirmed" and s.get("meets_limit") is not None:
            F.append(Finding("fail", "meets_limit_not_null", f"{ad}/{sc}: {s['status']} but meets_limit={s.get('meets_limit')}"))
    for ad, sc, amt in allocs:
        e = entries.get((ad, sc))
        if e is None:
            F.append(Finding("fail", "funded_pair_without_metrics", f"{ad}/{sc}")); continue
        if bundle:
            continue
        if e["primary"]["status"] != "confirmed":
            F.append(Finding("fail", "funded_primary_not_confirmed", f"{ad}/{sc}: {e['primary']['status']}"))
        if e["secondary"]["status"] != "confirmed" or e["secondary"].get("meets_limit") is not True:
            F.append(Finding("fail", "funded_fails_or_unknown_secondary", f"{ad}/{sc}: {e['secondary']['status']} meets={e['secondary'].get('meets_limit')}"))
    if allocs and parsed["unallocated"] > 0 and not bundle:
        funded = {(a, s) for a, s, _ in allocs}
        val = lambda e: _d(e["primary"].get("value"))
        fv = [val(entries[p]) for p in funded if p in entries and val(entries[p]) is not None]
        better = []
        for p, e in entries.items():
            sc = raw.scopes.get(p[1])
            if p in funded or not fv or e["primary"]["status"] != "confirmed" or e["secondary"].get("meets_limit") is not True or not sc or sc["case_id"] != case_id or sc["eligible"] != 1:
                continue
            v = val(e)
            if v is not None and ((objective == "cost_per_outcome" and v < max(fv)) or (objective != "cost_per_outcome" and v > min(fv))):
                better.append(f"{p[0]}/{p[1]}")
        if better:
            F.append(Finding("warn", "unfunded_better_candidate_with_unallocated_budget", ", ".join(sorted(better)[:4]) + " (check cap/exclusion reasons)"))

    seen_ids = set()
    for ref in parsed["evidence_refs_json"]:
        if not isinstance(ref, dict) or set(ref) != {"source_id", "detail"} or not isinstance(ref["source_id"], str) or not isinstance(ref["detail"], str) or not ref["detail"].strip():
            F.append(Finding("fail", "evidence_ref_shape", json.dumps(ref)[:100])); continue
        sid = ref["source_id"]
        if sid in seen_ids:
            F.append(Finding("fail", "evidence_ref_duplicate", sid))
        seen_ids.add(sid)
        why = resolve(raw, sid, case_id, campaign, as_of, case_scopes, peer_scopes, camp_ads)
        if why:
            F.append(Finding("fail", "evidence_ref_invalid", f"{sid}: {why}"))
        else:
            F += _detail_matches(raw, sid, ref["detail"])
    for c in parsed["creative_recommendations_json"]:
        F += _check_creative(raw, c, case_id, campaign, as_of, camp_ads, case_scopes, peer_scopes)
    for c in parsed["comparisons_json"]:
        F += _check_comparison(raw, c, req, case_scopes, camp_ads, parsed["unallocated"], cpool)
    cmps = parsed["comparisons_json"]
    cond_unmet_ok = False
    mc2 = re.search(r"test for (ad_\d+) only if (?:the )?(?:current )?cohort has a settled count of zero", question, re.I)
    if mc2 and not any(isinstance(c, dict) and c.get("status") == "proposed" for c in cmps):
        zero2 = any(raw.scopes[sc]["eligible"] == 1 and raw.visible_deliveries(sc, mc2[1], as_of) and
                    (lambda m_: m_["primary_status"] == "confirmed" and m_["count"] == 0)(raw.pair_metrics(sc, mc2[1], req)) for sc in sorted(case_scopes))
        if zero2:
            F.append(Finding("warn", "conditional_test_expected_but_missing", f"settled count of {mc2[1]} is confirmed zero but no test is proposed"))
        cond_unmet_ok = not zero2
    if not cmps and not cond_unmet_ok and re.search(r"(recommend|design|specify|assess|propose|how would you|how should we) [^.?]{0,60}\b(test|comparison|experiment)", question, re.I):
        F.append(Finding("warn", "test_requested_but_no_comparison", "the question appears to ask for a test or comparison; none returned"))
    if any(isinstance(c, dict) and c.get("status") == "proposed" for c in cmps) and not re.search(r"\b(a/b|test|experiment|trial|compar\w+)\b", question, re.I):
        F.append(Finding("warn", "proposal_not_requested", "a test is proposed but the question does not mention tests or comparisons"))
    mcond = re.search(r"test for (ad_\d+) only if (?:the )?(?:current )?cohort has a settled count of zero", question, re.I)
    if mcond and any(isinstance(c, dict) and c.get("status") == "proposed" for c in cmps):
        zero = False
        for sc in sorted(case_scopes):
            if raw.scopes[sc]["eligible"] == 1 and raw.visible_deliveries(sc, mcond[1], as_of):
                m_ = raw.pair_metrics(sc, mcond[1], req)
                zero = zero or (m_["primary_status"] == "confirmed" and m_["count"] == 0)
        if not zero:
            F.append(Finding("fail", "conditional_test_condition_not_met", f"a test is proposed for {mcond[1]} but its settled count is not confirmed zero in any eligible scope (pending is not zero)"))
    F += _check_rationale(parsed, allocs, question, raw, case_scopes, as_of, _derived_numbers(raw, req, [p for p in entries if p[0] in camp_ads and p[1] in case_scopes | peer_scopes]) | _copy_numbers(raw, camp_ads) | (_subset_sums(question) if bundle or re.search(r"fixed booking options?", question, re.I) else set()))
    for p in engine_problems or []:
        F.append(Finding("fail", "engine_validator", p))
    if trace_events is not None:
        F += _check_trace(raw, row, trace_events, case_id, campaign, as_of, case_scopes, peer_scopes, camp_ads)
    else:
        F.append(Finding("unverified", "trace_not_supplied", "no trace file for this case"))
    F.append(Finding("unverified", "semantic_quality", "relevance, wording and creative merit are not mechanically verifiable; see the audit sample"))
    return F
