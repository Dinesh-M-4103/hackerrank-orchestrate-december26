"""Path configuration. Paths never depend on the current working directory."""
from __future__ import annotations

import os
from pathlib import Path

# code/agent/config.py -> repository root is two levels above `code/`
REPO_ROOT: Path = Path(__file__).resolve().parents[2]
ENV_DATASET_DIR = "ORCHESTRATE_DATASET_DIR"

DB_FILES = {
    "ads": "ads.sqlite",
    "case_scopes": "case_scopes.sqlite",
    "delivery_report": "delivery_report.sqlite",
    "outcome_reports": "outcome_reports.sqlite",
    "secondary_reports": "secondary_reports.sqlite",
    "ad_limits": "ad_limits.sqlite",
    "ab_tests": "ab_tests.sqlite",
    "video_segment_metrics": "video_segment_metrics.sqlite",
}
SCORED_REQUESTS_CSV = "marketing_requests.csv"
SAMPLE_REQUESTS_CSV = "sample_marketing_requests.csv"
SAMPLE_OUTPUT_CSV = "sample_output.csv"
BRIEFS_DIR = "campaign_briefs"

# Heuristic (NOT an official threshold) used only to attach a warning to rates with small denominators.
SMALL_SAMPLE_HEURISTIC = 20


def dataset_dir(explicit: str | os.PathLike[str] | None = None) -> Path:
    """Resolve the dataset directory: explicit argument > env var > <repo>/dataset."""
    if explicit is not None:
        return Path(explicit).resolve()
    env = os.environ.get(ENV_DATASET_DIR)
    if env:
        return Path(env).resolve()
    return (REPO_ROOT / "dataset").resolve()
