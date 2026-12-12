"""Evaluator hand-off: independent read-back verification of a generated output.csv against the case-bound evidence.

verify_csv(path, store) re-reads the CSV (not the in-memory decisions), re-parses each cell, rebuilds the case evidence and re-runs
the independent allocation validator, citation resolution, reconciliation and the fixed-option check. Phase 6 builds the evaluator on this.
"""
from __future__ import annotations

import csv
import io
import json
from decimal import Decimal
from pathlib import Path

from . import fixed_options, schema, validator
from .question_constraints import parse_directives
from .runner import visible_ids
from .store import Store


def verify_csv(path: Path, store: Store, expected_case_ids=None) -> list[str]:
    problems = schema.check_file(path, expected_case_ids)
    rows = list(csv.DictReader(io.StringIO(Path(path).read_text(encoding="utf-8"), newline="")))
    for row in rows:
        cid = row["case_id"]
        if cid not in store.requests:
            problems.append(f"{cid}: unknown case_id")
            continue
        ev = store.case(cid)
        req = ev.request
        d = parse_directives(req.question, req.as_of)
        allocs = [(a["ad_variant_id"], a["scope"]["scope_id"], Decimal(str(a["allocation_usd"]))) for a in json.loads(row["allocations_json"])]
        unalloc = Decimal(row["unallocated_budget_usd"])
        viol = validator.hard(validator.validate_allocations(ev, allocs, unalloc, d))
        if "bundle_or_overlapping_bookings" in d.unsupported and allocs:
            # per-pair booking rules do not apply to question-stated fixed options; check them as a plan instead
            viol = [v for v in viol if v.code not in ("booking_not_whole",)]
            problems += [f"{cid}: {x}" for x in fixed_options.check_plan(ev, fixed_options.parse_options(req.question), allocs)]
        problems += [f"{cid}: {v.code} {v.detail}" for v in viol]
        vis = visible_ids(ev)
        for col in ("evidence_refs_json", "creative_recommendations_json"):
            for r in json.loads(row[col]):
                if r.get("source_id") and r["source_id"] not in vis:
                    problems.append(f"{cid}: unresolved source_id {r['source_id']} in {col}")
        for m in json.loads(row["decision_metrics_json"]):
            if m["scope"]["scope_id"] not in vis or m["ad_variant_id"] not in vis:
                problems.append(f"{cid}: metrics reference unknown ids")
    return problems
