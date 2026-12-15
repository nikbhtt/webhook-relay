import random

import pytest
from fastapi.testclient import TestClient

from webhookrelay.app import create_app
from webhookrelay.config import parse_config
from webhookrelay.delivery import Deliverer, Response, TransportError
from webhookrelay.store import Store

# test-only secrets, built at runtime so no file holds a real-looking key
OLD = "old-" + "s" * 28
NEW = "new-" + "k" * 28
ADMIN = "admin-" + "t" * 26


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class FakeTarget:
    """Plays back a script of responses per event id; default is 200."""

    def __init__(self):
        self.script = {}
        self.calls = []

    def __call__(self, url, body, headers, timeout):
        self.calls.append((url, headers["X-Relay-Event-Id"], headers["X-Relay-Attempt"]))
        steps = self.script.get(headers["X-Relay-Event-Id"])
        nxt = steps.pop(0) if steps else 200
        if nxt == "timeout":
            raise TransportError("ReadTimeout")
        if isinstance(nxt, tuple):
            return Response(nxt[0], nxt[1])
        return Response(nxt, {})


@pytest.fixture
def config():
    return parse_config({
        "admin_token": ADMIN,
        "sources": {
            "payments": {"secrets": [NEW, OLD], "target": "http://orders.internal/hooks",
                         "max_attempts": 4, "tolerance": 300},
        },
        "backoff_base": 2, "backoff_cap": 60,
    })


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store():
    s = Store(":memory:")
    yield s
    s.close()


@pytest.fixture
def client(config, store, clock):
    return TestClient(create_app(config, store, clock))


@pytest.fixture
def target():
    return FakeTarget()


@pytest.fixture
def deliverer(config, store, clock, target):
    return Deliverer(config, store, sender=target, clock=clock, rng=random.Random(7))
