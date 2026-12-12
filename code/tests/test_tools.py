"""Tool interface: case binding, errors, serialisation, determinism, trace hygiene, no future evidence in payloads."""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from agent.tools import CaseTools, TOOL_SPECS, TraceRecorder, dumps, jsonable
from tests import fixtures as F

ALL_CALLS = [("get_request", {}), ("get_brief", {}), ("get_scopes", {}), ("get_scopes", {"kind": "peer"}),
             ("get_deliveries", {}), ("get_outcomes", {"event": "*", "include_revisions": True}),
             ("get_secondary", {"metric": "*", "include_revisions": True}), ("get_limits", {}), ("get_ab_test", {}),
             ("get_video_segments", {})]


def walk(obj, key):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == key and isinstance(v, str):
                yield v
            yield from walk(v, key)
    elif isinstance(obj, list):
        for v in obj:
            yield from walk(v, key)


class SyntheticToolTests(unittest.TestCase):
    def setUp(self):
        self.tools = CaseTools(F.synthetic_store(), "caseA")

    def test_every_tool_serialises_and_has_a_spec(self):
        names = {s["name"] for s in TOOL_SPECS}
        self.assertEqual(names, {"get_request", "get_brief", "get_scopes", "get_deliveries", "get_outcomes",
                                 "get_secondary", "get_limits", "get_ab_test", "get_video_segments", "get_ad",
                                 "get_metrics", "get_creative_profile", "get_ab_analysis", "get_test_terms",
                                 "get_peer_benchmarks"})
        for name, kw in ALL_CALLS + [("get_ad", {"ad_id": "adA1"}), ("get_metrics", {"ad_id": "adA1", "scope_id": "S1"})]:
            res = self.tools.call(name, **kw)
            self.assertNotEqual(res["status"], "error", (name, res["error"]))
            json.loads(dumps(res))  # strict JSON round trip (allow_nan=False)

    def test_invalid_ids_return_errors_not_exceptions(self):
        self.assertEqual(self.tools.get_ad("nope")["status"], "error")
        self.assertIn("UnknownRecordError", self.tools.get_ad("nope")["error"])
        self.assertEqual(self.tools.get_deliveries(scope_id="nope")["status"], "error")
        self.assertEqual(self.tools.call("get_nothing")["status"], "error")
        self.assertEqual(self.tools.call("get_ad", ad_id="adA1", bogus=1)["status"], "error")  # bad args: no raise
        self.assertEqual(self.tools.call("get_ad")["status"], "error")
        self.assertEqual(self.tools.get_metrics()["status"], "error")

    def test_cross_case_access_is_refused(self):
        for res in (self.tools.get_ad("adB"), self.tools.get_deliveries(scope_id="SB"),
                    self.tools.get_outcomes(delivery_id="dB"), self.tools.get_ab_test("ab3"),
                    self.tools.get_limits(scope_id="SB")):
            self.assertEqual(res["status"], "error")
            self.assertIn("CrossCaseAccessError", res["error"])
        self.assertEqual(self.tools.get_outcomes(delivery_id="d4")["status"], "error")  # future delivery

    def test_no_future_records_leak_through_payloads(self):
        as_of = "2026-03-10"
        for name, kw in ALL_CALLS:
            res = self.tools.call(name, **kw)
            for key in ("reported_on", "delivery_date", "effective_on"):
                for v in walk(res["data"], key):
                    self.assertLessEqual(v, as_of, (name, key))
            for sid in res["source_ids"]:
                self.assertNotIn(sid, {"o1c", "s1b", "d4", "LR", "v2", "dB", "SB"})

    def test_not_yet_effective_limits_are_not_exposed(self):
        res = self.tools.get_limits()
        self.assertNotIn("LF", res["source_ids"])
        self.assertNotIn("LF", dumps(res))
        self.assertEqual(self.tools.get_limits(scope_id="S1", ad_id="adA2")["data"][0]["status"], "no_visible_limit")

    def test_future_date_window_is_clamped(self):
        res = self.tools.get_deliveries(date_to="2030-01-01")
        self.assertNotIn("d4", res["source_ids"])

    def test_deterministic_ordering_and_repeatability(self):
        a = dumps([self.tools.call(n, **k) for n, k in ALL_CALLS])
        b = dumps([CaseTools(F.synthetic_store(), "caseA").call(n, **k) for n, k in ALL_CALLS])
        self.assertEqual(a, b)

    def test_peer_scope_is_flagged_not_fundable(self):
        rows = {r["scope_id"]: r for r in self.tools.get_scopes()["data"]}
        self.assertEqual((rows["PEER1"]["kind"], rows["PEER1"]["fundable"]), ("peer", False))
        self.assertEqual((rows["S1"]["kind"], rows["S1"]["fundable"]), ("funding", True))
        self.assertFalse(rows["S2"]["fundable"])  # ineligible

    def test_get_ad_reports_text_only_and_missing_copy(self):
        d = self.tools.get_ad("adNoCopy")["data"]
        self.assertTrue(d["missing_copy"] and d["text_only"])
        self.assertEqual(len(self.tools.get_ad("adA2")["data"]["media_paths"]), 2)

    def test_trace_events_are_structured_sanitised_and_have_no_payload(self):
        self.tools.get_ad("adA1")
        self.tools.call("get_deliveries", scope_id="S1", api_key="sk-secret")  # rejected arg, still traced sanitised
        ev = self.tools.trace.events
        self.assertEqual([e["seq"] for e in ev], [1, 2])
        self.assertEqual(ev[1]["args"]["api_key"], "[REDACTED]")
        self.assertNotIn("data", ev[0])
        self.assertEqual(ev[0]["source_ids"], ["adA1"])
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "t.jsonl"
            self.tools.trace.write_jsonl(p)
            lines = p.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2)
            self.assertNotIn("sk-secret", p.read_text(encoding="utf-8"))
            self.assertNotIn("\r", p.read_bytes().decode())

    def test_video_cta_rate_uses_playbacks_at_start(self):
        rows = self.tools.get_video_segments(ad_id="adA2")["data"]
        self.assertEqual(rows[0]["cta_clicks_per_100_playbacks_at_start"], 1.0)  # 10 / 1000 * 100

    def test_jsonable_rejects_non_finite(self):
        with self.assertRaises(ValueError):
            jsonable(float("nan"))
        with self.assertRaises(ValueError):
            jsonable(float("inf"))
        from decimal import Decimal
        with self.assertRaises(ValueError):
            jsonable(Decimal("NaN"))


class RealToolTests(unittest.TestCase):
    def test_all_requests_all_tools_no_future_evidence_and_valid_json(self):
        store = F.real_store()
        for r in store.requests.values():
            tools = CaseTools(store, r.case_id)
            as_of = r.as_of.isoformat()
            for name, kw in ALL_CALLS:
                res = tools.call(name, **kw)
                self.assertNotEqual(res["status"], "error", (r.case_id, name, res["error"]))
                json.loads(dumps(res))
                for key in ("reported_on", "delivery_date", "effective_on"):
                    for v in walk(res["data"], key):
                        self.assertLessEqual(v, as_of, (r.case_id, name, key))

    def test_case_01_ground_truth_metrics(self):
        t = CaseTools(F.real_store(), "case_01")
        m = t.get_metrics(ad_id="ad_13", scope_id="scope_110")["data"]
        self.assertEqual((m["primary"]["value"], m["primary"]["status"]), (6.0, "confirmed"))
        self.assertEqual((m["secondary"]["value"], m["secondary"]["meets_limit"]), (12.0, False))
        m = t.get_metrics(ad_id="ad_12", scope_id="scope_110")["data"]
        self.assertEqual((m["primary"]["value"], m["secondary"]["value"], m["secondary"]["meets_limit"]), (9.0, 4.0, True))

    def test_pending_secondary_is_null_not_zero(self):
        store = F.real_store()
        found = False
        for r in store.requests.values():
            t = CaseTools(store, r.case_id)
            for row in t.get_secondary()["data"]:
                if row["status"] == "pending":
                    found = True
                    self.assertIsNone(row["numerator"])  # pending: never coerced to 0 (a denominator may exist)
        self.assertTrue(found)


if __name__ == "__main__":
    unittest.main()
