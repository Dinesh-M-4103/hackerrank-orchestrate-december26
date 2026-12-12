"""Phase 7 regression: conditional 'only if the settled count is zero' test requests (pending is not zero)."""
from __future__ import annotations

import json
import unittest

from agent.analysis import conditional_test_gate
from agent.runner import run_case
from tests.fixtures import real_store
from tests.test_evaluator import base, codes, mutate


def proposals(row):
    return [c for c in json.loads(row["comparisons_json"]) if c["status"] == "proposed"]


class ConditionalTest(unittest.TestCase):
    def test_pending_count_gives_no_test(self):
        st = real_store()
        g = conditional_test_gate(st.case("case_83"))
        self.assertFalse(g["met"]); self.assertIn("pending", g["state"])
        r = run_case(st, "case_83")
        self.assertEqual(r.status, "ok")
        self.assertEqual(proposals(r.row), [])
        self.assertIn("No follow-up test is recommended for ad_75", r.row["rationale"])

    def test_confirmed_zero_keeps_test(self):
        st = real_store()
        g = conditional_test_gate(st.case("case_55"))
        self.assertTrue(g["met"])
        r = run_case(st, "case_55")
        self.assertEqual(len(proposals(r.row)), 1)
        self.assertIn("is zero", r.row["rationale"])

    def test_no_condition_no_gate(self):
        self.assertIsNone(conditional_test_gate(real_store().case("case_01" if "case_01" in real_store().requests else "case_36")))

    def test_every_scored_conditional_case_is_consistent(self):
        c = base(); n = 0
        for cid in c["ids"]:
            g = conditional_test_gate(real_store().case(cid))
            if g is None:
                continue
            n += 1
            self.assertEqual(bool(proposals(c["rows"][cid])), g["met"], cid)
        self.assertEqual(n, 20)

    def test_evaluator_rejects_test_when_condition_unmet(self):
        c = base()
        prop = proposals(c["rows"]["case_55"])
        r = mutate("case_83", "comparisons_json", lambda cs: cs + prop)
        self.assertIn("conditional_test_condition_not_met", codes("case_83", r))
        self.assertNotIn("conditional_test_condition_not_met", codes("case_55", c["rows"]["case_55"]))

    def test_evaluator_warns_when_zero_condition_met_but_no_test(self):
        r = mutate("case_55", "comparisons_json", lambda cs: [c for c in cs if c["status"] != "proposed"])
        self.assertIn("conditional_test_expected_but_missing", codes("case_55", r))
        self.assertNotIn("conditional_test_expected_but_missing", codes("case_83", base()["rows"]["case_83"]))

    def test_unverified_visual_condition_is_disclosed(self):
        st = real_store()
        r = run_case(st, "case_639")  # the question hinges on an address visible in the image
        self.assertIn("Not verified: what the image or video actually shows", r.row["rationale"])
        plain = run_case(st, "case_480")
        self.assertNotIn("Not verified", plain.row["rationale"])
        self.assertLessEqual(len(r.row["rationale"]), 1100)


class UsageReportFields(unittest.TestCase):
    """problem_statement.md 'Token Usage and Cost Analysis': total/avg tokens, total/per-request cost must be reported."""

    def test_required_fields_and_per_request_math(self):
        from evaluation.main import render_usage
        u = {"provider": "none", "model": "none", "model_calls": 0, "input_tokens": 400, "output_tokens": 100, "total_tokens": 500,
             "estimated_cost_usd": 5.0, "requests_in_run": 100}
        md = render_usage(u, None, [], 1.0)
        self.assertIn("| total tokens | 500 |", md)
        self.assertIn("| average tokens per request | 5 |", md)
        self.assertIn("| estimated total cost (USD) | 5.0 |", md)
        self.assertIn("| estimated cost per request (USD) | 0.05 |", md)
        self.assertIn("| average tokens per request | unknown |", render_usage({"requests_in_run": 0, "total_tokens": 3}, None, [], None))


if __name__ == "__main__":
    unittest.main()
