"""Integration checks of the Store against the real dataset (read-only)."""
from __future__ import annotations

import sqlite3
import unittest
from collections import Counter
from pathlib import Path

from agent import config
from agent.reconcile import reconcile_samples, summarize
from agent.store import REQUIRED_COLUMNS, Store, inspect_schema, parse_media_paths
from tests import fixtures as F


class RealStoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = F.real_store()
        cls.ds = config.dataset_dir()

    def test_schema_matches_expectation_and_declares_no_foreign_keys(self):
        schema = inspect_schema(self.ds)
        for table, cols in REQUIRED_COLUMNS.items():
            self.assertEqual({c["name"] for c in schema[table]["columns"]} >= set(cols), True, table)
            self.assertEqual(schema[table]["foreign_keys"], [], table)  # joins are by convention only
        self.assertEqual({t: s["rows"] for t, s in schema.items()},
                         {"ads": 221, "case_scopes": 1239, "delivery_report": 2155, "outcome_reports": 4571,
                          "secondary_reports": 2193, "ad_limits": 792, "ab_tests": 210, "video_segment_metrics": 594})

    def test_all_rows_loaded(self):
        s = self.store
        self.assertEqual((len(s.tables.ads), len(s.tables.scopes), len(s.tables.deliveries), len(s.tables.outcomes),
                          len(s.tables.secondary), len(s.tables.limits), len(s.tables.ab_rows), len(s.tables.video)),
                         (221, 1239, 2155, 4571, 2193, 792, 210, 594))

    def test_databases_are_read_only(self):
        conn = sqlite3.connect(f"{(self.ds / 'ads.sqlite').as_uri()}?mode=ro", uri=True)
        with self.assertRaises(sqlite3.OperationalError):
            conn.execute("DELETE FROM ads")
        conn.close()

    def test_requests_parse_exactly(self):
        by_src = Counter(r.source for r in self.store.requests.values())
        self.assertEqual(by_src, {"sample": 37, "scored": 500})
        self.assertEqual(len(self.store.requests), 537)
        for r in self.store.requests.values():
            self.assertIn(r.secondary_operator, ("<=", ">="))
            self.assertLessEqual(r.as_of, r.decision_deadline)
        r = self.store.requests["case_01"]
        self.assertEqual(str(r.budget_usd), "180.0")
        self.assertEqual(r.as_of.isoformat(), "2026-06-05")

    def test_every_case_loads_with_brief_scopes_and_resolvable_events(self):
        deliveries_events = {(o.delivery_id, o.event) for o in self.store.tables.outcomes}
        sec_metrics = {(o.delivery_id, o.metric) for o in self.store.tables.secondary}
        unresolved = []
        for r in self.store.requests.values():
            ev = self.store.case(r)
            self.assertEqual(ev.brief().campaign_id, r.campaign_id)
            self.assertTrue(ev.fundable_scope_ids() or ev.scope_views(), r.case_id)
            dids = {d.delivery_id for d in ev.deliveries()}
            if not any((d, r.success_event) in deliveries_events for d in dids):
                unresolved.append((r.case_id, "success_event"))
            if not any((d, r.secondary_metric) in sec_metrics for d in dids):
                unresolved.append((r.case_id, "secondary_metric"))
        self.assertEqual(unresolved, [], "cases whose success_event / secondary_metric have no report at all")

    def test_briefs_are_keyed_by_embedded_campaign_id(self):
        self.assertEqual(len(self.store.briefs), 30)
        b = self.store.briefs["campaign_23"]
        self.assertEqual(b.path, "campaign_briefs/stripe.md")
        self.assertEqual(str(b.total_budget_usd), "620")
        self.assertEqual(str(b.testing_allowance_usd), "310")
        self.assertTrue(all(b.primary_metric and b.qualifying_outcome for b in self.store.briefs.values()))

    def test_ads_missing_copy_text_only_and_multi_media(self):
        ads = self.store.ads
        self.assertEqual(sorted(a.ad_id for a in ads.values() if a.ad_copy is None), ["ad_115", "ad_116", "ad_36"])
        self.assertEqual(sorted(a.ad_id for a in ads.values() if a.text_only),
                         sorted(["ad_12", "ad_58", "ad_59", "ad_60", "ad_61", "ad_62", "ad_162", "ad_163"]))
        self.assertTrue(any(len(a.media_paths) > 1 for a in ads.values()))
        self.assertEqual(parse_media_paths("a.jpg\nb.jpg\n"), ("a.jpg", "b.jpg"))
        self.assertEqual(parse_media_paths(""), ())

    def test_media_paths_stay_in_dataset_root_and_exist(self):
        for ad in self.store.ads.values():
            for p in self.store.resolve_media(ad):
                self.assertIn(self.ds.resolve(), p.parents)
        self.assertEqual(self.store.missing_media(), [])

    def test_media_path_traversal_is_rejected(self):
        t = F.synthetic_tables()
        t.ads.append(F.ad("evil", media=["../../secret.txt"]))
        s = Store(t, dataset=self.ds)
        with self.assertRaises(ValueError):
            s.resolve_media(s.ads["evil"])

    def test_peer_scopes_are_attached_by_campaign_and_never_fundable(self):
        n = sum(len(v) for v in self.store.peer_scopes_by_campaign.values())
        self.assertEqual(n, 45)
        for cid, scopes in self.store.peer_scopes_by_campaign.items():
            for sc in scopes:
                self.assertIsNone(sc.case_id)

    def test_duplicate_looking_deliveries_all_retained(self):
        groups = Counter((d.ad_id, d.scope_id, d.delivery_date) for d in self.store.tables.deliveries)
        dups = [k for k, v in groups.items() if v > 1]
        self.assertEqual(len(dups), 10)  # distinct delivery ids on same ad/scope/date; none are dropped
        self.assertEqual(len(self.store.deliveries), 2155)

    def test_paths_independent_of_cwd(self):
        import os
        old = os.getcwd()
        try:
            os.chdir(os.path.dirname(os.path.abspath(__file__)))
            self.assertEqual(Store.from_dataset(load_requests_csv=False).dataset, self.ds)
        finally:
            os.chdir(old)

    def test_sample_metric_reconciliation(self):
        sm = summarize(reconcile_samples(self.store))
        self.assertEqual(sm["cases"], 37)
        self.assertEqual(sm["unverifiable"], 0)
        self.assertEqual(sm["mismatch"], 0, sm["by_field"])
        self.assertEqual(sm["match"], sm["total"])


if __name__ == "__main__":
    unittest.main()
