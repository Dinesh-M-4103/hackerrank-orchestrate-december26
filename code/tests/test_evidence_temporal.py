"""Temporal isolation, revisions, null-vs-zero, cross-case leakage (synthetic fixtures + real-data audits)."""
from __future__ import annotations

import unittest
from datetime import date, timedelta
from decimal import Decimal

from agent.evidence import NotVisibleError
from agent.records import CrossCaseAccessError, MetricStatus, ScopeKind, UnknownRecordError
from tests import fixtures as F


class SyntheticTemporalTests(unittest.TestCase):
    def setUp(self):
        self.store = F.synthetic_store()
        self.ev = self.store.case("caseA")

    def test_as_of_is_inclusive_and_next_day_excluded(self):
        ids = {d.delivery_id for d in self.ev.deliveries()}
        self.assertIn("d3", ids)  # delivered exactly on as_of
        self.assertNotIn("d4", ids)  # day after
        later = F.synthetic_tables()
        later.requests[0] = F.request(as_of=date(2026, 3, 11))
        self.assertIn("d4", {d.delivery_id for d in F.synthetic_store(later).case("caseA").deliveries()})

    def test_latest_visible_revision_not_summed_and_future_revision_hidden(self):
        obs = {o.delivery_id: o for o in self.ev.outcomes(event="order")}
        o1 = obs["d1"]
        self.assertEqual(o1.count, 8)  # o1b, not 5+8 and not the future 99
        self.assertEqual([r.report_id for r in o1.revisions], ["o1a", "o1b"])
        self.assertNotIn("o1c", [r.report_id for r in o1.revisions])

    def test_pending_stays_pending_after_settle_date_and_zero_is_not_null(self):
        obs = {o.delivery_id: o for o in self.ev.outcomes(event="order")}
        self.assertEqual(obs["d2"].status, MetricStatus.PENDING)
        self.assertIsNone(obs["d2"].count)
        self.assertTrue(obs["d2"].settle_date_passed_unreported)  # flagged, NOT promoted to measured
        self.assertEqual(obs["d3"].status, MetricStatus.CONFIRMED)
        self.assertEqual(obs["d3"].count, 0)  # same-day report visible; measured zero preserved

    def test_missing_report_is_absent_not_zero(self):
        self.assertNotIn("d1", {o.delivery_id for o in self.ev.outcomes(event="never_reported")})

    def test_secondary_future_revision_hidden(self):
        s = {o.delivery_id: o for o in self.ev.secondary()}
        self.assertEqual((s["d1"].numerator, s["d1"].denominator), (1, 20))
        self.assertEqual(s["d2"].status, MetricStatus.PENDING)

    def test_limits_need_both_reported_and_effective(self):
        ids = {l.limit_id for l in self.ev.limits()}
        self.assertEqual(ids, {"L1"})  # LF not effective yet, LR not reported yet
        ann = {l.limit_id for l in self.ev.announced_limits()}
        self.assertEqual(ann, {"LF"})  # known but not applicable; LR (reported later) is invisible even as announced

    def test_ab_and_video_visibility(self):
        comps = {c.comparison_id: c for c in self.ev.ab_comparisons()}
        self.assertEqual(set(comps), {"ab1"})  # ab2's delivery is after as_of; ab3 is another case
        self.assertTrue(comps["ab1"].complete)
        with self.assertRaises(CrossCaseAccessError):
            self.ev.ab_comparisons("ab3")
        self.assertEqual([v.segment_report_id for v in self.ev.video_segments()], ["v1"])

    def test_date_window_can_only_narrow(self):
        got = self.ev.deliveries(date_to=date(2030, 1, 1))
        self.assertTrue(all(d.delivery_date <= self.ev.as_of for d in got))

    def test_decision_deadline_never_widens_visibility(self):
        t = F.synthetic_tables()
        t.requests[0] = F.request(decision_deadline=date(2027, 1, 1))
        ev = F.synthetic_store(t).case("caseA")
        self.assertNotIn("d4", {d.delivery_id for d in ev.deliveries()})
        self.assertEqual({o.report_id for o in (r for x in ev.outcomes() for r in x.revisions)} & {"o1c"}, set())

    def test_no_future_date_anywhere_in_all_visible_dates(self):
        for table, rid, d in self.ev.all_visible_dates():
            self.assertLessEqual(d, self.ev.as_of, (table, rid))

    def test_cross_case_and_peer_isolation(self):
        with self.assertRaises(CrossCaseAccessError):
            self.ev.scope_view("SB")
        with self.assertRaises(CrossCaseAccessError):
            self.ev.ad("adB")
        with self.assertRaises(CrossCaseAccessError):
            self.ev.delivery("dB")
        with self.assertRaises(NotVisibleError):
            self.ev.delivery("d4")
        with self.assertRaises(UnknownRecordError):
            self.ev.delivery("nope")
        peer = self.ev.scope_view("PEER1")
        self.assertIs(peer.kind, ScopeKind.PEER)
        self.assertFalse(peer.fundable)
        self.assertEqual(self.ev.fundable_scope_ids(), ["S1", "S3"])  # S2 ineligible, PEER1 peer, SB other case
        self.assertIn("dP", {d.delivery_id for d in self.ev.deliveries(scope_id="PEER1")})

    def test_cross_campaign_delivery_in_case_scope_is_excluded(self):
        t = F.synthetic_tables()
        t.deliveries.append(F.delivery("dX", "S1", "adB"))  # ad of another campaign delivered in this case's scope
        ev = F.synthetic_store(t).case("caseA")
        self.assertNotIn("dX", {d.delivery_id for d in ev.deliveries()})
        self.assertEqual(ev.temporal_exclusions()["cross_campaign_deliveries_excluded"], 1)

    def test_duplicate_looking_deliveries_are_kept_and_spend_not_multiplied(self):
        dels = self.ev.deliveries(scope_id="S1", ad_id="adA1")
        self.assertEqual([d.delivery_id for d in dels], ["d1", "d2"])  # two legitimate observations, same ad+scope
        # revisions/funnel rows must not multiply spend: total = rows' spend, once each
        self.assertEqual(sum(d.spend_usd for d in dels), Decimal("100"))

    def test_peer_scope_requires_peer_ads_of_the_campaign(self):
        t = F.synthetic_tables()
        t.deliveries.append(F.delivery("dPX", "PEER1", "adA1"))  # a client ad in a null-case scope: scope unusable
        self.assertNotIn("PEER1", {v.scope.scope_id for v in F.synthetic_store(t).case("caseA").scope_views()})


class RealDataTemporalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = F.real_store()

    def test_exclusion_counts_reproduce_phase1_audit(self):
        tot = dict(outcome=0, secondary=0, lim_rep=0, lim_eff=0, deliv=0)
        for r in self.store.requests.values():
            if r.source != "scored":
                continue
            x = self.store.case(r).temporal_exclusions()
            tot["outcome"] += x["outcome_rows_reported_after"]
            tot["secondary"] += x["secondary_rows_reported_after"]
            tot["lim_rep"] += x["limits_reported_after"]
            tot["lim_eff"] += x["limits_effective_after"]
            tot["deliv"] += x["deliveries_after_as_of"]
        self.assertEqual(tot, dict(outcome=54, secondary=11, lim_rep=116, lim_eff=184, deliv=0))

    def test_no_future_evidence_for_any_request(self):
        for r in self.store.requests.values():
            ev = self.store.case(r)
            for table, rid, d in ev.all_visible_dates():
                self.assertLessEqual(d, ev.as_of, (r.case_id, table, rid))

    def test_sample_boundary_record_is_visible(self):
        ev = self.store.case("case_01")  # as_of 2026-06-05; ad-limit_01 effective_on == reported_on == as_of
        self.assertIn("ad-limit_01", {l.limit_id for l in ev.limits()})

    def test_real_scopes_are_isolated_per_case(self):
        for r in self.store.requests.values():
            ev = self.store.case(r)
            for v in ev.scope_views(ScopeKind.FUNDING):
                self.assertEqual(v.scope.case_id, r.case_id)
            for v in ev.scope_views(ScopeKind.PEER):
                self.assertIsNone(v.scope.case_id)
                self.assertFalse(v.fundable)
            for d in ev.deliveries():
                self.assertEqual(self.store.ads[d.ad_id].campaign_id, r.campaign_id)

    def test_evidence_spend_equals_direct_sum_over_case_scopes(self):
        for r in list(self.store.requests.values())[:200]:
            ev = self.store.case(r)
            ids = {v.scope.scope_id for v in ev.scope_views()}
            direct = sum(d.spend_usd for s in ids for d in self.store.deliveries_by_scope.get(s, [])
                         if d.delivery_date <= r.as_of and self.store.ads[d.ad_id].campaign_id == r.campaign_id)
            self.assertEqual(sum(d.spend_usd for d in ev.deliveries()), direct, r.case_id)


if __name__ == "__main__":
    unittest.main()
