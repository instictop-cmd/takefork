"""Request budget, retry backoff and Retry-After handling.

Budget rules (PRD §4.2/§4.3):

* Every outbound HTTP request, including retries, consumes one unit.
* The hard cap (default 60) is never exceeded.
* 20% of the cap is reserved for refinement; base scoring uses
  ``max_requests - reserve_requests`` unless the caller explicitly plans
  refinement with the same ``Budget`` instance (``phase="refinement"``).
* 429 / 5xx / timeout / transport failures may be retried at most
  ``max_retries`` times (default 2) with bounded exponential backoff and
  jitter.  ``Retry-After`` is honoured (clamped to ``max_delay_s``).
* Auth (401/403), malformed/unsupported/safety 4xx and malformed 200
  responses are not retried.

Public API
----------
``Budget(max_requests=60, reserve_fraction=0.2)`` with thread-safe
``try_acquire(retry=False, phase="scoring")``, ``release_unused_request``,
``can_acquire(...)``, ``remaining``, ``scoring_remaining``,
``reserve_requests``, ``scoring_limit``, ``requests``, ``retries`` and
``snapshot()``.
``BackoffPolicy(max_retries=2, base_delay_s=0.5, max_delay_s=30.0,
jitter_fraction=0.25, jitter_source=None).compute_delay(retry_number,
retry_after_seconds=None) -> float``
``parse_retry_after_header(value, *, now=None) -> float | None``
"""

from __future__ import annotations

import math
import random
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Literal

from takefork.core.models import DEFAULT_MAX_REQUESTS

DEFAULT_RESERVE_FRACTION = 0.20
DEFAULT_MAX_RETRIES = 2
DEFAULT_BASE_DELAY_S = 0.5
DEFAULT_MAX_DELAY_S = 30.0
DEFAULT_JITTER_FRACTION = 0.25

BudgetPhase = Literal["scoring", "refinement"]


@dataclass(frozen=True)
class BudgetSnapshot:
    max_requests: int
    reserve_fraction: float
    reserve_requests: int
    scoring_limit: int
    requests: int
    retries: int
    remaining: int
    scoring_remaining: int

    def to_dict(self) -> dict[str, int | float]:
        return {
            "max_requests": self.max_requests,
            "reserve_fraction": self.reserve_fraction,
            "reserve_requests": self.reserve_requests,
            "scoring_limit": self.scoring_limit,
            "requests": self.requests,
            "retries": self.retries,
            "remaining": self.remaining,
            "scoring_remaining": self.scoring_remaining,
        }


def reserve_for_budget(
    max_requests: int, reserve_fraction: float = DEFAULT_RESERVE_FRACTION
) -> int:
    """Number of requests held back for refinement (floored)."""
    if isinstance(max_requests, bool) or not isinstance(max_requests, int) or max_requests < 1:
        raise ValueError("max_requests must be a positive integer")
    if not isinstance(reserve_fraction, (int, float)) or isinstance(reserve_fraction, bool):
        raise ValueError("reserve_fraction must be numeric")
    if not math.isfinite(reserve_fraction) or not (0.0 <= reserve_fraction <= 1.0):
        raise ValueError("reserve_fraction must be between 0 and 1")
    return int(max_requests * reserve_fraction)


class Budget:
    """Thread-safe outbound request counter shared by scoring and refinement."""

    def __init__(
        self,
        max_requests: int = DEFAULT_MAX_REQUESTS,
        *,
        reserve_fraction: float = DEFAULT_RESERVE_FRACTION,
    ) -> None:
        if isinstance(max_requests, bool) or not isinstance(max_requests, int) or max_requests < 1:
            raise ValueError("max_requests must be a positive integer")
        if isinstance(reserve_fraction, bool) or not isinstance(reserve_fraction, (int, float)):
            raise ValueError("reserve_fraction must be numeric")
        if not math.isfinite(reserve_fraction) or not (0.0 <= reserve_fraction <= 1.0):
            raise ValueError("reserve_fraction must be between 0 and 1")
        self.max_requests = max_requests
        self.reserve_fraction = float(reserve_fraction)
        self.reserve_requests = reserve_for_budget(max_requests, reserve_fraction)
        self.scoring_limit = max_requests - self.reserve_requests
        self._requests = 0
        self._retries = 0
        self._lock = threading.RLock()

    @property
    def requests(self) -> int:
        with self._lock:
            return self._requests

    @property
    def retries(self) -> int:
        with self._lock:
            return self._retries

    @property
    def remaining(self) -> int:
        with self._lock:
            return max(0, self.max_requests - self._requests)

    @property
    def scoring_remaining(self) -> int:
        with self._lock:
            return max(0, self.scoring_limit - self._requests)

    @property
    def reserve_remaining(self) -> int:
        return max(0, self.remaining - self.scoring_remaining)

    def effective_limit(self, phase: BudgetPhase = "scoring") -> int:
        if phase == "refinement":
            return self.max_requests
        if phase == "scoring":
            return self.scoring_limit
        raise ValueError(f"unknown budget phase: {phase!r}")

    def can_acquire(self, *, phase: BudgetPhase = "scoring") -> bool:
        with self._lock:
            return self._requests < self.effective_limit(phase)

    def try_acquire(self, *, retry: bool = False, phase: BudgetPhase = "scoring") -> bool:
        """Reserve one outbound request; returns False when the cap is reached."""
        with self._lock:
            if self._requests >= self.effective_limit(phase):
                return False
            self._requests += 1
            if retry:
                self._retries += 1
            return True

    def release_unused_request(self, *, retry: bool = False) -> None:
        """Undo an acquired request that was never sent (e.g. cancelled race)."""
        with self._lock:
            if self._requests > 0:
                self._requests -= 1
            if retry and self._retries > 0:
                self._retries -= 1

    def snapshot(self) -> BudgetSnapshot:
        with self._lock:
            remaining = max(0, self.max_requests - self._requests)
            scoring_remaining = max(0, self.scoring_limit - self._requests)
            return BudgetSnapshot(
                max_requests=self.max_requests,
                reserve_fraction=self.reserve_fraction,
                reserve_requests=self.reserve_requests,
                scoring_limit=self.scoring_limit,
                requests=self._requests,
                retries=self._retries,
                remaining=remaining,
                scoring_remaining=scoring_remaining,
            )


@dataclass(frozen=True)
class BackoffPolicy:
    """Bounded exponential backoff with jitter and Retry-After support."""

    max_retries: int = DEFAULT_MAX_RETRIES
    base_delay_s: float = DEFAULT_BASE_DELAY_S
    max_delay_s: float = DEFAULT_MAX_DELAY_S
    jitter_fraction: float = DEFAULT_JITTER_FRACTION
    jitter_source: Callable[[], float] | None = None

    def __post_init__(self) -> None:
        if (
            isinstance(self.max_retries, bool)
            or not isinstance(self.max_retries, int)
            or self.max_retries < 0
        ):
            raise ValueError("max_retries must be a non-negative integer")
        for name, value in (
            ("base_delay_s", self.base_delay_s),
            ("max_delay_s", self.max_delay_s),
            ("jitter_fraction", self.jitter_fraction),
        ):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{name} must be numeric")
            if not math.isfinite(value) or value < 0:
                raise ValueError(f"{name} must be finite and non-negative")
        if self.max_delay_s < self.base_delay_s and self.max_delay_s != 0:
            # Allowed, but never let base exceed the declared bound.
            pass

    def _random(self) -> float:
        value = self.jitter_source() if self.jitter_source is not None else random.random()
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return 0.0
        value = float(value)
        if not math.isfinite(value):
            return 0.0
        return min(1.0, max(0.0, value))

    def compute_delay(self, retry_number: int, retry_after_seconds: float | None = None) -> float:
        """Delay before retry ``retry_number`` (1-based).

        Exponential term is ``base * 2**(retry_number-1)``, plus up to
        ``jitter_fraction`` of that term, capped at ``max_delay_s``.  A valid
        ``Retry-After`` raises the delay to at least that value (still capped
        at ``max_delay_s`` so a job never sleeps unboundedly).
        """
        if isinstance(retry_number, bool) or not isinstance(retry_number, int) or retry_number < 1:
            raise ValueError("retry_number must be an integer >= 1")
        if self.max_delay_s <= 0:
            delay = 0.0
        else:
            exponent = min(retry_number - 1, 30)
            base_term = self.base_delay_s * (2**exponent)
            jitter = base_term * self.jitter_fraction * self._random()
            delay = min(self.max_delay_s, base_term + jitter)
        if retry_after_seconds is not None and (
            not isinstance(retry_after_seconds, bool)
            and isinstance(retry_after_seconds, (int, float))
            and math.isfinite(retry_after_seconds)
            and retry_after_seconds >= 0
        ):
            candidate = float(retry_after_seconds)
            candidate = min(candidate, self.max_delay_s) if self.max_delay_s > 0 else 0.0
            delay = max(delay, candidate)
        return max(0.0, float(delay))


def parse_retry_after_header(
    value: str | None,
    *,
    now: Callable[[], datetime] | None = None,
) -> float | None:
    """Parse an HTTP ``Retry-After`` header (delta-seconds or HTTP-date)."""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        seconds = None
    if seconds is not None:
        if not math.isfinite(seconds) or seconds < 0:
            return None
        return seconds
    try:
        parsed = parsedate_to_datetime(text)
    except (TypeError, ValueError, OverflowError):
        return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    current = now() if now is not None else datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    delta = (parsed - current).total_seconds()
    if not math.isfinite(delta):
        return None
    return max(0.0, delta)
