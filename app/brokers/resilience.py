"""Lightweight Circuit Breaker & Token Bucket rate limiter.

Adapted conceptually from MIT-licensed Kotak Neo Python SDK resilience patterns
for safe, bounded calls to broker market-data APIs and external LLM endpoints.
"""

import threading
import time
from collections.abc import Callable
from datetime import datetime, timezone
from enum import Enum
from typing import TypeVar

T = TypeVar("T")


class CircuitState(str, Enum):
    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


class CircuitBreakerOpenError(RuntimeError):
    """Raised when a call is blocked because the circuit breaker is OPEN."""

    def __init__(self, name: str, retry_after: float):
        super().__init__(f"Circuit breaker '{name}' is OPEN; retry after {retry_after:.1f}s.")
        self.name = name
        self.retry_after = retry_after


class CircuitBreaker:
    def __init__(
        self,
        name: str,
        failure_threshold: int = 5,
        success_threshold: int = 2,
        recovery_timeout: float = 60.0,
    ):
        self.name = name
        self.failure_threshold = failure_threshold
        self.success_threshold = success_threshold
        self.recovery_timeout = recovery_timeout
        self._state = CircuitState.CLOSED
        self._failure_count = 0
        self._success_count = 0
        self._last_failure_at: datetime | None = None
        self._lock = threading.Lock()

    @property
    def state(self) -> CircuitState:
        with self._lock:
            return self._state

    @property
    def failure_count(self) -> int:
        with self._lock:
            return self._failure_count

    def _elapsed_since_failure(self) -> float:
        if self._last_failure_at is None:
            return self.recovery_timeout
        return (datetime.now(timezone.utc) - self._last_failure_at).total_seconds()

    def call(self, fn: Callable[..., T], *args, **kwargs) -> T:
        with self._lock:
            if self._state == CircuitState.OPEN:
                elapsed = self._elapsed_since_failure()
                if elapsed < self.recovery_timeout:
                    raise CircuitBreakerOpenError(self.name, self.recovery_timeout - elapsed)
                self._state = CircuitState.HALF_OPEN
                self._success_count = 0

        try:
            result = fn(*args, **kwargs)
        except Exception:
            with self._lock:
                self._failure_count += 1
                self._last_failure_at = datetime.now(timezone.utc)
                if self._state == CircuitState.HALF_OPEN or self._failure_count >= self.failure_threshold:
                    self._state = CircuitState.OPEN
                    self._success_count = 0
            raise

        with self._lock:
            self._failure_count = 0
            if self._state == CircuitState.HALF_OPEN:
                self._success_count += 1
                if self._success_count >= self.success_threshold:
                    self._state = CircuitState.CLOSED
                    self._success_count = 0
        return result


class TokenBucket:
    """Thread-safe token bucket rate limiter (e.g. 25 req/sec for Kotak Neo quotes)."""

    def __init__(self, capacity: int = 25, refill_rate: float = 25.0):
        if capacity <= 0 or refill_rate <= 0:
            raise ValueError("capacity and refill_rate must be positive")
        self.capacity = capacity
        self.refill_rate = refill_rate
        self._tokens = float(capacity)
        self._last_refill = time.monotonic()
        self._lock = threading.Lock()

    def _refill(self) -> None:
        now = time.monotonic()
        elapsed = now - self._last_refill
        self._tokens = min(float(self.capacity), self._tokens + elapsed * self.refill_rate)
        self._last_refill = now

    def consume(self, tokens: float = 1.0) -> bool:
        with self._lock:
            self._refill()
            if self._tokens >= tokens:
                self._tokens -= tokens
                return True
            return False

    def acquire(self, tokens: float = 1.0, timeout: float = 5.0) -> None:
        deadline = time.monotonic() + timeout
        while True:
            if self.consume(tokens):
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Rate limit acquire timed out after {timeout:.2f}s.")
            time.sleep(min(0.04, remaining))
