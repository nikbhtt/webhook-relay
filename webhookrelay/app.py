"""FastAPI receiver and admin API.

POST /hooks/{source}        verify signature, store once, answer fast
GET  /healthz               liveness
GET  /admin/stats           counts by status and rejection reason  (bearer token)
GET  /admin/events?status=  list events                            (bearer token)
POST /admin/events/{id}/replay   send a dead event back to the queue (bearer token)

The receiver never calls the downstream service itself. It only writes to the
SQLite outbox and returns 202, so a slow or broken target cannot make the
provider time out and re-send. The worker (``webhook-relay worker``) does the
forwarding.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Callable

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from .config import RelayConfig
from .signing import SignatureError, verify
from .store import Store

SIGNATURE_HEADER = "Webhook-Signature"


def _event_id(header_value: str | None, body: bytes, field: str) -> str:
    if header_value:
        return header_value.strip()[:200]
    try:
        data = json.loads(body)
    except ValueError:
        data = None
    if isinstance(data, dict) and isinstance(data.get(field), (str, int)):
        return str(data[field])[:200]
    # no id from the provider: the body hash still stops exact re-sends
    return "sha256:" + hashlib.sha256(body).hexdigest()


def create_app(config: RelayConfig, store: Store,
               clock: Callable[[], float] = time.time) -> FastAPI:
    app = FastAPI(title="webhook-relay", version="0.1.0", docs_url=None, redoc_url=None)

    def require_admin(authorization: str | None) -> None:
        expected = f"Bearer {config.admin_token}"
        if not authorization or not hmac.compare_digest(authorization.encode(), expected.encode()):
            raise HTTPException(status_code=401, detail="unauthorized")

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.post("/hooks/{source}")
    async def receive(source: str, request: Request):
        src = config.sources.get(source)
        if src is None:
            raise HTTPException(status_code=404, detail="unknown source")
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > config.max_body_bytes:
            store.reject(source, "too_large", clock())
            raise HTTPException(status_code=413, detail="payload too large")
        body = await request.body()
        if len(body) > config.max_body_bytes:
            store.reject(source, "too_large", clock())
            raise HTTPException(status_code=413, detail="payload too large")
        now = clock()
        try:
            verify(request.headers.get(SIGNATURE_HEADER), body, src.secrets,
                   now=now, tolerance=src.tolerance)
        except SignatureError as exc:
            store.reject(source, exc.reason, now)
            # same answer for every failure: do not tell an attacker what was wrong
            raise HTTPException(status_code=401, detail="invalid signature")
        event_id = _event_id(request.headers.get(src.event_id_header), body, src.event_id_field)
        content_type = request.headers.get("content-type", "application/json")[:100]
        event, duplicate = store.add(source, event_id, body, now, content_type)
        if duplicate:
            return JSONResponse({"status": "duplicate", "id": event.id}, status_code=200)
        return JSONResponse({"status": "accepted", "id": event.id}, status_code=202)

    @app.get("/admin/stats")
    def stats(authorization: str | None = Header(default=None)):
        require_admin(authorization)
        return store.stats()

    @app.get("/admin/events")
    def events(status: str | None = None, limit: int = 100,
               authorization: str | None = Header(default=None)):
        require_admin(authorization)
        if status not in (None, "pending", "delivered", "dead"):
            raise HTTPException(status_code=400, detail="status must be pending, delivered or dead")
        return [e.summary() for e in store.list(status, max(1, min(limit, 500)))]

    @app.post("/admin/events/{event_id}/replay")
    def replay(event_id: int, authorization: str | None = Header(default=None)):
        require_admin(authorization)
        if not store.requeue(event_id, clock()):
            raise HTTPException(status_code=409, detail="event not found or not dead")
        return {"status": "requeued", "id": event_id}

    return app
