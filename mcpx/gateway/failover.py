"""Automatic failover engine with circuit breakers and exponential backoff."""

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum

from mcpx.gateway.router import RouteCandidate, clone_request_for_candidate
from mcpx.providers.base import (
    ClassifiedError,
    ErrorCategory,
    NormalizedResponse,
    ProviderError,
    ProviderRequest,
)


class CircuitState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass
class _ProviderCircuit:
    state: CircuitState = CircuitState.CLOSED
    consecutive_failures: int = 0
    opened_at: float = 0.0
    cooldown_seconds: float = 60.0
    last_error_category: ErrorCategory | None = None


class CircuitBreakerRegistry:
    """In-memory per-provider circuit breaker state."""

    def __init__(self, failure_threshold: int = 3, default_cooldown_seconds: float = 60.0) -> None:
        self.failure_threshold = failure_threshold
        self.default_cooldown_seconds = default_cooldown_seconds
        self._circuits: dict[str, _ProviderCircuit] = {}

    def _get(self, provider: str) -> _ProviderCircuit:
        key = provider.lower()
        if key not in self._circuits:
            self._circuits[key] = _ProviderCircuit(cooldown_seconds=self.default_cooldown_seconds)
        return self._circuits[key]

    def get_state(self, provider: str) -> CircuitState:
        circuit = self._get(provider)
        if circuit.state == CircuitState.OPEN:
            elapsed = time.monotonic() - circuit.opened_at
            if elapsed >= circuit.cooldown_seconds:
                circuit.state = CircuitState.HALF_OPEN
        return circuit.state

    def is_available(self, provider: str) -> bool:
        return self.get_state(provider) in (CircuitState.CLOSED, CircuitState.HALF_OPEN)

    def record_success(self, provider: str) -> None:
        circuit = self._get(provider)
        circuit.state = CircuitState.CLOSED
        circuit.consecutive_failures = 0
        circuit.last_error_category = None

    def record_failure(
        self,
        provider: str,
        category: ErrorCategory,
        trip_immediately: bool = False,
        cooldown_override: float | None = None,
    ) -> None:
        circuit = self._get(provider)
        circuit.consecutive_failures += 1
        circuit.last_error_category = category
        if trip_immediately or circuit.consecutive_failures >= self.failure_threshold:
            circuit.state = CircuitState.OPEN
            circuit.opened_at = time.monotonic()
            circuit.cooldown_seconds = cooldown_override or (
                900.0
                if category == ErrorCategory.QUOTA_EXHAUSTED
                else self.default_cooldown_seconds
            )

    def status_snapshot(self, provider: str) -> dict[str, str | int | None]:
        state = self.get_state(provider)
        circuit = self._get(provider)
        return {
            "state": state.value,
            "consecutive_failures": circuit.consecutive_failures,
            "last_error_category": (
                circuit.last_error_category.value if circuit.last_error_category else None
            ),
        }


@dataclass
class RoutingAttempt:
    from_provider: str
    to_provider: str | None
    error_category: ErrorCategory
    reason: str
    attempt_number: int


@dataclass
class FailoverResult:
    response: NormalizedResponse
    failover_occurred: bool
    attempts: int
    routing_events: list[RoutingAttempt] = field(default_factory=list)


class AllProvidersFailedError(Exception):
    """Raised when no eligible provider could satisfy the request."""

    def __init__(self, errors: list[ClassifiedError]) -> None:
        self.errors = errors
        summary = "; ".join(f"{e.provider}:{e.category}={e.message}" for e in errors)
        super().__init__(f"All eligible providers failed: {summary}")


class FailoverEngine:
    """Executes provider requests with bounded retries, jittered backoff, and failover."""

    def __init__(
        self,
        circuit_breakers: CircuitBreakerRegistry,
        max_retries: int = 2,
        base_delay_seconds: float = 0.5,
        max_delay_seconds: float = 8.0,
        max_retry_after_seconds: float = 10.0,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.circuit_breakers = circuit_breakers
        self.max_retries = max_retries
        self.base_delay_seconds = base_delay_seconds
        self.max_delay_seconds = max_delay_seconds
        self.max_retry_after_seconds = max_retry_after_seconds
        self._sleep = sleep_fn

    def _compute_backoff(self, attempt: int, retry_after: float | None) -> float | None:
        if retry_after is not None:
            if retry_after > self.max_retry_after_seconds:
                return None  # Too long to wait; fail over immediately
            return max(0.0, retry_after)
        exp = min(self.max_delay_seconds, self.base_delay_seconds * (2**attempt))
        return exp * random.uniform(0.5, 1.0)

    async def execute(
        self,
        request: ProviderRequest,
        candidates: list[RouteCandidate],
    ) -> FailoverResult:
        if not candidates:
            raise AllProvidersFailedError([])

        eligible = [c for c in candidates if self.circuit_breakers.is_available(c.provider.name)]
        if not eligible:
            # If all circuits are open, allow trying the primary candidate as a last-resort probe
            eligible = [candidates[0]]

        errors: list[ClassifiedError] = []
        routing_events: list[RoutingAttempt] = []
        total_attempts = 0
        primary_provider = eligible[0].provider.name

        for idx, candidate in enumerate(eligible):
            provider = candidate.provider
            provider_req = clone_request_for_candidate(request, candidate.model)
            next_provider = eligible[idx + 1].provider.name if idx + 1 < len(eligible) else None

            for retry_attempt in range(self.max_retries + 1):
                total_attempts += 1
                try:
                    response = await provider.generate(provider_req)
                    self.circuit_breakers.record_success(provider.name)
                    return FailoverResult(
                        response=response,
                        failover_occurred=(provider.name != primary_provider),
                        attempts=total_attempts,
                        routing_events=routing_events,
                    )
                except ProviderError as err:
                    classified = err.classified
                except Exception as exc:
                    classified = provider.classify_error(exc)

                errors.append(classified)

                # Non-recoverable client/config errors: do NOT retry or fail over
                if not classified.is_retryable and not classified.should_failover:
                    if classified.trip_circuit_immediately:
                        self.circuit_breakers.record_failure(
                            provider.name, classified.category, trip_immediately=True
                        )
                    raise ProviderError(classified)

                # Retryable error on same provider if retry budget remains
                if classified.is_retryable and retry_attempt < self.max_retries:
                    delay = self._compute_backoff(retry_attempt, classified.retry_after_seconds)
                    if delay is not None:
                        await self._sleep(delay)
                        continue

                # Exhausted retries or immediate-failover error (e.g. QUOTA_EXHAUSTED)
                self.circuit_breakers.record_failure(
                    provider.name,
                    classified.category,
                    trip_immediately=classified.trip_circuit_immediately,
                )
                routing_events.append(
                    RoutingAttempt(
                        from_provider=provider.name,
                        to_provider=next_provider,
                        error_category=classified.category,
                        reason=classified.message,
                        attempt_number=total_attempts,
                    )
                )
                break  # Move to next provider candidate

        raise AllProvidersFailedError(errors)
