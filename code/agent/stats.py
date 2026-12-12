"""Descriptive statistics for rates and counts (stdlib only, no invented variance for money metrics).

Conventions: counts are ints; rates are percentages (0-100) as float for intervals and Fraction where exact comparison matters.
* Wilson score interval: valid for a binomial proportion from independent trials. Report data are aggregated review counts, so
  independence within a delivery is an ASSUMPTION; the result is labelled `assumes_independent_trials`.
* Two-arm difference: Newcombe hybrid-score interval from the two Wilson intervals. Reported only when both arms have a
  denominator > 0. It is descriptive uncertainty; this module NEVER declares significance and never overrides eligibility rules.
* No interval for cost per outcome / net value: no variance model is supported by the data.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from typing import Optional

Z95 = 1.959963984540054  # two-sided 95%, standard normal quantile (constant, not a tuned threshold)


@dataclass(frozen=True)
class Proportion:
    numerator: int
    denominator: int

    @property
    def defined(self) -> bool:
        return self.denominator > 0

    @property
    def pct(self) -> Optional[Fraction]:
        return Fraction(100 * self.numerator, self.denominator) if self.denominator > 0 else None


def pool(parts: list[tuple[int, int]]) -> Proportion:
    """Pool counts and denominators (never average rates)."""
    return Proportion(sum(n for n, _ in parts), sum(d for _, d in parts))


def wilson(p: Proportion, z: float = Z95) -> Optional[tuple[float, float]]:
    if p.denominator <= 0 or p.numerator < 0 or p.numerator > p.denominator:
        return None
    n, x = p.denominator, p.numerator
    ph = x / n
    den = 1 + z * z / n
    centre = (ph + z * z / (2 * n)) / den
    half = z * math.sqrt(ph * (1 - ph) / n + z * z / (4 * n * n)) / den
    return (100 * max(0.0, centre - half), 100 * min(1.0, centre + half))


def difference_pp(a: Proportion, b: Proportion) -> Optional[Fraction]:
    """a - b in percentage points (exact)."""
    if not (a.defined and b.defined):
        return None
    return a.pct - b.pct


def relative_difference(a: Proportion, b: Proportion) -> Optional[Fraction]:
    """(a - b) / b; None when b is undefined or zero."""
    if not (a.defined and b.defined) or b.numerator == 0:
        return None
    return (a.pct - b.pct) / b.pct


def newcombe_diff_ci(a: Proportion, b: Proportion, z: float = Z95) -> Optional[tuple[float, float]]:
    wa, wb = wilson(a, z), wilson(b, z)
    if wa is None or wb is None:
        return None
    pa, pb = float(a.pct), float(b.pct)
    lo = (pa - pb) - math.sqrt((pa - wa[0]) ** 2 + (wb[1] - pb) ** 2)
    hi = (pa - pb) + math.sqrt((wa[1] - pa) ** 2 + (pb - wb[0]) ** 2)
    return (lo, hi)


def cost_per_outcome(spend: Decimal, outcomes: int) -> Optional[Fraction]:
    return Fraction(spend) / outcomes if outcomes > 0 else None


def small_sample(denominator: int, heuristic: int = 20) -> bool:
    """Heuristic flag only (config.SMALL_SAMPLE_HEURISTIC); not an official threshold."""
    return denominator < heuristic


def describe(a: Proportion, b: Proportion) -> dict:
    wa, wb = wilson(a), wilson(b)
    ci = newcombe_diff_ci(a, b)
    return {
        "a": {"n": a.numerator, "d": a.denominator, "pct": float(a.pct) if a.defined else None, "wilson95": wa},
        "b": {"n": b.numerator, "d": b.denominator, "pct": float(b.pct) if b.defined else None, "wilson95": wb},
        "diff_pp": float(difference_pp(a, b)) if difference_pp(a, b) is not None else None,
        "newcombe95_diff_pp": ci,
        "ci_excludes_zero": (ci is not None and (ci[0] > 0 or ci[1] < 0)),
        "assumes_independent_trials": True,
        "small_sample": small_sample(a.denominator) or small_sample(b.denominator),
        "note": "descriptive uncertainty only; not a significance claim",
    }
