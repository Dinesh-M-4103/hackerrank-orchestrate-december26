"""Phase 5 validation: run the CLI path in-process into build/, read back, verify, compare samples (fixtures: validation only), determinism, traces."""
from __future__ import annotations

import csv, hashlib, io, json, sys, time, tracemalloc
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "code"))
from agent import config, schema, serialize, verify
from agent.runner import run_batch, visible_ids
from agent.store import Store

OUT = ROOT / "build" / "phase5"


def sha(p): return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def rows_of(p): return {r["case_id"]: r for r in csv.DictReader(io.StringIO(Path(p).read_text(encoding="utf-8"), newline=""))}


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    store = Store.from_dataset()
    sample_ids = [r.case_id for r in store.requests.values() if r.source == "sample"]
    scored_ids = [r.case_id for r in store.requests.values() if r.source == "scored"]
    res = {}
    # 1. sample comparison against fixtures (validation only)
    b = run_batch(store, sample_ids, trace_dir=OUT / "traces_sample")
    serialize.write_csv(b.rows(), OUT / "sample_output.csv")
    mine = rows_of(OUT / "sample_output.csv")
    fix = rows_of(config.dataset_dir() / "sample_output.csv")
    c = Counter()
    for cid in sample_ids:
        m, f = mine[cid], fix[cid]
        ma = {(a["ad_variant_id"], a["scope"]["scope_id"], a["allocation_usd"]) for a in json.loads(m["allocations_json"])}
        fa = {(a["ad_variant_id"], a["scope"]["scope_id"], a["allocation_usd"]) for a in json.loads(f["allocations_json"])}
        c["alloc_exact"] += ma == fa
        c["unalloc_exact"] += float(m["unallocated_budget_usd"]) == float(f["unallocated_budget_usd"])
        mm = {(e["ad_variant_id"], e["scope"]["scope_id"]) for e in json.loads(m["decision_metrics_json"])}
        fm = {(e["ad_variant_id"], e["scope"]["scope_id"]) for e in json.loads(f["decision_metrics_json"])}
        c["metric_pairs_exact"] += mm == fm
        fe = {(e["ad_variant_id"], e["scope"]["scope_id"]): e for e in json.loads(f["decision_metrics_json"])}
        for e in json.loads(m["decision_metrics_json"]):
            g = fe.get((e["ad_variant_id"], e["scope"]["scope_id"]))
            if g:
                c["metric_entries_cmp"] += 1
                c["primary_value_eq"] += e["primary"]["value"] == g["primary"]["value"] or (
                    e["primary"]["value"] is not None and g["primary"]["value"] is not None and abs(e["primary"]["value"] - g["primary"]["value"]) < 0.006)
                c["primary_status_eq"] += e["primary"]["status"] == g["primary"]["status"]
                c["secondary_meets_eq"] += e["secondary"]["meets_limit"] == g["secondary"]["meets_limit"]
        c["creative_present_eq"] += bool(json.loads(m["creative_recommendations_json"])) == bool(json.loads(f["creative_recommendations_json"]))
        c["comparisons_present_eq"] += bool(json.loads(m["comparisons_json"])) == bool(json.loads(f["comparisons_json"]))
        c["analyzed_count_eq"] += sum(x["status"] == "analyzed" for x in json.loads(m["comparisons_json"])) == sum(x["status"] == "analyzed" for x in json.loads(f["comparisons_json"]))
        c["proposed_count_eq"] += sum(x["status"] == "proposed" for x in json.loads(m["comparisons_json"])) == sum(x["status"] == "proposed" for x in json.loads(f["comparisons_json"]))
    res["sample_vs_fixture"] = {"cases": len(sample_ids), **c}
    res["sample_verify_problems"] = verify.verify_csv(OUT / "sample_output.csv", store, sample_ids)[:10]
    # 2. scored twice + determinism + memory
    tracemalloc.start()
    t0 = time.perf_counter()
    b1 = run_batch(store, scored_ids, trace_dir=OUT / "traces_scored")
    t1 = time.perf_counter() - t0
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    serialize.write_csv(b1.rows(), OUT / "scored_a.csv")
    b2 = run_batch(store, scored_ids)
    serialize.write_csv(b2.rows(), OUT / "scored_b.csv")
    res["scored"] = {"rows": len(b1.rows()), "failed": [r.case_id for r in b1.results if r.status != "ok"], "seconds": round(t1, 2),
                     "peak_mb_tracemalloc": round(peak / 1e6, 1), "sha_a": sha(OUT / "scored_a.csv"), "sha_b": sha(OUT / "scored_b.csv"),
                     "deterministic": sha(OUT / "scored_a.csv") == sha(OUT / "scored_b.csv")}
    probs = verify.verify_csv(OUT / "scored_a.csv", store, scored_ids)
    res["scored_verify_problems"] = {"count": len(probs), "first": probs[:10]}
    # 3. output statistics
    R = rows_of(OUT / "scored_a.csv")
    st = Counter(); lens = []
    for cid, r in R.items():
        al = json.loads(r["allocations_json"]); cmps = json.loads(r["comparisons_json"])
        st["allocated" if al else "hold"] += 1
        st["proposed_tests"] += sum(x["status"] == "proposed" for x in cmps)
        st["proposed_priced"] += sum(x["status"] == "proposed" and x.get("estimated_cost_usd") is not None for x in cmps)
        st["proposed_unpriced"] += sum(x["status"] == "proposed" and x.get("estimated_cost_usd") is None for x in cmps)
        st["proposed_fits_budget_false"] += sum(x.get("fits_budget") is False for x in cmps)
        st["proposed_deadline_checked"] += sum(x.get("fits_deadline") is not None for x in cmps)
        st["analyzed_comparisons"] += sum(x["status"] == "analyzed" for x in cmps)
        st["creative_recs"] += len(json.loads(r["creative_recommendations_json"]))
        st["new_brief_recs"] += sum(x["element"].startswith("new still-image") for x in json.loads(r["creative_recommendations_json"]))
        lens.append(len(r["rationale"]))
    st["rationale_max"] = max(lens); st["rationale_mean"] = round(sum(lens) / len(lens))
    res["scored_stats"] = dict(st)
    # 4. trace integrity
    tb = Counter(); bad = []
    for cid in scored_ids:
        p = OUT / "traces_scored" / f"{cid}.jsonl"
        ev = store.case(cid); vis = visible_ids(ev)
        lines = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()]
        if lines[0].get("type") != "meta": bad.append(f"{cid}: no meta")
        if [l["seq"] for l in lines] != list(range(len(lines))): bad.append(f"{cid}: seq")
        for l in lines[1:]:
            tb[l["type"]] += 1
            if l["type"] == "tool_call":
                tb["tool:" + l["tool"]] += 1
                tb["tool_errors"] += l["status"] == "error"; tb["tool_empty"] += l["status"] == "empty"
                miss = [s for s in l.get("source_ids", []) if s not in vis]
                if miss: bad.append(f"{cid}:{l['tool']}: unresolved {miss[:3]}")
    res["traces"] = {"files": len(scored_ids), "events": dict(tb), "problems": bad[:10], "problem_count": len(bad)}
    print(json.dumps(res, indent=1, default=str))
    ok = (not res["scored"]["failed"] and not probs and res["scored"]["deterministic"] and not bad and not res["sample_verify_problems"])
    print("PHASE5_VALIDATE", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
