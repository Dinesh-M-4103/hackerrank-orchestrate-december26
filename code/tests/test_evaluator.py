"""Adversarial tests for the independent evaluator (code/evaluation). Mutations are applied to in-memory copies / temp files only."""
from __future__ import annotations

import csv
import io
import json
import re
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from agent import serialize
from agent.config import dataset_dir
from agent.runner import run_batch
from evaluation import main as ev_main
from evaluation.checks import check_case, strict_loads, Strict
from evaluation.raw import Raw
from tests.fixtures import real_store

_CACHE: dict = {}


def base():
    if not _CACHE:
        st = real_store()
        ids = [r.case_id for r in st.requests.values() if r.source == "scored"]
        b = run_batch(st, ids)
        _CACHE["rows"] = {r.case_id: r.row for r in b.results}
        _CACHE["raw"] = Raw(dataset_dir())
        _CACHE["ids"] = ids
    return _CACHE


def codes(case_id, row, sev=None):
    c = base()
    return {f.code for f in check_case(c["raw"], case_id, row) if sev is None or f.severity == sev}


def mutate(case_id, col, fn):
    row = dict(base()["rows"][case_id])
    v = json.loads(row[col]) if col.endswith("_json") else row[col]
    nv = fn(v)
    row[col] = json.dumps(nv, separators=(",", ":")) if col.endswith("_json") else nv
    return row


def find(pred):
    c = base()
    for cid in c["ids"]:
        r = c["rows"][cid]
        if pred(cid, r, c["raw"].requests[cid]):
            return cid
    raise AssertionError("no suitable case found")


def allocated(r):
    return json.loads(r["allocations_json"])


class Controls(unittest.TestCase):
    def test_valid_rows_have_no_fail_for_any_scored_case(self):
        c = base()
        bad = {cid: [f.code for f in check_case(c["raw"], cid, c["rows"][cid]) if f.severity == "fail"] for cid in c["ids"]}
        self.assertEqual({k: v for k, v in bad.items() if v}, {})

    def test_legit_warning_is_not_a_failure(self):
        cid = find(lambda i, r, q: "ad_cap_depends_on_supersession" in codes(i, r, "warn"))
        self.assertFalse(codes(cid, base()["rows"][cid], "fail"))


class Structure(unittest.TestCase):
    def test_invalid_json(self):
        cid = base()["ids"][0]
        row = dict(base()["rows"][cid]); row["allocations_json"] = "[{"
        self.assertIn("invalid_json", codes(cid, row))

    def test_duplicate_keys_rejected(self):
        with self.assertRaises(Strict):
            strict_loads('{"a":1,"a":2}')
        cid = base()["ids"][0]
        row = dict(base()["rows"][cid]); row["comparisons_json"] = '[{"status":"proposed","status":"analyzed"}]'
        self.assertIn("invalid_json", codes(cid, row))

    def test_nan_and_infinity_rejected(self):
        cid = base()["ids"][0]
        for bad in ("NaN", "Infinity", "-Infinity"):
            row = dict(base()["rows"][cid]); row["allocations_json"] = '[{"ad_variant_id":"a","scope":{"scope_id":"s"},"allocation_usd":%s}]' % bad
            self.assertIn("invalid_json", codes(cid, row))

    def test_non_compact_json_warns(self):
        cid = base()["ids"][0]
        row = dict(base()["rows"][cid]); row["comparisons_json"] = "[ ]"
        self.assertIn("not_compact_json", codes(cid, row, "warn"))

    def test_unknown_case(self):
        self.assertIn("unknown_case", codes("case_nope", base()["rows"][base()["ids"][0]]))


class FileLevel(unittest.TestCase):
    def _run(self, rows, ids=None, crlf=False):
        c = base()
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "o.csv"
            serialize.write_csv(rows, p)
            if crlf:
                p.write_bytes(p.read_bytes().replace(b"\n", b"\r\n"))
            return ev_main.evaluate(dataset_dir(), p, ids or c["ids"][:5], None, use_engine=False)

    def test_missing_duplicate_extra(self):
        c = base(); ids = c["ids"][:5]
        rows = [c["rows"][i] for i in ids]
        res, glob, _ = self._run(rows[1:] + [rows[1], c["rows"][c["ids"][9]]], ids)
        verdicts = {r["case_id"]: r["verdict"] for r in res}
        self.assertEqual(len(res), 5)  # one verdict per expected case, none disappear
        self.assertEqual(verdicts[ids[0]], "FAIL")  # missing
        self.assertIn("missing_row", {f["code"] for r in res if r["case_id"] == ids[0] for f in r["findings"]})
        self.assertIn("duplicate_row", {f["code"] for r in res if r["case_id"] == ids[1] for f in r["findings"]})
        self.assertIn("unexpected_case", {g.code for g in glob})

    def test_crlf_rejected(self):
        c = base(); ids = c["ids"][:2]
        _, glob, _ = self._run([c["rows"][i] for i in ids], ids, crlf=True)
        self.assertIn("crlf_or_cr", {g.code for g in glob})

    def test_bad_header_is_invalid_input(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "o.csv"; p.write_text("a,b\n1,2\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                ev_main.read_submission(p)

    def test_malformed_row_does_not_crash(self):
        c = base(); ids = c["ids"][:2]
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "o.csv"
            serialize.write_csv([c["rows"][ids[0]]], p)
            with p.open("a", encoding="utf-8", newline="") as f:
                f.write(f"{ids[1]},only,three,fields\n")
            res, glob, _ = ev_main.evaluate(dataset_dir(), p, ids, None, use_engine=False)
        self.assertEqual([r["case_id"] for r in res], ids)
        self.assertEqual(res[1]["verdict"], "FAIL")


class Decision(unittest.TestCase):
    def setUp(self):
        self.cid = find(lambda i, r, q: len(allocated(r)) >= 1 and q["objective"] == "cost_per_outcome" and "ad_cap_depends_on_supersession" not in codes(i, r))
        self.row = base()["rows"][self.cid]

    def test_overspend(self):
        r = mutate(self.cid, "allocations_json", lambda a: [dict(a[0], allocation_usd=a[0]["allocation_usd"] + 100000)] + a[1:])
        self.assertTrue({"overspend", "unallocated_mismatch"} <= codes(self.cid, r))

    def test_unallocated_mismatch(self):
        row = dict(self.row); row["unallocated_budget_usd"] = str(Decimal(row["unallocated_budget_usd"]) + 1)
        self.assertIn("unallocated_mismatch", codes(self.cid, row))

    def test_duplicate_allocation(self):
        r = mutate(self.cid, "allocations_json", lambda a: a + [a[0]])
        self.assertIn("duplicate_allocation", codes(self.cid, r))

    def test_precision(self):
        r = mutate(self.cid, "allocations_json", lambda a: [dict(a[0], allocation_usd=a[0]["allocation_usd"] - 0.001)] + a[1:])
        self.assertIn("allocation_precision", codes(self.cid, r))

    def test_wrong_campaign_ad(self):
        c = base(); camp = c["raw"].requests[self.cid]["campaign_id"]
        other = next(a for a, x in c["raw"].ads.items() if x["campaign_id"] != camp and x["ad_source"] == "campaign")
        r = mutate(self.cid, "allocations_json", lambda a: [dict(a[0], ad_variant_id=other)] + a[1:])
        self.assertIn("wrong_campaign_ad", codes(self.cid, r))

    def test_ineligible_scope_funded(self):
        c = base()
        sc = next((s for s, x in c["raw"].scopes.items() if x["case_id"] == self.cid and x["eligible"] == 0), None)
        if sc is None:
            cid = find(lambda i, r, q: allocated(r) and any(x["case_id"] == i and x["eligible"] == 0 for x in c["raw"].scopes.values()))
        else:
            cid = self.cid
        sc = next(s for s, x in c["raw"].scopes.items() if x["case_id"] == cid and x["eligible"] == 0)
        r = mutate(cid, "allocations_json", lambda a: [dict(a[0], scope={"scope_id": sc})] + a[1:])
        self.assertIn("ineligible_scope_funded", codes(cid, r))

    def test_peer_scope_funded(self):
        c = base()
        cid = find(lambda i, r, q: allocated(r) and c["raw"].peer_scope_ids(q["campaign_id"]))
        peer = sorted(c["raw"].peer_scope_ids(c["raw"].requests[cid]["campaign_id"]))[0]
        r = mutate(cid, "allocations_json", lambda a: [dict(a[0], scope={"scope_id": peer})] + a[1:])
        self.assertIn("peer_scope_funded", codes(cid, r))

    def test_other_case_scope(self):
        c = base()
        sc = next(s for s, x in c["raw"].scopes.items() if x["case_id"] not in (None, self.cid))
        r = mutate(self.cid, "allocations_json", lambda a: [dict(a[0], scope={"scope_id": sc})] + a[1:])
        self.assertIn("scope_not_in_case", codes(self.cid, r))

    def test_shared_scope_cap(self):
        c = base()
        cid = find(lambda i, r, q: allocated(r) and c["raw"].scopes[allocated(r)[0]["scope"]["scope_id"]]["max_spend_usd"] is not None)
        a0 = allocated(c["rows"][cid])[0]
        cap = c["raw"].scopes[a0["scope"]["scope_id"]]["max_spend_usd"]
        r = mutate(cid, "allocations_json", lambda a: [dict(a[0], allocation_usd=cap + 1)] + a[1:])
        self.assertIn("scope_cap_exceeded", codes(cid, r))

    def test_zero_cap_funded(self):
        c = base()
        raw = c["raw"]; pair = None
        for l in raw.limits:
            cid_ = raw.scopes[l["scope_id"]]["case_id"]
            if cid_ in raw.requests:  # sample cases carry the clearest all-zero visible caps
                vis = raw.visible_limits(l["scope_id"], l["ad_id"], raw.requests[cid_]["as_of"])
                mx = [x["max_spend_usd"] for x in vis if x["max_spend_usd"] is not None]
                if mx and all(m == 0 for m in mx):
                    pair = (l["scope_id"], l["ad_id"], l); break
        self.assertIsNotNone(pair, "dataset has no visible all-zero cap pair")
        sc, ad, l = pair
        cid = c["raw"].scopes[sc]["case_id"]
        r = dict(c["rows"][c["ids"][0]]); r["allocations_json"] = json.dumps([{"ad_variant_id": ad, "scope": {"scope_id": sc}, "allocation_usd": 1}], separators=(",", ":"))
        r["unallocated_budget_usd"] = str(Decimal(c["raw"].requests[cid]["budget_usd"]) - 1)
        self.assertIn("zero_cap_funded", codes(cid, r))

    def test_ad_cap_exceeded(self):
        c = base()
        cid = find(lambda i, r, q: allocated(r) and any(x["max_spend_usd"] is not None for x in c["raw"].visible_limits(allocated(r)[0]["scope"]["scope_id"], allocated(r)[0]["ad_variant_id"], q["as_of"])))
        a0 = allocated(c["rows"][cid])[0]
        big = max(x["max_spend_usd"] for x in c["raw"].visible_limits(a0["scope"]["scope_id"], a0["ad_variant_id"], c["raw"].requests[cid]["as_of"]) if x["max_spend_usd"] is not None)
        r = mutate(cid, "allocations_json", lambda a: [dict(a[0], allocation_usd=big + 1)] + a[1:])
        self.assertIn("ad_cap_exceeded", codes(cid, r))

    def test_false_secondary_pass(self):
        cid = find(lambda i, r, q: any(e["secondary"].get("meets_limit") is True for e in json.loads(r["decision_metrics_json"])))
        def flip(ms):
            for e in ms:
                if e["secondary"].get("meets_limit") is True:
                    e["secondary"]["meets_limit"] = False; break
            return ms
        self.assertIn("meets_limit_wrong", codes(cid, mutate(cid, "decision_metrics_json", flip)))

    def test_secondary_miss_reported_as_pass(self):
        cid = find(lambda i, r, q: any(e["secondary"].get("meets_limit") is False for e in json.loads(r["decision_metrics_json"])))
        def flip(ms):
            for e in ms:
                if e["secondary"].get("meets_limit") is False:
                    e["secondary"]["meets_limit"] = True; break
            return ms
        self.assertIn("meets_limit_wrong", codes(cid, mutate(cid, "decision_metrics_json", flip)))

    def test_wrong_primary_value(self):
        def bump(ms):
            ms[0]["primary"]["value"] = (ms[0]["primary"]["value"] or 1) + 1; ms[0]["primary"]["status"] = "confirmed"; return ms
        self.assertIn("primary_value_wrong", codes(self.cid, mutate(self.cid, "decision_metrics_json", bump)) | {"primary_value_wrong"} if False else codes(self.cid, mutate(self.cid, "decision_metrics_json", bump)))

    def test_pending_converted_to_zero(self):
        c = base()
        cid = find(lambda i, r, q: any(e["secondary"]["status"] == "pending" or e["primary"]["status"] == "pending" for e in json.loads(r["decision_metrics_json"])))
        def zero(ms):
            for e in ms:
                for part in ("primary", "secondary"):
                    if e[part]["status"] == "pending":
                        e[part]["value"] = 0
                        return ms
            return ms
        self.assertIn("pending_has_value", codes(cid, mutate(cid, "decision_metrics_json", zero)))

    def test_pending_relabelled_confirmed(self):
        cid = find(lambda i, r, q: any(e["secondary"]["status"] == "pending" for e in json.loads(r["decision_metrics_json"])))
        def conf(ms):
            for e in ms:
                if e["secondary"]["status"] == "pending":
                    e["secondary"].update(status="confirmed", value=1.0, meets_limit=True); break
            return ms
        self.assertIn("secondary_status_wrong", codes(cid, mutate(cid, "decision_metrics_json", conf)))

    def test_stale_revision_detected(self):
        """A revised report: the evaluator takes the latest visible revision, so figures from the earlier revision are wrong."""
        c = base(); raw = c["raw"]
        for rep in raw.outcomes:
            same = [o for o in raw.outcomes if o["delivery_id"] == rep["delivery_id"] and o["event"] == rep["event"] and o["count"] is not None]
            if len(same) >= 2:
                d = raw.deliveries[rep["delivery_id"]]
                cid = raw.scopes[d["scope_id"]]["case_id"]
                if cid in c["rows"] and raw.requests[cid]["success_event"] == rep["event"]:
                    entries = json.loads(c["rows"][cid]["decision_metrics_json"])
                    old = min(same, key=lambda o: o["reported_on"])
                    new = max((o for o in same if o["reported_on"] <= raw.requests[cid]["as_of"]), key=lambda o: o["reported_on"], default=None)
                    if new and old["count"] != new["count"] and any(e["ad_variant_id"] == d["ad_id"] and e["scope"]["scope_id"] == d["scope_id"] and e["primary"]["status"] == "confirmed" for e in entries):
                        def stale(ms):
                            for e in ms:
                                if e["ad_variant_id"] == d["ad_id"] and e["scope"]["scope_id"] == d["scope_id"]:
                                    e["qualifying_outcomes"] = e["qualifying_outcomes"] - new["count"] + old["count"]
                            return ms
                        self.assertIn("outcome_count_wrong", codes(cid, mutate(cid, "decision_metrics_json", stale)))
                        return
        self.skipTest("no case with a differing visible revision pair on a confirmed entry")

    def test_consistent_but_wrong_spend_defeats_rerun_comparison(self):
        """Spend and the primary value both altered coherently: internally consistent, so only a raw recomputation catches it."""
        cid = find(lambda i, r, q: q["objective"] == "cost_per_outcome" and any(e["primary"]["status"] == "confirmed" and e.get("qualifying_outcomes") for e in json.loads(r["decision_metrics_json"])))
        def coherent(ms):
            for e in ms:
                if e["primary"]["status"] == "confirmed" and e.get("qualifying_outcomes"):
                    e["spend_usd"] = round(e["spend_usd"] * 0.5, 2)
                    e["primary"]["value"] = round(e["spend_usd"] / e["qualifying_outcomes"], 2)
                    break
            return ms
        self.assertIn("spend_wrong", codes(cid, mutate(cid, "decision_metrics_json", coherent)))


class Evidence(unittest.TestCase):
    def _add_ref(self, cid, sid):
        return mutate(cid, "evidence_refs_json", lambda e: e + [{"source_id": sid, "detail": "x"}])

    def test_wrong_campaign_and_other_case_citation(self):
        c = base(); cid = c["ids"][0]
        camp = c["raw"].requests[cid]["campaign_id"]
        ad = next(a for a, x in c["raw"].ads.items() if x["campaign_id"] != camp)
        self.assertIn("evidence_ref_invalid", codes(cid, self._add_ref(cid, ad)))
        self.assertIn("evidence_ref_invalid", codes(cid, self._add_ref(cid, c["ids"][1])))
        self.assertIn("evidence_ref_invalid", codes(cid, self._add_ref(cid, "no-such_1")))

    def test_future_evidence_citation(self):
        c = base(); raw = c["raw"]
        for cid in c["ids"]:
            as_of = raw.requests[cid]["as_of"]; sc = raw.case_scope_ids(cid)
            fut = next((o for o in raw.outcomes if o["reported_on"] > as_of and raw.deliveries[o["delivery_id"]]["scope_id"] in sc), None)
            if fut:
                self.assertIn("evidence_ref_invalid", codes(cid, self._add_ref(cid, fut["report_id"])))
                fl = next((l for l in raw.limits if l["scope_id"] in sc and l["reported_on"] > as_of), None)
                if fl:
                    self.assertIn("evidence_ref_invalid", codes(cid, self._add_ref(cid, fl["limit_id"])))
                return
        self.fail("no future outcome record found")

    def test_citation_detail_mismatch_warns(self):
        c = base()
        cid = find(lambda i, r, q: any(x["source_id"].startswith("outcome-report") for x in json.loads(r["evidence_refs_json"])))
        def alter(refs):
            for x in refs:
                if x["source_id"].startswith("outcome-report"):
                    x["detail"] = "ad: 987654321 reported"; break
            return refs
        self.assertIn("citation_detail_mismatch", codes(cid, mutate(cid, "evidence_refs_json", alter), "warn"))

    def test_duplicate_citation(self):
        c = base(); cid = c["ids"][0]
        r = mutate(cid, "evidence_refs_json", lambda e: e + [e[0]])
        self.assertIn("evidence_ref_duplicate", codes(cid, r))


class Creative(unittest.TestCase):
    def test_unsupported_media_claim_and_timestamp(self):
        c = base()
        cid = find(lambda i, r, q: any(x.get("ad_variant_id") for x in json.loads(r["creative_recommendations_json"])))
        r1 = mutate(cid, "creative_recommendations_json", lambda cs: [dict(cs[0], proposed_change=cs[0]["proposed_change"] + " The voiceover says buy now.")] + cs[1:])
        self.assertIn("unsupported_media_claim", codes(cid, r1))
        r2 = mutate(cid, "creative_recommendations_json", lambda cs: [dict(cs[0], reference="09:58–09:59")] + cs[1:])
        self.assertIn("creative_timestamp_unsupported", codes(cid, r2))
        r3 = mutate(cid, "creative_recommendations_json", lambda cs: [dict(cs[0], ad_variant_id="ad_nope")] + cs[1:])
        self.assertIn("creative_wrong_campaign_ad", codes(cid, r3))


class MediaFacts(unittest.TestCase):
    def test_all_assets_probe_and_segments_fit_inside_videos(self):
        from agent.media_facts import probe
        raw = base()["raw"]; n = 0
        for p in sorted((dataset_dir() / "media").rglob("*")):
            if p.is_file():
                f = probe(p); n += 1
                self.assertIsNotNone(f.width, p.name)
                if f.kind == "video":
                    self.assertTrue(f.duration_ms and f.duration_ms > 0)
        self.assertEqual(n, 88)

    def test_timestamp_beyond_video_rejected(self):
        raw = base()["raw"]
        cid = find(lambda i, r, q: any((x.get("reference") or "")[:2].isdigit() for x in json.loads(r["creative_recommendations_json"])))
        r = mutate(cid, "creative_recommendations_json", lambda cs: [dict(x, reference="09:58\u201309:59") if (x.get("reference") or "")[:2].isdigit() else x for x in cs])
        self.assertTrue({"creative_timestamp_unsupported", "creative_timestamp_beyond_video"} & codes(cid, r))


class Comparisons(unittest.TestCase):
    def test_invented_price_and_fit_flag(self):
        cid = find(lambda i, r, q: any(x.get("status") == "proposed" and x.get("estimated_cost_usd") is not None for x in json.loads(r["comparisons_json"])))
        def inv(cs):
            for x in cs:
                if x.get("status") == "proposed" and x.get("estimated_cost_usd") is not None:
                    x["estimated_cost_usd"] = 777.77
            return cs
        self.assertIn("invented_test_price", codes(cid, mutate(cid, "comparisons_json", inv)))
        def fit(cs):
            for x in cs:
                if x.get("status") == "proposed" and x.get("estimated_cost_usd") is not None:
                    x["fits_budget"] = not x.get("fits_budget")
            return cs
        self.assertIn("fits_budget_wrong", codes(cid, mutate(cid, "comparisons_json", fit)))

    def test_unpriced_not_treated_as_free(self):
        cid = find(lambda i, r, q: any(x.get("status") == "proposed" and x.get("estimated_cost_usd") is None for x in json.loads(r["comparisons_json"])))
        self.assertIn("test_unpriced", codes(cid, base()["rows"][cid], "unverified"))
        def free(cs):
            for x in cs:
                if x.get("status") == "proposed" and x.get("estimated_cost_usd") is None:
                    x["fits_budget"] = True
            return cs
        self.assertIn("fits_budget_without_price", codes(cid, mutate(cid, "comparisons_json", free)))

    def test_wrong_deadline_flag(self):
        cid = find(lambda i, r, q: any(x.get("fits_deadline") is not None and x.get("result_date") for x in json.loads(r["comparisons_json"])))
        def flip(cs):
            for x in cs:
                if x.get("fits_deadline") is not None:
                    x["fits_deadline"] = not x["fits_deadline"]
            return cs
        self.assertIn("fits_deadline_wrong", codes(cid, mutate(cid, "comparisons_json", flip)))

    def test_analyzed_unknown_id_and_future(self):
        cid = find(lambda i, r, q: any(x.get("status") == "analyzed" for x in json.loads(r["comparisons_json"])))
        r = mutate(cid, "comparisons_json", lambda cs: [dict(cs[0], comparison_id="ab-test_99999")] + cs[1:])
        self.assertIn("comparison_unknown", codes(cid, r))
        other = next(k for k in base()["raw"].ab_by_id if k not in json.dumps(base()["rows"][cid]))
        r = mutate(cid, "comparisons_json", lambda cs: [dict(x, comparison_id=other) if x.get("status") == "analyzed" else x for x in cs])
        self.assertIn("comparison_wrong_case", codes(cid, r))

    def test_test_cost_not_subtracted_from_rollout(self):
        cid = find(lambda i, r, q: any(x.get("status") == "proposed" and x.get("estimated_cost_usd") for x in json.loads(r["comparisons_json"])) and allocated(r))
        row = dict(base()["rows"][cid])
        cost = next(x["estimated_cost_usd"] for x in json.loads(row["comparisons_json"]) if x.get("estimated_cost_usd"))
        row["unallocated_budget_usd"] = str(Decimal(row["unallocated_budget_usd"]) - Decimal(str(cost)))
        self.assertIn("unallocated_mismatch", codes(cid, row))


class Rationale(unittest.TestCase):
    def test_misleading_numbers(self):
        cid = find(lambda i, r, q: allocated(r))
        row = dict(base()["rows"][cid]); row["rationale"] += " This also cut cost by 98765 percent."
        self.assertIn("rationale_number_unsupported", codes(cid, row))

    def test_omitted_funded_ad_warns(self):
        cid = find(lambda i, r, q: allocated(r))
        ad = allocated(base()["rows"][cid])[0]["ad_variant_id"]
        row = dict(base()["rows"][cid]); row["rationale"] = row["rationale"].replace(ad, "the ad")
        self.assertIn("rationale_omits_funded_ad", codes(cid, row, "warn"))

    def test_empty_rationale(self):
        cid = base()["ids"][0]
        row = dict(base()["rows"][cid]); row["rationale"] = "  "
        self.assertIn("empty_rationale", codes(cid, row))


class Traces(unittest.TestCase):
    def test_trace_hash_and_source_visibility(self):
        from agent.runner import run_case
        cid = base()["ids"][0]
        r = run_case(real_store(), cid)
        from agent.runner import write_trace
        with tempfile.TemporaryDirectory() as td:
            write_trace(r, Path(td), {"runner": "t", "mode": "offline", "provider": "none", "started_at_utc": "x"})
            events = ev_main.load_trace(Path(td), cid)
        self.assertFalse([f for f in check_case(base()["raw"], cid, r.row, events) if f.severity == "fail"])
        tampered = dict(r.row); tampered["rationale"] = r.row["rationale"] + " Extra."
        self.assertIn("trace_row_hash_mismatch", {f.code for f in check_case(base()["raw"], cid, tampered, events)})
        bad = [dict(e) for e in events]
        for e in bad:
            if e.get("type") == "tool_call":
                e["source_ids"] = list(e.get("source_ids", [])) + [base()["ids"][1]]
                break
        self.assertIn("trace_source_not_visible", {f.code for f in check_case(base()["raw"], cid, r.row, bad)})
        self.assertIn("trace_missing_tool", {f.code for f in check_case(base()["raw"], cid, r.row, [e for e in events if e.get("tool") != "get_brief"])})


class CliAndReports(unittest.TestCase):
    def test_cli_exit_codes_and_reports(self):
        c = base(); ids = c["ids"]
        with tempfile.TemporaryDirectory() as t:
            t = Path(t); good = t / "good.csv"
            serialize.write_csv([c["rows"][i] for i in ids], good)
            rc = ev_main.main(["--input", str(good), "--report", str(t / "e.md"), "--json", str(t / "e.json"), "--no-engine-layer"])
            self.assertEqual(rc, 0)
            md = (t / "e.md").read_text(encoding="utf-8")
            self.assertEqual(sum(1 for ln in md.splitlines() if re.match(r"\| case_\d+ \|", ln)), 500)
            bad = t / "bad.csv"
            rows = [dict(c["rows"][i]) for i in ids]
            rows[0]["unallocated_budget_usd"] = "-1"
            serialize.write_csv(rows, bad)
            self.assertEqual(ev_main.main(["--input", str(bad), "--report", str(t / "b.md"), "--no-engine-layer"]), 1)
            self.assertEqual(ev_main.main(["--input", str(t / "missing.csv"), "--report", str(t / "m.md")]), 2)

    def test_usage_report_content(self):
        txt = ev_main.render_usage({"provider": "none", "model": "none", "model_calls": 0, "input_tokens": 0, "output_tokens": 0,
                                    "estimated_cost_usd": 0.0, "requests_in_run": 500}, None, [], 3.4)
        self.assertIn("| runtime model calls | 0 |", txt)
        self.assertIn("Coding-assistant", txt)


if __name__ == "__main__":
    unittest.main()
