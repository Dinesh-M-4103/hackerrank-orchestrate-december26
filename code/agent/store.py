"""Read-only data access layer: loads the eight SQLite tables, request CSVs and briefs into typed records.

The Store holds *all* rows and has no notion of a case or of `as_of`; every case-facing access goes through
`agent.evidence.CaseEvidence`, which enforces the temporal and campaign boundaries.
"""
from __future__ import annotations

import csv
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterable, Optional

from . import config
from .records import (
    AbRow,
    Ad,
    AdLimit,
    Brief,
    Delivery,
    OutcomeReport,
    Request,
    Scope,
    SecondaryReport,
    VideoSegment,
)

# Columns each table must expose; a missing column fails loudly instead of silently mis-parsing.
REQUIRED_COLUMNS: dict[str, tuple[str, ...]] = {
    "ads": ("ad_id", "campaign_id", "ad_copy", "cta", "media_path", "ad_source", "brand"),
    "case_scopes": ("scope_id", "case_id", "country", "region", "audience", "platform", "channel", "device", "os",
                    "language", "age_band", "eligible", "max_spend_usd"),
    "delivery_report": ("delivery_id", "scope_id", "delivery_date", "impressions", "clicks", "interactions",
                        "video_starts", "spend_usd", "ad_id"),
    "outcome_reports": ("report_id", "delivery_id", "event", "stage", "count", "reported_on", "settles_on",
                        "measurement_definition"),
    "secondary_reports": ("report_id", "delivery_id", "metric", "numerator", "denominator", "window_days",
                          "reported_on", "settles_on"),
    "ad_limits": ("limit_id", "scope_id", "ad_id", "max_spend_usd", "remaining_capacity", "effective_on",
                  "reported_on", "reason"),
    "ab_tests": ("comparison_id", "arm_id", "delivery_id", "assignment_method", "changed_element", "held_fixed",
                 "reported_on"),
    "video_segment_metrics": ("segment_report_id", "delivery_id", "segment_start_ms", "segment_end_ms",
                              "playbacks_at_start", "playbacks_at_end", "cta_clicks", "reported_on"),
}

REQUEST_COLUMNS = ("case_id", "campaign_id", "question", "as_of", "decision_deadline", "budget_usd", "objective",
                   "success_event", "outcome_value_usd", "incentive_cost_usd", "secondary_metric",
                   "secondary_operator", "secondary_limit_pct")
ALLOWED_OPERATORS = ("<=", ">=")  # the only operators present in the supplied requests
ALLOWED_OBJECTIVES = ("cost_per_outcome", "net_value", "max_confirmed_outcomes")


def _d(value: Optional[str]) -> Optional[date]:
    return date.fromisoformat(value) if value else None


def _dec(value: Any) -> Optional[Decimal]:
    """Exact decimal from SQLite REAL/INTEGER/str. REAL goes through repr() so 72.0 -> Decimal('72.0')."""
    if value is None or value == "":
        return None
    return Decimal(repr(value) if isinstance(value, float) else str(value))


def _ro_connect(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise FileNotFoundError(f"missing database: {path}")
    return sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)


def _rows(conn: sqlite3.Connection, table: str, columns: Iterable[str]) -> list[tuple]:
    cols = ", ".join(f'"{c}"' for c in columns)
    # table/column names come from REQUIRED_COLUMNS constants, never from user input.
    return conn.execute(f'SELECT {cols} FROM "{table}" ORDER BY rowid').fetchall()


def inspect_schema(dataset: Path) -> dict[str, dict[str, Any]]:
    """Actual schema of every table: columns, declared PK / UNIQUE constraints, declared FKs, indexes, row count."""
    out: dict[str, dict[str, Any]] = {}
    for table, fname in config.DB_FILES.items():
        conn = _ro_connect(dataset / fname)
        try:
            info = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
            if not info:
                raise ValueError(f"{fname}: table {table!r} not found")
            idx = []
            for _seq, name, unique, *_ in conn.execute(f'PRAGMA index_list("{table}")').fetchall():
                cols = [r[2] for r in conn.execute(f'PRAGMA index_info("{name}")').fetchall()]
                idx.append({"name": name, "unique": bool(unique), "columns": cols})
            out[table] = {
                "columns": [{"name": r[1], "type": r[2], "notnull": bool(r[3]), "pk": r[5]} for r in info],
                "foreign_keys": [list(r) for r in conn.execute(f'PRAGMA foreign_key_list("{table}")').fetchall()],
                "indexes": idx,
                "rows": conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0],
            }
        finally:
            conn.close()
    return out


def parse_media_paths(raw: Optional[str]) -> tuple[str, ...]:
    """`media_path` is '', one relative path, or several newline-separated relative paths (carousel)."""
    if not raw:
        return ()
    return tuple(p.strip() for p in raw.splitlines() if p.strip())


_MONEY = r"(?:USD\s*|\$)\s*([0-9][0-9,]*(?:\.[0-9]+)?)"


def parse_brief(path: Path, dataset: Path) -> Brief:
    """Brief fields are parsed from the markdown content. The campaign id is the one embedded in the text,
    never the file name."""
    text = path.read_text(encoding="utf-8")
    m = re.search(r"\*\*Campaign ID\*\*\s*`([^`]+)`", text)
    if not m:
        raise ValueError(f"{path.name}: no embedded campaign id")
    title = text.splitlines()[0].lstrip("# ").strip()

    def bullet(label: str) -> str:
        mm = re.search(rf"^- \*\*{re.escape(label)}\*\*\s*(.*)$", text, re.M)
        return mm.group(1).strip() if mm else ""

    def section(heading: str) -> str:
        mm = re.search(rf"^## {re.escape(heading)}\s*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
        return mm.group(1).strip() if mm else ""

    def money(label: str) -> Optional[Decimal]:
        mm = re.search(_MONEY, bullet(label))
        return Decimal(mm.group(1).replace(",", "")) if mm else None

    return Brief(
        campaign_id=m.group(1),
        title=title,
        path=path.relative_to(dataset).as_posix(),
        goal=section("What the campaign is about"),
        primary_metric=bullet("Primary metric"),
        qualifying_outcome=bullet("Qualifying outcome"),
        total_budget_usd=money("Total budget"),
        testing_allowance_usd=money("Testing allowance"),
        decision_deadline_text=bullet("Decision deadline"),
        text=text,
    )


def load_requests(csv_path: Path, source: str) -> list[Request]:
    """Strict parse of a requests CSV: dates -> date, amounts -> Decimal, operator/objective validated."""
    out: list[Request] = []
    with csv_path.open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        missing = [c for c in REQUEST_COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(f"{csv_path.name}: missing columns {missing}")
        for i, row in enumerate(reader, start=2):
            try:
                op = row["secondary_operator"]
                if op not in ALLOWED_OPERATORS:
                    raise ValueError(f"unsupported operator {op!r}")
                if row["objective"] not in ALLOWED_OBJECTIVES:
                    raise ValueError(f"unsupported objective {row['objective']!r}")
                out.append(Request(
                    case_id=row["case_id"], campaign_id=row["campaign_id"], question=row["question"],
                    as_of=date.fromisoformat(row["as_of"]),
                    decision_deadline=date.fromisoformat(row["decision_deadline"]),
                    budget_usd=Decimal(row["budget_usd"]), objective=row["objective"],
                    success_event=row["success_event"],
                    outcome_value_usd=_dec(row["outcome_value_usd"]),
                    incentive_cost_usd=_dec(row["incentive_cost_usd"]),
                    secondary_metric=row["secondary_metric"], secondary_operator=op,
                    secondary_limit_pct=Decimal(row["secondary_limit_pct"]), source=source,
                ))
            except (ValueError, InvalidOperation, KeyError) as exc:
                raise ValueError(f"{csv_path.name} line {i} ({row.get('case_id')}): {exc}") from exc
    ids = [r.case_id for r in out]
    if len(ids) != len(set(ids)):
        raise ValueError(f"{csv_path.name}: duplicate case_id")
    return out


@dataclass
class Tables:
    """Raw typed rows. Tests build this directly from synthetic records; `Store.from_dataset` fills it from disk."""

    ads: list[Ad] = field(default_factory=list)
    scopes: list[Scope] = field(default_factory=list)
    deliveries: list[Delivery] = field(default_factory=list)
    outcomes: list[OutcomeReport] = field(default_factory=list)
    secondary: list[SecondaryReport] = field(default_factory=list)
    limits: list[AdLimit] = field(default_factory=list)
    ab_rows: list[AbRow] = field(default_factory=list)
    video: list[VideoSegment] = field(default_factory=list)
    briefs: list[Brief] = field(default_factory=list)
    requests: list[Request] = field(default_factory=list)


class Store:
    """All rows plus lookup indexes. Has no as_of / case semantics by design."""

    def __init__(self, tables: Tables, dataset: Optional[Path] = None):
        self.dataset = dataset
        self.tables = tables
        self.ads: dict[str, Ad] = _unique(tables.ads, lambda r: r.ad_id, "ad_id")
        self.scopes: dict[str, Scope] = _unique(tables.scopes, lambda r: r.scope_id, "scope_id")
        self.deliveries: dict[str, Delivery] = _unique(tables.deliveries, lambda r: r.delivery_id, "delivery_id")
        self.briefs: dict[str, Brief] = _unique(tables.briefs, lambda r: r.campaign_id, "campaign_id")
        self.requests: dict[str, Request] = _unique(tables.requests, lambda r: r.case_id, "case_id")
        self.limits_by_id: dict[str, AdLimit] = _unique(tables.limits, lambda r: r.limit_id, "limit_id")
        self.scopes_by_case: dict[str, list[Scope]] = defaultdict(list)
        for s in tables.scopes:
            if s.case_id is not None:
                self.scopes_by_case[s.case_id].append(s)
        self.deliveries_by_scope: dict[str, list[Delivery]] = defaultdict(list)
        for d in tables.deliveries:
            self.deliveries_by_scope[d.scope_id].append(d)
        self.outcomes_by_delivery: dict[str, list[OutcomeReport]] = defaultdict(list)
        for o in tables.outcomes:
            self.outcomes_by_delivery[o.delivery_id].append(o)
        self.secondary_by_delivery: dict[str, list[SecondaryReport]] = defaultdict(list)
        for s2 in tables.secondary:
            self.secondary_by_delivery[s2.delivery_id].append(s2)
        self.limits_by_scope: dict[str, list[AdLimit]] = defaultdict(list)
        for lim in tables.limits:
            self.limits_by_scope[lim.scope_id].append(lim)
        self.ab_by_comparison: dict[str, list[AbRow]] = defaultdict(list)
        for a in tables.ab_rows:
            self.ab_by_comparison[a.comparison_id].append(a)
        self.video_by_delivery: dict[str, list[VideoSegment]] = defaultdict(list)
        for v in tables.video:
            self.video_by_delivery[v.delivery_id].append(v)
        self.ads_by_campaign: dict[str, list[Ad]] = defaultdict(list)
        for ad in tables.ads:
            self.ads_by_campaign[ad.campaign_id].append(ad)
        # Peer (benchmark) scopes: scope.case_id is NULL. A peer scope is attached to a campaign ONLY if every ad
        # delivered in it is a peer-source ad of that one campaign; anything else is left unattached (unusable).
        self.peer_scopes_by_campaign: dict[str, list[Scope]] = defaultdict(list)
        for sc in tables.scopes:
            if sc.case_id is not None:
                continue
            camps = {self.ads[d.ad_id].campaign_id for d in self.deliveries_by_scope.get(sc.scope_id, [])
                     if d.ad_id in self.ads and self.ads[d.ad_id].ad_source == "peer"}
            non_peer = any(d.ad_id not in self.ads or self.ads[d.ad_id].ad_source != "peer"
                           for d in self.deliveries_by_scope.get(sc.scope_id, []))
            if len(camps) == 1 and not non_peer:
                self.peer_scopes_by_campaign[next(iter(camps))].append(sc)

    # ------------------------------------------------------------------ construction
    @classmethod
    def from_dataset(cls, dataset_directory: str | Path | None = None, *, load_requests_csv: bool = True) -> "Store":
        ds = config.dataset_dir(dataset_directory)
        schema = inspect_schema(ds)
        for table, cols in REQUIRED_COLUMNS.items():
            have = {c["name"] for c in schema[table]["columns"]}
            missing = [c for c in cols if c not in have]
            if missing:
                raise ValueError(f"{table}: missing required columns {missing}")

        def conn(name: str) -> sqlite3.Connection:
            return _ro_connect(ds / config.DB_FILES[name])

        t = Tables()
        c = conn("ads")
        t.ads = [Ad(r[0], r[1], r[2] or None, r[3] or None, parse_media_paths(r[4]), r[5], r[6])
                 for r in _rows(c, "ads", REQUIRED_COLUMNS["ads"])]
        c.close()
        c = conn("case_scopes")
        t.scopes = [Scope(r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8], r[9], r[10], r[11], _dec(r[12]))
                    for r in _rows(c, "case_scopes", REQUIRED_COLUMNS["case_scopes"])]
        c.close()
        c = conn("delivery_report")
        t.deliveries = [Delivery(r[0], r[1], date.fromisoformat(r[2]), r[3], r[4], r[5], r[6], _dec(r[7]), r[8])
                        for r in _rows(c, "delivery_report", REQUIRED_COLUMNS["delivery_report"])]
        c.close()
        c = conn("outcome_reports")
        t.outcomes = [OutcomeReport(r[0], r[1], r[2], r[3], r[4], date.fromisoformat(r[5]), _d(r[6]), r[7])
                      for r in _rows(c, "outcome_reports", REQUIRED_COLUMNS["outcome_reports"])]
        c.close()
        c = conn("secondary_reports")
        t.secondary = [SecondaryReport(r[0], r[1], r[2], r[3], r[4], r[5], date.fromisoformat(r[6]), _d(r[7]))
                       for r in _rows(c, "secondary_reports", REQUIRED_COLUMNS["secondary_reports"])]
        c.close()
        c = conn("ad_limits")
        t.limits = [AdLimit(r[0], r[1], r[2], _dec(r[3]), r[4], date.fromisoformat(r[5]), date.fromisoformat(r[6]),
                            r[7]) for r in _rows(c, "ad_limits", REQUIRED_COLUMNS["ad_limits"])]
        c.close()
        c = conn("ab_tests")
        t.ab_rows = [AbRow(r[0], r[1], r[2], r[3], r[4], r[5], date.fromisoformat(r[6]))
                     for r in _rows(c, "ab_tests", REQUIRED_COLUMNS["ab_tests"])]
        c.close()
        c = conn("video_segment_metrics")
        t.video = [VideoSegment(r[0], r[1], r[2], r[3], r[4], r[5], r[6], date.fromisoformat(r[7]))
                   for r in _rows(c, "video_segment_metrics", REQUIRED_COLUMNS["video_segment_metrics"])]
        c.close()
        briefs_dir = ds / config.BRIEFS_DIR
        t.briefs = [parse_brief(p, ds) for p in sorted(briefs_dir.glob("*.md"))]
        if load_requests_csv:
            t.requests = (load_requests(ds / config.SAMPLE_REQUESTS_CSV, "sample")
                          + load_requests(ds / config.SCORED_REQUESTS_CSV, "scored"))
        return cls(t, ds)

    # ------------------------------------------------------------------ lookups
    def request(self, case_id: str) -> Request:
        from .records import UnknownRecordError
        try:
            return self.requests[case_id]
        except KeyError:
            raise UnknownRecordError(f"unknown case_id {case_id!r}") from None

    def case(self, case_or_request: "str | Request"):
        """Case-bound, temporally filtered evidence view (the only intended access path for agent code)."""
        from .evidence import CaseEvidence
        req = case_or_request if isinstance(case_or_request, Request) else self.request(case_or_request)
        return CaseEvidence(self, req)

    def resolve_media(self, ad: Ad) -> list[Path]:
        """Absolute media paths for an ad. Raises ValueError if any path escapes the dataset root.
        Existence is NOT required here (use `missing_media`)."""
        if self.dataset is None:
            raise ValueError("store has no dataset directory")
        root = self.dataset.resolve()
        out = []
        for rel in ad.media_paths:
            p = (root / rel).resolve()
            if root != p and root not in p.parents:
                raise ValueError(f"media path escapes dataset root: {rel!r}")
            out.append(p)
        return out

    def missing_media(self) -> list[tuple[str, str]]:
        """(ad_id, relative path) for every referenced media file that does not exist on disk."""
        missing = []
        for ad in self.tables.ads:
            for rel, p in zip(ad.media_paths, self.resolve_media(ad)):
                if not p.is_file():
                    missing.append((ad.ad_id, rel))
        return missing


def _unique(rows: Iterable[Any], key, name: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for r in rows:
        k = key(r)
        if k in out:
            raise ValueError(f"duplicate {name}: {k!r}")
        out[k] = r
    return out
