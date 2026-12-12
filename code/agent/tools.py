"""Agent tool interface, bound to ONE case so callers cannot widen the campaign or `as_of` boundary.

Every tool returns a JSON-serialisable dict:
    {"tool", "case_id", "as_of", "status": "ok"|"empty"|"error", "count", "source_ids": [...], "data", "error"}
`source_ids` are the stable record IDs (table primary keys) behind the data, ready for evidence_refs_json.
Tools never raise: evidence errors (unknown id, cross-case id, not visible at as_of) come back as status "error"
and are traced. Runtime traces (`TraceRecorder`) are separate from the development log.
"""
from __future__ import annotations

import dataclasses
import json
import math
import re
from datetime import date
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Optional

from . import metrics, policy
from .evidence import CaseEvidence
from .records import EvidenceError, ScopeKind
from .store import Store

_SECRET_KEY = re.compile(r"key|token|secret|password|credential|authorization", re.I)


def jsonable(obj: Any) -> Any:
    """Convert to plain JSON types. Decimal -> int/float (exact for the supplied money precision); date -> ISO;
    Enum -> value; dataclass -> dict; NaN/Infinity are rejected (never emitted)."""
    if obj is None or isinstance(obj, (str, bool, int)):
        return obj
    if isinstance(obj, float):
        if not math.isfinite(obj):
            raise ValueError("non-finite float cannot be serialised")
        return obj
    if isinstance(obj, Decimal):
        if not obj.is_finite():
            raise ValueError("non-finite Decimal cannot be serialised")
        return int(obj) if obj == obj.to_integral_value() else float(obj)
    if isinstance(obj, date):
        return obj.isoformat()
    if isinstance(obj, Enum):
        return obj.value
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: jsonable(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, dict):
        return {str(k): jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        items = sorted(obj, key=str) if isinstance(obj, (set, frozenset)) else obj
        return [jsonable(v) for v in items]
    raise TypeError(f"cannot serialise {type(obj).__name__}")


def dumps(obj: Any) -> str:
    """Compact, deterministic JSON (allow_nan=False)."""
    return json.dumps(jsonable(obj), ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False)


def _sanitize_args(args: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for k, v in args.items():
        if v is None:
            continue
        if _SECRET_KEY.search(k):
            out[k] = "[REDACTED]"
        elif isinstance(v, (str, int, float, bool)):
            out[k] = v
        elif isinstance(v, date):
            out[k] = v.isoformat()
        else:
            out[k] = str(v)
    return out


class TraceRecorder:
    """Structured runtime trace: one event per tool call (no payloads, only a summary and source IDs)."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def record(self, case_id: str, tool: str, args: dict[str, Any], status: str, count: int,
               source_ids: list[str], error: Optional[str]) -> None:
        self.events.append({"seq": len(self.events) + 1, "type": "tool_call", "case_id": case_id, "tool": tool,
                            "args": _sanitize_args(args), "status": status, "result_count": count,
                            "source_ids": source_ids, "error": error})

    def note(self, case_id: str, kind: str, payload: dict[str, Any]) -> None:
        """Engine-side event (decision, validation, serialisation, usage). Not a tool call; `type` says which."""
        self.events.append({"seq": len(self.events) + 1, "type": kind, "case_id": case_id, **payload})

    def write_jsonl(self, path: str | Path) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("w", encoding="utf-8", newline="\n") as fh:
            for e in self.events:
                fh.write(dumps(e) + "\n")


TOOL_SPECS: list[dict[str, Any]] = [
    {"name": "get_request", "description": "The structured request row for this case (authoritative fields).", "parameters": {}},
    {"name": "get_brief", "description": "Campaign brief: goal, primary metric, qualifying outcome, budget, testing allowance.", "parameters": {}},
    {"name": "get_scopes", "description": "Scopes visible to this case. kind: funding|peer|all. Only funding scopes with fundable=true may be bought; peer scopes are benchmark-only.", "parameters": {"kind": "str?"}},
    {"name": "get_deliveries", "description": "Delivery rows on/before as_of, optionally filtered.", "parameters": {"scope_id": "str?", "ad_id": "str?", "date_from": "YYYY-MM-DD?", "date_to": "YYYY-MM-DD?"}},
    {"name": "get_outcomes", "description": "Latest visible outcome/funnel report per (delivery, event), with status confirmed|pending|unavailable. Defaults to the request's success_event.", "parameters": {"delivery_id": "str?", "scope_id": "str?", "ad_id": "str?", "event": "str? ('*' = all events)", "include_revisions": "bool?"}},
    {"name": "get_secondary", "description": "Latest visible secondary-metric report per delivery. Defaults to the request's secondary_metric.", "parameters": {"delivery_id": "str?", "scope_id": "str?", "ad_id": "str?", "metric": "str? ('*' = all)", "include_revisions": "bool?"}},
    {"name": "get_limits", "description": "Resolved ad-specific limits per (scope, ad): effective cap, status, superseded records, qualitative restrictions, flags.", "parameters": {"scope_id": "str?", "ad_id": "str?"}},
    {"name": "get_ab_test", "description": "Completed A/B comparisons visible to this case (arms, delivery assignment, what changed / held fixed).", "parameters": {"comparison_id": "str?"}},
    {"name": "get_video_segments", "description": "Video segment playbacks and CTA clicks (timestamps in ms from the start of the original video).", "parameters": {"delivery_id": "str?", "ad_id": "str?"}},
    {"name": "get_ad", "description": "Ad copy, CTA, media paths (empty = text-only) and source (campaign|peer).", "parameters": {"ad_id": "str"}},
    {"name": "get_creative_profile", "description": "Offline creative facts for one ad: exact copy lines, CTA, script/language check, asset file facts (size, hash, dimensions, MP4 duration) and visible video-segment CTA rates. Visual content is NOT analysed.", "parameters": {"ad_id": "str", "scope_id": "str?"}},
    {"name": "get_ab_analysis", "description": "Completed A/B comparisons analysed per arm (pooled deliveries, primary + secondary, isolation of the varied element, uncertainty).", "parameters": {"comparison_id": "str?"}},
    {"name": "get_test_terms", "description": "Visible test price/timing terms (per-arm media, setup fee, capacity, delivery/review days) and feasibility against the budget left after rollout.", "parameters": {"available_usd": "number", "deadline": "YYYY-MM-DD?"}},
    {"name": "get_peer_benchmarks", "description": "Peer ads with comparability checks (event, audience, language, placement, window). Analysis only; never fundable.", "parameters": {}},
    {"name": "get_metrics", "description": "Primary + secondary metrics for a (ad, scope) group with formula inputs and provenance.", "parameters": {"ad_id": "str?", "scope_id": "str?"}},
]


def _d(v: Any) -> Optional[date]:
    if v is None or isinstance(v, date):
        return v
    return date.fromisoformat(str(v))


class CaseTools:
    def __init__(self, store: Store, case_id: str, trace: Optional[TraceRecorder] = None):
        self.store = store
        self.ev: CaseEvidence = store.case(case_id)
        self.case_id = case_id
        self.trace = trace if trace is not None else TraceRecorder()

    # ------------------------------------------------------------------ registry
    @staticmethod
    def specs() -> list[dict[str, Any]]:
        return TOOL_SPECS

    def call(self, name: str, **kwargs: Any) -> dict[str, Any]:
        if name not in {s["name"] for s in TOOL_SPECS}:
            self.trace.record(self.case_id, name, kwargs, "error", 0, [], "unknown tool")
            return self._envelope(name, "error", [], [], f"unknown tool {name!r}")
        try:
            return getattr(self, name)(**kwargs)
        except TypeError as exc:  # unexpected / missing arguments: tools never raise
            self.trace.record(self.case_id, name, kwargs, "error", 0, [], f"TypeError: {exc}")
            return self._envelope(name, "error", [], [], f"TypeError: {exc}")

    # ------------------------------------------------------------------ plumbing
    def _envelope(self, tool: str, status: str, data: Any, source_ids: list[str], error: Optional[str]) -> dict[str, Any]:
        count = len(data) if isinstance(data, list) else (1 if data else 0)
        return {"tool": tool, "case_id": self.case_id, "as_of": self.ev.as_of.isoformat(), "status": status,
                "count": count, "source_ids": sorted(set(source_ids)), "data": jsonable(data), "error": error}

    def _run(self, tool: str, args: dict[str, Any], fn: Callable[[], tuple[Any, list[str]]]) -> dict[str, Any]:
        try:
            data, sids = fn()
            status = "empty" if data is None or data == [] or data == {} else "ok"
            env = self._envelope(tool, status, data, sids, None)
        except (EvidenceError, ValueError, TypeError, KeyError) as exc:
            env = self._envelope(tool, "error", [], [], f"{type(exc).__name__}: {exc}")
        self.trace.record(self.case_id, tool, args, env["status"], env["count"], env["source_ids"], env["error"])
        return env

    # ------------------------------------------------------------------ tools
    def get_request(self) -> dict[str, Any]:
        def fn():
            r = self.ev.request
            return dataclasses.asdict(r), [r.case_id]
        return self._run("get_request", {}, fn)

    def get_brief(self) -> dict[str, Any]:
        def fn():
            b = self.ev.brief()
            d = dataclasses.asdict(b)
            d.pop("text")
            return d, [b.campaign_id]
        return self._run("get_brief", {}, fn)

    def get_scopes(self, kind: Optional[str] = None) -> dict[str, Any]:
        def fn():
            k = None if kind in (None, "all") else ScopeKind(kind)
            views = self.ev.scope_views(k)
            data = [{**dataclasses.asdict(v.scope), "kind": v.kind.value, "fundable": v.fundable} for v in views]
            return data, [v.scope.scope_id for v in views]
        return self._run("get_scopes", {"kind": kind}, fn)

    def get_deliveries(self, scope_id: Optional[str] = None, ad_id: Optional[str] = None,
                       date_from: Optional[str] = None, date_to: Optional[str] = None) -> dict[str, Any]:
        def fn():
            ds = self.ev.deliveries(scope_id, ad_id, _d(date_from), _d(date_to))
            return [dataclasses.asdict(d) for d in ds], [d.delivery_id for d in ds]
        return self._run("get_deliveries", {"scope_id": scope_id, "ad_id": ad_id, "date_from": date_from, "date_to": date_to}, fn)

    def get_outcomes(self, delivery_id: Optional[str] = None, scope_id: Optional[str] = None, ad_id: Optional[str] = None,
                     event: Optional[str] = None, include_revisions: bool = False) -> dict[str, Any]:
        def fn():
            ev_name = self.ev.request.success_event if event is None else (None if event == "*" else event)
            obs = self.ev.outcomes(delivery_id, scope_id, ad_id, ev_name)
            data, sids = [], []
            for o in obs:
                row = {"delivery_id": o.delivery_id, "event": o.event, "stage": o.stage, "status": o.status.value,
                       "count": o.count, "source_id": o.source_id, "reported_on": o.report.reported_on,
                       "settles_on": o.report.settles_on, "measurement_definition": o.report.measurement_definition,
                       "settle_date_passed_unreported": o.settle_date_passed_unreported}
                if include_revisions:
                    row["revisions"] = [{"source_id": r.report_id, "reported_on": r.reported_on, "count": r.count,
                                         "settles_on": r.settles_on} for r in o.revisions]
                data.append(row)
                sids.extend(r.report_id for r in o.revisions)
            return data, sids
        return self._run("get_outcomes", {"delivery_id": delivery_id, "scope_id": scope_id, "ad_id": ad_id,
                                          "event": event, "include_revisions": include_revisions}, fn)

    def get_secondary(self, delivery_id: Optional[str] = None, scope_id: Optional[str] = None, ad_id: Optional[str] = None,
                      metric: Optional[str] = None, include_revisions: bool = False) -> dict[str, Any]:
        def fn():
            m = self.ev.request.secondary_metric if metric is None else (None if metric == "*" else metric)
            obs = self.ev.secondary(delivery_id, scope_id, ad_id, m)
            data, sids = [], []
            for o in obs:
                row = {"delivery_id": o.delivery_id, "metric": o.metric, "status": o.status.value,
                       "numerator": o.numerator, "denominator": o.denominator, "window_days": o.window_days,
                       "source_id": o.source_id, "reported_on": o.report.reported_on, "settles_on": o.report.settles_on,
                       "settle_date_passed_unreported": o.settle_date_passed_unreported}
                if include_revisions:
                    row["revisions"] = [{"source_id": r.report_id, "reported_on": r.reported_on,
                                         "numerator": r.numerator, "denominator": r.denominator,
                                         "settles_on": r.settles_on} for r in o.revisions]
                data.append(row)
                sids.extend(r.report_id for r in o.revisions)
            return data, sids
        return self._run("get_secondary", {"delivery_id": delivery_id, "scope_id": scope_id, "ad_id": ad_id,
                                           "metric": metric, "include_revisions": include_revisions}, fn)

    def get_limits(self, scope_id: Optional[str] = None, ad_id: Optional[str] = None) -> dict[str, Any]:
        def fn():
            if scope_id and ad_id:
                resolved = {(scope_id, ad_id): policy.resolve_limit(self.ev, scope_id, ad_id)}
            else:
                # Only limits that are reported AND effective by as_of are exposed. Not-yet-effective ("announced")
                # policies are deliberately excluded from tool results (Phase 2 spec); see policy.resolve_limit.
                keys = sorted({(l.scope_id, l.ad_id) for l in self.ev.limits(scope_id, ad_id)})
                resolved = {k: policy.resolve_limit(self.ev, *k) for k in keys}
            data, sids = [], []
            for rl in resolved.values():
                d = dataclasses.asdict(rl)
                d["needs_conservative_handling"] = rl.needs_conservative_handling
                scope_cap = self.ev.scope_view(rl.scope_id).scope.max_spend_usd
                d["scope_cap_usd"] = scope_cap  # separate hard cap from case_scopes
                data.append(d)
                sids.extend(rl.source_ids)
            return data, sids
        return self._run("get_limits", {"scope_id": scope_id, "ad_id": ad_id}, fn)

    def get_ab_test(self, comparison_id: Optional[str] = None) -> dict[str, Any]:
        def fn():
            comps = self.ev.ab_comparisons(comparison_id)
            data = [{"comparison_id": c.comparison_id, "complete": c.complete, "arm_ids": c.arm_ids,
                     "rows": [dataclasses.asdict(r) for r in c.rows]} for c in comps]
            return data, [c.comparison_id for c in comps]
        return self._run("get_ab_test", {"comparison_id": comparison_id}, fn)

    def get_video_segments(self, delivery_id: Optional[str] = None, ad_id: Optional[str] = None) -> dict[str, Any]:
        def fn():
            segs = self.ev.video_segments(delivery_id, ad_id)
            data = []
            for v in segs:
                row = dataclasses.asdict(v)
                row["cta_clicks_per_100_playbacks_at_start"] = (
                    Decimal(100) * v.cta_clicks / Decimal(v.playbacks_at_start)
                    if v.cta_clicks is not None and v.playbacks_at_start > 0 else None)
                data.append(row)
            return data, [v.segment_report_id for v in segs]
        return self._run("get_video_segments", {"delivery_id": delivery_id, "ad_id": ad_id}, fn)

    def get_creative_profile(self, ad_id: str, scope_id: Optional[str] = None) -> dict[str, Any]:
        def fn():
            from . import creative
            lang = self.ev.scope_view(scope_id).scope.language if scope_id else None
            p = creative.profile_ad(self.ev, ad_id, lang)
            return p.to_json(), list(p.source_ids)
        return self._run("get_creative_profile", {"ad_id": ad_id, "scope_id": scope_id}, fn)

    def get_ab_analysis(self, comparison_id: Optional[str] = None) -> dict[str, Any]:
        def fn():
            from . import ab_analysis
            res = ab_analysis.analyze_all(self.ev, [comparison_id] if comparison_id else None)
            return [r.to_json() for r in res], [x for r in res for x in r.source_ids]
        return self._run("get_ab_analysis", {"comparison_id": comparison_id}, fn)

    def get_test_terms(self, available_usd: Any, deadline: Optional[str] = None) -> dict[str, Any]:
        def fn():
            from . import experiment_planner as P
            avail = Decimal(str(available_usd))
            q = self.ev.request.question if deadline is None else f"{self.ev.request.question} Results by {_d(deadline).strftime('%B %d')}."
            best, allv, warn = P.choose(self.ev, avail, q)
            data = {"chosen": None if best is None else {k: v for k, v in best.__dict__.items()},
                    "all": [{k: v for k, v in a.__dict__.items()} for a in allv], "warnings": warn}
            return data, [self.case_id if sid == "request.question" else sid for a in allv for sid in a.source_ids]
        return self._run("get_test_terms", {"available_usd": str(available_usd), "deadline": deadline}, fn)

    def get_peer_benchmarks(self) -> dict[str, Any]:
        def fn():
            from . import benchmarks
            bs = benchmarks.peer_benchmarks(self.ev)
            return [b.to_json() for b in bs], [x for b in bs for x in b.source_ids]
        return self._run("get_peer_benchmarks", {}, fn)

    def get_ad(self, ad_id: str) -> dict[str, Any]:
        def fn():
            ad = self.ev.ad(ad_id)
            d = dataclasses.asdict(ad)
            d["text_only"] = ad.text_only
            d["missing_copy"] = ad.ad_copy is None
            d["media_exists"] = [p.is_file() for p in self.store.resolve_media(ad)] if self.store.dataset else None
            return d, [ad.ad_id]
        return self._run("get_ad", {"ad_id": ad_id}, fn)

    def get_metrics(self, ad_id: Optional[str] = None, scope_id: Optional[str] = None) -> dict[str, Any]:
        def fn():
            if ad_id is None and scope_id is None:
                raise ValueError("give ad_id and/or scope_id")
            from .question_constraints import parse_directives
            req = self.ev.request
            fb = {c.ad_id: (c.contribution_usd, "question_text") for c in parse_directives(req.question, req.as_of).contributions}
            g = metrics.evaluate_group(self.ev, ad_id=ad_id, scope_id=scope_id, fallback_value_by_ad=fb or None)
            p, s = g.primary, g.secondary
            data = {"ad_id": ad_id, "scope_id": scope_id, "delivery_ids": g.delivery_ids, "spend_usd": g.spend_usd,
                    "primary": {**p.to_json(), "inputs": p.inputs, "warnings": p.warnings, "sample_size": p.sample_size},
                    "secondary": {**s.to_json(), "numerator": s.numerator, "denominator": s.denominator,
                                  "window_days": s.window_days, "warnings": s.warnings},
                    "scope_kind": self.ev.scope_view(scope_id).kind.value if scope_id else None}
            sids = list(g.delivery_ids) + list(p.source_ids) + list(s.source_ids)
            return data, sids
        return self._run("get_metrics", {"ad_id": ad_id, "scope_id": scope_id}, fn)
