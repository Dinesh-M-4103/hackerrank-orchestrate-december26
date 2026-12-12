"""Phase 5 tests: schema, serialization, runner, traces, prose fallback, CLI, verify."""
from __future__ import annotations

import csv, io, json, subprocess, sys, tempfile, unittest
from decimal import Decimal
from pathlib import Path

from agent import prose, schema, serialize, verify
from agent.runner import run_case, run_batch, visible_ids
from tests.fixtures import real_store

ROOT = Path(__file__).resolve().parents[2]


def good_row(cid="case_01"):
    r = run_case(real_store(), cid)
    assert r.status == "ok", r.error
    return r


class FakeProvider:
    name, model = "fake", "fake-1"

    def __init__(self, text): self.text = text

    def refine(self, packet): return self.text, {"input_tokens": 10, "output_tokens": 5, "cost_usd": None}


class SchemaTests(unittest.TestCase):
    def test_header_exact(self):
        self.assertEqual(schema.HEADER, ["case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
                                         "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale"])

    def test_good_row_passes(self):
        self.assertEqual(schema.check_row(good_row().row), [])

    def _mut(self, col, val):
        row = dict(good_row().row); row[col] = val
        return schema.check_row(row)

    def test_rejects_nan(self):
        self.assertTrue(self._mut("allocations_json", '[{"ad_variant_id":"a","scope":{"scope_id":"s"},"allocation_usd":NaN}]'))

    def test_rejects_non_array(self):
        self.assertTrue(self._mut("allocations_json", "{}"))

    def test_rejects_negative_allocation(self):
        self.assertTrue(self._mut("allocations_json", '[{"ad_variant_id":"a","scope":{"scope_id":"s"},"allocation_usd":-1}]'))

    def test_rejects_empty_rationale(self):
        self.assertTrue(self._mut("rationale", ""))

    def test_rejects_negative_unallocated(self):
        self.assertTrue(self._mut("unallocated_budget_usd", "-3"))

    def test_rejects_bad_metric_status(self):
        row = dict(good_row().row)
        m = json.loads(row["decision_metrics_json"]); m[0]["primary"]["status"] = "great"
        row["decision_metrics_json"] = serialize.dumps(m)
        self.assertTrue(schema.check_row(row))

    def test_pending_must_have_null_value(self):
        row = dict(good_row().row)
        m = json.loads(row["decision_metrics_json"]); m[0]["secondary"].update(status="pending", value=0, meets_limit=None)
        row["decision_metrics_json"] = serialize.dumps(m)
        self.assertTrue(schema.check_row(row))

    def test_duplicate_evidence_source_rejected(self):
        row = dict(good_row().row)
        e = json.loads(row["evidence_refs_json"]); e.append(e[0])
        row["evidence_refs_json"] = serialize.dumps(e)
        self.assertTrue(schema.check_row(row))

    def test_multiline_json_rejected(self):
        self.assertTrue(self._mut("comparisons_json", "[\n]"))

    def test_file_checks(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "o.csv"
            serialize.write_csv([good_row("case_01").row, good_row("case_02").row], p)
            self.assertEqual(schema.check_file(p, ["case_01", "case_02"]), [])
            self.assertTrue(schema.check_file(p, ["case_01", "case_02", "case_03"]))
            self.assertTrue(schema.check_file(p, ["case_01"]))
            b = p.read_bytes()
            self.assertNotIn(b"\r", b)
            p.write_bytes(b.replace(b"\n", b"\r\n"))
            self.assertTrue(schema.check_file(p, ["case_01", "case_02"]))


class SerializeTests(unittest.TestCase):
    def test_num(self):
        self.assertEqual(serialize.num(Decimal("15.00")), 15)
        self.assertIsInstance(serialize.num(Decimal("15.00")), int)
        self.assertEqual(serialize.num(Decimal("6.32")), 6.32)

    def test_dumps_strict(self):
        with self.assertRaises(ValueError):
            serialize.dumps({"x": float("nan")})
        self.assertEqual(serialize.dumps({"a": [1, None]}), '{"a":[1,null]}')

    def test_csv_roundtrip_quotes_unicode(self):
        row = dict(good_row().row); row["rationale"] = 'He said "ok", café — 5%'
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "o.csv"
            serialize.write_csv([row], p)
            back = list(csv.DictReader(io.StringIO(p.read_text(encoding="utf-8"), newline="")))[0]
            self.assertEqual(back["rationale"], row["rationale"])
            self.assertEqual(back["allocations_json"], row["allocations_json"])

    def test_atomic_write_leaves_no_temp(self):
        with tempfile.TemporaryDirectory() as t:
            serialize.write_csv([good_row().row], Path(t) / "o.csv")
            self.assertEqual([x.name for x in Path(t).iterdir()], ["o.csv"])


class RunnerTests(unittest.TestCase):
    def test_reconciles_cents(self):
        st = real_store()
        for cid in ("case_01", "case_12", "case_34", "case_637"):
            r = good_row(cid)
            al = json.loads(r.row["allocations_json"])
            tot = sum(Decimal(str(a["allocation_usd"])) for a in al)
            self.assertEqual(Decimal(str(st.requests[cid].budget_usd)) - tot, Decimal(r.row["unallocated_budget_usd"]))

    def test_zero_budget_no_allocations(self):
        r = good_row("case_34")
        self.assertEqual(json.loads(r.row["allocations_json"]), [])
        self.assertIn("$0", r.row["rationale"])

    def test_priced_test_shortfall(self):
        r = good_row("case_637")
        props = [c for c in json.loads(r.row["comparisons_json"]) if c["status"] == "proposed"]
        self.assertTrue(props and props[0]["fits_budget"] is False)
        self.assertIsNone(props[0]["comparison_id"])

    def test_creative_timestamp_cited(self):
        self.assertIn("00:03", good_row("case_01").row["creative_recommendations_json"])

    def test_bundle_case_validates_as_plan(self):
        r = good_row("case_293")
        self.assertEqual(len(json.loads(r.row["allocations_json"])), 2)
        self.assertEqual(r.decision.result.method, "fixed_options_exhaustive")

    def test_new_brief_labelled_proposal(self):
        r = good_row("case_275")
        recs = json.loads(r.row["creative_recommendations_json"])
        brief = [c for c in recs if c["ad_variant_id"] is None]
        self.assertEqual(len(brief), 1)
        self.assertIn("not an observed one", brief[0]["proposed_change"])

    def test_sources_resolve(self):
        st = real_store()
        for cid in ("case_01", "case_91", "case_275"):
            r = good_row(cid)
            vis = visible_ids(st.case(cid))
            for e in json.loads(r.row["evidence_refs_json"]):
                self.assertIn(e["source_id"], vis)

    def test_unknown_case_fails_visibly(self):
        r = run_case(real_store(), "case_nope")
        self.assertEqual(r.status, "error")
        self.assertIsNone(r.row)

    def test_batch_order_and_determinism(self):
        ids = ["case_03", "case_01", "case_02"]
        a = run_batch(real_store(), ids); b = run_batch(real_store(), ids)
        self.assertEqual([x.case_id for x in a.results], ids)
        self.assertEqual(a.rows(), b.rows())


class TraceTests(unittest.TestCase):
    def test_trace_file_structure(self):
        with tempfile.TemporaryDirectory() as t:
            run_batch(real_store(), ["case_01"], trace_dir=Path(t))
            lines = [json.loads(x) for x in (Path(t) / "case_01.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual(lines[0]["type"], "meta")
            self.assertEqual([l["seq"] for l in lines], list(range(len(lines))))
            tools = [l["tool"] for l in lines if l["type"] == "tool_call"]
            for need in ("get_request", "get_brief", "get_scopes", "get_deliveries", "get_metrics", "get_limits"):
                self.assertIn(need, tools)
            self.assertEqual({l["case_id"] for l in lines}, {"case_01"})
            vis = visible_ids(real_store().case("case_01"))
            for l in lines:
                if l["type"] == "tool_call":
                    self.assertTrue(set(l["source_ids"]) <= vis, l)
            self.assertNotIn("api_key", json.dumps(lines).lower())


class ProseTests(unittest.TestCase):
    def test_default_zero_calls(self):
        b = run_batch(real_store(), ["case_01"])
        self.assertEqual(b.usage.to_json()["model_calls"], 0)

    def test_valid_prose_accepted_and_numbers_checked(self):
        base = good_row().row["rationale"]
        u = prose.UsageTracker()
        text, fb = prose.refine(FakeProvider(base), {"facts": base}, base, u)
        self.assertEqual((text, fb), (base, None))

    def test_invented_number_rejected_falls_back(self):
        base = good_row().row["rationale"]
        u = prose.UsageTracker()
        text, fb = prose.refine(FakeProvider(base + " Spend 98765 more."), {"facts": base}, base, u)
        self.assertEqual(text, base)
        self.assertIsNotNone(fb)
        self.assertEqual(u.fallbacks, 1)

    def test_multiline_and_empty_rejected(self):
        base = "Fund ad_1 for $10."
        for bad in ("", "a\nb"):
            text, fb = prose.refine(FakeProvider(bad), {"f": base}, base, prose.UsageTracker())
            self.assertEqual(text, base); self.assertIsNotNone(fb)

    def test_provider_exception_falls_back(self):
        class Boom(FakeProvider):
            def refine(self, packet): raise RuntimeError("down")
        base = "Fund ad_1 for $10."
        text, fb = prose.refine(Boom(""), {"f": base}, base, prose.UsageTracker())
        self.assertEqual(text, base); self.assertIn("provider_error", fb)

    def test_allocations_unchanged_with_provider(self):
        st = real_store()
        a = run_case(st, "case_01")
        b = run_case(st, "case_01", prose=FakeProvider(a.row["rationale"]), usage=prose.UsageTracker())
        for col in ("allocations_json", "decision_metrics_json", "evidence_refs_json", "comparisons_json"):
            self.assertEqual(a.row[col], b.row[col])


class VerifyAndCliTests(unittest.TestCase):
    def test_verify_clean_and_tampered(self):
        st = real_store()
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "o.csv"
            r = good_row("case_01").row
            serialize.write_csv([r], p)
            self.assertEqual(verify.verify_csv(p, st, ["case_01"]), [])
            bad = dict(r)
            al = json.loads(bad["allocations_json"]); al[0]["allocation_usd"] = 100000
            bad["allocations_json"] = serialize.dumps(al)
            serialize.write_csv([bad], p)
            self.assertTrue(verify.verify_csv(p, st, ["case_01"]))
            bad = dict(r)
            al = json.loads(r["allocations_json"]); al[0]["scope"]["scope_id"] = "scope_999999"
            bad["allocations_json"] = serialize.dumps(al)
            serialize.write_csv([bad], p)
            self.assertTrue(verify.verify_csv(p, st, ["case_01"]))

    def _cli(self, *args):
        return subprocess.run([sys.executable, "-I", "-X", "utf8", str(ROOT / "code" / "main.py"), *args], capture_output=True, text=True, cwd=tempfile.gettempdir())

    def test_cli_runs_from_other_cwd_and_exit_codes(self):
        with tempfile.TemporaryDirectory() as t:
            out = Path(t) / "o.csv"
            p = self._cli("--requests", "sample", "--cases", "case_01", "--output", str(out), "--trace-dir", str(Path(t) / "tr"))
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertTrue(out.is_file() and (Path(t) / "tr" / "case_01.jsonl").is_file())
            p = self._cli("--requests", "sample", "--cases", "case_zzz", "--output", str(Path(t) / "x.csv"))
            self.assertEqual(p.returncode, 3)
            self.assertFalse((Path(t) / "x.csv").exists())


if __name__ == "__main__":
    unittest.main()
