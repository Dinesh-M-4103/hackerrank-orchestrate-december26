"""Independent raw-evidence reader for the evaluator.

Deliberately does NOT import anything from `agent/`: it opens the SQLite files read-only with its own SQL and applies its own
as_of / latest-revision logic, so a defect shared with the agent's evidence layer can be detected.
"""
from __future__ import annotations

import csv
import sqlite3
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any, Optional


class Raw:
    def __init__(self, dataset: Path):
        self.dataset = Path(dataset)

        def conn(name: str) -> sqlite3.Connection:
            c = sqlite3.connect(f"file:{(self.dataset / (name + '.sqlite')).as_posix()}?mode=ro", uri=True)
            c.row_factory = sqlite3.Row
            return c

        self.ads = {r["ad_id"]: dict(r) for r in conn("ads").execute("select * from ads")}
        self.scopes = {r["scope_id"]: dict(r) for r in conn("case_scopes").execute("select * from case_scopes")}
        self.deliveries = {r["delivery_id"]: dict(r) for r in conn("delivery_report").execute("select * from delivery_report")}
        self.outcomes = [dict(r) for r in conn("outcome_reports").execute("select * from outcome_reports")]
        self.secondary = [dict(r) for r in conn("secondary_reports").execute("select * from secondary_reports")]
        self.limits = [dict(r) for r in conn("ad_limits").execute("select * from ad_limits")]
        self.ab = [dict(r) for r in conn("ab_tests").execute("select * from ab_tests")]
        self.segments = [dict(r) for r in conn("video_segment_metrics").execute("select * from video_segment_metrics")]
        self.by_delivery: dict[tuple, list[dict]] = {}
        for d in self.deliveries.values():
            self.by_delivery.setdefault((d["scope_id"], d["ad_id"]), []).append(d)
        # id -> (table, row)
        self.ids: dict[str, tuple[str, dict]] = {}
        for t, rows, k in (("ads", self.ads.values(), "ad_id"), ("case_scopes", self.scopes.values(), "scope_id"),
                           ("delivery_report", self.deliveries.values(), "delivery_id"),
                           ("outcome_reports", self.outcomes, "report_id"), ("secondary_reports", self.secondary, "report_id"),
                           ("ad_limits", self.limits, "limit_id"), ("video_segment_metrics", self.segments, "segment_report_id")):
            for r in rows:
                self.ids[r[k]] = (t, r)
        self.ab_by_id: dict[str, list[dict]] = {}
        for r in self.ab:
            self.ab_by_id.setdefault(r["comparison_id"], []).append(r)
        self.requests = {}
        for name in ("marketing_requests.csv", "sample_marketing_requests.csv"):
            p = self.dataset / name
            if p.is_file():
                with p.open(encoding="utf-8", newline="") as f:
                    for r in csv.DictReader(f):
                        self.requests[r["case_id"]] = r
        self.brief_ids = set()
        bd = self.dataset / "campaign_briefs"
        if bd.is_dir():
            for p in bd.glob("*.md"):
                import re
                self.brief_ids |= set(re.findall(r"\bcampaign_\d+\b", p.read_text(encoding="utf-8")))

    # ---- case scope helpers
    def campaign_ads(self, campaign: str) -> set[str]:
        return {a for a, r in self.ads.items() if r["campaign_id"] == campaign}

    def case_scope_ids(self, case_id: str) -> set[str]:
        return {s for s, r in self.scopes.items() if r["case_id"] == case_id}

    def peer_scope_ids(self, campaign: str) -> set[str]:
        """Scopes with no case that only ever delivered peer ads of this campaign (analysis-only)."""
        out = set()
        for s, r in self.scopes.items():
            if r["case_id"] is not None:
                continue
            ds = [d for (sc, _), L in self.by_delivery.items() if sc == s for d in L]
            if ds and all(self.ads.get(d["ad_id"], {}).get("ad_source") == "peer" and self.ads[d["ad_id"]]["campaign_id"] == campaign for d in ds):
                out.add(s)
        return out

    # ---- temporal evidence
    def visible_deliveries(self, scope_id: str, ad_id: str, as_of: str) -> list[dict]:
        return sorted((d for d in self.by_delivery.get((scope_id, ad_id), []) if d["delivery_date"] <= as_of), key=lambda d: d["delivery_id"])

    def latest_outcome(self, delivery_id: str, event: str, as_of: str) -> Optional[dict]:
        c = [r for r in self.outcomes if r["delivery_id"] == delivery_id and r["event"] == event and r["stage"] == "outcome" and r["reported_on"] <= as_of]
        return max(c, key=lambda r: (r["reported_on"], r["report_id"])) if c else None

    def latest_secondary(self, delivery_id: str, metric: str, as_of: str) -> Optional[dict]:
        c = [r for r in self.secondary if r["delivery_id"] == delivery_id and r["metric"] == metric and r["reported_on"] <= as_of]
        return max(c, key=lambda r: (r["reported_on"], r["report_id"])) if c else None

    def visible_limits(self, scope_id: str, ad_id: str, as_of: str) -> list[dict]:
        return [r for r in self.limits if r["scope_id"] == scope_id and r["ad_id"] == ad_id and r["reported_on"] <= as_of and r["effective_on"] <= as_of]

    # ---- recomputation of one (ad, scope) pair
    def pair_metrics(self, scope_id: str, ad_id: str, req: dict) -> dict[str, Any]:
        as_of = req["as_of"]
        ds = self.visible_deliveries(scope_id, ad_id, as_of)
        spend = sum((Decimal(str(d["spend_usd"])) for d in ds), Decimal(0))
        out: dict[str, Any] = {"deliveries": [d["delivery_id"] for d in ds], "spend": spend}
        # primary
        counts, pend, missing = [], 0, 0
        for d in ds:
            r = self.latest_outcome(d["delivery_id"], req["success_event"], as_of)
            if r is None:
                missing += 1
            elif r["count"] is None:
                pend += 1
            else:
                counts.append(r["count"])
        out["primary_status"] = "unavailable" if not ds or missing and not counts and not pend else ("pending" if pend else ("unavailable" if missing else "confirmed"))
        out["count"] = sum(counts) if out["primary_status"] == "confirmed" else None
        # secondary
        nums, dens, spend_pend, smiss = 0, 0, 0, 0
        for d in ds:
            r = self.latest_secondary(d["delivery_id"], req["secondary_metric"], as_of)
            if r is None:
                smiss += 1
            elif r["numerator"] is None:
                spend_pend += 1
            else:
                nums += r["numerator"]; dens += r["denominator"]
        out["secondary_status"] = "unavailable" if not ds or smiss and not spend_pend and not dens else ("pending" if spend_pend else ("unavailable" if smiss else "confirmed"))
        out["num"], out["den"] = (nums, dens) if out["secondary_status"] == "confirmed" else (None, None)
        lim = req.get("secondary_limit_pct")
        out["meets"] = None
        if out["secondary_status"] == "confirmed" and out["den"] and lim not in (None, ""):
            rate = Fraction(out["num"], out["den"]) * 100
            L = Fraction(Decimal(str(lim)))
            out["rate_pct"] = rate
            out["meets"] = rate <= L if req["secondary_operator"] == "<=" else rate >= L
        return out
