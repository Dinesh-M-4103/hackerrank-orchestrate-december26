"""Independent evaluator for an `output.csv` produced by the agent.

    python -I -X utf8 code/evaluation/main.py --input output.csv --requests scored --traces <trace_dir> --usage <usage.json> \
        --report code/evaluation/evaluation.md --usage-report code/evaluation/usage_report.md

Reads the CSV and the raw SQLite evidence independently (see raw.py / checks.py); it never reruns the agent to compare outputs.
Verdicts: FAIL = at least one mandatory violation; REVIEW = mechanically valid but with quality warnings or claims that cannot be
verified from the data; PASS = every mechanical check passed. There is no official score; counts are not a score.
Exit codes: 0 no FAIL, 1 at least one FAIL, 2 invalid inputs (unreadable CSV/header/dataset).
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import platform
import sys
import time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE.parent))

from evaluation.checks import HEADER, Finding, check_case  # noqa: E402
from evaluation.raw import Raw  # noqa: E402


def expected_ids(dataset: Path, mode: str) -> list[str]:
    name = {"scored": "marketing_requests.csv", "sample": "sample_marketing_requests.csv"}[mode]
    with (dataset / name).open(encoding="utf-8", newline="") as f:
        return [r["case_id"] for r in csv.DictReader(f)]


def read_submission(path: Path) -> tuple[dict[str, list[dict]], list[Finding]]:
    """Return {case_id: [row,...]} plus file-level findings. Malformed rows never abort the run."""
    glob: list[Finding] = []
    data = path.read_bytes()
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as e:
        raise ValueError(f"not UTF-8: {e}")
    if "\r" in text:
        glob.append(Finding("fail", "crlf_or_cr", "file contains CR characters; LF line endings required"))
    rows: dict[str, list[dict]] = {}
    rdr = csv.reader(io.StringIO(text, newline=""))
    header = next(rdr, None)
    if header != HEADER:
        raise ValueError(f"header is {header}, expected {HEADER}")
    for i, rec in enumerate(rdr, start=2):
        if not rec:
            continue
        if len(rec) != len(HEADER):
            glob.append(Finding("fail", "bad_field_count", f"line {i}: {len(rec)} fields (case {rec[0] if rec else '?'})"))
            rows.setdefault(rec[0], []).append({"__malformed__": True})
            continue
        rows.setdefault(rec[0], []).append(dict(zip(HEADER, rec)))
    return rows, glob


def load_trace(trace_dir: Path | None, cid: str):
    if trace_dir is None:
        return None
    p = trace_dir / f"{cid}.jsonl"
    if not p.is_file():
        return []
    try:
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
    except json.JSONDecodeError:
        return [{"type": "corrupt"}]


def steps_summary(events) -> str:
    if not events:
        return "no trace"
    tools = Counter(e["tool"] for e in events if e.get("type") == "tool_call")
    kinds = [e["type"] for e in events if e.get("type") not in ("meta", "tool_call")]
    ret = ", ".join(f"{t}x{n}" if n > 1 else t for t, n in tools.items())
    return f"retrieved: {ret}; then " + " > ".join(dict.fromkeys(kinds))


def engine_layer(dataset: Path, csv_path: Path, ids: list[str]) -> dict[str, list[str]]:
    """agent.verify.verify_csv as ONE additional layer (shares code with the agent, so it is not relied on alone)."""
    try:
        sys.path.insert(0, str(ROOT / "code"))
        from agent import verify
        from agent.store import Store
        probs = verify.verify_csv(csv_path, Store.from_dataset(dataset), ids)
    except Exception as e:  # layer failure must be visible, not silent
        return {"*": [f"engine layer could not run: {type(e).__name__}: {e}"]}
    out: dict[str, list[str]] = {}
    for p in probs:
        cid, _, rest = p.partition(": ")
        out.setdefault(cid if cid.startswith("case_") else "*", []).append(rest or p)
    return out


def verdict(findings: list[Finding]) -> str:
    if any(f.severity == "fail" for f in findings):
        return "FAIL"
    if any(f.severity == "warn" or (f.severity == "unverified" and f.code not in ("semantic_quality", "trace_not_supplied")) for f in findings):
        return "REVIEW"
    return "PASS"


def evaluate(dataset: Path, csv_path: Path, ids: list[str], trace_dir: Path | None, use_engine: bool = True):
    raw = Raw(dataset)
    rows, glob = read_submission(csv_path)
    eng = engine_layer(dataset, csv_path, ids) if use_engine else {}
    results = []
    for cid in ids:
        recs = rows.get(cid, [])
        if not recs:
            f = [Finding("fail", "missing_row", "no row for this case in the submission")]
            ev = None
        else:
            f = []
            if len(recs) > 1:
                f.append(Finding("fail", "duplicate_row", f"{len(recs)} rows for this case"))
            if recs[0].get("__malformed__"):
                f.append(Finding("fail", "malformed_row", "wrong number of fields"))
                ev = None
            else:
                ev = load_trace(trace_dir, cid)
                try:
                    f += check_case(raw, cid, recs[0], ev, eng.get(cid))
                except Exception as e:
                    f.append(Finding("fail", "evaluator_error", f"{type(e).__name__}: {e}"))
        results.append({"case_id": cid, "verdict": verdict(f), "findings": [x.to_json() for x in f], "steps": steps_summary(ev)})
    extra = sorted(set(rows) - set(ids))
    for x in extra:
        glob.append(Finding("fail", "unexpected_case", x))
    for p in eng.get("*", []):
        glob.append(Finding("fail", "engine_layer", p))
    return results, glob, len(rows)


def render_md(results, glob, args, csv_path: Path, seconds: float) -> str:
    n = Counter(r["verdict"] for r in results)
    codes = Counter((f["severity"], f["code"]) for r in results for f in r["findings"] if f["code"] != "semantic_quality")
    L = ["# Evaluation report", "",
         f"Evaluator: `code/evaluation/main.py` (independent raw-SQLite recomputation + agent.verify layer). Input: `{csv_path.name}`, mode `{args.requests}`.",
         "This is a mechanical evaluation against the visible evidence at each case's `as_of`. It is NOT an official score; no official scoring weights are known.", "",
         "## Verdict semantics",
         "- **FAIL**: at least one mandatory violation (invalid structure, ineligible or over-cap funding, wrong arithmetic, unresolved/future/cross-case evidence, invented price, etc.).",
         "- **REVIEW**: mechanically valid, but has quality warnings or contains claims that cannot be verified from the data (e.g. projected bundle values, unpriced tests).",
         "- **PASS**: all mechanical checks passed. Relevance and wording quality are never claimed to be verified (finding `semantic_quality`).", "",
         "## Summary", f"- Cases evaluated: {len(results)} (one verdict each)",
         f"- PASS {n['PASS']} / REVIEW {n['REVIEW']} / FAIL {n['FAIL']}",
         f"- File-level problems: {len(glob)}", f"- Evaluation runtime: {seconds:.1f}s", ""]
    if glob:
        L += ["## File-level problems"] + [f"- {f.code}: {f.detail}" for f in glob] + [""]
    L += ["## Finding counts (across all cases)", "| severity | code | cases |", "|---|---|---|"]
    per = Counter()
    for r in results:
        for k in {(f["severity"], f["code"]) for f in r["findings"] if f["code"] != "semantic_quality"}:
            per[k] += 1
    for (s, c), k in sorted(per.items(), key=lambda x: (x[0][0] != "fail", x[0][0] != "warn", -x[1])):
        L.append(f"| {s} | {c} | {k} |")
    L += ["", "## Limitations of this evaluation",
          "- Semantic quality (does the text answer the question, is the creative idea sensible) is NOT verified mechanically; only a sampled manual read was done outside this tool.",
          "- Booking and fixed-bundle rules, and cap supersession, are verified only partly: the independent layer checks caps from raw records; booking/bundle plans rely on the agent's engine logic (via `agent.verify`).",
          "- Image and video content is not analysed (no pixels, frames, OCR or audio); only copy, measured segment data and container facts are checked.",
          "- Verdict weights are our own and are not the official scorer's. Unpriced tests (no visible price) are listed as unverified, not as errors.", ""]
    L += ["## Verdict per case", "| case_id | verdict | reason | relevant steps |", "|---|---|---|---|"]
    for r in results:
        rs = [f for f in r["findings"] if f["severity"] in ("fail", "warn") or (f["severity"] == "unverified" and f["code"] not in ("semantic_quality", "trace_not_supplied"))]
        reason = "all mechanical checks passed" if not rs else "; ".join(f"{f['code']}: {f['detail']}" for f in rs[:3]) + (f" (+{len(rs) - 3} more)" if len(rs) > 3 else "")
        L.append(f"| {r['case_id']} | {r['verdict']} | {reason.replace('|', '/')[:420]} | {r['steps'].replace('|', '/')[:200]} |")
    return "\n".join(L) + "\n"


def _per_request(u: dict, key: str) -> str:
    """Measured total divided by the number of requests in the run; 'unknown' if either is missing."""
    n, t = u.get("requests_in_run"), u.get(key)
    if isinstance(n, (int, float)) and n > 0 and isinstance(t, (int, float)):
        return f"{t / n:.6f}".rstrip("0").rstrip(".") if t else "0"
    return "unknown"


def render_usage(usage: dict | None, trace_dir: Path | None, ids: list[str], runtime_s: float | None) -> str:
    u = usage or {}
    tool_calls = None
    if trace_dir is not None:
        tool_calls = 0
        for cid in ids:
            p = trace_dir / f"{cid}.jsonl"
            if p.is_file():
                tool_calls += sum('"type":"tool_call"' in ln for ln in p.read_text(encoding="utf-8").splitlines())
    def v(k):
        return u.get(k, "unknown")
    L = ["# Usage report", "",
         "Scope: the runtime agent run that generated the evaluated CSV. Coding-assistant (development) token usage and cost are NOT included and are not known to this report.", "",
         "| item | value |", "|---|---|",
         f"| requests in run | {v('requests_in_run')} |", f"| provider | {v('provider')} |", f"| model | {v('model')} |",
         f"| runtime model calls | {v('model_calls')} |", f"| input tokens | {v('input_tokens')} |", f"| output tokens | {v('output_tokens')} |",
         f"| total tokens | {v('total_tokens')} |", f"| average tokens per request | {_per_request(u, 'total_tokens')} |",
         f"| estimated total cost (USD) | {v('estimated_cost_usd')} |", f"| estimated cost per request (USD) | {_per_request(u, 'estimated_cost_usd')} |",
         f"| accepted model outputs | {v('accepted_outputs')} |",
         f"| fallbacks to deterministic text | {v('fallbacks_to_deterministic')} |",
         f"| agent tool calls (from traces) | {tool_calls if tool_calls is not None else 'unknown (no trace dir)'} |",
         f"| measured batch runtime (s) | {runtime_s if runtime_s is not None else 'unknown'} |",
         f"| python | {platform.python_version()} on {platform.system()} {platform.release()} |", "",
         "## Per-model breakdown", "No model was used (provider none, model none): there is no per-model breakdown; the overall totals are the rows above, all measured from the runtime usage tracker for the full 500-request run.", "",
         "## Method", "Figures come from the agent's own usage tracker (`--usage-out` JSON written by `code/main.py`) and from counting `tool_call` events in the per-case traces. "
         "The default agent is fully offline and deterministic: it makes no model or network calls, so calls, tokens and cost are genuinely zero. "
         "If a runtime provider is ever enabled, its calls, tokens, cost and fallbacks are recorded in the same tracker.", ""]
    if u.get("notes"):
        L += ["## Notes"] + [f"- {x}" for x in u["notes"]] + [""]
    return "\n".join(L)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dataset", default=str(ROOT / "dataset"))
    ap.add_argument("--input", default=str(ROOT / "output.csv"))
    ap.add_argument("--requests", choices=["scored", "sample"], default="scored")
    ap.add_argument("--traces", default=None, help="directory of <case_id>.jsonl traces")
    ap.add_argument("--usage", default=None, help="usage JSON written by code/main.py --usage-out")
    ap.add_argument("--runtime-seconds", type=float, default=None)
    ap.add_argument("--report", default=str(HERE / "evaluation.md"))
    ap.add_argument("--json", default=None, help="optional machine-readable diagnostics")
    ap.add_argument("--usage-report", default=None)
    ap.add_argument("--no-engine-layer", action="store_true")
    a = ap.parse_args(argv)
    dataset, csv_path = Path(a.dataset), Path(a.input)
    try:
        ids = expected_ids(dataset, a.requests)
        t0 = time.perf_counter()
        results, glob, _ = evaluate(dataset, csv_path, ids, Path(a.traces) if a.traces else None, not a.no_engine_layer)
    except (OSError, ValueError) as e:
        print(f"invalid input: {e}", file=sys.stderr)
        return 2
    dt = time.perf_counter() - t0
    Path(a.report).parent.mkdir(parents=True, exist_ok=True)
    Path(a.report).write_text(render_md(results, glob, a, csv_path, dt), encoding="utf-8", newline="\n")
    if a.json:
        Path(a.json).parent.mkdir(parents=True, exist_ok=True)
        Path(a.json).write_text(json.dumps({"file_problems": [g.to_json() for g in glob], "cases": results}, indent=1), encoding="utf-8", newline="\n")
    if a.usage_report:
        usage = json.loads(Path(a.usage).read_text(encoding="utf-8")) if a.usage else None
        Path(a.usage_report).write_text(render_usage(usage, Path(a.traces) if a.traces else None, ids, a.runtime_seconds), encoding="utf-8", newline="\n")
    n = Counter(r["verdict"] for r in results)
    print(f"evaluated {len(results)} cases: PASS {n['PASS']} REVIEW {n['REVIEW']} FAIL {n['FAIL']}; file problems {len(glob)}; report {a.report}")
    return 1 if n["FAIL"] or glob else 0


if __name__ == "__main__":
    sys.exit(main())
