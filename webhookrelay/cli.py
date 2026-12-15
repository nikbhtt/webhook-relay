"""Command line: serve, worker, sign, dead, replay, stats."""

from __future__ import annotations

import argparse
import json
import sys
import time

from .config import ConfigError, load_config
from .signing import sign
from .store import Store, to_json


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="webhook-relay", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="run the receiver (uvicorn)")
    s.add_argument("--config", required=True)
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8080)

    w = sub.add_parser("worker", help="forward due events to their targets")
    w.add_argument("--config", required=True)
    w.add_argument("--once", action="store_true", help="one pass, then exit")
    w.add_argument("--interval", type=float, default=1.0)

    g = sub.add_parser("sign", help="print a signature header for a body (for testing senders)")
    g.add_argument("--secret", required=True)
    g.add_argument("--body-file", required=True)
    g.add_argument("--timestamp", type=int)

    for name in ("dead", "stats"):
        x = sub.add_parser(name)
        x.add_argument("--config", required=True)
    r = sub.add_parser("replay", help="requeue a dead event")
    r.add_argument("--config", required=True)
    r.add_argument("id", type=int)

    args = p.parse_args(argv)

    if args.cmd == "sign":
        with open(args.body_file, "rb") as fh:
            body = fh.read()
        print(sign(args.secret, body, args.timestamp or int(time.time())))
        return 0

    try:
        config = load_config(args.config)
    except (ConfigError, OSError, ValueError) as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    store = Store(config.db_path)

    if args.cmd == "serve":
        import uvicorn
        from .app import create_app
        uvicorn.run(create_app(config, store), host=args.host, port=args.port)
        return 0
    if args.cmd == "worker":
        from .delivery import Deliverer
        d = Deliverer(config, store)
        while True:
            for o in d.run_once():
                print(f"event {o.event_id}: {o.result} ({o.detail})", flush=True)
            if args.once:
                return 0
            time.sleep(args.interval)
    if args.cmd == "dead":
        print(to_json(store.list("dead")))
        return 0
    if args.cmd == "stats":
        print(json.dumps(store.stats(), indent=2))
        return 0
    if args.cmd == "replay":
        ok = store.requeue(args.id, time.time())
        print("requeued" if ok else "not found or not dead")
        return 0 if ok else 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
