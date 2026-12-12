"""Synthetic fixtures (no database files are touched or written) and a lazily loaded real Store."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Optional

from agent.records import (AbRow, Ad, AdLimit, Brief, Delivery, OutcomeReport, Request, Scope, SecondaryReport,
                           VideoSegment)
from agent.store import Store, Tables

D = date.fromisoformat
AS_OF = D("2026-03-10")

_REAL: Optional[Store] = None


def real_store() -> Store:
    global _REAL
    if _REAL is None:
        _REAL = Store.from_dataset()
    return _REAL


def request(**kw) -> Request:
    base = dict(case_id="caseA", campaign_id="C1", question="Fund the best ad.", as_of=AS_OF,
                decision_deadline=D("2026-03-13"), budget_usd=Decimal("100"), objective="cost_per_outcome",
                success_event="order", outcome_value_usd=None, incentive_cost_usd=None,
                secondary_metric="fail_rate", secondary_operator="<=", secondary_limit_pct=Decimal("10"),
                source="scored")
    base.update(kw)
    return Request(**base)


def scope(sid, case_id="caseA", eligible=1, cap="100", region="Boston", **kw) -> Scope:
    return Scope(sid, case_id, "US", region, "adults", "Facebook", "facebook_feed", "mobile", "iOS", "en", "18+",
                 eligible, Decimal(cap) if cap is not None else None)


def ad(aid, campaign="C1", source="campaign", media=(), copy="copy") -> Ad:
    return Ad(aid, campaign, copy, "Shop now", tuple(media), source, "Brand")


def delivery(did, sid, aid, day="2026-03-01", spend="50", impressions=1000) -> Delivery:
    return Delivery(did, sid, D(day), impressions, 10, 20, None, Decimal(spend), aid)


def outcome(rid, did, count, reported, settles=None, event="order", stage="outcome") -> OutcomeReport:
    return OutcomeReport(rid, did, event, stage, count, D(reported), D(settles) if settles else None, None)


def secondary(rid, did, num, den, reported, settles=None, metric="fail_rate", window=7) -> SecondaryReport:
    return SecondaryReport(rid, did, metric, num, den, window, D(reported), D(settles) if settles else None)


def limit(lid, sid, aid, cap, reason, effective="2026-03-01", reported="2026-03-01", capacity=None) -> AdLimit:
    return AdLimit(lid, sid, aid, Decimal(cap) if cap is not None else None, capacity, D(effective), D(reported), reason)


def brief(cid="C1") -> Brief:
    return Brief(cid, "Brand", f"campaign_briefs/{cid}.md", "goal", "primary", "qualifying", Decimal("500"), Decimal("200"),
                 "in 3 days", "text")


def synthetic_tables() -> Tables:
    t = Tables()
    t.ads = [ad("adA1"), ad("adA2", media=["media/x/a.jpg", "media/x/b.jpg"]), ad("adP", source="peer"),
             ad("adB", campaign="C2"), ad("adNoCopy", copy=None)]
    t.scopes = [scope("S1"), scope("S2", eligible=0, cap=None), scope("S3", cap=None),
                scope("SB", case_id="caseB"), scope("PEER1", case_id=None, eligible=None, cap=None, region="Boston")]
    t.deliveries = [
        delivery("d1", "S1", "adA1", "2026-03-01", "50"),
        delivery("d2", "S1", "adA1", "2026-03-02", "50"),  # same ad+scope, different delivery id (legitimate)
        delivery("d3", "S1", "adA2", "2026-03-10", "40"),  # exactly on as_of
        delivery("d4", "S1", "adA2", "2026-03-11", "40"),  # after as_of
        delivery("d5", "S2", "adA1", "2026-03-01", "30"),
        delivery("dB", "SB", "adB", "2026-03-01", "70"),
        delivery("dP", "PEER1", "adP", "2026-03-01", "20"),
    ]
    t.outcomes = [
        outcome("o1a", "d1", 5, "2026-03-05"),
        outcome("o1b", "d1", 8, "2026-03-09"),  # later visible revision supersedes o1a (not summed)
        outcome("o1c", "d1", 99, "2026-03-11"),  # future revision: must never be visible
        outcome("o2", "d2", None, "2026-03-05", settles="2026-03-08"),  # pending, settle date already passed
        outcome("o3", "d3", 0, "2026-03-10"),  # measured zero, reported exactly on as_of
        outcome("o5", "d5", 4, "2026-03-05"),
        outcome("o1f", "d1", 120, "2026-03-04", event="clicks_in", stage="funnel"),
    ]
    t.secondary = [
        secondary("s1", "d1", 1, 20, "2026-03-05"),
        secondary("s2", "d2", None, None, "2026-03-05", settles="2026-03-12"),
        secondary("s3", "d3", 0, 0, "2026-03-10"),  # zero denominator
        secondary("s1b", "d1", 3, 30, "2026-03-12"),  # future
    ]
    t.limits = [
        limit("L1", "S1", "adA1", "60", "Placement approval for this variant and segment."),
        limit("LF", "S1", "adA2", "50", "Future clearance.", effective="2026-03-15", reported="2026-03-09"),
        limit("LR", "S1", "adA2", "45", "Not yet reported.", effective="2026-03-09", reported="2026-03-11"),
    ]
    t.ab_rows = [
        AbRow("ab1", "arm_01", "d1", "random", "video vs text", "copy", D("2026-03-09")),
        AbRow("ab1", "arm_02", "d2", "random", "video vs text", "copy", D("2026-03-09")),
        AbRow("ab2", "arm_01", "d4", "random", "x", "y", D("2026-03-09")),  # delivery d4 is after as_of
        AbRow("ab3", "arm_01", "dB", "random", "x", "y", D("2026-03-09")),  # other case
    ]
    t.video = [
        VideoSegment("v1", "d3", 0, 3000, 1000, 600, 10, D("2026-03-10")),
        VideoSegment("v2", "d3", 3000, 4000, 600, 500, 30, D("2026-03-11")),  # future
    ]
    t.briefs = [brief("C1"), brief("C2")]
    t.requests = [request(), request(case_id="caseB", campaign_id="C2")]
    return t


def synthetic_store(tables: Optional[Tables] = None) -> Store:
    return Store(tables or synthetic_tables())
