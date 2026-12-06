import threading
import time
from dataclasses import dataclass


@dataclass
class CircuitBreakerState:
    failure_threshold: int = 5
    cooldown_seconds: float = 30.0
    max_inflight_llm: int = 20

    def __post_init__(self) -> None:
        self._lock = threading.Lock()
        self._consecutive_failures = 0
        self._open_until = 0.0
        self._inflight = 0

    def try_acquire_llm_slot(self) -> tuple[bool, str]:
        """
        Check circuit breaker state and concurrency cap before calling the LLM.
        Returns (allowed, reason_code).
        """
        now = time.monotonic()
        with self._lock:
            if now < self._open_until:
                return False, "CIRCUIT_BREAKER_OPEN"
            if self._inflight >= self.max_inflight_llm:
                return False, "LLM_CONCURRENCY_SHED"
            self._inflight += 1
            return True, "OK"

    def release_llm_slot(self) -> None:
        with self._lock:
            if self._inflight > 0:
                self._inflight -= 1

    def record_success(self) -> None:
        with self._lock:
            self._consecutive_failures = 0
            self._open_until = 0.0

    def record_failure(self) -> None:
        now = time.monotonic()
        with self._lock:
            self._consecutive_failures += 1
            if self._consecutive_failures >= self.failure_threshold:
                self._open_until = now + self.cooldown_seconds

    def reset(self) -> None:
        with self._lock:
            self._consecutive_failures = 0
            self._open_until = 0.0
            self._inflight = 0


_default_breaker = CircuitBreakerState()


def get_breaker() -> CircuitBreakerState:
    return _default_breaker
