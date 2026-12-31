"""Shared numeric validation helpers for QA Gate, Tripo Runner, and Providers."""

from __future__ import annotations

import math
from typing import Any


def validate_non_negative_number(
    value: Any,
    name: str,
    *,
    allow_none: bool = False,
) -> float | None:
    """Validate that `value` is a finite non-negative number (rejects bool, NaN, +/-inf, < 0, non-numeric).

    When `allow_none=True`, `None` returns `None`. Explicit `0` / `0.0` is preserved and never
    confused with `None`.
    """
    if value is None:
        if allow_none:
            return None
        raise ValueError(f"Invalid value for '{name}': must be a finite non-negative number, got None")
    if isinstance(value, bool):
        raise ValueError(f"Invalid value for '{name}': boolean {value!r} is not a valid number")
    if isinstance(value, (int, float)):
        num = float(value)
    elif isinstance(value, str):
        s = value.strip()
        if not s:
            raise ValueError(f"Invalid value for '{name}': empty string is not a valid number")
        try:
            num = float(s)
        except ValueError as exc:
            raise ValueError(f"Invalid value for '{name}': {value!r} is not a valid number") from exc
    else:
        raise ValueError(
            f"Invalid value for '{name}': expected finite non-negative number, "
            f"got {type(value).__name__} ({value!r})"
        )

    if not math.isfinite(num):
        raise ValueError(f"Invalid value for '{name}': must be finite, got {value!r}")
    if num < 0.0:
        raise ValueError(f"Invalid value for '{name}': must be >= 0, got {num}")
    return num


def validate_finite_sum(a: float, b: float, label: str = "credit_sum") -> float:
    """Compute a + b and raise ValueError if the result overflows to non-finite."""
    total = a + b
    if not math.isfinite(total):
        raise ValueError(f"Numeric overflow for '{label}': {a} + {b} is not finite")
    return total
