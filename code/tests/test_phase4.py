"""Phase 4 tests: stats, creative, completed A/B analysis, experiment planner, benchmarks, fixed options, analysis."""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

from agent import ab_analysis as AB, analysis, benchmarks, creative, experiment_planner as P, fixed_options, stats
from agent.decision import allocate_case
from agent.records import AbRow, Delivery, VideoSegment
from agent.store import Store, Tables
from agent.tools import CaseTools, dumps
from tests import fixtures as F

D = Decimal
d = F.D


class StatsTests(unittest.TestCase):
    def test_wilson_and_edges(self):
        self.assertIsNone(stats.wilson(stats.Proportion(0, 0)))
        lo, hi = stats.wilson(stats.Proportion(0, 20))
        self.assertEqual(lo, 0.0)
        self.assertGreater(hi, 0)
        lo, hi = stats.wilson(stats.Proportion(10, 100))
        self.assertLess(lo, 10.0 < hi and 10.0 or 0)
        self.assertIsNone(stats.wilson(stats.Proportion(5, 4)))

    def test_pool_not_average(self):
        p = stats.pool([(1, 10), (9, 90)])
        self.assertEqual((p.numerator, p.denominator), (10, 100))
        self.assertEqual(p.pct, Fraction(10))

    def test_difference_and_relative(self):
        a, b = stats.Proportion(12, 100), stats.Proportion(4, 100)
        self.assertEqual(stats.difference_pp(a, b), Fraction(8))
        self.assertEqual(stats.relative_difference(a, b), Fraction(2))
        self.assertIsNone(stats.relative_difference(a, stats.Proportion(0, 50)))
        self.assertIsNone(stats.difference_pp(a, stats.Proportion(0, 0)))

    def test_newcombe_and_flags(self):
        out = stats.describe(stats.Proportion(3, 15), stats.Proportion(1, 15))
        self.assertTrue(out["small_sample"])
        self.assertFalse(out["ci_excludes_zero"])  # small counts: descriptive, no significance claim
        self.assertIn("not a significance claim", out["note"])
        big = stats.describe(stats.Proportion(300, 1000), stats.Proportion(100, 1000))
        self.assertTrue(big["ci_excludes_zero"])
        self.assertIsNone(stats.newcombe_diff_ci(stats.Proportion(1, 0), stats.Proportion(1, 5)))

    def test_cost_per_outcome_zero(self):
        self.assertIsNone(stats.cost_per_outcome(D(10), 0))
        self.assertEqual(stats.cost_per_outcome(D(10), 4), Fraction(5, 2))


class CreativeTests(unittest.TestCase):
    @staticmethod
    def store_real():
        return F.real_store()

    def test_timestamp_formatting_boundaries(self):
        self.assertEqual(creative.fmt_ms(0), "00:00")
        self.assertEqual(creative.fmt_ms(3000), "00:03")
        self.assertEqual(creative.fmt_ms(7800), "00:07.8")
        self.assertEqual(creative.fmt_ms(60000), "01:00")

    def test_language_and_script(self):
        self.assertEqual(creative.language_compatibility("पंचवटी, नाशिकमध्ये आहात?", "mr-IN")["status"], "script_matches_audience_language")
        self.assertEqual(creative.language_compatibility("పంచవటి", "en-IN")["status"], "script_differs_from_audience_language")
        self.assertEqual(creative.language_compatibility("Visit us", "mr-IN")["status"], "latin_copy_vs_non_english_audience_possible_mismatch")
        self.assertEqual(creative.language_compatibility("Visit us", "en-US")["status"], "latin_copy_audience_latin_language")
        self.assertEqual(creative.language_compatibility(None, "en-US")["status"], "no_copy")
        self.assertEqual(creative.language_compatibility("Hi", None)["status"], "audience_language_missing")

    def test_copy_lines(self):
        self.assertEqual(creative.copy_lines("On a break? Order now. Free pickup!"), ["On a break?", "Order now.", "Free pickup!"])
        self.assertEqual(creative.copy_lines(None), [])

    def test_assets_missing_unreadable_and_outside(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            (root / "media").mkdir()
            (root / "media" / "bad.mp4").write_bytes(b"not an mp4")
            (root / "media" / "bad.jpg").write_bytes(b"not a jpg")
            creative._CACHE.clear()
            self.assertEqual(creative.observe_asset(root, "media/none.jpg").status, "missing")
            self.assertEqual(creative.observe_asset(root, "media/bad.mp4").status, "unreadable")
            self.assertEqual(creative.observe_asset(root, "media/bad.jpg").status, "unreadable")
            self.assertEqual(creative.observe_asset(root, "../escape.jpg").status, "outside_dataset")
            o = creative.observe_asset(root, "media/bad.jpg")
            self.assertEqual(o.visual_content, "not_analyzed")
            creative._CACHE.clear()

    def test_mp4_duration_parse(self):
        import struct
        mvhd = b"\x00\x00\x00\x00" + b"\x00" * 8 + struct.pack(">II", 1000, 10006) + b"\x00" * 80
        mvhd_box = struct.pack(">I4s", 8 + len(mvhd), b"mvhd") + mvhd
        moov = struct.pack(">I4s", 8 + len(mvhd_box), b"moov") + mvhd_box
        ftyp = struct.pack(">I4s", 16, b"ftyp") + b"isom\x00\x00\x00\x00"
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "a.mp4"
            p.write_bytes(ftyp + moov)
            self.assertEqual(creative._mp4_duration_ms(p), 10006)

    def test_profile_text_only_missing_copy_and_future_segment_excluded(self):
        st = F.synthetic_store()
        ev = st.case("caseA")
        p = creative.profile_ad(ev, "adNoCopy")
        self.assertTrue(p.text_only)
        self.assertIn("MISSING_COPY", p.warnings)
        p2 = creative.profile_ad(ev, "adA2", "en-US")
        self.assertFalse(p2.text_only)
        self.assertEqual([s.segment_id for s in p2.segments], ["v1"])  # v2 is reported after as_of
        self.assertEqual(p2.segments[0].window, "00:00–00:03")
        self.assertEqual(p2.segments[0].cta_per_100_starts, Fraction(1))
        self.assertTrue(any(w.startswith("ASSET_ROOT_UNAVAILABLE") for w in p2.warnings))  # synthetic store has no dataset dir
        self.assertIn("VISUAL_CONTENT_NOT_ANALYZED", p2.warnings)

    def test_unsupported_causal_claim_in_recommendation_text(self):
        st = F.synthetic_store()
        ev = st.case("caseA")
        rec, hint, warn = analysis.recommend(ev, "adA2", "S1")
        # a recommendation may only describe measured engagement, never assert causation or unseen visuals
        self.assertIsNotNone(rec)
        self.assertNotRegex(rec["reason"] + rec["proposed_change"], r"\b(caused|because the (shot|scene)|shows a|depicts)\b")
        # a real (non-keep) segment recommendation carries the explicit disclaimer
        ev2 = self.store_real().case("case_34")
        rec2 = analysis.recommend(ev2, "ad_13", None)[0]
        self.assertIn("not proof", rec2["reason"])


def ab_store(rows, extra_dels=(), outcomes=None, secondary=None):
    t = F.synthetic_tables()
    t.ab_rows = list(rows)
    t.deliveries += list(extra_dels)
    if outcomes:
        t.outcomes += outcomes
    if secondary:
        t.secondary += secondary
    return Store(t)


def abrow(cid, arm, did, changed, held="Both arms shared copy, CTA label, offer, audience, placement, delivery dates, and total arm spend.", rep="2026-03-09"):
    return AbRow(cid, arm, did, "random", changed, held, d(rep))


class AbAnalysisTests(unittest.TestCase):
    def _t(self, changed_a="The attachment changed from video to text only.", **kw):
        t = F.synthetic_tables()
        t.deliveries += [F.delivery("dx1", "S1", "adA1", "2026-03-03", "40"), F.delivery("dx2", "S1", "adA2", "2026-03-03", "40")]
        t.outcomes += [F.outcome("ox1", "dx1", 10, "2026-03-06"), F.outcome("ox2", "dx2", 8, "2026-03-06")]
        t.secondary += [F.secondary("sx1", "dx1", 3, 25, "2026-03-06"), F.secondary("sx2", "dx2", 1, 25, "2026-03-06")]
        t.ab_rows = [abrow("abX", "arm_01", "dx1", changed_a), abrow("abX", "arm_02", "dx2", changed_a)]
        return t

    def test_isolated_element_is_credited(self):
        ev = Store(self._t()).case("caseA")
        a = AB.analyze_all(ev, ["abX"])[0]
        self.assertEqual((a.status, a.attribution, a.isolated_element), ("analyzed", "isolated_element", "media attachment"))
        self.assertIn("$4 each", a.finding)  # 10 orders on $40
        self.assertIn("12.00% (3/25) misses <= 10", a.finding)
        self.assertIn("4.00% (1/25) meets <= 10", a.finding)
        self.assertEqual(a.submission()["comparison_id"], "abX")

    def test_confounded_elements_not_credited(self):
        ev = Store(self._t("The attachment changed from video to text only. The traffic handoff also reports a CTA difference.")).case("caseA")
        a = AB.analyze_all(ev, ["abX"])[0]
        self.assertEqual(a.attribution, "full_variant_only")
        self.assertIsNone(a.isolated_element)
        self.assertIn("does not credit one element", a.finding)
        ev = Store(self._t("The product image changed in both cup composition and featured flavor.")).case("caseA")
        self.assertEqual(AB.analyze_all(ev, ["abX"])[0].attribution, "full_variant_only")

    def test_pending_arm_is_inconclusive_not_zero(self):
        t = self._t()
        t.secondary = [s for s in t.secondary if s.delivery_id != "dx2"] + [F.secondary("sx2", "dx2", None, None, "2026-03-06", settles="2026-03-20")]
        a = AB.analyze_all(Store(t).case("caseA"), ["abX"])[0]
        self.assertEqual(a.status, "inconclusive_pending")
        self.assertIn("pending", a.finding)

    def test_future_revision_and_boundary(self):
        t = self._t()
        t.outcomes.append(F.outcome("ox1_future", "dx1", 99, "2026-03-11"))  # after as_of
        a = AB.analyze_all(Store(t).case("caseA"), ["abX"])[0]
        self.assertIn("10 ", a.finding)
        self.assertNotIn("99", a.finding)
        t2 = self._t()
        t2.outcomes.append(F.outcome("ox1_b", "dx1", 11, "2026-03-10"))  # exactly as_of: visible revision replaces (not summed)
        a2 = AB.analyze_all(Store(t2).case("caseA"), ["abX"])[0]
        self.assertIn("11 ", a2.finding)

    def test_missing_arm_and_other_case_rows(self):
        t = self._t()
        t.ab_rows = [abrow("abX", "arm_01", "dx1", "The CTA changed from “A” to “B”.")]
        a = AB.analyze_all(Store(t).case("caseA"), ["abX"])[0]
        self.assertEqual(a.status, "incomplete")
        self.assertIn("MISSING_ARM", a.warnings)

    def test_multi_delivery_arm_is_pooled(self):
        t = self._t()
        t.deliveries.append(F.delivery("dx3", "S1", "adA1", "2026-03-04", "20"))
        t.outcomes.append(F.outcome("ox3", "dx3", 5, "2026-03-06"))
        t.secondary.append(F.secondary("sx3", "dx3", 1, 25, "2026-03-06"))
        t.ab_rows.append(abrow("abX", "arm_01", "dx3", "The attachment changed from video to text only."))
        a = AB.analyze_all(Store(t).case("caseA"), ["abX"])[0]
        arm1 = a.arms[0]
        self.assertEqual(arm1.delivery_ids, ("dx1", "dx3"))
        self.assertEqual(arm1.metrics.primary.inputs["outcomes_confirmed"], 15)
        self.assertEqual((arm1.metrics.secondary.numerator, arm1.metrics.secondary.denominator), (4, 50))
        self.assertEqual(arm1.metrics.spend_usd, D(60))

    def test_cross_case_comparison_invisible(self):
        ev = F.synthetic_store().case("caseA")
        self.assertEqual([c.comparison_id for c in ev.ab_comparisons()], ["ab1"])  # ab3 belongs to caseB
        self.assertEqual(len(AB.analyze_all(ev, ["ab3"])), 0)

    def test_parse_held_fixed(self):
        rows = [abrow("c", "arm_01", "d1", "x", held="Both arms shared audience, placement, caption, and total arm spend.")]
        self.assertEqual(AB.parse_held_fixed(rows), ["audience", "placement", "caption", "total arm spend"])
        rows = [abrow("c", "arm_01", "d1", "x", held="Same eligible randomized audience, placement, delivery dates and qualifying cohort")]
        self.assertEqual(AB.parse_held_fixed(rows)[:2], ["eligible randomized audience", "placement"])


class PlannerTests(unittest.TestCase):
    IKEA = ("Signed placement clearance for the current rollout. The separate New York test slot is January 28. The agreed media floor is $22 for each arm "
            "and the experiment readout setup is $6 once. Each arm must book 15 distinct eligible recipients, with 34 available per arm in total and 18 assigned "
            "per arm per day. Allow two days after delivery for fulfillment and eligibility reports. Compute the result date by adding full delivery days and "
            "then full review days to the start date. The start date is day zero.")
    CAD = ("Signed placement clearance for the current rollout. London talent clearance for the new overlay begins 2026-12-10. The existing booth cut remains approved. "
           "Media is $23 per arm with no setup charge. The slot takes 19 unique eligible people per arm, with 24 available per arm and room to assign 21 per arm each day. "
           "Allow two days after delivery for the claims review.")
    POST = ("Both slots attach to this general PDF version. Start February 22 and allow two more days after delivery for confirmed download and failure reports. "
            "Standard costs $28 total, needs 24 assigned users per arm, has 30 available per arm in total, and delivers 12 per arm per day. "
            "Accelerated costs $22 total, needs 16 per arm, can deliver 16 per arm per day, and has 17 approved unique users per arm in total for the entire slot. "
            "The slots are mutually exclusive and the minimums apply to both arms.")

    def test_quote_families(self):
        q = P.parse_quote_text(self.IKEA, "L1", 2026)[0]
        self.assertEqual((q.cost(), q.delivery_days(), q.result_date()), (D(50), 1, date(2026, 1, 31)))
        q = P.parse_quote_text(self.CAD, "L2", 2026)[0]
        self.assertEqual((q.cost(), q.setup_fee, q.result_date()), (D(46), D(0), date(2026, 12, 13)))
        qs = P.parse_quote_text(self.POST, "L3", 2026)
        self.assertEqual([x.label for x in qs], ["standard", "accelerated"])
        self.assertEqual([x.result_date() for x in qs], [date(2026, 2, 26), date(2026, 2, 25)])
        self.assertEqual([x.capacity_ok() for x in qs], [True, True])

    def test_budget_fit_shortfall_zero_budget(self):
        q = P.parse_quote_text(self.IKEA, "L1", 2026)[0]
        self.assertTrue(P.assess(q, D(60), None).fits_budget)
        f = P.assess(q, D(30), None)
        self.assertEqual((f.fits_budget, f.shortfall_usd, f.feasible), (False, D(20), False))
        z = P.assess(q, D(0), None)
        self.assertEqual((z.fits_budget, z.shortfall_usd), (False, D(50)))

    def test_deadline_conflicts_and_slot_choice(self):
        qs = P.parse_quote_text(self.POST, "L3", 2026)
        fs = [P.assess(x, D(100), date(2026, 2, 25)) for x in qs]
        self.assertEqual([f.fits_deadline for f in fs], [False, True])
        self.assertEqual([f.feasible for f in fs], [False, True])
        fs2 = [P.assess(x, D(100), date(2026, 2, 24)) for x in qs]
        self.assertEqual([f.feasible for f in fs2], [False, False])

    def test_question_terms_and_deadline_parse(self):
        q = P.parse_question_terms("A useful comparison requires at least $27 of media per arm plus a one-time $6 setup fee.")
        self.assertEqual((q.cost()), D(60))
        q = P.parse_question_terms("A useful comparison requires at least $24 of media per arm.")
        self.assertEqual(q.cost(), D(48))
        q = P.parse_question_terms("The release-notes team can reserve an experiment at $25 of media for each arm.")
        self.assertEqual(q.cost(), D(50))
        self.assertIsNone(P.parse_question_terms("No prices here."))
        self.assertEqual(P.question_deadline("Decide whether both arms can report by January 31.", 2026), date(2026, 1, 31))
        self.assertIsNone(P.question_deadline("Report the numbers.", 2026))

    def test_unapproved_or_missing_price_not_assumed_free(self):
        ev = F.synthetic_store().case("caseA")
        best, allv, warn = P.choose(ev, D(100), "Propose a test.")
        self.assertIsNone(best)
        self.assertTrue(any("NO_VISIBLE_TEST_PRICE" in w for w in warn))

    def test_pending_deadline_without_result_date(self):
        q = P.TestQuote("q", "x", media_per_arm=D(10))
        f = P.assess(q, D(100), date(2026, 1, 1))
        self.assertIsNone(f.fits_deadline)
        self.assertTrue(f.notes)

    def test_submission_fields_only_when_priced(self):
        q = P.TestQuote("q", "x", media_per_arm=D(25))
        f = P.assess(q, D(30), None)
        self.assertEqual(f.submission_fields(), {"estimated_cost_usd": D(50), "available_for_test_usd": D(30), "fits_budget": False, "shortfall_usd": D(20)})
        self.assertNotIn("fits_deadline", f.submission_fields())


class FixedOptionTests(unittest.TestCase):
    def test_parse_and_overlap(self):
        q = ("Seattle video: spend $60 on ad_13 in Seattle for 12 qualifying orders from 20 installs with 3 expected uninstalls. "
             "Boston text: spend $60 on ad_12 in Boston for 8 qualifying orders from 20 installs with 1 expected uninstall. "
             "Two-market bundle: spend $42 on Seattle ad_13 for 10 qualifying orders and $58 on Boston ad_12 for 7. "
             "The bundle projects 1 uninstall from 12 Seattle installs and 1 from 18 Boston installs. The signed plan has three fixed booking options.")
        opts = fixed_options.parse_options(q)
        self.assertEqual([o.label for o in opts], ["Seattle video", "Boston text", "Two-market bundle"])
        self.assertEqual(len(opts[2].components), 2)
        self.assertEqual((opts[2].components[0].installs, opts[2].components[0].uninstalls), (12, 1))
        self.assertEqual(fixed_options.parse_options("no options here"), [])


class RealDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = F.real_store()

    def test_bundle_cases_pick_nonoverlapping_projected_best(self):
        for cid in ("case_293", "case_442"):
            dec = allocate_case(self.store.case(cid))
            self.assertEqual(dec.status, "allocated")
            self.assertEqual(sum(a.amount_usd for a in dec.allocations), D(120))
            self.assertTrue(all(a.kind == "fixed_option" for a in dec.allocations))
            self.assertEqual([v for v in dec.violations if v.severity == "hard"], [])

    def test_video_segment_recommendation_is_data_derived(self):
        ev = self.store.case("case_34")
        a = analysis.analyze_case(ev, allocate_case(ev))
        rec = a.creative_recommendations[0]
        self.assertEqual((rec["ad_variant_id"], rec["reference"], rec["source_id"]), ("ad_13", "00:04–00:07.8", "video-segment_473"))
        self.assertIn("29 CTA clicks from 549", rec["reason"])

    def test_priced_test_feasibility_uses_unallocated_only(self):
        ev = self.store.case("case_637")
        dec = allocate_case(ev)
        a = analysis.analyze_case(ev, dec)
        prop = [c for c in a.comparisons if c["status"] == "proposed"][0]
        self.assertEqual(prop["available_for_test_usd"], dec.unallocated_budget_usd)
        self.assertEqual(prop["estimated_cost_usd"], D(50))
        self.assertIs(prop["fits_budget"], dec.unallocated_budget_usd >= 50)

    def test_deadline_fields_only_when_question_gives_deadline(self):
        ev = self.store.case("case_433")
        a = analysis.analyze_case(ev, allocate_case(ev))
        props = [c for c in a.comparisons if c["status"] == "proposed"]
        if props:
            self.assertIn("fits_deadline", props[0])

    def test_peer_benchmarks_analysis_only(self):
        n = 0
        for r in self.store.requests.values():
            for b in benchmarks.peer_benchmarks(self.store.case(r)):
                n += 1
                self.assertIn(b.peer_scope_id, {s.scope.scope_id for s in self.store.case(r).scope_views()})
                if not b.comparable:
                    self.assertTrue(b.mismatches)
            if n > 40:
                break
        self.assertGreater(n, 0)

    def test_completed_comparison_counts(self):
        total = 0
        pend = 0
        for r in self.store.requests.values():
            for a in AB.analyze_all(self.store.case(r)):
                total += 1
                pend += a.status == "inconclusive_pending"
                json.dumps(a.to_json(), default=str, allow_nan=False)
        self.assertEqual(total, 98)

    def test_new_tools_trace_and_serialise(self):
        t = CaseTools(self.store, "case_50")
        for name, kw in [("get_test_terms", {"available_usd": 75}), ("get_ab_analysis", {}), ("get_peer_benchmarks", {}),
                         ("get_creative_profile", {"ad_id": "ad_01"})]:
            res = t.call(name, **kw)
            self.assertNotEqual(res["status"], "error", res["error"])
            json.loads(dumps(res))
        self.assertGreaterEqual(len(t.trace.events), 4)
        self.assertEqual(t.call("get_creative_profile", ad_id="ad_nope")["status"], "error")

    def test_analysis_is_deterministic(self):
        ev = self.store.case("case_01")
        dec = allocate_case(ev)
        j1 = json.dumps(analysis.analyze_case(ev, dec).to_json(), default=str, sort_keys=True)
        j2 = json.dumps(analysis.analyze_case(self.store.case("case_01"), allocate_case(self.store.case("case_01"))).to_json(), default=str, sort_keys=True)
        self.assertEqual(j1, j2)


if __name__ == "__main__":
    unittest.main()
