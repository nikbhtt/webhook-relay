"""End-to-end demo with no network: a payment provider sends webhooks while the
internal orders service has a 10-minute outage.

What happens:
- 20 real events, 4 of them re-sent by the provider (its own retry logic)
- 2 forged requests signed with the wrong key, 1 captured request replayed
  an hour later
- the orders service answers 503 for the first 10 minutes, and rejects one
  malformed event with 422

Run:  python examples/demo.py [--json out.json]
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from webhookrelay.app import create_app  # noqa: E402
from webhookrelay.config import parse_config  # noqa: E402
from webhookrelay.delivery import Deliverer, Response  # noqa: E402
from webhookrelay.signing import sign  # noqa: E402
from webhookrelay.store import Store  # noqa: E402

SECRET = "demo-only-" + "q" * 22
START = 1_800_000_000.0


class Clock:
    t = START

    def __call__(self):
        return self.t


class OrdersService:
    """Stand-in for the internal service the relay forwards to."""

    def __init__(self, clock):
        self.clock = clock
        self.received = []
        self.ok_calls = 0

    def __call__(self, url, body, headers, timeout):
        if self.clock() < START + 600:
            return Response(503, {})
        event = json.loads(body)
        if "amount" not in event:
            return Response(422, {})
        key = headers["Idempotency-Key"]
        if key not in self.received:
            self.received.append(key)
        self.ok_calls += 1
        return Response(200, {})


def run() -> dict:
    clock = Clock()
    cfg = parse_config({
        "admin_token": "demo-admin-" + "z" * 20,
        "sources": {"payments": {"secrets": [SECRET], "target": "http://orders.internal/webhooks",
                                 "max_attempts": 10}},
        "backoff_base": 5, "backoff_cap": 300,
    })
    store = Store(":memory:")
    client = TestClient(create_app(cfg, store, clock))
    orders = OrdersService(clock)
    worker = Deliverer(cfg, store, sender=orders, clock=clock, rng=random.Random(42))
    rng = random.Random(1)

    def send(body: bytes, secret=SECRET, ts=None):
        header = sign(secret, body, int(ts if ts is not None else clock()))
        return client.post("/hooks/payments", content=body,
                           headers={"Webhook-Signature": header}).json().get("status", "rejected")

    answers = {"accepted": 0, "duplicate": 0, "rejected": 0}
    captured = None
    for i in range(1, 21):
        event = {"id": f"evt_{i:03d}", "type": "payment.succeeded", "amount": rng.randint(500, 90000)}
        if i == 13:
            del event["amount"]  # the malformed one the orders service will refuse
        body = json.dumps(event).encode()
        captured = captured or body
        answers[send(body)] += 1
        if i in (3, 7, 11, 19):  # provider re-sends a few events
            clock.t += 2
            answers[send(body)] += 1
        clock.t += 15
        worker.run_once()

    answers[send(b'{"id":"evt_999","type":"refund","amount":1}', secret="wrong-key-" + "w" * 20)] += 1
    answers[send(b'{"id":"evt_998","type":"refund","amount":1}', secret="another-" + "w" * 20)] += 1
    answers[send(captured, ts=START - 3600)] += 1  # replayed capture, old timestamp

    passes = 0
    while store.due(float("inf")) and passes < 500:
        nxt = min(e.next_attempt_at for e in store.due(float("inf")))
        clock.t = max(clock.t, nxt)
        worker.run_once()
        passes += 1

    stats = store.stats()
    dead = store.list("dead")
    return {
        "requests": sum(answers.values()),
        "answers": answers,
        "stored_events": len(store.list(limit=1000)),
        "delivered": stats["delivered"],
        "dead": stats["dead"],
        "dead_events": [{"event_id": e.event_id, "last_error": e.last_error} for e in dead],
        "rejected_by_reason": stats["rejected"],
        "duplicate_deliveries_seen_by_orders": orders.ok_calls - len(orders.received),
        "minutes_until_queue_drained": round((clock.t - START) / 60, 1),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json")
    args = ap.parse_args()
    report = run()
    print(json.dumps(report, indent=2))
    if args.json:
        Path(args.json).write_text(json.dumps(report, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
