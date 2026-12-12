"""Phase 3 validation: sample comparison (validation only), scored-case invariants, determinism. Not a submission."""
from __future__ import annotations

import csv, json, sys, time
from collections import Counter
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "code"))
from agent import config
from agent.decision import allocate_case
from agent.store import Store


def canon(d) -> str:
    return json.dumps(d.to_json(), sort_keys=True, default=str)


def sample_compare(store, verbose=True):
    path = config.dataset_dir(store.dataset) / config.SAMPLE_OUTPUT_CSV
    rows = {r["case_id"]: r for r in csv.DictReader(path.open(encoding="utf-8", newline=""))}
    res = {"exact": [], "partial": [], "different": []}
    for cid, row in rows.items():
        d = allocate_case(store.case(cid))
        exp = {(a["ad_variant_id"], a["scope"]["scope_id"]): Decimal(str(a["allocation_usd"])) for a in json.loads(row["allocations_json"])}
        got = {a.key: a.amount_usd for a in d.allocations}
        eu = Decimal(row["unallocated_budget_usd"])
        if exp == got and eu == d.unallocated_budget_usd:
            res["exact"].append(cid)
        elif set(exp) == set(got):
            res["partial"].append((cid, "same pairs, amounts differ", exp, got, eu, d.unallocated_budget_usd))
        else:
            res["different"].append((cid, "pair sets differ", exp, got, eu, d.unallocated_budget_usd, d.status, d.reason_codes))
    return res


def main():
    store = Store.from_dataset()
    t0 = time.time()
    s = sample_compare(store)
    print(f"SAMPLES exact={len(s['exact'])} partial={len(s['partial'])} different={len(s['different'])} of 37")
    for r in s["partial"] + s["different"]:
        print(" ", r[0], r[1], "\n    expected", {k: str(v) for k, v in r[2].items()}, r[4], "\n    got     ", {k: str(v) for k, v in r[3].items()}, r[5], r[6:] )
    scored = [r for r in store.requests.values() if r.source == "scored"]
    stats = Counter(); excl = Counter(); obj = Counter(); warns = Counter(); unall = []; spend = []
    t1 = time.time(); canon1 = []; errors = []
    for r in scored:
        try:
            d = allocate_case(store.case(r))
        except Exception as e:  # noqa
            errors.append((r.case_id, repr(e))); continue
        canon1.append(canon(d))
        stats[d.status] += 1; obj[(r.objective, d.status)] += 1
        if d.status == "rejected_invalid_plan": errors.append((r.case_id, [v.code for v in d.violations if v.severity == "hard"]))
        for c in d.candidates.candidates:
            for e in c.exclusions: excl[e.code.value] += 1
        for sx in d.candidates.scope_exclusions: excl["scope:" + sx.code.value] += 1
        for w in d.warnings: warns[w.split(":")[-1][:40] if "closure" not in w else "closure_hint"] += 1
        if d.result and not d.result.optimal_proven: stats["optimality_not_proven"] += 1
        stats["n_candidates"] += len(d.candidates.candidates); stats["n_eligible"] += len(d.candidates.eligible()) if hasattr(d.candidates, "eligible") else 0
        unall.append(float(d.unallocated_budget_usd / d.budget_usd) if d.budget_usd else 0)
        spend.append(float(d.budget_usd - d.unallocated_budget_usd))
        if d.directives.unsupported: stats["unsupported_directive"] += 1
    t2 = time.time()
    canon2 = [canon(allocate_case(store.case(r))) for r in scored]
    print("SCORED", dict(stats)); print("errors/rejections", errors[:10], len(errors))
    print("exclusions", dict(excl.most_common())); print("objective x status", dict(obj))
    print("warnings", dict(warns.most_common(12)))
    import statistics
    print("unallocated fraction: mean %.3f median %.3f full-hold %d full-spend %d" % (statistics.mean(unall), statistics.median(unall), sum(1 for u in unall if u == 1), sum(1 for u in unall if u == 0)))
    print("deterministic:", canon1 == canon2, " elapsed scored pass %.1fs, total %.1fs" % (t2 - t1, time.time() - t0))


if __name__ == "__main__":
    main()
