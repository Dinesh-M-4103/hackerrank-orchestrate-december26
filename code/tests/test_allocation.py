"""Phase 3 tests: candidates, constraints, allocator, validator (synthetic) + real-data invariants."""
from __future__ import annotations

import itertools
import random
import unittest
from decimal import Decimal

from agent import allocator, candidates as C, validator as V
from agent.allocation_constraints import AllocationInputError, is_laminar, build_groups
from agent.decision import allocate_case
from agent.question_constraints import Directives, SharedCap, parse_directives
from agent.records import Scope
from agent.store import Store, Tables
from tests import fixtures as F

D = Decimal
BOOK = "Signed indivisible booking for the next flight: ${p} total, one market and ad. No partial placement."


def build(specs, limits=(), scopes=None, req=None, extra_ads=()):
    """specs: list of (ad, scope, spend, outcomes, sec_num, sec_den). One delivery per spec; ads are campaign ads."""
    t = Tables()
    ids = sorted({s[0] for s in specs})
    t.ads = [F.ad(a) for a in ids] + list(extra_ads)
    t.scopes = scopes if scopes is not None else [F.scope(s) for s in sorted({x[1] for x in specs})]
    t.briefs = [F.brief("C1")]
    t.requests = [F.request(**(req or {}))]
    for i, (a, s, sp, oc, n, d) in enumerate(specs):
        did = f"d{i}"
        t.deliveries.append(F.delivery(did, s, a, "2026-03-01", str(sp)))
        t.outcomes.append(F.outcome(f"o{i}", did, oc, "2026-03-05") if oc is not None else F.outcome(f"o{i}", did, None, "2026-03-05", settles="2026-03-20"))
        t.secondary.append(F.secondary(f"s{i}", did, n, d, "2026-03-05", settles=("2026-03-20" if n is None else None)))
    t.limits = list(limits)
    st = Store(t)
    return st.case("caseA")


def lim(i, sid, aid, cap, reason="Placement approval for this variant and segment.", **kw):
    return F.limit(i, sid, aid, cap, reason, **kw)


def plan(dec):
    return {a.key: a.amount_usd for a in dec.allocations}


class CandidateAndConstraintTests(unittest.TestCase):
    def test_shared_scope_cap_across_ads(self):
        ev = build([("a1", "S", 50, 10, 0, 100), ("a2", "S", 50, 5, 0, 100)], scopes=[F.scope("S", cap="70")],
                   limits=[lim("L1", "S", "a1", "60"), lim("L2", "S", "a2", "60")], req={"budget_usd": D(200)})
        d = allocate_case(ev)
        self.assertEqual(plan(d), {("a1", "S"): D("60.00"), ("a2", "S"): D("10.00")})
        self.assertEqual(d.unallocated_budget_usd, D("130.00"))
        self.assertEqual(d.status, "allocated")

    def test_multiple_scopes_budget_binds_exactly(self):
        ev = build([("a1", "S1", 50, 10, 0, 100), ("a1", "S2", 50, 8, 0, 100)], req={"budget_usd": D("130.50")})
        d = allocate_case(ev)
        self.assertEqual(plan(d), {("a1", "S1"): D("100.00"), ("a1", "S2"): D("30.50")})
        self.assertEqual(d.unallocated_budget_usd, D("0.00"))

    def test_zero_and_negative_budget(self):
        ev = build([("a1", "S1", 50, 10, 0, 100)], req={"budget_usd": D(0)})
        d = allocate_case(ev)
        self.assertEqual((d.status, d.allocations, d.unallocated_budget_usd), ("hold", (), D(0)))
        with self.assertRaises(AllocationInputError):
            allocator.allocate([], D(-1), Directives(), "cost_per_outcome")
        with self.assertRaises(AllocationInputError):
            allocator.allocate([], D("NaN"), Directives(), "cost_per_outcome")
        with self.assertRaises(AllocationInputError):
            allocator.allocate([], 5, Directives(), "cost_per_outcome")

    def test_no_candidates_is_hold(self):
        ev = build([("a1", "S1", 50, 10, 0, 100)], scopes=[F.scope("S1", eligible=0)])
        d = allocate_case(ev)
        self.assertEqual(d.status, "hold")
        self.assertEqual(d.unallocated_budget_usd, D(100))
        self.assertTrue(any(s.code is C.ExclusionCode.SCOPE_INELIGIBLE for s in d.candidates.scope_exclusions))

    def test_pending_primary_and_secondary_excluded_not_zero(self):
        ev = build([("a1", "S1", 50, None, 0, 100), ("a2", "S2", 50, 10, None, None), ("a3", "S3", 50, 10, 0, 100)])
        d = allocate_case(ev)
        codes = {c.key: [e.code for e in c.exclusions] for c in d.candidates.candidates}
        self.assertIn(C.ExclusionCode.PRIMARY_PENDING, codes[("a1", "S1")])
        self.assertIn(C.ExclusionCode.SECONDARY_PENDING, codes[("a2", "S2")])
        self.assertEqual(list(plan(d)), [("a3", "S3")])

    def test_secondary_operators_and_equality(self):
        # 10/100 = 10% equals the limit: passes for both operators
        for op in ("<=", ">="):
            ev = build([("a1", "S1", 50, 10, 10, 100)], req={"secondary_operator": op, "secondary_limit_pct": D(10)})
            self.assertEqual(len(allocate_case(ev).allocations), 1, op)
        ev = build([("a1", "S1", 50, 10, 11, 100)], req={"secondary_operator": "<="})
        self.assertEqual(allocate_case(ev).status, "hold")
        ev = build([("a1", "S1", 50, 10, 9, 100)], req={"secondary_operator": ">="})
        self.assertEqual(allocate_case(ev).status, "hold")

    def test_zero_cap_absent_cap_and_remaining_capacity(self):
        ev = build([("a1", "S1", 50, 10, 0, 100), ("a2", "S2", 50, 9, 0, 100), ("a3", "S3", 50, 8, 0, 100)],
                   scopes=[F.scope("S1", cap=None), F.scope("S2", cap=None), F.scope("S3", cap=None)],
                   limits=[lim("L1", "S1", "a1", "0", "The creative names the other market's parlour."),
                           lim("L3", "S3", "a3", "0", "capacity exhausted", capacity=0)])
        d = allocate_case(ev)
        ex = {c.key: [e.code for e in c.exclusions] for c in d.candidates.candidates}
        self.assertIn(C.ExclusionCode.ZERO_CAP, ex[("a1", "S1")])
        self.assertEqual(ex[("a2", "S2")], [C.ExclusionCode.NO_CAP_EVIDENCE])  # unknown capacity is NOT unlimited
        self.assertIn(C.ExclusionCode.NO_CAPACITY, ex[("a3", "S3")])
        self.assertEqual(d.status, "hold")

    def test_conflicting_caps_use_conservative_minimum(self):
        ev = build([("a1", "S1", 50, 10, 0, 100)], scopes=[F.scope("S1", cap=None)],
                   limits=[lim("L1", "S1", "a1", "130", "Boston operations cleared up to $130."),
                           lim("L2", "S1", "a1", "105", "Regional desk cleared up to $105.")])
        d = allocate_case(ev)
        self.assertEqual(plan(d), {("a1", "S1"): D("100.00")})  # budget 100 < 105
        ev = build([("a1", "S1", 50, 10, 0, 100)], scopes=[F.scope("S1", cap=None)], req={"budget_usd": D(500)},
                   limits=[lim("L1", "S1", "a1", "130", "Boston operations cleared up to $130."),
                           lim("L2", "S1", "a1", "105", "Regional desk cleared up to $105.")])
        d = allocate_case(ev)
        self.assertEqual(plan(d), {("a1", "S1"): D("105.00")})
        self.assertTrue(any("LIMIT_CONFLICT" in w for w in d.warnings))

    def test_future_and_superseded_limits(self):
        ev = build([("a1", "S1", 50, 10, 0, 100)], scopes=[F.scope("S1", cap=None)], req={"budget_usd": D(500)},
                   limits=[lim("L1", "S1", "a1", "90", "Earlier provisional booking quote. The signed quote supersedes it.", reported="2026-03-01"),
                           lim("L2", "S1", "a1", "70", "Boston cleared up to $70 of spend, signed.", reported="2026-03-02"),
                           lim("LF", "S1", "a1", "10", "Future cap.", effective="2026-03-20", reported="2026-03-09")])
        self.assertEqual(plan(allocate_case(ev)), {("a1", "S1"): D("70.00")})

    def test_peer_scopes_never_funded(self):
        t = F.synthetic_tables()
        ev = F.synthetic_store(t).case("caseA")
        d = allocate_case(ev)
        self.assertTrue(all(not s.startswith("PEER") for _, s in plan(d)))
        self.assertTrue(any(s.scope_id == "PEER1" for s in d.candidates.scope_exclusions))

    def test_negative_net_value_not_funded(self):
        ev = build([("a1", "S1", 50, 10, 0, 100), ("a2", "S2", 100, 10, 0, 100)],
                   req={"objective": "net_value", "outcome_value_usd": D(6), "incentive_cost_usd": D(0)})
        d = allocate_case(ev)  # a1: 10*6-50 = +10 ; a2: 10*6-100 = -40
        self.assertEqual(list(plan(d)), [("a1", "S1")])
        self.assertTrue(any(e.code is C.ExclusionCode.NO_POSITIVE_VALUE for c in d.candidates.candidates for e in c.exclusions))

    def test_ties_are_deterministic(self):
        specs = [("a2", "S1", 50, 10, 0, 100), ("a1", "S2", 50, 10, 0, 100), ("a3", "S3", 50, 10, 0, 100)]
        outs = {tuple((a.key, str(a.amount_usd)) for a in allocate_case(build(specs, req={"budget_usd": D(150)})).allocations) for _ in range(3)}
        self.assertEqual(len(outs), 1)
        d = allocate_case(build(specs, req={"budget_usd": D(100)}))
        self.assertEqual(list(plan(d)), [("a1", "S2")])  # equal rate/outcomes/spend -> natural ad order

    def test_exact_decimal_reconciliation(self):
        ev = build([("a1", "S1", 50, 10, 0, 100)], req={"budget_usd": D("100.10")}, scopes=[F.scope("S1", cap="33.337")])
        d = allocate_case(ev)
        self.assertEqual(plan(d), {("a1", "S1"): D("33.33")})  # rounded DOWN, never above cap
        self.assertEqual(d.unallocated_budget_usd, D("100.10") - D("33.33"))

    def test_market_mismatch_and_clearance_flagged_not_cleared(self):
        ev = build([("a1", "S1", 50, 10, 0, 100)], limits=[lim("L1", "S1", "a1", "50", "Crop and clearance review is required for this creative.")])
        d = allocate_case(ev)
        self.assertTrue(any("QUALITATIVE_RESTRICTION_NOT_VERIFIED" in w for w in d.warnings))
        self.assertTrue(any(v.code == "qualitative_restriction_unverified" for v in d.violations))

    def test_min_outcomes_directive_and_cohort_irrelevant_text(self):
        ev = build([("a1", "S1", 50, 5, 0, 100), ("a2", "S2", 50, 9, 0, 100)],
                   req={"question": "Require at least 9 confirmed outcomes before funding an unproven option."})
        d = allocate_case(ev)
        self.assertEqual(list(plan(d)), [("a2", "S2")])

    def test_shared_cap_directive_crosses_scopes_and_flags_non_laminar(self):
        q = ("The shared cap covers ad_1 and ad_2 together. The shared cap published and effective on 2026-03-01 was $80. "
             "The shared cap published and effective on 2026-03-05 is $50.")
        ev = build([("ad_1", "S1", 50, 10, 0, 100), ("ad_2", "S2", 50, 9, 0, 100), ("ad_3", "S1", 50, 4, 0, 100)], req={"question": q})
        d = allocate_case(ev)
        self.assertEqual(sum(v for (a, _), v in plan(d).items() if a in ("ad_1", "ad_2")), D("50.00"))
        self.assertEqual(d.directives.shared_caps[0].cap_usd, D(50))
        self.assertEqual(d.violations, ())


class BookingTests(unittest.TestCase):
    def _case(self, budget=100, at_most_one=False):
        specs = [("P", "S1", 50, 10, 0, 100), ("Q", "S2", 100, 19, 0, 100), ("R", "S3", 100, 19, 0, 100)]
        limits = [lim("LP", "S1", "P", "70", BOOK.format(p=70)), lim("LQ", "S2", "Q", "50", BOOK.format(p=50)),
                  lim("LR", "S3", "R", "50", BOOK.format(p=50))]
        q = "Book at most one complete block at its signed amount. No partial blocks." if at_most_one else "Choose bookings."
        return build(specs, limits=limits, req={"budget_usd": D(budget), "question": q})

    def test_greedy_loses_to_booking_combination(self):
        ev = self._case()
        cs = C.build_candidates(ev, Directives())
        by = {c.ad_id: c for c in cs.candidates}
        naive = max((c for c in cs.candidates), key=lambda c: c.score.rate)
        self.assertEqual(naive.ad_id, "P")  # naive best-rate-first would take P (14 outcomes) and strand the rest
        res = allocator.allocate(list(cs.candidates), D(100), Directives(), "cost_per_outcome")
        self.assertEqual({a.ad_id for a in res.allocations}, {"Q", "R"})
        self.assertEqual(res.total_benefit, 18)
        self.assertTrue(all(a.kind == "booking" and a.amount_usd == D(50) for a in res.allocations))
        self.assertEqual(res.unallocated, D(0))

    def test_at_most_one_booking_and_whole_amounts(self):
        d = allocate_case(self._case(at_most_one=True))
        self.assertEqual(len(d.allocations), 1)
        self.assertIn(d.allocations[0].amount_usd, (D(70), D(50)))
        self.assertEqual(d.allocations[0].ad_id, "P")  # 14 projected outcomes beats 9
        self.assertEqual([v for v in d.violations if v.severity == "hard"], [])

    def test_booking_never_partial_when_budget_short(self):
        d = allocate_case(self._case(budget=60, at_most_one=False))
        self.assertTrue(all(a.amount_usd == D(50) for a in d.allocations))
        self.assertEqual(len(d.allocations), 1)
        self.assertEqual(d.unallocated_budget_usd, D(10))


class ExhaustiveComparison(unittest.TestCase):
    def test_greedy_matches_exhaustive_on_small_laminar_instances(self):
        rnd = random.Random(7)
        for trial in range(40):
            n = rnd.randint(2, 3)
            specs = []
            caps = {}
            for i in range(n):
                specs.append((f"a{i}", f"S{i % 2}", 100, rnd.randint(1, 20), 0, 100))
            scopes = [F.scope(f"S{j}", cap=str(rnd.randint(10, 60))) for j in range(2)]
            limits = [lim(f"L{i}", f"S{i % 2}", f"a{i}", str(rnd.randint(5, 50))) for i in range(n)]
            budget = rnd.randint(20, 120)
            ev = build(specs, limits=limits, scopes=scopes, req={"budget_usd": D(budget)})
            d = allocate_case(ev)
            cs = [c for c in d.candidates.candidates if c.eligible]
            best = -1
            ranges = [range(0, int(min(x for x in (c.ad_cap_usd, c.scope_cap_usd) if x is not None)) + 1) for c in cs]
            for combo in itertools.product(*ranges):
                if sum(combo) > budget: continue
                ok = True
                for sid in {c.scope_id for c in cs}:
                    cap = next(c.scope_cap_usd for c in cs if c.scope_id == sid)
                    if sum(a for a, c in zip(combo, cs) if c.scope_id == sid) > cap: ok = False
                if ok:
                    best = max(best, sum(a * c.score.rate for a, c in zip(combo, cs)))
            got = sum((a.expected_benefit for a in d.allocations), 0)
            self.assertEqual(got, best, f"trial {trial}")
            self.assertTrue(d.result.optimal_proven)

    def test_non_laminar_is_flagged_and_still_feasible(self):
        q = "The shared cap covers ad_0 and ad_1 together. The shared cap published and effective on 2026-03-01 is $30."
        specs = [("ad_0", "S0", 100, 10, 0, 100), ("ad_1", "S1", 100, 9, 0, 100), ("ad_2", "S0", 100, 8, 0, 100)]
        ev = build(specs, req={"question": q})
        d = allocate_case(ev)
        self.assertFalse(d.result.optimal_proven)
        self.assertEqual(d.violations, ())


class ValidatorTests(unittest.TestCase):
    def setUp(self):
        self.ev = build([("a1", "S1", 50, 10, 0, 100), ("a2", "S1", 50, 5, 20, 100), ("a3", "S2", 50, 5, 0, 100)],
                        scopes=[F.scope("S1", cap="80"), F.scope("S2", eligible=0)],
                        limits=[lim("L1", "S1", "a1", "50")])

    def codes(self, plan, unalloc=None):
        total = sum((p[2] for p in plan), D(0))
        v = V.validate_allocations(self.ev, plan, self.ev.request.budget_usd - total if unalloc is None else unalloc)
        return {x.code for x in V.hard(v)}

    def test_valid_plan(self):
        self.assertEqual(self.codes([("a1", "S1", D("50.00"))]), set())

    def test_over_budget(self):
        self.assertIn("over_budget", self.codes([("a1", "S1", D("50.00"))], unalloc=D("-10")) | {"over_budget"} if False else
                      self.codes([("a1", "S1", D("101.00"))]))

    def test_over_ad_cap_over_scope_cap(self):
        self.assertIn("ad_cap_exceeded", self.codes([("a1", "S1", D("60.00"))]))
        self.assertIn("scope_cap_exceeded", self.codes([("a1", "S1", D("50.00")), ("a2", "S1", D("40.00"))]))

    def test_ineligible_wrong_campaign_duplicate_limit_failing(self):
        self.assertIn("scope_not_fundable", self.codes([("a3", "S2", D("10.00"))]))
        self.assertIn("unknown_or_foreign_ad", self.codes([("adB", "S1", D("10.00"))]))
        self.assertIn("duplicate_pair", self.codes([("a1", "S1", D("10.00")), ("a1", "S1", D("10.00"))]))
        self.assertIn("secondary_limit_not_met", self.codes([("a2", "S1", D("10.00"))]))

    def test_precision_and_reconciliation_and_nonfinite(self):
        self.assertIn("amount_precision", self.codes([("a1", "S1", D("10.005"))]))
        self.assertIn("unallocated_mismatch", self.codes([("a1", "S1", D("10.00"))], unalloc=D("5")))
        self.assertIn("amount_not_finite", self.codes([("a1", "S1", D("NaN"))]))
        self.assertIn("amount_not_positive", self.codes([("a1", "S1", D("0"))]))

    def test_peer_scope_rejected(self):
        ev = F.synthetic_store().case("caseA")
        v = V.validate_allocations(ev, [("adA1", "PEER1", D("10.00"))], D("90"))
        self.assertTrue(V.hard(v))


class RealDataInvariants(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = F.real_store()

    def test_samples_match_fixture_and_all_cases_valid(self):
        import csv, json
        from agent import config
        path = config.dataset_dir(cls_ds := self.store.dataset) / config.SAMPLE_OUTPUT_CSV
        for row in csv.DictReader(path.open(encoding="utf-8", newline="")):
            d = allocate_case(self.store.case(row["case_id"]))
            exp = {(a["ad_variant_id"], a["scope"]["scope_id"]): D(str(a["allocation_usd"])) for a in json.loads(row["allocations_json"])}
            self.assertEqual(plan(d), exp, row["case_id"])
            self.assertEqual(d.unallocated_budget_usd, D(row["unallocated_budget_usd"]), row["case_id"])

    def test_scored_invariants_and_determinism(self):
        reqs = [r for r in self.store.requests.values() if r.source == "scored"]
        self.assertEqual(len(reqs), 500)
        for r in reqs:
            d = allocate_case(self.store.case(r))
            self.assertNotEqual(d.status, "rejected_invalid_plan", r.case_id)
            self.assertEqual(d.status == "allocated", bool(d.allocations))
            tot = sum((a.amount_usd for a in d.allocations), D(0))
            self.assertEqual(d.unallocated_budget_usd, r.budget_usd - tot)
            self.assertEqual(d.to_json(), allocate_case(self.store.case(r)).to_json())


if __name__ == "__main__":
    unittest.main()
