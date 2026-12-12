# PHASE 5 VALIDATION - agent integration

Date: 2026-12-12. Nothing was submitted; no root `output.csv`; no archives. All runs wrote to git-ignored `build/phase5/`.

## 1. Commands and actual results (repo root)
| Command | Result |
|---|---|
| `python -I -X utf8 -m unittest discover -s code/tests -t code` | 195 tests OK (161 prior + 34 new in `test_phase5.py`) |
| `python -I -X utf8 code/scripts/phase2_validate.py` | sample metric reconciliation: 270 entries matched, 0 mismatched (2152 field checks, as in Phase 2) |
| `python -I -X utf8 code/scripts/phase3_validate.py` | 37/37 sample allocations exact; 500 scored: 483 allocated, 17 hold, 0 invalid |
| `python -I -X utf8 code/scripts/phase4_validate.py` | 0 errors, 0 invalid citations, 0 budget/test violations, deterministic |
| `python -I -X utf8 code/scripts/phase5_validate.py` | PASS (details below) |
| `python -I -X utf8 code/main.py --requests scored --output build/phase5/scored_a.csv --trace-dir build/phase5/traces_scored --usage-out build/phase5/usage_scored.json` | 500 rows, failed=0, 3.4 s, runtime model calls=0 |

## 2. Sample comparison (fixtures used for validation only)
37 cases: allocations exact 37/37; unallocated exact 37/37; metric pair sets exact 37/37; 270 metric entries compared: primary value, primary status and `meets_limit` equal in 270/270; presence of creative recs equal 37/37; presence of comparisons equal 37/37; analyzed count equal 37/37; proposed count equal 37/37. Prose, creative wording and evidence-ref lists are not compared (free text). Three earlier creative-reference differences (case_32, 636, 637) are not machine-checkable here because the references are visual wording; we did not copy fixture text.

## 3. 500 scored cases (invariants, not scores)
- Rows 500, failed 0, schema problems 0, `verify_csv` problems 0 (re-parses the CSV, re-runs the independent validator, bundle-plan check, citation resolution).
- Determinism: two runs gave identical SHA-256 `aec6e40e0dd9243f5c7fc735450a0b30253140ebb98cbfccc6968ca0cb128137` (value for this code version; changes when code changes).
- Runtime 3-12 s for the batch depending on tracing/tracemalloc; peak Python heap 12.1 MB (tracemalloc, store excluded from start).
- Allocated 483 / hold 17.
- Proposed tests: 111 total = 20 priced (a quote or question price exists) + 91 unpriced (cost omitted, not assumed free); 8 priced proposals do not fit the budget (`fits_budget=false`); 6 have a deadline check. Analyzed comparisons 64. Creative recommendations 115 (1 is a new-ad brief).
- The earlier "133 vs 77" figure compared an intent regex (any mention) with the strict detector. After the audit the detector wants test=118 and the output has 111 proposals; the 7 difference are requests whose test cannot be planned (reported in the rationale as "Not provided").
- Rationale length mean 402, max 1015 characters.

## 4. Traces
Format: one JSONL file per case in `--trace-dir` (git-ignored): a `meta` line (runner, mode, provider, started_at_utc), then `tool_call` events (tool, args, status, result_count, source_ids, error) and engine notes (`intent`, `decision`, `validation`, `consistency`, `analysis`, `serialization` with row sha256, `usage`). 500 files, 5169 tool calls: 0 errors, 40 `empty` (peer benchmark/AB tools legitimately returning nothing). All tool source_ids resolve to case-visible evidence (this check found a pseudo id `request.question`, now mapped to the case id). The official docs do not define a runtime trace format, so this is our own format.

## 5. Runtime model decision
No LLM is used. README only requires `python3 code/main.py`; the phrase "run through its API" in AGENTS.md is ambiguous (the agent's API vs a model API) and is NOT claimed as resolved. `prose.py` offers an optional provider-neutral interface (validated, fallback to deterministic text, cannot alter numbers, citations, allocations). No SDK, key or provider is configured; usage = 0 calls, 0 tokens, $0.

## 6. Media
Capabilities probed: Pillow and numpy only; no ffmpeg, OpenCV, OCR or vision model. The runtime agent does not analyse pixels, frames, OCR or audio. Creative output cites copy lines and measured video-segment windows only. The 1 new-brief case (case_275) now gets a brief built from the best ad's copy/CTA, the campaign goal and audience scope; the scene is explicitly "a proposal, not an observed one" and peer ads are idea-only (peer image not inspected). Remediation for Phase 6: optionally approve a small frame-extraction dependency, or accept the limitation.

## 7. Risk decisions
- `no_cap_evidence`: conservative default kept (not funded). Sensitivity: 22 scored cases / 30 pairs are excluded only for this reason; 14 holds would change. Not an official rule either way.
- 9 funded pairs carry placement-content requirements (crop, one image, footage): unknown without vision; reported as warnings, never as cleared.
- `remaining_capacity`: 0 excludes; positive values are warnings (unit unverified).
- No scored question needs cohort/date-window subsetting (57 "reference delivery" mentions are analysis-only).
- Fixed bundles (case_293, case_442): runner and verifier check them as a plan (`fixed_options.check_plan`), combined projected rate 10% passes `<=10` on equality; values are labelled projected.

## 8. Known limitations
Rationale/creative text quality unscored; regex intent/test detection untested on hidden phrasing; 91 unpriced proposals depend on no price being stated; no official evaluator or weights; transcript export not performed; `chat_transcript.zip` and `code.zip` not built.
