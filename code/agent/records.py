"""Typed records mirroring the supplied tables. All dataclasses are frozen; identifiers are preserved verbatim."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import Enum
from typing import Optional


class MetricStatus(str, Enum):
    """Statuses from dataset/output_json.md. PARTIAL_WINDOW / PROJECTED are never produced by Phase 2 code
    (no source field establishes them); they exist so later phases can emit them."""

    CONFIRMED = "confirmed"
    PENDING = "pending"
    UNAVAILABLE = "unavailable"
    PARTIAL_WINDOW = "partial_window"
    PROJECTED = "projected"


@dataclass(frozen=True)
class Request:
    case_id: str
    campaign_id: str
    question: str
    as_of: date
    decision_deadline: date
    budget_usd: Decimal
    objective: str
    success_event: str
    outcome_value_usd: Optional[Decimal]
    incentive_cost_usd: Optional[Decimal]
    secondary_metric: str
    secondary_operator: str
    secondary_limit_pct: Decimal
    source: str  # "scored" | "sample"


@dataclass(frozen=True)
class Brief:
    campaign_id: str
    title: str
    path: str  # relative to the dataset directory
    goal: str
    primary_metric: str
    qualifying_outcome: str
    total_budget_usd: Optional[Decimal]
    testing_allowance_usd: Optional[Decimal]
    decision_deadline_text: str
    text: str


@dataclass(frozen=True)
class Ad:
    ad_id: str
    campaign_id: str
    ad_copy: Optional[str]  # None when missing/empty in the source
    cta: Optional[str]
    media_paths: tuple[str, ...]  # may be empty (text-only) or several (newline separated in source)
    ad_source: str  # "campaign" | "peer"
    brand: str

    @property
    def text_only(self) -> bool:
        return not self.media_paths


@dataclass(frozen=True)
class Scope:
    scope_id: str
    case_id: Optional[str]
    country: str
    region: Optional[str]
    audience: str
    platform: str
    channel: str
    device: Optional[str]
    os: Optional[str]
    language: Optional[str]
    age_band: Optional[str]
    eligible: Optional[int]
    max_spend_usd: Optional[Decimal]


@dataclass(frozen=True)
class Delivery:
    delivery_id: str
    scope_id: str
    delivery_date: date
    impressions: int
    clicks: int
    interactions: Optional[int]
    video_starts: Optional[int]
    spend_usd: Decimal
    ad_id: str


@dataclass(frozen=True)
class OutcomeReport:
    report_id: str
    delivery_id: str
    event: str
    stage: str  # "funnel" | "outcome"
    count: Optional[int]
    reported_on: date
    settles_on: Optional[date]
    measurement_definition: Optional[str]


@dataclass(frozen=True)
class SecondaryReport:
    report_id: str
    delivery_id: str
    metric: str
    numerator: Optional[int]
    denominator: Optional[int]
    window_days: int
    reported_on: date
    settles_on: Optional[date]


@dataclass(frozen=True)
class AdLimit:
    limit_id: str
    scope_id: str
    ad_id: str
    max_spend_usd: Optional[Decimal]
    remaining_capacity: Optional[int]
    effective_on: date
    reported_on: date
    reason: str


@dataclass(frozen=True)
class AbRow:
    comparison_id: str
    arm_id: str
    delivery_id: str
    assignment_method: str
    changed_element: str
    held_fixed: str
    reported_on: date


@dataclass(frozen=True)
class VideoSegment:
    segment_report_id: str
    delivery_id: str
    segment_start_ms: int
    segment_end_ms: int
    playbacks_at_start: int
    playbacks_at_end: int
    cta_clicks: Optional[int]
    reported_on: date


class ScopeKind(str, Enum):
    FUNDING = "funding"  # scope carries this case_id; may be bought if eligible
    PEER = "peer"  # case_id NULL, delivered only peer ads of the case's campaign: benchmark only


@dataclass(frozen=True)
class ScopeView:
    scope: Scope
    kind: ScopeKind

    @property
    def fundable(self) -> bool:
        """Only a funding-kind scope with eligible == 1 may become an allocation candidate. Peer never."""
        return self.kind is ScopeKind.FUNDING and self.scope.eligible == 1


class EvidenceError(Exception):
    """Base class for evidence-access errors."""


class UnknownRecordError(EvidenceError):
    """The identifier does not exist anywhere in the dataset."""


class CrossCaseAccessError(EvidenceError):
    """The identifier exists but is outside the case's permitted evidence."""
