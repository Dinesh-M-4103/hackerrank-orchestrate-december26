"""Production orchestration: run_case / run_batch.

Flow per case (every step is traced; nothing is hidden):
  tools: get_request, get_brief, get_scopes -> intent/directives -> allocate_case (engine; same CaseEvidence object the tools use)
  -> per-candidate get_deliveries / get_metrics / get_limits (retrieval + cross-check against the engine's numbers)
  -> analyze_case (+ get_ab_analysis / get_creative_profile / get_test_terms / get_peer_benchmarks when the request asks)
  -> rationale (deterministic; optional prose provider with validation + fallback) -> row -> schema + citation checks.
A case that fails any check is reported as an error; it is never emitted as an empty decision.
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Optional

from . import analysis as analysis_mod, prose as prose_mod, rationale as rationale_mod, schema, serialize
from .decision import AllocationDecision, allocate_case
from .evidence import CaseEvidence
from .store import Store
from .tools import CaseTools, TraceRecorder, dumps as tdumps

RUNNER_VERSION = "phase5-1"


@dataclass
class CaseResult:
    case_id: str
    row: Optional[dict[str, str]]
    status: str  # "ok" | "error"
    error: Optional[str]
    decision: Optional[AllocationDecision]
    analysis: Optional[analysis_mod.CaseAnalysis]
    events: list[dict] = field(default_factory=list)
    fallback: Optional[str] = None
    seconds: float = 0.0


def visible_ids(ev: CaseEvidence) -> set[str]:
    ids = {ev.case_id, ev.request.campaign_id}
    ids |= {a.ad_id for a in ev.ads()}
    ids |= {v.scope.scope_id for v in ev.scope_views()}
    ids |= {d.delivery_id for d in ev.deliveries()}
    for o in ev.outcomes():
        ids |= {r.report_id for r in o.revisions}
    for o in ev.secondary():
        ids |= {r.report_id for r in o.revisions}
    for v in ev.scope_views():
        for ad in {d.ad_id for d in ev.deliveries(scope_id=v.scope.scope_id)}:
            ids |= {l.limit_id for l in ev.limits(v.scope.scope_id, ad)}
    ids |= {c.comparison_id for c in ev.ab_comparisons()}
    ids |= {s.segment_report_id for s in ev.video_segments()}
    return ids


class CaseFailure(Exception):
    pass


def _check_tool(res: dict, name: str) -> dict:
    if res["status"] == "error":
        raise CaseFailure(f"tool {name} failed: {res['error']}")
    return res


def run_case(store: Store, case_id: str, *, prose: Optional[prose_mod.ProseProvider] = None,
             usage: Optional[prose_mod.UsageTracker] = None) -> CaseResult:
    t0 = time.perf_counter()
    trace = TraceRecorder()
    usage = usage or prose_mod.UsageTracker()
    decision = analysis = None
    fallback = None
    try:
        tools = CaseTools(store, case_id, trace)
        ev = tools.ev
        req = ev.request
        _check_tool(tools.get_request(), "get_request")
        _check_tool(tools.get_brief(), "get_brief")
        _check_tool(tools.get_scopes(kind="funding"), "get_scopes")
        decision = allocate_case(ev)
        trace.note(case_id, "intent", {"directives": tdumps(decision.directives.to_json())[:1500]})
        trace.note(case_id, "decision", {"engine": "allocate_case", "status": decision.status,
                                         "method": decision.result.method if decision.result else None,
                                         "optimal_proven": decision.result.optimal_proven if decision.result else None,
                                         "allocations": [[a.ad_id, a.scope_id, str(a.amount_usd), a.kind] for a in decision.allocations],
                                         "unallocated_budget_usd": str(decision.unallocated_budget_usd),
                                         "reason_codes": list(decision.reason_codes), "warnings": list(decision.warnings)[:12],
                                         "binding_groups": list(decision.result.binding_groups) if decision.result else []})
        trace.note(case_id, "validation", {"validator": "validate_allocations", "hard_violations": [v.code for v in decision.violations if v.severity == "hard"],
                                           "warnings": [v.code for v in decision.violations if v.severity == "warning"]})
        if decision.result and decision.result.method == "fixed_options_exhaustive":
            from . import fixed_options
            fp = fixed_options.check_plan(ev, fixed_options.parse_options(req.question), [(a.ad_id, a.scope_id, a.amount_usd) for a in decision.allocations])
            trace.note(case_id, "validation", {"validator": "fixed_options.check_plan", "problems": fp})
            if fp:
                raise CaseFailure(f"fixed-option plan invalid: {fp}")
        if decision.status in ("rejected_invalid_plan", "error"):
            raise CaseFailure(f"decision not usable: {decision.status} {decision.reason_codes}")
        # real retrieval per candidate pair, cross-checked against the engine's numbers
        for c in decision.candidates.candidates:
            _check_tool(tools.get_deliveries(scope_id=c.scope_id, ad_id=c.ad_id), "get_deliveries")
            m = _check_tool(tools.get_metrics(ad_id=c.ad_id, scope_id=c.scope_id), "get_metrics")
            _check_tool(tools.get_limits(scope_id=c.scope_id, ad_id=c.ad_id), "get_limits")
            j = c.metrics.to_json()
            got = m["data"]
            if got["primary"].get("value") != tools_val(j["primary"]["value"]) or got["secondary"].get("meets_limit") != j["secondary"]["meets_limit"]:
                raise CaseFailure(f"tool/engine mismatch for {c.ad_id}@{c.scope_id}")
        trace.note(case_id, "consistency", {"checked_pairs": len(decision.candidates.candidates), "result": "tool results equal engine metrics"})
        analysis = analysis_mod.analyze_case(ev, decision)
        w = analysis.wants
        if w.get("completed"):
            _check_tool(tools.get_ab_analysis(), "get_ab_analysis")
        for ad in analysis.focus_ad_ids[:1] if (w.get("creative") or w.get("test") or w.get("new_brief")) else ():
            _check_tool(tools.get_creative_profile(ad_id=ad), "get_creative_profile")
        if w.get("test"):
            _check_tool(tools.get_test_terms(available_usd=str(decision.unallocated_budget_usd)), "get_test_terms")
        if w.get("peer"):
            _check_tool(tools.get_peer_benchmarks(), "get_peer_benchmarks")
        trace.note(case_id, "analysis", {"wants": w, "creative_recommendations": len(analysis.creative_recommendations),
                                         "comparisons": [c["status"] for c in analysis.comparisons], "warnings": list(analysis.warnings)[:10],
                                         "unsupported": list(analysis.unsupported)})
        base = rationale_mod.compose(ev, decision, analysis)
        packet = {"case_id": case_id, "budget_usd": str(req.budget_usd), "rationale_draft": base,
                  "allocations": [[a.ad_id, a.scope_id, str(a.amount_usd)] for a in decision.allocations]}
        text, fb = prose_mod.refine(prose, packet, base, usage)
        fallback = fb
        if prose is not None:
            trace.note(case_id, "model_call", {"provider": usage.provider, "model": usage.model, "fallback": fb})
        row = serialize.build_row(ev, decision, analysis, text)
        problems = schema.check_row(row)
        bad_refs = [r["source_id"] for r in json.loads(row["evidence_refs_json"]) if r["source_id"] not in visible_ids(ev)]
        bad_refs += [r["source_id"] for r in json.loads(row["creative_recommendations_json"]) if r.get("source_id") and r["source_id"] not in visible_ids(ev)]
        total = sum((a.amount_usd for a in decision.allocations), Decimal(0))
        if Decimal(row["unallocated_budget_usd"]) != req.budget_usd - total:
            problems.append("unallocated_budget_usd does not reconcile")
        trace.note(case_id, "serialization", {"schema_problems": problems, "unresolved_source_ids": bad_refs,
                                              "row_sha256": hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()})
        if problems or bad_refs:
            raise CaseFailure(f"output checks failed: {problems[:3]} unresolved={bad_refs[:3]}")
        trace.note(case_id, "usage", {"runtime_model_calls": usage.calls})
        return CaseResult(case_id, row, "ok", None, decision, analysis, trace.events, fallback, time.perf_counter() - t0)
    except CaseFailure as e:
        trace.note(case_id, "error", {"message": str(e)})
        return CaseResult(case_id, None, "error", str(e), decision, analysis, trace.events, fallback, time.perf_counter() - t0)
    except Exception as e:  # unexpected: surfaced, never swallowed
        trace.note(case_id, "error", {"message": f"{type(e).__name__}: {e}"})
        return CaseResult(case_id, None, "error", f"{type(e).__name__}: {e}", decision, analysis, trace.events, fallback, time.perf_counter() - t0)


def tools_val(v):
    return v  # numbers are already JSON numbers on both sides


def write_trace(result: CaseResult, trace_dir: Path, run_meta: dict) -> Path:
    trace_dir = Path(trace_dir)
    trace_dir.mkdir(parents=True, exist_ok=True)
    p = trace_dir / f"{result.case_id}.jsonl"
    with p.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(tdumps({"seq": 0, "type": "meta", "case_id": result.case_id, **run_meta}) + "\n")
        for e in result.events:
            fh.write(tdumps(e) + "\n")
    return p


@dataclass
class BatchResult:
    results: list[CaseResult]
    usage: prose_mod.UsageTracker
    seconds: float

    @property
    def ok(self) -> bool:
        return all(r.status == "ok" for r in self.results)

    def rows(self) -> list[dict[str, str]]:
        return [r.row for r in self.results if r.row]


def run_batch(store: Store, case_ids: list[str], *, trace_dir: Optional[Path] = None, prose: Optional[prose_mod.ProseProvider] = None,
              mode: str = "offline") -> BatchResult:
    t0 = time.perf_counter()
    usage = prose_mod.UsageTracker()
    results = []
    meta = {"runner": RUNNER_VERSION, "mode": mode, "provider": "none" if prose is None else prose.name,
            "started_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    for cid in case_ids:
        r = run_case(store, cid, prose=prose, usage=usage)
        results.append(r)
        if trace_dir is not None:
            write_trace(r, trace_dir, meta)
    return BatchResult(results, usage, time.perf_counter() - t0)
