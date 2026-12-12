"""Peer benchmarks (analysis only; peer scopes are never funding candidates).

A peer result is called comparable only when ALL of these are verifiable from visible records:
  event      the peer reports outcomes for the request's success_event (same definition label)
  audience   peer scope audience text equals a client funding scope's audience
  language   same language setting
  placement  same platform and channel
  window     same secondary-metric review window (days)
Anything unverifiable or different is listed as a mismatch and the peer numbers are shown as context, not as a benchmark.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from . import metrics
from .evidence import CaseEvidence
from .records import ScopeKind


@dataclass(frozen=True)
class PeerBenchmark:
    peer_ad_id: str
    peer_scope_id: str
    client_scope_id: Optional[str]
    criteria: dict
    comparable: bool
    mismatches: tuple[str, ...]
    primary: dict
    secondary: dict
    source_ids: tuple[str, ...]

    def to_json(self) -> dict:
        return {"peer_ad_id": self.peer_ad_id, "peer_scope_id": self.peer_scope_id, "client_scope_id": self.client_scope_id,
                "criteria": self.criteria, "comparable": self.comparable, "mismatches": list(self.mismatches),
                "peer_primary": self.primary, "peer_secondary": self.secondary, "source_ids": list(self.source_ids),
                "use": "benchmark" if self.comparable else "idea_only_not_a_benchmark"}


def peer_benchmarks(ev: CaseEvidence) -> list[PeerBenchmark]:
    req = ev.request
    clients = [v.scope for v in ev.scope_views(ScopeKind.FUNDING) if v.fundable]
    client_windows = {w for sc in clients for o in ev.request_secondary(scope_id=sc.scope_id) for w in [o.window_days]
                      if w is not None}
    out: list[PeerBenchmark] = []
    for pv in ev.scope_views(ScopeKind.PEER):
        ps = pv.scope
        for ad_id in sorted({d.ad_id for d in ev.deliveries(scope_id=ps.scope_id)}):
            if ev.ad(ad_id).ad_source != "peer":
                continue
            g = metrics.evaluate_group(ev, ad_id=ad_id, scope_id=ps.scope_id)
            evs = {o.event for o in ev.outcomes(scope_id=ps.scope_id, ad_id=ad_id)}
            best = None
            for cs in clients or [None]:
                crit = {
                    "event": req.success_event in evs,
                    "audience": bool(cs and cs.audience == ps.audience),
                    "language": bool(cs and cs.language == ps.language),
                    "placement": bool(cs and cs.platform == ps.platform and cs.channel == ps.channel),
                    "window": bool(g.secondary.window_days and set(g.secondary.window_days) <= client_windows),
                }
                score = sum(crit.values())
                if best is None or score > best[0]:
                    best = (score, cs, crit)
            _, cs, crit = best
            mism = tuple(k for k, v in crit.items() if not v)
            if not clients:
                mism = mism + ("no_client_funding_scope",)
            out.append(PeerBenchmark(ad_id, ps.scope_id, cs.scope_id if cs else None, crit, not mism, mism,
                                     g.primary.to_json(), g.secondary.to_json(),
                                     tuple(dict.fromkeys(g.primary.source_ids + g.secondary.source_ids + g.delivery_ids))))
    return out
