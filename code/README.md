# Solution README - "Are the campaigns working?"

Offline, deterministic agent: no network, no API key, no model calls. Standard library only (Python 3.12). numpy/pandas/scipy/Pillow are not required.

## Run (from any directory)
```
python -I -X utf8 code/main.py                       # scored requests -> <repo>/output.csv (+ nothing else)
python -I -X utf8 code/main.py --requests sample --output build/sample.csv --trace-dir build/traces
python -I -X utf8 code/main.py --cases case_01,case_02 --requests sample --output build/two.csv
```
Flags: `--dataset DIR`, `--requests {scored,sample,all}`, `--cases`, `--output`, `--trace-dir` (one JSONL per case), `--usage-out`, `--model-provider none`, `--allow-partial`.
Exit codes: 0 ok, 2 case failures (nothing written unless `--allow-partial`), 3 unknown case ids, 4 output failed schema re-check. Output is written atomically (UTF-8, LF).

## Tests and validation
```
python -I -X utf8 -m unittest discover -s code/tests -t code
python -I -X utf8 code/scripts/phase5_validate.py
```
`agent/verify.py: verify_csv(path, store)` re-reads a CSV and independently re-validates every row (evaluator hand-off for Phase 6).

## Design
Evidence is read only through the case-bound `CaseEvidence` (as_of inclusive, latest visible revision, NULL = pending). `runner.run_case` calls traced tools, allocates (`decision.allocate_case`), validates independently, analyses (`analysis.analyze_case`), composes a fact-based rationale and serialises to the 8-column schema. Details: `docs/project/ARCHITECTURE.md`.

## Runtime model
None is used (0 calls, 0 tokens). `agent/prose.py` defines an optional provider interface that can only reword the rationale and is rejected if it adds numbers/ids; no provider is bundled.

## Limits
Images/videos are not analysed at runtime (copy lines and measured segment windows only). Samples in `dataset/sample_output.csv` are used only in validation scripts, never at runtime.

## Evaluator
```
python -I -X utf8 code/evaluation/main.py --requests scored --input output.csv --traces <trace_dir> --usage <usage.json> \
    --report code/evaluation/evaluation.md --usage-report code/evaluation/usage_report.md --runtime-seconds <N>
```
Independent of the agent: it reads the raw SQLite files itself (`evaluation/raw.py`), recomputes metrics/caps/citations, validates traces, and emits one PASS / REVIEW / FAIL verdict per case with reasons and the relevant retrieval steps. REVIEW means valid but with warnings or unverifiable claims; semantic quality is never claimed verified. Exit codes: 0 no FAIL, 1 FAIL/file problem, 2 invalid input. Mutation tests: `code/tests/test_evaluator.py`.

## Reproduce the final release
```
python -I -X utf8 code/main.py --requests scored --output output.csv --trace-dir <trace_dir> --usage-out <usage.json>
python -I -X utf8 code/evaluation/main.py --requests scored --input output.csv --traces <trace_dir> --usage <usage.json> --report code/evaluation/evaluation.md --usage-report code/evaluation/usage_report.md --runtime-seconds <N> --json <diag.json>
```
Output is deterministic (three runs byte-identical); only trace metadata (`started_at_utc`) varies. No model costs: the runtime uses no model. Dependencies: see `code/requirements.txt` (standard library only).

## Using this README from the extracted code.zip
`code.zip` holds the contents of `code/` at its root (so `main.py`, `agent/`, `evaluation/`, `README.md`, `requirements.txt` sit at the top level; there is no enclosing `code/` folder and no nested zip). Replace `code/main.py` with `main.py` and `code/evaluation/main.py` with `evaluation/main.py` in the commands above. Extra files in the zip: `runtime_traces/<case_id>.jsonl` (the 500 scored runtime traces of the run that produced the submitted `output.csv`), `run_artifacts/usage.json` (runtime usage of that run: 0 model calls, 0 tokens, $0), `run_artifacts/eval.json` (machine-readable evaluator output for that run) and `run_artifacts/timing.json` (measured wall time).

**The dataset is not in the zip.** Supply the original kickoff `dataset/` directory with `--dataset <path>` (or set `ORCHESTRATE_DATASET_DIR`); the default `<repo>/dataset` only resolves when the code sits in a checkout.

**ONE command to reproduce `output.csv`** (run from the extracted directory; Windows `py -3.12 -I -X utf8`, otherwise `python3 -I -X utf8`):
```
python -I -X utf8 main.py --dataset <path-to-dataset> --requests scored --output output.csv --trace-dir traces_new --usage-out usage_new.json
```
Expected `output.csv` SHA-256: `40f320397f6a0cfec484b44ceb3e8fc7574442c3e92465ce39cb86c6ff2c9a77` (verified byte-identical with and without Pillow). The evaluator (`evaluation/main.py`, same flags as above plus `--dataset <path>`) regenerates `evaluation/evaluation.md` and `usage_report.md`; the committed reports were produced from the shipped traces and `run_artifacts/usage.json`.
Tests (`python -I -X utf8 -m unittest discover -s tests -t .`) load the real data and expect the dataset at `<parent-of-extracted-dir>/dataset` (i.e. extract the zip into a folder that sits next to `dataset/`). `ORCHESTRATE_DATASET_DIR` is honoured by `main.py` and most tests, but the evaluator CLI default and one CLI test use `<parent>/dataset`; pass `--dataset` to the evaluator explicitly otherwise.
