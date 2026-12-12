"""Optional, provider-neutral prose refinement. OFF by default: the deterministic rationale is always the fallback.

A provider receives a bounded structured evidence packet and may return replacement rationale text. It can never change
allocations, metrics, citations, feasibility or statuses: only the `rationale` string is replaceable, and only if
`validate_prose` passes (no numbers or IDs outside the packet, length bound, non-empty plain text).
No provider SDK is bundled; configure one by implementing `ProseProvider` (see README). Runtime usage is tracked in UsageTracker.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional, Protocol

NUM = re.compile(r"\d+(?:[.,]\d+)*")
ID = re.compile(r"\b(?:ad|scope|delivery|case|ab-test|outcome-report|secondary-report|ad-limit|video-segment)_\d+\b")


class ProseProvider(Protocol):
    name: str
    model: str

    def refine(self, packet: dict) -> tuple[str, dict]:
        """Return (text, usage) where usage = {"input_tokens": int, "output_tokens": int, "cost_usd": float|None}."""


@dataclass
class UsageTracker:
    provider: str = "none"
    model: str = "none"
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: Optional[float] = 0.0
    accepted: int = 0
    fallbacks: int = 0
    notes: list[str] = field(default_factory=list)

    def to_json(self) -> dict:
        return {"provider": self.provider, "model": self.model, "model_calls": self.calls, "input_tokens": self.input_tokens,
                "output_tokens": self.output_tokens, "total_tokens": self.input_tokens + self.output_tokens,
                "estimated_cost_usd": self.cost_usd, "accepted_outputs": self.accepted, "fallbacks_to_deterministic": self.fallbacks,
                "notes": self.notes, "scope": "runtime agent only (coding-assistant usage is not included)"}


def packet_numbers(packet: dict) -> set[str]:
    import json
    txt = json.dumps(packet, default=str)
    return {n.replace(",", "") for n in NUM.findall(txt)}


def validate_prose(text: str, packet: dict, base: str, max_chars: int = 1600) -> list[str]:
    problems = []
    if not text or not text.strip():
        return ["empty"]
    if len(text) > max_chars:
        problems.append("too long")
    if "\n" in text.strip():
        problems.append("multi-line")
    allowed = packet_numbers(packet) | {n.replace(",", "") for n in NUM.findall(base)}
    for n in NUM.findall(text):
        if n.replace(",", "") not in allowed:
            problems.append(f"number not in evidence packet: {n}")
    import json
    allowed_ids = set(ID.findall(json.dumps(packet, default=str))) | set(ID.findall(base))
    for i in ID.findall(text):
        if i not in allowed_ids:
            problems.append(f"id not in evidence packet: {i}")
    return problems


def refine(provider: Optional[ProseProvider], packet: dict, base: str, usage: UsageTracker) -> tuple[str, Optional[str]]:
    """Return (rationale, fallback_reason). Never raises."""
    if provider is None:
        return base, None
    usage.provider, usage.model = provider.name, provider.model
    try:
        text, u = provider.refine(packet)
    except Exception as e:  # provider failure: deterministic fallback
        usage.calls += 1
        usage.fallbacks += 1
        return base, f"provider_error:{type(e).__name__}"
    usage.calls += 1
    usage.input_tokens += int(u.get("input_tokens", 0))
    usage.output_tokens += int(u.get("output_tokens", 0))
    if u.get("cost_usd") is None:
        usage.cost_usd = None
    elif usage.cost_usd is not None:
        usage.cost_usd += float(u["cost_usd"])
    problems = validate_prose(text, packet, base)
    if problems:
        usage.fallbacks += 1
        return base, "rejected:" + "; ".join(problems[:3])
    usage.accepted += 1
    return text.strip(), None
