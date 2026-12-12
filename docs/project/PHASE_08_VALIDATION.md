# Phase 8A validation - packaging and release verification

Status: 8A complete; 8B (local transcript packaging by the user) pending. Nothing submitted, committed, pushed or installed. No decision logic changed.

## Official layout (SUBMISSION.md / agent_trace_instructions.md) vs the Phase 8 prompt
No conflicts. Three uploads: `code.zip`, `output.csv`, `chat_transcript.zip` (root entries exactly `log.txt` + `agent-trace.zip`). `agent-trace.zip` holds `agent-trace/<tool>/...`. Not documented anywhere in the repo: deadline, size limits, upload fields, scoring weights, what "run through its API" means (no runtime model is required). These stay unresolved: check the portal.

## Baseline re-verified (fresh)
- All manifest artifacts and 500/500 traces match their Phase 7 hashes. `output.csv` 1,409,776 bytes, SHA-256 `40f320397f6a0cfec484b44ceb3e8fc7574442c3e92465ce39cb86c6ff2c9a77`, 500 rows in input order, header OK, no CR/BOM, 0 sample IDs.
- `python -I -X utf8 -m unittest discover -s code/tests -t code`: 249 tests OK.
- Evaluator on the final CSV with temp report paths: PASS 352 / REVIEW 148 / FAIL 0, 0 file problems; verdicts identical to `build/phase7/eval.json`; `usage_report.md` byte-identical; `evaluation.md` differs only in the runtime line.
- Git: HEAD is `d335bb1` ("phase 7 completed", made by the user). Phase 8 changed only `code/README.md` and `code/requirements.txt` (uncommitted). Revision alone does not reproduce the Phase 8 README text.

## Dependency audit
Imports are stdlib only except `PIL` in `agent/media_facts.py` (guarded). With `PIL` import blocked (`build/phase8/nopil.py`), `output.csv` is byte-identical (same SHA-256). requirements.txt now states this. Not tested: other Python versions (3.12.10 only).

## code.zip
Built by `build/phase8/make_code_zip.py` (allowlist; fixed timestamps; staging dir `submission-stage/`; previous zip moved to `build/phase8/code.zip.previous`).
- 558 entries, 745,948->746,016 bytes after the final README fix: **746,016 bytes, SHA-256 `43b003e0890c820cbcdbac050f2b1910af6cedd4991c4a91a3bb944a154c18fc`** (also in `build/phase8/code_zip.sha256`).
- Layout: root `README.md`, `main.py`, `requirements.txt`; `agent/` (30), `evaluation/` (5, incl. `evaluation.md`, `usage_report.md`), `tests/` (13), `scripts/` (4), `runtime_traces/` (500, from the Phase 7 final run), `run_artifacts/` (`usage.json`, `eval.json`, `timing.json`, same run).
- Checks: testzip OK; no duplicates, absolute/traversal paths, nested zips, dataset, .git, .env, build output, `output.csv`; no local user paths inside traces/reports (grep); traces equal the Phase 7 inventory hashes (0 mismatches/500); reports and usage/eval JSON byte-identical to canonical.
- Doc fix: README gained a "Using this README from the extracted code.zip" section (zip layout, `--dataset`, the ONE command). It also states that the evaluator CLI default dataset and one CLI test use `<parent>/dataset` and ignore `ORCHESTRATE_DATASET_DIR` (a first draft wrongly claimed otherwise; found by the extraction test; no code change made).

## Clean extraction test (scratchpad, not the repo)
- Extracted `code.zip`; ran `python -I -X utf8 main.py --dataset <repo>/dataset ...` with PYTHONPATH and API keys unset: 500 rows, 0 failures, 0 runtime model calls, 11.6 s; CSV SHA-256 identical to the release hash; 500 traces written.
- Extracted evaluator: PASS 352 / REVIEW 148 / FAIL 0, 0 file problems, exit 0; usage report byte-identical to the shipped one.
- Extracted tests: with the dataset at `<parent>/dataset`, 249 OK. With only `ORCHESTRATE_DATASET_DIR` set, 248 pass and `test_cli_exit_codes_and_reports` fails (evaluator CLI default ignores the env var). Documented, not changed.
- Not a pristine machine: same Windows host, Python 3.12.10 with site packages present (but `python -I` ignores user site; Pillow-blocked run covers the one optional package).

## Transcript sources (read-only discovery)
- Claude Code session `%USERPROFILE%\.claude\projects\c--Users-dm240-Desktop-hackathon\f04cf056-531a-4f04-bab2-6c801635434a.jsonl` (~9.9 MB, 2.7k lines, still growing while this session is open) plus `<session>/subagents/agent-a158dbc84aa520b9e.jsonl` + `.meta.json` (the one web-fetch subagent) and `<session>/tool-results/b157t68w9.txt`.
- Deliberately excluded: the project folder's `memory/`, `subagents/model-calls/` (internal records), every other project/session. No Antigravity `brain/` conversation mentions this repo (read-only grep) and no export function was invoked; Antigravity is only the host of the Claude Code extension.
- The parent project folder name covers the whole `hackathon` directory; only this one session is in it.
- Not done: nothing copied into the final `agent-trace/`; a trial stage was run to test the script, moved to `build/phase8/stage-dryrun-agent-trace/`, and a full dry run of both scripts in a throwaway fake repo passed all 27 checks.
- The staged copies contain 24 e-mail-like strings (the user's e-mail address appears in injected context). The stage script does not redact them; the user decides. No secret-pattern matches were found.

## Handoff scripts (`build/phase8/`)
`stage_transcript.py` (copy allowlist, stability check, JSONL validation, secret redaction in copies, report) and `finalize_release.py --reviewed` (build `agent-trace.zip`, `chat_transcript.zip`, verify all three uploads, write `final_manifest.json`, print `PHASE 8B FINAL VERIFICATION`, exit nonzero on any failed check). Both syntax-checked (py_compile) and dry-run.

## Known limitations
No semantic vision (geometry, copy and measured segments only); "run through its API" ambiguous; 148 REVIEW verdicts retained; evaluator weights are not official and no official score exists; deadline unknown; transcript completeness cannot be proven by script; log.txt headings before this phase are date-only (not strict `## [ISO-8601 timestamp]`) and Phase 4-7 entries are condensed summaries - see the correction entry in log.txt.

## Phase 8 correction (approved by the user): usage_report fields
`problem_statement.md` ("Token Usage and Cost Analysis") requires total tokens, average tokens per request, estimated total cost and estimated cost per request; the earlier report lacked three of them. Fixed in `code/evaluation/main.py` (`render_usage`, report writer only; no allocation/creative/decision logic, `output.csv` unchanged: SHA-256 `40f320397f6a0cfec484b44ceb3e8fc7574442c3e92465ce39cb86c6ff2c9a77`). New unit test `UsageReportFields` (250 tests). Regenerated `code/evaluation/usage_report.md` from the measured run (0 calls, 0 tokens, $0, 500 requests). `code.zip` rebuilt: **746,711 bytes, SHA-256 `07148bb00b9fa48fda3d412e267d069dfd84aa79548006b370554d4378b1c88e`** (supersedes the 746,016-byte file above). `evaluation.md` is unchanged.
