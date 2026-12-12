"""Entry point.  `python3 code/main.py` (or `py code\\main.py` on Windows) writes <repo>/output.csv for the scored requests.

Offline and deterministic by default: no network, no API key, zero runtime model calls.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from agent import config, schema, serialize  # noqa: E402
from agent.runner import run_batch  # noqa: E402
from agent.store import Store  # noqa: E402


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="HackerRank Orchestrate December 2026 campaign agent")
    ap.add_argument("--dataset", default=None, help="dataset directory (default: <repo>/dataset or $ORCHESTRATE_DATASET_DIR)")
    ap.add_argument("--requests", choices=["scored", "sample", "all"], default="scored", help="which request file(s) to run")
    ap.add_argument("--cases", nargs="*", default=None, help="only these case_ids")
    ap.add_argument("--output", default=str(config.REPO_ROOT / "output.csv"), help="output CSV (default: <repo>/output.csv)")
    ap.add_argument("--trace-dir", default=None, help="write one JSONL trace per case here")
    ap.add_argument("--usage-out", default=None, help="write the runtime usage summary JSON here")
    ap.add_argument("--model-provider", choices=["none"], default="none", help="runtime prose provider (only 'none' is bundled)")
    ap.add_argument("--allow-partial", action="store_true", help="write the CSV even if some cases failed (default: refuse)")
    return ap.parse_args(argv)


def main(argv=None) -> int:
    a = parse_args(argv)
    t0 = time.time()
    store = Store.from_dataset(a.dataset)
    reqs = [r for r in store.requests.values() if a.requests == "all" or r.source == a.requests]
    ids = [r.case_id for r in reqs]
    if a.cases:
        unknown = [c for c in a.cases if c not in store.requests]
        if unknown:
            print(f"unknown case ids: {unknown}", file=sys.stderr)
            return 3
        ids = [c for c in a.cases]
    batch = run_batch(store, ids, trace_dir=Path(a.trace_dir) if a.trace_dir else None, mode="offline")
    failed = [r for r in batch.results if r.status != "ok"]
    for r in failed:
        print(f"FAILED {r.case_id}: {r.error}", file=sys.stderr)
    if a.usage_out:
        Path(a.usage_out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.usage_out).write_text(json.dumps({**batch.usage.to_json(), "requests_in_run": len(ids)}, indent=2) + "\n", encoding="utf-8", newline="\n")
    if failed and not a.allow_partial:
        print(f"{len(failed)} of {len(ids)} cases failed; output not written (use --allow-partial to override)", file=sys.stderr)
        return 2
    rows = batch.rows()
    serialize.write_csv(rows, Path(a.output))
    problems = schema.check_file(Path(a.output), ids if not failed else None)
    if problems:
        print(f"schema problems in {a.output}: {problems[:5]}", file=sys.stderr)
        return 4
    print(f"wrote {len(rows)} rows to {a.output} in {time.time() - t0:.1f}s; failed={len(failed)}; runtime model calls={batch.usage.calls}")
    return 0 if not failed else 2


if __name__ == "__main__":
    sys.exit(main())
