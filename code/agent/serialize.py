"""Official eight-column serialisation (dataset/output_json.md). Separate from schema.py, which checks the result independently."""
from __future__ import annotations

import csv
import io
import json
import os
import tempfile
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

from .analysis import CaseAnalysis
from .candidates import Candidate
from .decision import AllocationDecision
from .evidence import CaseEvidence
from .metrics import round_output
from .rationale import money, scope_name
from .records import MetricStatus
from .schema import HEADER
from .tools import jsonable

MAX_REFS = 28


def dumps(obj: Any) -> str:
    return json.dumps(jsonable(obj), ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def num(x: Decimal) -> int | float:
    return int(x) if x == x.to_integral_value() else float(x)


def allocations(d: AllocationDecision) -> list[dict]:
    return [{"ad_variant_id": a.ad_id, "scope": {"scope_id": a.scope_id}, "allocation_usd": num(a.amount_usd)} for a in d.allocations]


def metric_entries(d: AllocationDecision) -> list[dict]:
    funded = {a.key: i for i, a in enumerate(d.allocations)}
    ordered = sorted(d.candidates.candidates, key=lambda c: (0, funded[c.key]) if c.key in funded else (1, 0))
    out = []
    for c in ordered:
        j = c.metrics.to_json()
        entry = {"ad_variant_id": c.ad_id, "scope": {"scope_id": c.scope_id}, "spend_usd": j["spend_usd"],
                 "qualifying_outcomes": j.get("qualifying_outcomes"), "primary": j["primary"], "secondary": j["secondary"]}
        out.append(entry)
    return out


def creative(a: Optional[CaseAnalysis]) -> list[dict]:
    out = []
    for r in (a.creative_recommendations if a else ()):
        o = {"ad_variant_id": r.get("ad_variant_id"), "element": r["element"], "proposed_change": r["proposed_change"]}
        for k in ("reference", "reason", "source_id"):
            if r.get(k):
                o[k] = r[k]
        out.append(o)
    return out


def comparisons(ev: CaseEvidence, a: Optional[CaseAnalysis]) -> list[dict]:
    out = []
    ask_shortfall = "shortfall" in ev.request.question.lower()
    for c in (a.comparisons if a else ()):
        o = dict(c)
        o["status"] = "proposed" if c.get("status") == "proposed" else "analyzed"
        if not ask_shortfall:
            o.pop("shortfall_usd", None)
        out.append(o)
    return out


def _obs_refs(ev: CaseEvidence, c: Candidate) -> list[dict]:
    req = ev.request
    where = f"{c.ad_id} in {scope_name(ev, c.scope_id)}"
    refs = []
    for o in ev.outcomes(scope_id=c.scope_id, ad_id=c.ad_id, event=req.success_event):
        if o.count is not None:
            refs.append({"source_id": o.source_id, "detail": f"{where}: {o.count} {req.success_event.replace('_', ' ')} reported"})
        else:
            refs.append({"source_id": o.source_id, "detail": f"{where}: outcome count still pending"})
    for o in ev.secondary(scope_id=c.scope_id, ad_id=c.ad_id, metric=req.secondary_metric):
        if o.numerator is not None:
            refs.append({"source_id": o.source_id, "detail": f"{where}: {o.numerator} of {o.denominator} reviewed for {req.secondary_metric.replace('_', ' ')}"})
        else:
            refs.append({"source_id": o.source_id, "detail": f"{where}: {req.secondary_metric.replace('_', ' ')} report pending"})
    ids = set(c.limit.source_ids)
    for l in ev.limits(c.scope_id, c.ad_id):
        if l.limit_id in ids:
            cap = "no cap" if l.max_spend_usd is None else f"cap {money(l.max_spend_usd)}"
            refs.append({"source_id": l.limit_id, "detail": f"{where}: {cap} ({l.reason[:70].rstrip()})"})
    return refs


def evidence_refs(ev: CaseEvidence, d: AllocationDecision, a: Optional[CaseAnalysis]) -> list[dict]:
    req = ev.request
    refs = [{"source_id": req.case_id,
             "detail": f"{money(req.budget_usd)} budget; {req.secondary_metric.replace('_', ' ')} must be {req.secondary_operator} {req.secondary_limit_pct.normalize():f}%"}]
    cands = {c.key: c for c in d.candidates.candidates}
    for al in d.allocations:
        sc = ev.scope_view(al.scope_id).scope
        cap = "no scope cap" if sc.max_spend_usd is None else f"scope cap {money(sc.max_spend_usd)}"
        refs.append({"source_id": al.scope_id, "detail": f"{sc.region or sc.country} {sc.audience}, {sc.channel}: eligible, {cap}"})
        if al.key in cands:
            refs += _obs_refs(ev, cands[al.key])
    others = [c for c in d.candidates.candidates if c.key not in {x.key for x in d.allocations}]
    others.sort(key=lambda c: (0 if not c.eligible else 1, c.ad_id, c.scope_id))
    for c in others[:3]:
        refs += _obs_refs(ev, c)
    if a:
        refs += list(a.evidence_refs)
    seen, out = set(), []
    for r in refs:
        if r["source_id"] in seen:
            continue
        seen.add(r["source_id"])
        out.append({"source_id": r["source_id"], "detail": r["detail"]})
    return out[:MAX_REFS]


def build_row(ev: CaseEvidence, d: AllocationDecision, a: Optional[CaseAnalysis], rationale: str) -> dict[str, str]:
    u = d.unallocated_budget_usd
    return {"case_id": ev.request.case_id,
            "allocations_json": dumps(allocations(d)),
            "unallocated_budget_usd": str(num(u)),
            "decision_metrics_json": dumps(metric_entries(d)),
            "creative_recommendations_json": dumps(creative(a)),
            "comparisons_json": dumps(comparisons(ev, a)),
            "evidence_refs_json": dumps(evidence_refs(ev, d, a)),
            "rationale": rationale.replace("\r", " ").replace("\n", " ").strip()}


def write_csv(rows: list[dict[str, str]], path: Path) -> None:
    """Atomic write: complete file or nothing. UTF-8, LF, minimal quoting."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
    w.writerow(HEADER)
    for r in rows:
        w.writerow([r[h] for h in HEADER])
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(buf.getvalue().encode("utf-8"))
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
