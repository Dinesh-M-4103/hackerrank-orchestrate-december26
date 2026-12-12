"""Pure metric tests: statuses, pooling, operators, boundaries, money precision, JSON safety, glue to evidence."""
from __future__ import annotations

import json
import unittest
from decimal import Decimal

from agent import metrics as M
from agent.evidence import OutcomeObservation, SecondaryObservation
from agent.records import MetricStatus as S
from tests import fixtures as F

D = Decimal


def dl(did, spend):
    return F.delivery(did, "S1", "adA1", spend=spend)


def oo(did, count, settles=None, rid=None):
    rep = F.outcome(rid or f"o_{did}", did, count, "2026-03-05", settles)
    st = S.CONFIRMED if count is not None else (S.PENDING if settles else S.UNAVAILABLE)
    return OutcomeObservation(did, "order", "outcome", st, count, rep, (rep,), False)


def so(did, num, den, settles=None):
    rep = F.secondary(f"s_{did}", did, num, den, "2026-03-05", settles)
    st = S.CONFIRMED if num is not None else (S.PENDING if settles else S.UNAVAILABLE)
    return SecondaryObservation(did, "fail_rate", st, num, den, 7, rep, (rep,), False)


class PrimaryTests(unittest.TestCase):
    def test_cost_per_outcome_exact_and_pooled(self):
        p = M.pool_outcomes([dl("a", "72.0"), dl("b", "58.0")], [oo("a", 12), oo("b", 6)])
        r = M.primary_metric("cost_per_outcome", p)
        self.assertEqual(r.status, S.CONFIRMED)
        self.assertEqual(r.value, D("130.0") / D(18))  # pooled spend / pooled outcomes, not mean of ratios
        self.assertEqual(M.as_json_number(r.value), 7.22)

    def test_spend_counted_once_per_delivery_even_with_extra_revisions(self):
        a = oo("a", 4)
        rep2 = F.outcome("o_a2", "a", 4, "2026-03-06")
        a2 = OutcomeObservation("a", "order", "outcome", S.CONFIRMED, 4, rep2, (a.report, rep2), False)
        p = M.pool_outcomes([dl("a", "40")], [a2])
        self.assertEqual((p.spend_total, p.outcomes_confirmed), (D(40), 4))

    def test_duplicate_observation_for_one_delivery_is_rejected(self):
        with self.assertRaises(ValueError):
            M.pool_outcomes([dl("a", "1")], [oo("a", 1, rid="x1"), oo("a", 2, rid="x2")])
        with self.assertRaises(ValueError):
            M.pool_outcomes([dl("a", "1"), dl("a", "1")], [oo("a", 1)])

    def test_pending_withholds_value_but_keeps_provisional(self):
        p = M.pool_outcomes([dl("a", "40"), dl("b", "40")], [oo("a", 8), oo("b", None, "2026-03-12")])
        r = M.primary_metric("cost_per_outcome", p)
        self.assertEqual(r.status, S.PENDING)
        self.assertIsNone(r.value)
        self.assertEqual(r.inputs["provisional_value"], D(5))
        self.assertEqual(M.as_json_number(r.value), None)  # JSON null

    def test_zero_outcomes_is_unavailable_not_infinity(self):
        p = M.pool_outcomes([dl("a", "40")], [oo("a", 0)])
        r = M.primary_metric("cost_per_outcome", p)
        self.assertEqual(r.status, S.UNAVAILABLE)
        self.assertIsNone(r.value)
        self.assertEqual(M.primary_metric("max_confirmed_outcomes", p).value, D(0))  # measured zero stays 0

    def test_missing_report_is_unavailable(self):
        p = M.pool_outcomes([dl("a", "40")], [])
        self.assertEqual(M.primary_metric("cost_per_outcome", p).status, S.UNAVAILABLE)

    def test_max_confirmed_outcomes(self):
        p = M.pool_outcomes([dl("a", "64")], [oo("a", 17)])
        r = M.primary_metric("max_confirmed_outcomes", p)
        self.assertEqual((r.value, r.unit, r.status), (D(17), "count", S.CONFIRMED))
        self.assertEqual(r.to_json()["value"], 17)  # integer for counts

    def test_net_value_with_and_without_incentive(self):
        p = M.pool_outcomes([dl("a", "58")], [oo("a", 19)])
        self.assertEqual(M.primary_metric("net_value", p, outcome_value_usd=D(26)).value, D(436))  # 19*26-58 (sample case_12)
        r = M.primary_metric("net_value", p, outcome_value_usd=D("9.20"), incentive_cost_usd=D("0.55"))
        self.assertEqual(r.value, D(19) * D("8.65") - D(58))
        self.assertTrue(any("inferred" in w for w in r.warnings))
        self.assertEqual(M.primary_metric("net_value", p).status, S.UNAVAILABLE)  # no value stated -> not guessed

    def test_money_is_exact(self):
        p = M.pool_outcomes([dl("a", "0.10"), dl("b", "0.20")], [oo("a", 1), oo("b", 2)])
        self.assertEqual(p.spend_total, D("0.30"))  # float would give 0.30000000000000004

    def test_unknown_objective_raises(self):
        with self.assertRaises(ValueError):
            M.primary_metric("roas", M.pool_outcomes([], []))


class SecondaryTests(unittest.TestCase):
    def sec(self, obs, op="<=", limit="10", **kw):
        return M.secondary_metric("fail_rate", obs, op, D(limit), **kw)

    def test_pooled_rate_not_average_of_rates(self):
        r = self.sec([so("a", 1, 2), so("b", 1, 100)])  # rates 50% and 1%
        self.assertEqual((r.numerator, r.denominator), (2, 102))
        self.assertEqual(M.as_json_number(r.value), 1.96)

    def test_boundary_equality_passes_for_both_operators(self):
        self.assertTrue(self.sec([so("a", 1, 10)], "<=", "10").meets_limit)  # exactly 10%
        self.assertTrue(self.sec([so("a", 1, 10)], ">=", "10").meets_limit)
        self.assertFalse(self.sec([so("a", 11, 100)], "<=", "10").meets_limit)
        self.assertFalse(self.sec([so("a", 9, 100)], ">=", "10").meets_limit)

    def test_comparison_uses_exact_value_not_rounded_display(self):
        r = self.sec([so("a", 1, 15)], "<=", "6.67")  # 6.666..% displays 6.67 but is <= 6.67 exactly
        self.assertTrue(r.meets_limit)
        r = self.sec([so("a", 1, 14)], "<=", "7.14")  # 7.142857% > 7.14 although it displays 7.14
        self.assertEqual(M.as_json_number(r.value), 7.14)
        self.assertFalse(r.meets_limit)

    def test_pending_gives_null_limit_check(self):
        r = self.sec([so("a", None, None, "2026-03-12")])
        self.assertEqual((r.status, r.value, r.meets_limit), (S.PENDING, None, None))
        mixed = self.sec([so("a", 1, 20), so("b", None, None, "2026-03-12")])
        self.assertEqual((mixed.status, mixed.meets_limit), (S.PENDING, None))

    def test_zero_denominator_unavailable(self):
        r = self.sec([so("a", 0, 0)])
        self.assertEqual((r.status, r.value, r.meets_limit), (S.UNAVAILABLE, None, None))

    def test_measured_zero_numerator_is_zero_percent(self):
        r = self.sec([so("a", 0, 25)])
        self.assertEqual((r.value, r.meets_limit, r.status), (D(0), True, S.CONFIRMED))

    def test_missing_report_downgrades_status(self):
        r = self.sec([so("a", 1, 20)], expected_deliveries=2)
        self.assertEqual(r.status, S.UNAVAILABLE)
        self.assertIsNone(r.meets_limit)

    def test_small_sample_warning_is_labelled_heuristic(self):
        r = self.sec([so("a", 1, 5)])
        self.assertTrue(any("not an official threshold" in w for w in r.warnings))
        self.assertEqual(r.sample_size, 5)

    def test_unsupported_operator(self):
        with self.assertRaises(ValueError):
            M.rate_meets_limit(1, 10, "<", D(10))


class HelperTests(unittest.TestCase):
    def test_max_tolerable_events_and_margin(self):
        self.assertEqual(M.max_tolerable_events(24, D(6)), 1)  # 1/24 = 4.17% ok, 2/24 = 8.3% not
        self.assertEqual(M.max_tolerable_events(50, D(6)), 3)  # boundary: 3/50 = 6% passes
        self.assertEqual(M.margin_pp(D("4.0"), "<=", D(10)), D(6))
        self.assertEqual(M.margin_pp(D("85"), ">=", D(80)), D(5))

    def test_rounding_is_half_even_and_json_safe(self):
        self.assertEqual(M.as_json_number(D("5.125")), 5.12)
        self.assertEqual(M.as_json_number(D("5.135")), 5.14)
        self.assertIsNone(M.as_json_number(None))
        json.dumps(M.as_json_number(D("1.005")), allow_nan=False)


class GlueTests(unittest.TestCase):
    def test_evaluate_group_on_synthetic_case(self):
        ev = F.synthetic_store().case("caseA")
        g = M.evaluate_group(ev, ad_id="adA1", scope_id="S1")  # d1 confirmed 8 (latest rev), d2 pending
        self.assertEqual(g.primary.status, S.PENDING)
        self.assertEqual(g.spend_usd, D(100))
        self.assertEqual(g.secondary.status, S.PENDING)
        g2 = M.evaluate_group(ev, ad_id="adA1", scope_id="S1", date_to=F.D("2026-03-01"))  # only d1
        self.assertEqual(g2.primary.status, S.CONFIRMED)
        self.assertEqual(g2.primary.value, D(50) / D(8))
        self.assertEqual((g2.secondary.numerator, g2.secondary.denominator), (1, 20))

    def test_group_over_empty_selection_is_unavailable(self):
        ev = F.synthetic_store().case("caseA")
        g = M.evaluate_group(ev, ad_id="adA2", scope_id="S3")
        self.assertEqual(g.primary.status, S.UNAVAILABLE)
        self.assertEqual(g.spend_usd, D(0))

    def test_evaluate_all_groups_is_deterministic(self):
        ev = F.synthetic_store().case("caseA")
        a = [(g.ad_id, g.scope_id) for g in M.evaluate_all_groups(ev)]
        self.assertEqual(a, sorted(a))


if __name__ == "__main__":
    unittest.main()
