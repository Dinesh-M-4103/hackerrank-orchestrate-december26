"""Limit/policy resolver tests (synthetic) + real-data distribution checks."""
from __future__ import annotations

import unittest
from decimal import Decimal

from agent import policy as P
from agent.records import AdLimit
from tests import fixtures as F

D = Decimal


def L(lid, cap, reason, eff="2026-03-01", rep="2026-03-01", cap_n=None):
    return F.limit(lid, "S1", "adA1", cap, reason, eff, rep, cap_n)


class ResolverTests(unittest.TestCase):
    def test_missing_limit_is_unknown_not_unrestricted(self):
        r = P.resolve_rules("S1", "adA1", [])
        self.assertEqual(r.status, P.LimitStatus.NO_VISIBLE_LIMIT)
        self.assertIsNone(r.cap_usd)
        self.assertTrue(r.needs_conservative_handling)

    def test_single_cap_resolves(self):
        r = P.resolve_rules("S1", "adA1", [L("a", "55", "Boston operations cleared up to $55 of additional spend.")])
        self.assertEqual((r.status, r.cap_usd, r.conservative_cap_usd), (P.LimitStatus.RESOLVED, D(55), D(55)))
        self.assertFalse(r.needs_conservative_handling)

    def test_zero_cap_market_mismatch(self):
        r = P.resolve_rules("S1", "adA1", [L("a", "0", "The creative names the other market's parlour.")])
        self.assertEqual(r.status, P.LimitStatus.ZERO_CAP)
        self.assertIn(P.Category.MARKET_MISMATCH, r.active[0].categories)

    def test_explicit_supersession_with_signed_successor(self):
        r = P.resolve_rules("S1", "adA1", [
            L("q1", "90", "Earlier provisional booking quote. The signed quote supersedes it.", rep="2026-03-01"),
            L("q2", "70", "Signed indivisible booking for the next flight: $70 total, one market and ad. No partial placement.", rep="2026-03-02")])
        self.assertEqual((r.status, r.cap_usd), (P.LimitStatus.RESOLVED, D(70)))
        self.assertEqual([(s.rule.source_id, s.superseded_by, s.inferred) for s in r.superseded], [("q1", "q2", False)])
        self.assertEqual(r.qualitative[0].booking_total_usd, D(70))

    def test_explicit_supersession_without_visible_successor_is_flagged(self):
        r = P.resolve_rules("S1", "adA1", [L("q1", "90", "Earlier provisional booking quote. The signed quote supersedes it.")])
        self.assertIn("explicit_supersession_unresolved", r.flags)
        self.assertTrue(r.needs_conservative_handling)
        self.assertEqual(r.active[0].source_id, "q1")  # stays active: no successor visible

    def test_provisional_superseded_by_later_nonprovisional_is_inferred(self):
        r = P.resolve_rules("S1", "adA1", [
            L("p", "40", "Provisional clearance before the placement review.", rep="2026-03-01"),
            L("f", "60", "Revised placement clearance after the next inventory check.", rep="2026-03-03")])
        self.assertEqual((r.status, r.cap_usd), (P.LimitStatus.RESOLVED, D(60)))
        self.assertTrue(r.superseded[0].inferred)
        self.assertIn("inferred_supersession", r.flags)

    def test_provisional_only_stays_active_with_flag(self):
        r = P.resolve_rules("S1", "adA1", [L("p", "40", "Provisional clearance before the placement review.")])
        self.assertEqual(r.cap_usd, D(40))
        self.assertIn("provisional_only", r.flags)
        self.assertTrue(r.needs_conservative_handling)

    def test_provisional_not_superseded_by_same_day_or_earlier_record(self):
        r = P.resolve_rules("S1", "adA1", [
            L("f", "60", "Current approved ceiling for this delivery line.", rep="2026-03-01"),
            L("p", "40", "Provisional clearance before the placement review.", rep="2026-03-01")])
        self.assertEqual(r.status, P.LimitStatus.CONFLICT)  # no assumption that either wins

    def test_conflicting_active_caps_use_min_as_conservative_bound(self):
        r = P.resolve_rules("S1", "adA1", [
            L("a", "130", "The shared caption is enough during temporary text placement.", rep="2026-03-01"),
            L("b", "105", "Seattle mobile video clearance. Keep the app order-ahead message.", rep="2026-03-03")])
        self.assertEqual(r.status, P.LimitStatus.CONFLICT)
        self.assertIsNone(r.cap_usd)
        self.assertEqual(r.conservative_cap_usd, D(105))
        self.assertTrue(r.conflicts and r.needs_conservative_handling)

    def test_equal_caps_do_not_conflict_and_caps_are_not_summed(self):
        r = P.resolve_rules("S1", "adA1", [L("a", "68", "Placement approval for this variant and segment."),
                                           L("b", "68", "Current signed spend clearance for this placement.")])
        self.assertEqual((r.status, r.cap_usd), (P.LimitStatus.RESOLVED, D(68)))

    def test_not_approved_finance_revision_is_never_applicable(self):
        r = P.resolve_rules("S1", "adA1", [
            L("f1", "135", "Signed account finance terms for this full $135 booking. Contribution is $9.20 per qualifying order, after costs and before the per-order incentive."),
            L("f2", "135", "Next-cycle finance revision: contribution $11.45 before incentive. Not approved for the current booking.")])
        self.assertEqual([a.source_id for a in r.active], ["f1"])
        self.assertEqual(r.superseded[0].basis, "not_approved_text")

    def test_announced_limits_are_listed_but_not_applied(self):
        ann = [AdLimit("n", "S1", "adA1", D(500), None, F.D("2026-04-01"), F.D("2026-03-05"), "Next release.")]
        r = P.resolve_rules("S1", "adA1", [L("a", "50", "Current approved ceiling for this delivery line.")], ann)
        self.assertEqual(r.cap_usd, D(50))
        self.assertEqual(r.announced[0].source_id, "n")
        self.assertIn("announced_not_effective", r.flags)

    def test_remaining_capacity_min_over_active(self):
        r = P.resolve_rules("S1", "adA1", [L("a", "50", "Current approved ceiling for this delivery line.", cap_n=12)])
        self.assertEqual(r.remaining_capacity, 12)

    def test_classification_of_known_patterns(self):
        c = P.classify_reason
        self.assertIn(P.Category.TEST_TERMS, c("The agreed media floor is $22 for each arm and the experiment readout setup is $6 once."))
        self.assertIn(P.Category.CREATIVE_RESTRICTION, c("Artwork must show a team, project or key-level ownership breakdown."))
        self.assertIn(P.Category.LOCAL_CAPACITY, c("Availability is local and cannot be transferred."))
        self.assertIn(P.Category.INDIVISIBLE_BOOKING, c("Signed indivisible booking for the next flight: $131 total. No partial placement."))
        self.assertNotIn(P.Category.SIGNED, c("The unsigned version assumed a Learn More unit."))


class EvidenceIntegrationTests(unittest.TestCase):
    def test_resolver_respects_visibility_and_membership(self):
        ev = F.synthetic_store().case("caseA")
        self.assertEqual(P.resolve_limit(ev, "S1", "adA1").cap_usd, D(60))
        r = P.resolve_limit(ev, "S1", "adA2")  # only a future / unreported record exists
        self.assertEqual(r.status, P.LimitStatus.NO_VISIBLE_LIMIT)
        self.assertEqual(r.announced, ())  # not-yet-effective policy excluded by default
        audit = P.resolve_limit(ev, "S1", "adA2", include_announced=True)  # explicit internal opt-in
        self.assertEqual([a.source_id for a in audit.announced], ["LF"])
        self.assertNotIn("LR", audit.source_ids)
        self.assertNotIn("LR", [a.source_id for a in audit.announced])  # reported after as_of: invisible even so

    def test_finance_term_lookup(self):
        t = F.synthetic_tables()
        t.limits.append(F.limit("F1", "S1", "adA1", "135", "Signed account finance terms for this full $135 booking. Contribution is $9.20 per qualifying order."))
        t.limits.append(F.limit("F2", "S1", "adA1", "135", "Next-cycle finance revision: contribution $11.45 before incentive. Not approved for the current booking."))
        ev = F.synthetic_store(t).case("caseA")
        term, why = P.applicable_finance_term(ev, "S1", "adA1")
        self.assertEqual((term.source_id, term.contribution_usd, why), ("F1", D("9.20"), []))
        none, why = P.applicable_finance_term(ev, "S1", "adA2")
        self.assertIsNone(none)


class RealDataPolicyTests(unittest.TestCase):
    def test_distribution_and_no_exceptions_over_all_cases(self):
        store = F.real_store()
        counts = {}
        for r in store.requests.values():
            for key, rl in P.resolve_all_limits(store.case(r)).items():
                counts[rl.status.value] = counts.get(rl.status.value, 0) + 1
                self.assertTrue(all(a.effective_on <= r.as_of and a.reported_on <= r.as_of for a in rl.active))
                self.assertTrue(all(a.reported_on <= r.as_of for a in rl.announced))
        self.assertEqual(sum(counts.values()), 424)  # (scope, ad) keys with a visible or announced limit
        self.assertEqual(counts.get("conflict"), 1)
        self.assertGreater(counts.get("zero_cap", 0), 0)

    def test_every_real_reason_is_handled_without_error(self):
        for lim in F.real_store().tables.limits:
            P.make_rule(lim)


if __name__ == "__main__":
    unittest.main()
