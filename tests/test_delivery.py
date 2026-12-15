import random

from webhookrelay.delivery import backoff


def add(store, clock, eid):
    return store.add("payments", eid, b'{"id":"%s"}' % eid.encode(), clock())[0]


def test_success_marks_delivered_with_idempotency_headers(store, clock, deliverer, target):
    add(store, clock, "e1")
    [o] = deliverer.run_once()
    assert o.result == "delivered"
    assert target.calls == [("http://orders.internal/hooks", "e1", "1")]
    assert store.list("delivered")[0].delivered_at == clock()


def test_server_errors_retry_with_growing_delay_then_succeed(store, clock, deliverer, target):
    ev = add(store, clock, "e1")
    target.script["e1"] = [503, "timeout", 200]
    assert deliverer.run_once()[0].result == "retry"
    first = store.get(ev.id).next_attempt_at - clock()
    assert deliverer.run_once() == []  # not due yet
    clock.t = store.get(ev.id).next_attempt_at
    assert deliverer.run_once()[0].result == "retry"
    second = store.get(ev.id).next_attempt_at - clock()
    assert 1 <= first <= 2 and 2 <= second <= 4
    clock.t = store.get(ev.id).next_attempt_at
    assert deliverer.run_once()[0].result == "delivered"
    assert store.get(ev.id).attempts == 3


def test_permanent_4xx_goes_straight_to_dead_letter(store, clock, deliverer, target):
    ev = add(store, clock, "e1")
    target.script["e1"] = [400]
    assert deliverer.run_once()[0].result == "dead"
    assert store.get(ev.id).attempts == 1 and "permanent" in store.get(ev.id).last_error


def test_gives_up_after_max_attempts(store, clock, deliverer, target):
    ev = add(store, clock, "e1")
    target.script["e1"] = [500] * 10
    results = []
    for _ in range(6):
        results += [o.result for o in deliverer.run_once()]
        clock.t += 120
    assert results == ["retry", "retry", "retry", "dead"]
    assert "after 4 attempts" in store.get(ev.id).last_error


def test_rate_limit_respects_retry_after(store, clock, deliverer, target):
    ev = add(store, clock, "e1")
    target.script["e1"] = [(429, {"Retry-After": "45"})]
    assert deliverer.run_once()[0].result == "retry"
    assert store.get(ev.id).next_attempt_at - clock() == 45


def test_backoff_is_capped_and_jittered():
    rng = random.Random(1)
    delays = [backoff(n, 2, 60, rng) for n in range(1, 12)]
    assert all(0 < d <= 60 for d in delays)
    assert delays[-1] >= 30 and len(set(delays)) == len(delays)


def test_one_broken_event_does_not_block_the_rest(store, clock, deliverer, target):
    for eid in ("a", "b", "c"):
        add(store, clock, eid)
    target.script["b"] = ["timeout"]
    outcomes = {o.event_id: o.result for o in deliverer.run_once()}
    assert sorted(outcomes.values()) == ["delivered", "delivered", "retry"]
