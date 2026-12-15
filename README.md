# webhook-relay

[![CI](https://github.com/nikbhtt/webhook-relay/actions/workflows/ci.yml/badge.svg)](https://github.com/nikbhtt/webhook-relay/actions/workflows/ci.yml)

A small service that sits between webhook providers (payments, CRM, shipping,
Git hosting) and your internal systems. It checks that each webhook is genuine,
stores it once, and keeps trying to deliver it until your service accepts it.

## The problem

Webhook endpoints are often written in an afternoon and break in the same few ways:

- **No signature check, or a weak one.** Anyone who finds the URL can post a fake
  "payment succeeded" event. A plain `==` on the signature also leaks timing.
- **Replays.** A captured request can be sent again later and is still "valid".
- **Duplicates.** Providers retry on any timeout, so the same event arrives two or
  three times, and the order gets shipped twice.
- **Lost events.** The handler calls the internal service inline. If that service
  is down, the provider gives up after its own retries and the event is gone.
- **No place for bad events.** An event your service rejects disappears into logs
  and nobody sees it.

## What webhook-relay does

| Step | How |
|---|---|
| Verify | HMAC-SHA256 over `timestamp.body`, compared in constant time. Several secrets per source, so keys can be rotated without downtime. |
| Block replays | The signed timestamp must be within a window (default 5 minutes), and changing it breaks the signature. |
| Store once | Each event is written to a SQLite outbox **before** the 202 reply. `(source, event_id)` is unique, so a re-sent event is answered `200 duplicate` and stored once. The id comes from a header, a JSON field, or the body hash. |
| Deliver | A worker forwards events with an `Idempotency-Key` header. 5xx, 408, 425, 429 and timeouts are retried with capped exponential backoff and jitter, honouring `Retry-After`. |
| Dead-letter | Other 4xx answers (the payload itself is wrong) and events that run out of attempts go to a dead-letter list. An admin endpoint lists them and replays one once it is fixed. |
| Stay quiet | Every signature failure gets the same `401 invalid signature`. The real reason (missing, malformed, stale, future, mismatch) is only counted in the admin stats. Body size is capped. Admin routes need a bearer token. |

## Quick start

```bash
pip install -e ".[dev]"
pytest -q                      # 22 tests (33 cases)
python examples/demo.py        # outage simulation, no network needed
```

Run it for real:

```bash
export RELAY_ADMIN_TOKEN=... PAYMENTS_SECRET_NEW=... PAYMENTS_SECRET_OLD=... CRM_WEBHOOK_SECRET=...
webhook-relay serve  --config examples/relay.json --port 8080   # receiver
webhook-relay worker --config examples/relay.json               # forwarder
webhook-relay stats  --config examples/relay.json
webhook-relay dead   --config examples/relay.json
webhook-relay replay --config examples/relay.json 42
```

Secrets in the config are written as `env:NAME`, so the file can be committed
without any secret in it. A secret shorter than 16 characters is refused.

Sending a test webhook:

```bash
SIG=$(webhook-relay sign --secret "$PAYMENTS_SECRET_NEW" --body-file event.json)
curl -X POST localhost:8080/hooks/payments -H "Webhook-Signature: $SIG" --data-binary @event.json
```

## The demo

`examples/demo.py` runs the whole flow in one process with a fake clock:

- a payment provider sends 20 events and re-sends 4 of them;
- 2 forged requests are signed with the wrong key, and 1 captured request is replayed an hour later;
- the internal orders service returns 503 for its first 10 minutes and rejects one malformed event with 422.

Result (from `examples/demo-report.json`, also checked in CI):

| | |
|---|---|
| Requests received | 27 |
| Accepted / duplicate / rejected | 20 / 4 / 3 (2 bad signature, 1 stale) |
| Delivered after the outage | 19 |
| Dead-lettered | 1 (`evt_013`, HTTP 422) |
| Duplicate deliveries seen by the orders service | 0 |
| Time to drain the queue | 14.4 simulated minutes |

## Design choices

- **Store first, deliver later.** The receiver only writes to the outbox and returns,
  so a slow internal service never makes the provider time out and re-send.
- **SQLite with WAL** is enough for thousands of events a minute on one box and
  needs no extra infrastructure. The `Store` class is the only place that touches
  SQL, so moving to Postgres means rewriting one file.
- **Permanent vs temporary errors.** Retrying a 400 or 422 cannot help and only
  delays a human looking at it, so those go to the dead-letter list at once.
- **Full jitter backoff** stops every queued event from hitting a recovering
  service at the same second.
- **Same 401 for every failure**, with the detailed reason kept for metrics only.
- **No secrets in the repo.** Tests build their throwaway keys at runtime.

## Layout

```
webhookrelay/
  signing.py   sign / verify, header parsing, key rotation
  config.py    JSON config, env: secrets, validation
  store.py     SQLite outbox, idempotency, dead letters, stats
  delivery.py  retry policy, backoff, Retry-After, worker pass
  app.py       FastAPI receiver and admin API
  cli.py       serve, worker, sign, stats, dead, replay
examples/      demo, sample config, demo report
tests/         signing, app, delivery, config
```

## Limits

- One worker process at a time. Running several would need row locking
  (`SELECT ... FOR UPDATE SKIP LOCKED` on Postgres).
- The header format is the common `t=...,v1=...` scheme. Providers with a
  different scheme need a small adapter in `signing.py`.

MIT licence. Built by Nikhil Bhatt as an open-source portfolio project.
