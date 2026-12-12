"""Compare metrics recomputed from raw evidence with the `decision_metrics_json` of the worked sample plans.

The sample plans are VALIDATION FIXTURES only; nothing here feeds runtime decisions. Each field comparison is
classified as match / mismatch / unverifiable and mismatches are reported, never tuned away.
"""
from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

from . import config, metrics
from .metrics import round_output
from .store import Store


@dataclass
class FieldCheck:
    case_id: str
    ad_id: str
    scope_id: str
    field: str
    expected: Any
    actual: Any
    verdict: str  # match | mismatch | unverifiable
    note: str = ""


def _num(x: Any) -> Optional[Decimal]:
    return None if x is None else Decimal(str(x))


def reconcile_samples(store: Store, sample_output_csv: Optional[Path] = None) -> list[FieldCheck]:
    path = sample_output_csv or (config.dataset_dir(store.dataset) / config.SAMPLE_OUTPUT_CSV)
    checks: list[FieldCheck] = []
    with path.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    for row in rows:
        case_id = row["case_id"]
        req = store.requests.get(case_id)
        if req is None or req.source != "sample":
            continue
        ev = store.case(req)
        for item in json.loads(row["decision_metrics_json"]):
            ad_id, scope_id = item.get("ad_variant_id"), (item.get("scope") or {}).get("scope_id")

            def add(fieldname, exp, act, verdict, note=""):
                checks.append(FieldCheck(case_id, ad_id, scope_id, fieldname, exp, act, verdict, note))

            try:
                g = metrics.evaluate_group(ev, ad_id=ad_id, scope_id=scope_id)
            except Exception as exc:  # cross-case / unknown ids in a fixture are reported, not hidden
                add("group", None, None, "unverifiable", f"{type(exc).__name__}: {exc}")
                continue
            if not g.delivery_ids:
                add("group", None, None, "unverifiable", "no visible delivery for this ad/scope at as_of")
                continue
            p, s = g.primary, g.secondary
            prim = item.get("primary") or {}
            sec = item.get("secondary") or {}

            def cmp_num(fieldname, exp, act):
                if exp is None and act is None:
                    add(fieldname, exp, act, "match"); return
                if exp is None or act is None:
                    add(fieldname, exp, act, "mismatch"); return
                e, a = _num(exp), round_output(act, 2)
                add(fieldname, float(e), float(a), "match" if e == a else "mismatch")

            if "spend_usd" in item:
                cmp_num("spend_usd", item["spend_usd"], g.spend_usd)
            if "qualifying_outcomes" in item:
                add("qualifying_outcomes", item["qualifying_outcomes"], p.inputs["outcomes_confirmed"],
                    "match" if item["qualifying_outcomes"] == p.inputs["outcomes_confirmed"] else "mismatch")
            if prim.get("name") != req.objective:
                add("primary.name", prim.get("name"), req.objective, "mismatch")
            cmp_num("primary.value", prim.get("value"), p.value)
            add("primary.status", prim.get("status"), p.status.value, "match" if prim.get("status") == p.status.value else "mismatch")
            if sec:
                cmp_num("secondary.value", sec.get("value"), s.value)
                add("secondary.status", sec.get("status"), s.status.value, "match" if sec.get("status") == s.status.value else "mismatch")
                add("secondary.meets_limit", sec.get("meets_limit"), s.meets_limit, "match" if sec.get("meets_limit") == s.meets_limit else "mismatch")
                add("secondary.limit", sec.get("limit"), float(s.limit), "match" if _num(sec.get("limit")) == s.limit else "mismatch")
    return checks


def summarize(checks: list[FieldCheck]) -> dict[str, Any]:
    out: dict[str, Any] = {"total": len(checks)}
    for v in ("match", "mismatch", "unverifiable"):
        out[v] = sum(c.verdict == v for c in checks)
    by_field: dict[str, dict[str, int]] = {}
    for c in checks:
        by_field.setdefault(c.field, {"match": 0, "mismatch": 0, "unverifiable": 0})[c.verdict] += 1
    out["by_field"] = by_field
    out["cases"] = len({c.case_id for c in checks})
    return out
