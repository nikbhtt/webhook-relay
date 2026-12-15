"""Forward stored events to the internal target with retries.

Retry policy:
- 2xx: delivered.
- 408, 425, 429 and 5xx, timeouts and connection errors: retry with
  exponential backoff and full jitter, capped. A Retry-After header on 429/503
  is respected if it is longer than the computed delay.
- Any other 4xx: the target rejected the payload, so retrying cannot help.
  The event goes straight to the dead-letter list for a human to look at.
- After ``max_attempts`` the event is dead-lettered as well.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Callable, Protocol

from .config import RelayConfig
from .store import Event, Store

RETRYABLE = {408, 425, 429}


@dataclass
class Response:
    status: int
    headers: dict


class Sender(Protocol):
    def __call__(self, url: str, body: bytes, headers: dict, timeout: float) -> Response: ...


class TransportError(Exception):
    """Timeout, DNS failure, refused connection and the like."""


def httpx_sender(url: str, body: bytes, headers: dict, timeout: float) -> Response:
    import httpx
    try:
        r = httpx.post(url, content=body, headers=headers, timeout=timeout)
    except httpx.HTTPError as exc:  # timeouts and connection errors
        raise TransportError(f"{type(exc).__name__}: {exc}") from exc
    return Response(r.status_code, dict(r.headers))


def backoff(attempt: int, base: float, cap: float, rng: random.Random) -> float:
    """Full-jitter exponential backoff for the given (1-based) attempt number."""
    ceiling = min(cap, base * (2 ** (attempt - 1)))
    return rng.uniform(ceiling / 2, ceiling)


def _retry_after(headers: dict) -> float | None:
    for k, v in headers.items():
        if k.lower() == "retry-after":
            try:
                return max(0.0, float(v))
            except ValueError:
                return None
    return None


@dataclass
class Outcome:
    event_id: int
    result: str  # delivered | retry | dead
    detail: str


class Deliverer:
    def __init__(self, config: RelayConfig, store: Store, sender: Sender = httpx_sender,
                 clock: Callable[[], float] | None = None, rng: random.Random | None = None):
        import time
        self.config = config
        self.store = store
        self.sender = sender
        self.clock = clock or time.time
        self.rng = rng or random.Random()

    def _headers(self, ev: Event) -> dict:
        return {
            "Content-Type": ev.content_type,
            "X-Relay-Source": ev.source,
            "X-Relay-Event-Id": ev.event_id,
            "X-Relay-Attempt": str(ev.attempts + 1),
            # the downstream can use this as its own idempotency key
            "Idempotency-Key": f"{ev.source}:{ev.event_id}",
        }

    def deliver(self, ev: Event) -> Outcome:
        src = self.config.sources.get(ev.source)
        if src is None:
            self.store.mark_dead(ev.id, "source removed from config")
            return Outcome(ev.id, "dead", "source removed from config")
        attempt = ev.attempts + 1
        retry_hint = None
        try:
            resp = self.sender(src.target, ev.body, self._headers(ev), self.config.timeout)
        except TransportError as exc:
            error = str(exc)
        else:
            if 200 <= resp.status < 300:
                self.store.mark_delivered(ev.id, self.clock())
                return Outcome(ev.id, "delivered", f"HTTP {resp.status}")
            error = f"HTTP {resp.status}"
            if resp.status < 500 and resp.status not in RETRYABLE:
                self.store.mark_dead(ev.id, error + " (permanent)")
                return Outcome(ev.id, "dead", error + " (permanent)")
            retry_hint = _retry_after(resp.headers)
        if attempt >= src.max_attempts:
            self.store.mark_dead(ev.id, f"{error} after {attempt} attempts")
            return Outcome(ev.id, "dead", f"{error} after {attempt} attempts")
        delay = backoff(attempt, self.config.backoff_base, self.config.backoff_cap, self.rng)
        if retry_hint is not None:
            delay = max(delay, min(retry_hint, self.config.backoff_cap))
        self.store.mark_retry(ev.id, error, self.clock() + delay)
        return Outcome(ev.id, "retry", f"{error}, next try in {delay:.1f}s")

    def run_once(self, limit: int = 50) -> list[Outcome]:
        """Deliver every event that is due now. Returns what happened to each."""
        return [self.deliver(ev) for ev in self.store.due(self.clock(), limit)]
