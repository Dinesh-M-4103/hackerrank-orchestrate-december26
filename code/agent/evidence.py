"""Case-bound evidence view: the ONLY place where `as_of` and campaign boundaries are enforced.

Rules (see docs/project/DATA_AUDIT.md and PHASE_02_VALIDATION.md):
* as_of is INCLUSIVE: a record dated exactly `as_of` is visible (verified on sample case_01, whose cited
  ad-limit_01 has effective_on == reported_on == as_of).
* delivery rows: visible if delivery_date <= as_of.
* outcome / secondary / video / A-B rows: visible if reported_on <= as_of.
* ad limits: visible (applicable) if reported_on <= as_of AND effective_on <= as_of. Limits reported by as_of but
  effective later are exposed only as `announced` (known, not applicable).
* Revisions: per logical key the LATEST visible report is current; earlier visible reports are kept as history
  and never summed. Keys are (delivery_id, event) and (delivery_id, metric). Ties cannot occur for outcome /
  secondary (UNIQUE(delivery_id,event|metric,reported_on)).
* A report with a NULL count / numerator is PENDING; passing its `settles_on` date does not turn it into a
  measurement (a flag is raised instead). NULL is never coerced to 0.
* decision_deadline is never used for visibility.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Iterable, Optional

from .records import (
    AbRow,
    Ad,
    AdLimit,
    Brief,
    CrossCaseAccessError,
    Delivery,
    EvidenceError,
    MetricStatus,
    OutcomeReport,
    Request,
    Scope,
    ScopeKind,
    ScopeView,
    SecondaryReport,
    UnknownRecordError,
    VideoSegment,
)
from .store import Store


class NotVisibleError(EvidenceError):
    """The record exists but is not visible at the case's as_of (deliberately uninformative)."""


@dataclass(frozen=True)
class OutcomeObservation:
    delivery_id: str
    event: str
    stage: str
    status: MetricStatus  # CONFIRMED (count present), PENDING (count NULL + settles_on), UNAVAILABLE (count NULL, no settles_on)
    count: Optional[int]
    report: OutcomeReport  # current (latest visible) revision
    revisions: tuple[OutcomeReport, ...]  # every visible revision, ascending reported_on (includes current)
    settle_date_passed_unreported: bool  # settles_on <= as_of but no newer report visible

    @property
    def source_id(self) -> str:
        return self.report.report_id


@dataclass(frozen=True)
class SecondaryObservation:
    delivery_id: str
    metric: str
    status: MetricStatus
    numerator: Optional[int]
    denominator: Optional[int]
    window_days: int
    report: SecondaryReport
    revisions: tuple[SecondaryReport, ...]
    settle_date_passed_unreported: bool

    @property
    def source_id(self) -> str:
        return self.report.report_id


@dataclass(frozen=True)
class AbComparisonView:
    comparison_id: str
    rows: tuple[AbRow, ...]  # visible rows only, ordered (arm_id, delivery_id)
    complete: bool  # False if some rows of the comparison are not visible / not in this case's scopes

    @property
    def arm_ids(self) -> tuple[str, ...]:
        return tuple(sorted({r.arm_id for r in self.rows}))


def _status(count_like: Optional[int], settles_on: Optional[date]) -> MetricStatus:
    if count_like is not None:
        return MetricStatus.CONFIRMED
    return MetricStatus.PENDING if settles_on is not None else MetricStatus.UNAVAILABLE


class CaseEvidence:
    def __init__(self, store: Store, request: Request):
        self.store = store
        self.request = request
        self.as_of: date = request.as_of
        self.case_id = request.case_id
        self.campaign_id = request.campaign_id

        views: dict[str, ScopeView] = {}
        for s in store.scopes_by_case.get(request.case_id, []):
            views[s.scope_id] = ScopeView(s, ScopeKind.FUNDING)
        for s in store.peer_scopes_by_campaign.get(request.campaign_id, []):
            views[s.scope_id] = ScopeView(s, ScopeKind.PEER)
        self._scopes = views
        self._ads: dict[str, Ad] = {a.ad_id: a for a in store.ads_by_campaign.get(request.campaign_id, [])}

        # Deliveries: permitted scope + ad of this campaign + delivered on/before as_of.
        self._deliveries: dict[str, Delivery] = {}
        self._cross_campaign_deliveries = 0
        for sid in views:
            for d in store.deliveries_by_scope.get(sid, []):
                if d.ad_id not in self._ads:
                    self._cross_campaign_deliveries += 1
                    continue
                if d.delivery_date <= self.as_of:
                    self._deliveries[d.delivery_id] = d

    # ------------------------------------------------------------------ identity checks
    def _require_scope(self, scope_id: str) -> ScopeView:
        if scope_id in self._scopes:
            return self._scopes[scope_id]
        if scope_id in self.store.scopes:
            raise CrossCaseAccessError(f"scope {scope_id!r} is not part of case {self.case_id}")
        raise UnknownRecordError(f"unknown scope_id {scope_id!r}")

    def _require_ad(self, ad_id: str) -> Ad:
        if ad_id in self._ads:
            return self._ads[ad_id]
        if ad_id in self.store.ads:
            raise CrossCaseAccessError(f"ad {ad_id!r} does not belong to campaign {self.campaign_id}")
        raise UnknownRecordError(f"unknown ad_id {ad_id!r}")

    def _require_delivery(self, delivery_id: str) -> Delivery:
        if delivery_id in self._deliveries:
            return self._deliveries[delivery_id]
        if delivery_id in self.store.deliveries:
            d = self.store.deliveries[delivery_id]
            if d.scope_id in self._scopes and d.ad_id in self._ads:
                raise NotVisibleError(f"delivery {delivery_id!r} is not visible at as_of")
            raise CrossCaseAccessError(f"delivery {delivery_id!r} is outside case {self.case_id}")
        raise UnknownRecordError(f"unknown delivery_id {delivery_id!r}")

    # ------------------------------------------------------------------ brief / ads / scopes
    def brief(self) -> Brief:
        try:
            return self.store.briefs[self.campaign_id]
        except KeyError:
            raise UnknownRecordError(f"no brief for {self.campaign_id!r}") from None

    def ads(self, source: Optional[str] = None) -> list[Ad]:
        return sorted((a for a in self._ads.values() if source in (None, a.ad_source)), key=lambda a: a.ad_id)

    def ad(self, ad_id: str) -> Ad:
        return self._require_ad(ad_id)

    def scope_views(self, kind: Optional[ScopeKind] = None) -> list[ScopeView]:
        return sorted((v for v in self._scopes.values() if kind in (None, v.kind)), key=lambda v: v.scope.scope_id)

    def scope_view(self, scope_id: str) -> ScopeView:
        return self._require_scope(scope_id)

    def fundable_scope_ids(self) -> list[str]:
        return [v.scope.scope_id for v in self.scope_views() if v.fundable]

    # ------------------------------------------------------------------ deliveries
    def deliveries(self, scope_id: Optional[str] = None, ad_id: Optional[str] = None,
                   date_from: Optional[date] = None, date_to: Optional[date] = None) -> list[Delivery]:
        if scope_id is not None:
            self._require_scope(scope_id)
        if ad_id is not None:
            self._require_ad(ad_id)
        hi = min(date_to, self.as_of) if date_to else self.as_of  # a window can only narrow, never widen past as_of
        out = [d for d in self._deliveries.values()
               if (scope_id is None or d.scope_id == scope_id) and (ad_id is None or d.ad_id == ad_id)
               and (date_from is None or d.delivery_date >= date_from) and d.delivery_date <= hi]
        return sorted(out, key=lambda d: (d.delivery_date, d.delivery_id))

    def delivery(self, delivery_id: str) -> Delivery:
        return self._require_delivery(delivery_id)

    def _delivery_ids(self, delivery_id: Optional[str], scope_id: Optional[str], ad_id: Optional[str]) -> list[str]:
        if delivery_id is not None:
            self._require_delivery(delivery_id)
            ids = {delivery_id}
            d = self._deliveries[delivery_id]
            if (scope_id and d.scope_id != scope_id) or (ad_id and d.ad_id != ad_id):
                return []
            return sorted(ids)
        return [d.delivery_id for d in self.deliveries(scope_id=scope_id, ad_id=ad_id)]

    # ------------------------------------------------------------------ outcomes / secondary
    def outcomes(self, delivery_id: Optional[str] = None, scope_id: Optional[str] = None,
                 ad_id: Optional[str] = None, event: Optional[str] = None,
                 stage: Optional[str] = None) -> list[OutcomeObservation]:
        out: list[OutcomeObservation] = []
        for did in self._delivery_ids(delivery_id, scope_id, ad_id):
            groups: dict[str, list[OutcomeReport]] = {}
            for r in self.store.outcomes_by_delivery.get(did, []):
                if r.reported_on <= self.as_of and (event is None or r.event == event) \
                        and (stage is None or r.stage == stage):
                    groups.setdefault(r.event, []).append(r)
            for ev, revs in groups.items():
                revs.sort(key=lambda r: (r.reported_on, r.report_id))
                cur = revs[-1]
                out.append(OutcomeObservation(
                    delivery_id=did, event=ev, stage=cur.stage, status=_status(cur.count, cur.settles_on),
                    count=cur.count, report=cur, revisions=tuple(revs),
                    settle_date_passed_unreported=(cur.count is None and cur.settles_on is not None
                                                   and cur.settles_on <= self.as_of)))
        return sorted(out, key=lambda o: (o.delivery_id, o.event))

    def success_outcomes(self, scope_id: Optional[str] = None, ad_id: Optional[str] = None) -> list[OutcomeObservation]:
        return self.outcomes(scope_id=scope_id, ad_id=ad_id, event=self.request.success_event)

    def secondary(self, delivery_id: Optional[str] = None, scope_id: Optional[str] = None,
                  ad_id: Optional[str] = None, metric: Optional[str] = None) -> list[SecondaryObservation]:
        out: list[SecondaryObservation] = []
        for did in self._delivery_ids(delivery_id, scope_id, ad_id):
            groups: dict[str, list[SecondaryReport]] = {}
            for r in self.store.secondary_by_delivery.get(did, []):
                if r.reported_on <= self.as_of and (metric is None or r.metric == metric):
                    groups.setdefault(r.metric, []).append(r)
            for m, revs in groups.items():
                revs.sort(key=lambda r: (r.reported_on, r.report_id))
                cur = revs[-1]
                out.append(SecondaryObservation(
                    delivery_id=did, metric=m, status=_status(cur.numerator, cur.settles_on),
                    numerator=cur.numerator, denominator=cur.denominator, window_days=cur.window_days,
                    report=cur, revisions=tuple(revs),
                    settle_date_passed_unreported=(cur.numerator is None and cur.settles_on is not None
                                                   and cur.settles_on <= self.as_of)))
        return sorted(out, key=lambda o: (o.delivery_id, o.metric))

    def request_secondary(self, scope_id: Optional[str] = None, ad_id: Optional[str] = None) -> list[SecondaryObservation]:
        return self.secondary(scope_id=scope_id, ad_id=ad_id, metric=self.request.secondary_metric)

    # ------------------------------------------------------------------ limits
    def limits(self, scope_id: Optional[str] = None, ad_id: Optional[str] = None) -> list[AdLimit]:
        """Applicable limit records (reported AND effective on/before as_of)."""
        return self._limits(scope_id, ad_id, announced=False)

    def announced_limits(self, scope_id: Optional[str] = None, ad_id: Optional[str] = None) -> list[AdLimit]:
        """Limits already reported by as_of but not yet effective. Known, NOT applicable."""
        return self._limits(scope_id, ad_id, announced=True)

    def _limits(self, scope_id, ad_id, announced: bool) -> list[AdLimit]:
        if scope_id is not None:
            self._require_scope(scope_id)
        if ad_id is not None:
            self._require_ad(ad_id)
        sids = [scope_id] if scope_id else list(self._scopes)
        out: list[AdLimit] = []
        for sid in sids:
            for lim in self.store.limits_by_scope.get(sid, []):
                if lim.ad_id not in self._ads or (ad_id and lim.ad_id != ad_id):
                    continue
                if lim.reported_on > self.as_of:
                    continue
                if (lim.effective_on > self.as_of) == announced:
                    out.append(lim)
        return sorted(out, key=lambda l: (l.scope_id, l.ad_id, l.reported_on, l.limit_id))

    # ------------------------------------------------------------------ experiments / video
    def ab_comparisons(self, comparison_id: Optional[str] = None) -> list[AbComparisonView]:
        ids = [comparison_id] if comparison_id else sorted(self.store.ab_by_comparison)
        if comparison_id and comparison_id not in self.store.ab_by_comparison:
            raise UnknownRecordError(f"unknown comparison_id {comparison_id!r}")
        out = []
        for cid in ids:
            allrows = self.store.ab_by_comparison[cid]
            vis = tuple(sorted((r for r in allrows if r.delivery_id in self._deliveries and r.reported_on <= self.as_of),
                               key=lambda r: (r.arm_id, r.delivery_id)))
            if not vis:
                if comparison_id:
                    raise CrossCaseAccessError(f"comparison {cid!r} has no evidence visible to case {self.case_id}")
                continue
            out.append(AbComparisonView(cid, vis, complete=len(vis) == len(allrows)))
        return out

    def video_segments(self, delivery_id: Optional[str] = None, ad_id: Optional[str] = None) -> list[VideoSegment]:
        out = []
        for did in self._delivery_ids(delivery_id, None, ad_id):
            out.extend(v for v in self.store.video_by_delivery.get(did, []) if v.reported_on <= self.as_of)
        return sorted(out, key=lambda v: (v.delivery_id, v.segment_start_ms, v.segment_end_ms, v.segment_report_id))

    # ------------------------------------------------------------------ diagnostics (counts only)
    def temporal_exclusions(self) -> dict[str, int]:
        """How many rows of THIS case's permitted evidence were excluded because of as_of. Counts only; used by
        audits and never returned from tools. Main keys count FUNDING scopes only (peer scopes are shared by every
        case of a campaign, so they are reported separately under `peer_*`)."""
        n = dict(deliveries_after_as_of=0, outcome_rows_reported_after=0, secondary_rows_reported_after=0,
                 limits_reported_after=0, limits_effective_after=0, video_rows_reported_after=0,
                 ab_rows_reported_after=0, peer_outcome_rows_reported_after=0, peer_secondary_rows_reported_after=0,
                 cross_campaign_deliveries_excluded=self._cross_campaign_deliveries)
        for sid, view in self._scopes.items():
            pre = "peer_" if view.kind is ScopeKind.PEER else ""
            for d in self.store.deliveries_by_scope.get(sid, []):
                if d.ad_id not in self._ads:
                    continue
                if d.delivery_date > self.as_of:
                    n["deliveries_after_as_of"] += 1
                n[pre + "outcome_rows_reported_after"] += sum(r.reported_on > self.as_of for r in self.store.outcomes_by_delivery.get(d.delivery_id, []))
                n[pre + "secondary_rows_reported_after"] += sum(r.reported_on > self.as_of for r in self.store.secondary_by_delivery.get(d.delivery_id, []))
                if not pre:
                    n["video_rows_reported_after"] += sum(r.reported_on > self.as_of for r in self.store.video_by_delivery.get(d.delivery_id, []))
            for lim in self.store.limits_by_scope.get(sid, []):
                if lim.ad_id in self._ads:
                    n["limits_reported_after"] += lim.reported_on > self.as_of
                    n["limits_effective_after"] += lim.effective_on > self.as_of
        for cid, rows in self.store.ab_by_comparison.items():
            n["ab_rows_reported_after"] += sum(r.reported_on > self.as_of and r.delivery_id in self._deliveries for r in rows)
        return n

    def all_visible_dates(self) -> Iterable[tuple[str, str, date]]:
        """(table, record_id, date) for every record this view can emit, for leakage audits."""
        for d in self._deliveries.values():
            yield "delivery_report", d.delivery_id, d.delivery_date
        for o in self.outcomes():
            for r in o.revisions:
                yield "outcome_reports", r.report_id, r.reported_on
        for s in self.secondary():
            for r in s.revisions:
                yield "secondary_reports", r.report_id, r.reported_on
        for l in self.limits():
            yield "ad_limits", l.limit_id, max(l.reported_on, l.effective_on)
        for l in self.announced_limits():
            yield "ad_limits", l.limit_id, l.reported_on
        for c in self.ab_comparisons():
            for r in c.rows:
                yield "ab_tests", c.comparison_id, r.reported_on
        for v in self.video_segments():
            yield "video_segment_metrics", v.segment_report_id, v.reported_on
