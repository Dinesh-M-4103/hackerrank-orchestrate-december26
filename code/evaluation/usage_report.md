# Usage report

Scope: the runtime agent run that generated the evaluated CSV. Coding-assistant (development) token usage and cost are NOT included and are not known to this report.

| item | value |
|---|---|
| requests in run | 500 |
| provider | none |
| model | none |
| runtime model calls | 0 |
| input tokens | 0 |
| output tokens | 0 |
| total tokens | 0 |
| average tokens per request | 0 |
| estimated total cost (USD) | 0.0 |
| estimated cost per request (USD) | 0 |
| accepted model outputs | 0 |
| fallbacks to deterministic text | 0 |
| agent tool calls (from traces) | 5149 |
| measured batch runtime (s) | 12.9 |
| python | 3.12.10 on Windows 11 |

## Per-model breakdown
No model was used (provider none, model none): there is no per-model breakdown; the overall totals are the rows above, all measured from the runtime usage tracker for the full 500-request run.

## Method
Figures come from the agent's own usage tracker (`--usage-out` JSON written by `code/main.py`) and from counting `tool_call` events in the per-case traces. The default agent is fully offline and deterministic: it makes no model or network calls, so calls, tokens and cost are genuinely zero. If a runtime provider is ever enabled, its calls, tokens, cost and fallbacks are recorded in the same tracker.
