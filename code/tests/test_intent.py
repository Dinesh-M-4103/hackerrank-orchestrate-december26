from __future__ import annotations

import unittest
from datetime import date
from decimal import Decimal

from agent.intent import parse_intent, intent_for_case
from tests import fixtures as F


class IntentUnitTests(unittest.TestCase):
    def test_spans_reproduce_original_text(self):
        q = "Divide the $180 using the completed Boston comparison. Then propose a single opening-shot test with a timestamp."
        it = parse_intent(q)
        for m in it.matches:
            self.assertEqual(q[m.start:m.end], m.text)

    def test_core_categories_and_entities(self):
        q = ("Divide the $180 using the completed Boston comparison and the Seattle reports. Count one first paid app order "
             "per new customer. A useful comparison requires at least $24 of media per arm. Report by Jan 28 within 3 days.")
        it = parse_intent(q, as_of=date(2026, 1, 17), regions=["Boston", "Seattle", "Denver"])
        for c in ("allocate_budget", "completed_comparison", "count_definition", "test_cost_terms", "timing_deadline"):
            self.assertIn(c, it.categories)
        self.assertEqual([m.amount for m in it.money], [Decimal(180), Decimal(24)])
        self.assertEqual(it.regions_mentioned, ("Boston", "Seattle"))
        self.assertIn(date(2026, 1, 28), it.dates)
        self.assertIn("3 day", it.windows)

    def test_unknown_sentences_are_reported_not_ignored(self):
        it = parse_intent("Zork quux blorp.")
        self.assertEqual(it.unknown_sentences, (0,))
        self.assertFalse(it.fully_recognised)

    def test_closed_wording_without_region_is_flagged_ambiguous(self):
        it = parse_intent("The buy has ended.", regions=["Boston"])
        self.assertTrue(any("closed_or_assigned" in a for a in it.ambiguous))
        it2 = parse_intent("Boston is closed for this buy.", regions=["Boston"])
        self.assertEqual(it2.closed_hints, ("s0: Boston",))

    def test_peer_requests_are_flagged_for_comparability_check(self):
        self.assertTrue(any("peer" in a for a in parse_intent("Use one idea from the peer creative.").ambiguous))

    def test_deterministic(self):
        q = "Propose one follow-up A/B test. Keep the Seattle audience fixed."
        self.assertEqual(parse_intent(q), parse_intent(q))


class IntentCorpusTests(unittest.TestCase):
    def test_all_537_questions_parse_and_structured_fields_are_untouched(self):
        store = F.real_store()
        self.assertEqual(len(store.requests), 537)
        recognised = 0
        for r in store.requests.values():
            it = intent_for_case(store.case(r))
            self.assertEqual(it.question, r.question)  # original text preserved
            self.assertTrue(it.sentences)
            recognised += it.fully_recognised
        # coverage = recognised patterns, not semantic accuracy; guard against regressions only
        self.assertGreaterEqual(recognised, 500)


if __name__ == "__main__":
    unittest.main()
