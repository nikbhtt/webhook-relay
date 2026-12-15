import json

from webhookrelay.signing import sign

from .conftest import ADMIN, NEW, OLD

AUTH = {"Authorization": f"Bearer {ADMIN}"}


def post(client, clock, body: dict | bytes, secret=NEW, ts=None, headers=None):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    h = {"Webhook-Signature": sign(secret, raw, int(ts if ts is not None else clock())),
         "Content-Type": "application/json"}
    h.update(headers or {})
    return client.post("/hooks/payments", content=raw, headers=h)


def test_valid_webhook_is_accepted_and_stored(client, clock, store):
    r = post(client, clock, {"id": "evt_1", "type": "payment.succeeded"})
    assert r.status_code == 202 and r.json()["status"] == "accepted"
    assert store.stats()["pending"] == 1


def test_resent_event_is_stored_once(client, clock, store):
    assert post(client, clock, {"id": "evt_1"}).status_code == 202
    clock.t += 60  # provider retries a minute later with a fresh signature
    r = post(client, clock, {"id": "evt_1"}, secret=OLD)
    assert r.status_code == 200 and r.json()["status"] == "duplicate"
    assert len(store.list()) == 1


def test_event_id_header_wins_and_body_hash_is_fallback(client, clock, store):
    post(client, clock, {"id": "in-body"}, headers={"Webhook-Id": "hdr-9"})
    post(client, clock, b"plain text body, no id")
    ids = sorted(e.event_id for e in store.list())
    assert ids[0] == "hdr-9" and ids[1].startswith("sha256:")


def test_bad_signatures_get_one_generic_401_and_are_counted(client, clock, store):
    stale = post(client, clock, {"id": "a"}, ts=clock() - 1000)
    forged = post(client, clock, {"id": "b"}, secret="attacker-" + "x" * 20)
    missing = client.post("/hooks/payments", content=b"{}")
    for r in (stale, forged, missing):
        assert r.status_code == 401 and r.json() == {"detail": "invalid signature"}
    assert store.stats()["rejected"] == {"stale": 1, "mismatch": 1, "missing": 1}
    assert store.list() == []


def test_unknown_source_and_oversized_body(client, clock, store):
    assert client.post("/hooks/nope", content=b"{}").status_code == 404
    big = {"id": "big", "pad": "x" * (300 * 1024)}
    assert post(client, clock, big).status_code == 413
    assert store.stats()["rejected"] == {"too_large": 1}


def test_admin_endpoints_need_the_token(client):
    assert client.get("/admin/stats").status_code == 401
    assert client.get("/admin/stats", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/admin/stats", headers=AUTH).status_code == 200
    assert client.get("/admin/events?status=weird", headers=AUTH).status_code == 400


def test_dead_letter_listing_and_replay(client, clock, store, deliverer, target):
    post(client, clock, {"id": "evt_bad"})
    target.script["evt_bad"] = [422]
    deliverer.run_once()
    dead = client.get("/admin/events?status=dead", headers=AUTH).json()
    assert [d["event_id"] for d in dead] == ["evt_bad"]
    assert "422" in dead[0]["last_error"]
    r = client.post(f"/admin/events/{dead[0]['id']}/replay", headers=AUTH)
    assert r.status_code == 200
    assert client.post(f"/admin/events/{dead[0]['id']}/replay", headers=AUTH).status_code == 409
    deliverer.run_once()  # target fixed: default answer is 200
    assert store.stats()["delivered"] == 1
