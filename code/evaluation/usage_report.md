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
| estimated cost (USD) | 0.0 |
| accepted model outputs | 0 |
| fallbacks to deterministic text | 0 |
| agent tool calls (from traces) | 5149 |
| measured batch runtime (s) | 12.9 |
| python | 3.12.10 on Windows 11 |

## Method
Figures come from the agent's own usage tracker (`--usage-out` JSON written by `code/main.py`) and from counting `tool_call` events in the per-case traces. The default agent is fully offline and deterministic: it makes no model or network calls, so calls, tokens and cost are genuinely zero. If a runtime provider is ever enabled, its calls, tokens, cost and fallbacks are recorded in the same tracker.
