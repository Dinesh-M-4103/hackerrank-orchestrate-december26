"""Phase 2 validation report (read-only). Usage from the repo root:

    python -X utf8 code/scripts/phase2_validate.py [--out build/phase2/validation.json]

Runs: temporal audit, sample metric reconciliation, intent coverage (counts only for scored questions; examples come
from the 37 public sample questions), policy distribution, and a read-only smoke test of every tool on all 500 scored
requests (no decisions are generated).
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import metrics, policy  # noqa: E402
from agent.intent import intent_for_case  # noqa: E402
from agent.reconcile import reconcile_samples, summarize  # noqa: E402
from agent.store import Store  # noqa: E402
from agent.tools import CaseTools, dumps  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(Path(__file__).resolve().parents[2] / "build" / "phase2" / "validation.json"))
    args = ap.parse_args()
    t0 = time.perf_counter()
    store = Store.from_dataset()
    load_s = time.perf_counter() - t0
    scored = [r for r in store.requests.values() if r.source == "scored"]
    report: dict = {"load_seconds": round(load_s, 3), "requests": {"sample": 37, "scored": len(scored)}}

    # temporal audit (funding scopes; peer counts separate)
    tot: collections.Counter = collections.Counter()
    for r in scored:
        for k, v in store.case(r).temporal_exclusions().items():
            tot[k] += v
    report["temporal_exclusions_scored"] = dict(tot)

    # sample reconciliation
    checks = reconcile_samples(store)
    report["sample_reconciliation"] = summarize(checks)
    report["sample_reconciliation"]["non_matches"] = [vars(c) for c in checks if c.verdict != "match"][:20]

    # intent coverage
    cat: collections.Counter = collections.Counter()
    sent = unknown = weak = full = 0
    examples: dict[str, str] = {}
    unk_examples: list[str] = []
    for r in store.requests.values():
        it = intent_for_case(store.case(r))
        sent += len(it.sentences)
        unknown += len(it.unknown_sentences)
        weak += len(it.weak_sentences)
        full += it.fully_recognised
        cat.update(it.categories)
        if r.source == "sample":  # examples only from public sample questions
            for m in it.matches:
                examples.setdefault(m.category, it.sentences[m.sentence_index][:140])
            unk_examples += [it.sentences[i][:140] for i in it.unknown_sentences]
    report["intent"] = {"questions": len(store.requests), "fully_recognised_questions": full, "sentences": sent,
                        "unknown_sentences": unknown, "weak_sentences": weak, "category_counts": dict(cat.most_common()),
                        "sample_examples": examples, "sample_unknown_examples": unk_examples[:8]}

    # policy distribution over scored requests
    pol: collections.Counter = collections.Counter()
    flags: collections.Counter = collections.Counter()
    for r in scored:
        for rl in policy.resolve_all_limits(store.case(r)).values():
            pol[rl.status.value] += 1
            flags.update(rl.flags)
    report["policy_scored"] = {"status": dict(pol), "flags": dict(flags)}

    # smoke test: every tool, every case, plus metrics for every (ad, scope) group
    t1 = time.perf_counter()
    errors: list[dict] = []
    calls = groups = 0
    status_counts: collections.Counter = collections.Counter()
    for r in scored:
        tools = CaseTools(store, r.case_id)
        for name, kw in (("get_request", {}), ("get_brief", {}), ("get_scopes", {}), ("get_deliveries", {}),
                         ("get_outcomes", {"event": "*"}), ("get_secondary", {"metric": "*"}), ("get_limits", {}),
                         ("get_ab_test", {}), ("get_video_segments", {})):
            res = tools.call(name, **kw)
            calls += 1
            dumps(res)
            if res["status"] == "error":
                errors.append({"case_id": r.case_id, "tool": name, "error": res["error"]})
        for g in metrics.evaluate_all_groups(tools.ev):
            groups += 1
            res = tools.get_metrics(ad_id=g.ad_id, scope_id=g.scope_id)
            calls += 1
            dumps(res)
            if res["status"] == "error":
                errors.append({"case_id": r.case_id, "tool": "get_metrics", "error": res["error"]})
            status_counts[f"primary:{g.primary.status.value}"] += 1
            status_counts[f"secondary:{g.secondary.status.value}"] += 1
    report["smoke"] = {"cases": len(scored), "tool_calls": calls, "metric_groups": groups,
                       "seconds": round(time.perf_counter() - t1, 3), "errors": errors[:20], "error_count": len(errors),
                       "group_status_counts": dict(status_counts)}

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8", newline="\n")
    print(json.dumps({k: v for k, v in report.items() if k not in ("intent",)}, indent=1, sort_keys=True)[:6000])
    print(json.dumps({k: v for k, v in report["intent"].items() if k not in ("sample_examples",)}, indent=1)[:2500])
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
