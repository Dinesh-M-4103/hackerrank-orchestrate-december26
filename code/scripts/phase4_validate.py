"""Phase 4 validation: sample diagnostics (fixtures never used at runtime), 500-case smoke, citation/temporal/budget checks."""
from __future__ import annotations

import csv, json, sys, time
from collections import Counter
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "code"))
from agent import config, validator
from agent.analysis import analyze_case
from agent.decision import allocate_case
from agent.store import Store


def visible_ids(ev) -> set[str]:
    ids = {ev.case_id, ev.request.campaign_id}
    ids |= {a.ad_id for a in ev.ads()}
    ids |= {v.scope.scope_id for v in ev.scope_views()}
    for d in ev.deliveries():
        ids.add(d.delivery_id)
    for o in ev.outcomes():
        ids |= {r.report_id for r in o.revisions}
    for o in ev.secondary():
        ids |= {r.report_id for r in o.revisions}
    for sv in ev.scope_views():
        for ad in {d.ad_id for d in ev.deliveries(scope_id=sv.scope.scope_id)}:
            ids |= {l.limit_id for l in ev.limits(sv.scope.scope_id, ad)}
    for c in ev.ab_comparisons():
        ids.add(c.comparison_id)
    ids |= {s.segment_report_id for s in ev.video_segments()}
    return ids


def canon(a, d):
    return json.dumps({"alloc": d.to_json(), "analysis": a.to_json()}, sort_keys=True, default=str)


def sample_diagnostics(store):
    path = config.dataset_dir(store.dataset) / config.SAMPLE_OUTPUT_CSV
    rows = list(csv.DictReader(path.open(encoding="utf-8", newline="")))
    c = Counter(); ex = []
    for row in rows:
        ev = store.case(row["case_id"]); a = analyze_case(ev, allocate_case(ev))
        fcr = json.loads(row["creative_recommendations_json"]); fcp = json.loads(row["comparisons_json"])
        mcr = list(a.creative_recommendations); mcp = list(a.comparisons)
        # creative
        for f in fcr:
            c["creative_fixture"] += 1
            m = [x for x in mcr if x["ad_variant_id"] == f["ad_variant_id"]]
            if not m: c["creative_ad_missing"] += 1; continue
            if f.get("reference") and m[0].get("reference") == f["reference"]: c["creative_reference_exact"] += 1
            elif f.get("reference"): c["creative_reference_differs"] += 1; ex.append((row["case_id"], "ref", f.get("reference"), m[0].get("reference")))
            c["creative_ad_match"] += 1
        c["creative_generated_without_fixture"] += max(0, len(mcr) - len(fcr))
        # comparisons
        fa = {x["comparison_id"]: x for x in fcp if x["status"] == "analyzed"}
        ma = {x["comparison_id"]: x for x in mcp if x["status"] != "proposed"}
        for k, f in fa.items():
            c["analyzed_fixture"] += 1
            if k in ma:
                c["analyzed_id_match"] += 1
                c["analyzed_arms_match"] += f["arms"] == ma[k]["arms"]
            else: c["analyzed_missing"] += 1
        c["analyzed_extra"] += len(set(ma) - set(fa))
        fp = [x for x in fcp if x["status"] == "proposed"]; mp = [x for x in mcp if x["status"] == "proposed"]
        c["proposed_fixture"] += len(fp); c["proposed_generated"] += len(mp)
        for f in fp:
            if "estimated_cost_usd" in f:
                c["priced_fixture"] += 1
                m = [x for x in mp if "estimated_cost_usd" in x]
                if m:
                    c["priced_cost_match"] += m[0]["estimated_cost_usd"] == Decimal(str(f["estimated_cost_usd"]))
                    c["priced_available_match"] += m[0]["available_for_test_usd"] == Decimal(str(f["available_for_test_usd"]))
                    c["priced_fits_match"] += m[0]["fits_budget"] == f["fits_budget"]
                    if "fits_deadline" in f: c["deadline_fixture"] += 1; c["deadline_match"] += m[0].get("fits_deadline") == f["fits_deadline"]
                else: c["priced_missing"] += 1
    return c, ex


def main():
    store = Store.from_dataset()
    t0 = time.time()
    c, ex = sample_diagnostics(store)
    print("SAMPLE DIAGNOSTICS (fixture comparison, not scoring):", dict(sorted(c.items())))
    for e in ex[:6]: print("  diff", e)
    scored = [r for r in store.requests.values() if r.source == "scored"]
    st = Counter(); errors = []; bad_refs = []; budget_viol = []; canon1 = []; warn = Counter(); unsup = Counter()
    t1 = time.time()
    for r in scored:
        try:
            ev = store.case(r); d = allocate_case(ev); a = analyze_case(ev, d)
        except Exception as e:  # noqa
            errors.append((r.case_id, repr(e))); continue
        canon1.append(canon(a, d))
        for k, v in a.wants.items():
            if k != "negated_sentences" and v: st["wants_" + k] += 1
        st["creative_recs"] += len(a.creative_recommendations); st["cases_with_creative"] += bool(a.creative_recommendations)
        for cp in a.comparisons:
            st["comparisons_" + cp["status"]] += 1
            if cp["status"] == "proposed":
                if "estimated_cost_usd" in cp:
                    st["proposed_priced"] += 1; st["fits_budget_true" if cp["fits_budget"] else "fits_budget_false"] += 1
                    if cp["fits_budget"] != (cp["estimated_cost_usd"] <= cp["available_for_test_usd"]): budget_viol.append(r.case_id)
                    if cp["available_for_test_usd"] != d.unallocated_budget_usd: budget_viol.append(r.case_id)
                if "fits_deadline" in cp: st["proposed_deadline_checked"] += 1; st["fits_deadline_true" if cp["fits_deadline"] else "fits_deadline_false"] += 1
        vis = visible_ids(ev)
        for ref in a.evidence_refs:
            st["refs"] += 1
            if ref["source_id"] not in vis: bad_refs.append((r.case_id, ref["source_id"]))
        for rec in a.creative_recommendations:
            if rec.get("source_id") and rec["source_id"] not in vis: bad_refs.append((r.case_id, rec["source_id"]))
        for w in a.warnings: warn[w.split(":")[0] if w.startswith("ad_") is False else w.split(":")[1][:40]] += 1
        for u in a.unsupported: unsup[u.split(":")[0]] += 1
        if d.status == "rejected_invalid_plan": errors.append((r.case_id, "validator_rejected"))
        if validator.hard(d.violations): errors.append((r.case_id, "hard_violation"))
    t2 = time.time()
    canon2 = []
    for r in scored:
        ev = store.case(r); d = allocate_case(ev); canon2.append(canon(analyze_case(ev, d), d))
    print("SCORED", dict(sorted(st.items())))
    print("warnings", dict(warn.most_common(10))); print("unsupported", dict(unsup))
    print("errors", errors[:8], len(errors)); print("invalid citations", bad_refs[:8], len(bad_refs)); print("budget/test violations", budget_viol[:8], len(budget_viol))
    print("deterministic:", canon1 == canon2, "pass seconds %.1f, total %.1f" % (t2 - t1, time.time() - t0))


if __name__ == "__main__":
    main()
