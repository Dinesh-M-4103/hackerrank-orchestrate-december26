"""Independent output-schema checks for output.csv (does not import the serializer).

Source of truth: dataset/output_json.md, problem_statement.md#required-output, SUBMISSION.md (read-back checks).
"""
from __future__ import annotations

import csv
import json
import math
from pathlib import Path
from typing import Any, Iterable, Optional

HEADER = ["case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json", "creative_recommendations_json",
          "comparisons_json", "evidence_refs_json", "rationale"]
JSON_COLUMNS = HEADER[1:2] + HEADER[3:7]
METRIC_STATUSES = {"confirmed", "pending", "unavailable", "partial_window", "projected"}
COMPARISON_STATUSES = {"analyzed", "proposed"}
OPERATORS = {"<=", ">="}
# fields documented in output_json.md plus the documented optional ones (feasibility, sample size, timing)
CREATIVE_KEYS = {"ad_variant_id", "element", "proposed_change", "reference", "reason", "source_id"}
COMPARISON_KEYS = {"status", "comparison_id", "arms", "varied", "held_fixed", "finding", "decision_rule", "estimated_cost_usd",
                   "available_for_test_usd", "fits_budget", "fits_deadline", "shortfall_usd", "result_date", "required_per_arm",
                   "available_per_arm", "estimated_cost_by_arm_usd", "setup_fee_usd"}
METRIC_ENTRY_KEYS = {"ad_variant_id", "scope", "spend_usd", "qualifying_outcomes", "primary", "secondary"}


def _finite(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _num_or_null(x: Any) -> bool:
    return x is None or _finite(x)


def _strict_loads(s: str):
    def bad(v):
        raise ValueError(f"non-finite constant {v}")
    return json.loads(s, parse_constant=bad)


def check_row(row: dict[str, str]) -> list[str]:
    """Return a list of problems (empty = valid) for one parsed CSV row."""
    p: list[str] = []
    cid = row.get("case_id", "?")
    if list(row.keys()) != HEADER:
        p.append(f"{cid}: columns {list(row.keys())} != header")
        return p
    if not row["case_id"]:
        p.append("empty case_id")
    try:
        u = float(row["unallocated_budget_usd"])
        if not math.isfinite(u) or u < 0:
            p.append(f"{cid}: unallocated_budget_usd invalid {row['unallocated_budget_usd']!r}")
    except ValueError:
        p.append(f"{cid}: unallocated_budget_usd not numeric")
    parsed: dict[str, list] = {}
    for col in JSON_COLUMNS:
        cell = row[col]
        try:
            v = _strict_loads(cell)
        except ValueError as e:
            p.append(f"{cid}.{col}: invalid JSON ({e})")
            continue
        if not isinstance(v, list):
            p.append(f"{cid}.{col}: not an array")
            continue
        if "\n" in cell or "\r" in cell:
            p.append(f"{cid}.{col}: JSON cell is not single-line")
        if cell != json.dumps(v, ensure_ascii=False, separators=(",", ":")) and cell != "[]":
            p.append(f"{cid}.{col}: not compact JSON")
        parsed[col] = v
    if not row["rationale"].strip():
        p.append(f"{cid}: empty rationale")
    for i, a in enumerate(parsed.get("allocations_json", [])):
        if not (isinstance(a, dict) and set(a) == {"ad_variant_id", "scope", "allocation_usd"}):
            p.append(f"{cid}.allocations[{i}]: keys {sorted(a) if isinstance(a, dict) else type(a)}")
            continue
        if not (isinstance(a["scope"], dict) and isinstance(a["scope"].get("scope_id"), str) and isinstance(a["ad_variant_id"], str)):
            p.append(f"{cid}.allocations[{i}]: ids")
        if not (_finite(a["allocation_usd"]) and a["allocation_usd"] > 0):
            p.append(f"{cid}.allocations[{i}]: allocation_usd must be a positive finite number")
    for i, m in enumerate(parsed.get("decision_metrics_json", [])):
        if not isinstance(m, dict) or not {"ad_variant_id", "scope", "primary", "secondary"} <= set(m) or set(m) - METRIC_ENTRY_KEYS:
            p.append(f"{cid}.metrics[{i}]: keys")
            continue
        pr, se = m["primary"], m["secondary"]
        if not (isinstance(pr, dict) and {"name", "value", "unit", "status"} == set(pr)):
            p.append(f"{cid}.metrics[{i}].primary keys")
        else:
            if pr["status"] not in METRIC_STATUSES:
                p.append(f"{cid}.metrics[{i}].primary.status {pr['status']!r}")
            if not _num_or_null(pr["value"]):
                p.append(f"{cid}.metrics[{i}].primary.value")
            if pr["status"] in ("pending", "unavailable") and pr["value"] is not None:
                p.append(f"{cid}.metrics[{i}].primary pending/unavailable must have null value")
        if not (isinstance(se, dict) and {"name", "value", "unit", "status", "operator", "limit", "meets_limit"} == set(se)):
            p.append(f"{cid}.metrics[{i}].secondary keys")
        else:
            if se["status"] not in METRIC_STATUSES:
                p.append(f"{cid}.metrics[{i}].secondary.status {se['status']!r}")
            if se["operator"] not in OPERATORS or not _finite(se["limit"]) or not _num_or_null(se["value"]):
                p.append(f"{cid}.metrics[{i}].secondary operator/limit/value")
            if se["meets_limit"] not in (True, False, None):
                p.append(f"{cid}.metrics[{i}].secondary.meets_limit")
            if se["status"] != "confirmed" and se["meets_limit"] is not None:
                p.append(f"{cid}.metrics[{i}].meets_limit must be null unless confirmed")
            if se["status"] in ("pending", "unavailable") and se["value"] is not None:
                p.append(f"{cid}.metrics[{i}].secondary pending/unavailable must have null value")
        for k in ("spend_usd", "qualifying_outcomes"):
            if k in m and not _num_or_null(m[k]):
                p.append(f"{cid}.metrics[{i}].{k}")
    for i, c in enumerate(parsed.get("creative_recommendations_json", [])):
        if not (isinstance(c, dict) and {"ad_variant_id", "element", "proposed_change"} <= set(c)) or set(c) - CREATIVE_KEYS:
            p.append(f"{cid}.creative[{i}]: keys")
            continue
        if c["ad_variant_id"] is not None and not isinstance(c["ad_variant_id"], str):
            p.append(f"{cid}.creative[{i}].ad_variant_id")
        for k in ("element", "proposed_change"):
            if not (isinstance(c[k], str) and c[k].strip()):
                p.append(f"{cid}.creative[{i}].{k} empty")
    for i, c in enumerate(parsed.get("comparisons_json", [])):
        if not isinstance(c, dict) or c.get("status") not in COMPARISON_STATUSES or set(c) - COMPARISON_KEYS:
            p.append(f"{cid}.comparisons[{i}]: status/keys")
            continue
        for k in ("arms", "varied", "held_fixed"):
            if not (isinstance(c.get(k), list) and all(isinstance(x, str) for x in c[k])):
                p.append(f"{cid}.comparisons[{i}].{k} must be a list of strings")
        if c["status"] == "analyzed":
            if not (isinstance(c.get("comparison_id"), str) and c.get("finding")):
                p.append(f"{cid}.comparisons[{i}]: analyzed needs comparison_id and finding")
        else:
            if c.get("comparison_id") is not None or not c.get("decision_rule"):
                p.append(f"{cid}.comparisons[{i}]: proposed needs null comparison_id and decision_rule")
        for k in ("estimated_cost_usd", "available_for_test_usd", "shortfall_usd"):
            if k in c and not _finite(c[k]):
                p.append(f"{cid}.comparisons[{i}].{k}")
        if "fits_budget" in c and not isinstance(c["fits_budget"], bool):
            p.append(f"{cid}.comparisons[{i}].fits_budget")
        if "fits_deadline" in c and not isinstance(c["fits_deadline"], bool):
            p.append(f"{cid}.comparisons[{i}].fits_deadline")
    seen = set()
    for i, r in enumerate(parsed.get("evidence_refs_json", [])):
        if not (isinstance(r, dict) and set(r) == {"source_id", "detail"} and isinstance(r["source_id"], str) and r["source_id"]
                and isinstance(r["detail"], str) and r["detail"].strip()):
            p.append(f"{cid}.evidence_refs[{i}]: keys/types")
        elif r["source_id"] in seen:
            p.append(f"{cid}.evidence_refs[{i}]: duplicate source_id {r['source_id']}")
        else:
            seen.add(r["source_id"])
    return p


def check_file(path: Path, expected_case_ids: Optional[Iterable[str]] = None) -> list[str]:
    problems: list[str] = []
    raw = Path(path).read_bytes()
    if b"\r" in raw:
        problems.append("CR characters present (LF required)")
    import io
    text = raw.decode("utf-8")
    reader = csv.reader(io.StringIO(text, newline=""))
    rows = list(reader)
    if not rows or rows[0] != HEADER:
        problems.append(f"header mismatch: {rows[0] if rows else None}")
        return problems
    data = rows[1:]
    ids = []
    for r in data:
        if len(r) != len(HEADER):
            problems.append(f"row with {len(r)} fields")
            continue
        d = dict(zip(HEADER, r))
        ids.append(d["case_id"])
        problems += check_row(d)
    if len(ids) != len(set(ids)):
        problems.append("duplicate case_id")
    if expected_case_ids is not None:
        exp = list(expected_case_ids)
        if set(exp) != set(ids):
            problems.append(f"case_id coverage mismatch: missing {sorted(set(exp) - set(ids))[:5]}, extra {sorted(set(ids) - set(exp))[:5]}")
        if len(ids) != len(exp):
            problems.append(f"row count {len(ids)} != {len(exp)}")
    return problems
