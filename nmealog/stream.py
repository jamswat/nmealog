"""Signal K selected vessel updates, sampled history and read-only subscriptions."""

import json
import threading
import time
from datetime import datetime

from flask import Response, request

from . import api, settings, signalk

slots = threading.BoundedSemaphore(4)


def hello(tree, config, now):
    return {
        "name": "nmealog",
        "version": signalk.SIGNALK_VERSION,
        "timestamp": signalk.iso_time(now),
        "self": tree["self"],
        "roles": ["master", config["sk_role"]],
    }


def vessel(tree):
    return next(iter(tree["vessels"].values()))


def sample(tree, did, interval):
    """Keep only this receiver's contribution so clearing it also removes its history."""
    boat = vessel(tree)
    source = f"nmealog.{did}"
    fields = {key: value for key, value in boat.items() if key not in signalk.VESSEL_GROUPS}
    for path, node in signalk.leaves(boat):
        if node["$source"] == source:
            signalk._set_path(fields, path, {k: v for k, v in node.items() if k != "values"})
    return [interval, tree["sources"]["nmealog"][str(did)], fields]


def snapshot(db, raw):
    stamp = datetime.fromisoformat(raw)
    if stamp.tzinfo is None:
        raise ValueError
    when = stamp.timestamp()
    # Match the millisecond precision of the published sample timestamps.
    upper = (int(when * 1000) + 1) / 1000
    t = db.execute("SELECT max(received_at) FROM measurements WHERE received_at<?", (upper,)).fetchone()[0]
    boat = {}
    sources = {"config": {"label": "Vessel settings"}}
    for did, payload in db.execute("SELECT device_id,payload FROM measurements WHERE received_at=?", (t,)):
        saved = json.loads(payload).get("_sk")
        if not saved:
            continue
        interval, label, fields = saved
        if when - t > interval:
            continue
        sources[str(did)] = label
        for key, value in fields.items():
            if key not in signalk.VESSEL_GROUPS:
                boat[key] = value
        for path, node in signalk.leaves(fields):
            if node["$source"] != "nmealog.config":
                age = when - datetime.fromisoformat(node["timestamp"]).timestamp()
                if age < node["meta"]["timeout"]:
                    signalk._set_path(boat, path, node)
    if not boat:
        raise ValueError
    urn = boat["uuid"]
    return {
        "version": signalk.SIGNALK_VERSION,
        "self": "vessels." + urn,
        "vessels": {urn: boat},
        "sources": {"nmealog": sources},
    }


def matches(pattern, path):
    parts = path.split(".")
    for index, key in enumerate(pattern.replace("/", ".").split(".")):
        if index >= len(parts) or key not in ("*", parts[index]):
            return False
    return True


class Subscriptions:
    def __init__(self, active=True):
        self.rules = {"*": ("instant", 1, 0, "delta")} if active else {}
        self.sent = {}

    def change(self, msg, context):
        if not isinstance(msg, dict) or msg.get("context", "vessels.self") not in (
            "*",
            "vessels.*",
            "vessels.self",
            context,
        ):
            raise ValueError
        if not ("subscribe" in msg or "unsubscribe" in msg):
            raise ValueError
        rules = self.rules.copy()
        for key in ("unsubscribe", "subscribe"):
            entries = msg.get(key, [])
            if not isinstance(entries, list) or len(entries) > 128:
                raise ValueError
            for item in entries:
                if not isinstance(item, dict):
                    raise TypeError
                path = item.get("path")
                if not isinstance(path, str) or not path or len(path) > 256:
                    raise ValueError
                if key == "unsubscribe":
                    rules = {k: v for k, v in rules.items() if not matches(path, k)}
                    if rules:
                        rules[path] = None
                    continue
                policy = item.get("policy", "ideal")
                fmt = item.get("format", "delta")
                period = item.get("period", 1000)
                minimum = item.get("minPeriod", 0)
                if policy not in ("ideal", "fixed", "instant") or fmt not in ("delta", "full"):
                    raise ValueError
                if (
                    type(period) != int
                    or type(minimum) != int
                    or not 0 < period <= 86400000
                    or not 0 <= minimum <= 86400000
                ):
                    raise ValueError
                rules.pop(path, None)
                rules[path] = (policy, period / 1000, minimum / 1000, fmt)
        if len(rules) > 128:
            raise ValueError
        self.rules = rules
        self.sent.clear()

    def messages(self, tree, data, now, *, cached=True):
        nodes = dict(signalk.leaves(vessel(tree)))
        updates = []
        full = {}
        for path, node in nodes.items():
            rule = next((v for k, v in reversed(self.rules.items()) if matches(k, path)), None)
            if not rule:
                continue
            policy, period, minimum, fmt = rule
            last, previous = self.sent.get(path, (-float("inf"), None))
            elapsed = now - last
            if previous is not None:
                if policy == "fixed" and elapsed < period:
                    continue
                if policy != "fixed" and (
                    elapsed < minimum or (node == previous and (policy == "instant" or elapsed < period))
                ):
                    continue
            self.sent[path] = (now, node)
            if fmt == "full" and cached:
                signalk._set_path(full, path, node)
                continue
            update = {"timestamp": node["timestamp"], "values": [{"path": path, "value": node["value"]}]}
            did = node["$source"].split(".")[-1]
            if did == "config":
                update["$source"] = node["$source"]
            else:
                reading = data[int(did)][path.removeprefix("navigation.")]
                source = dict(tree["sources"]["nmealog"][did])
                for key in ("talker", "sentence"):
                    if reading.get(key):
                        source[key] = reading[key]
                update["source"] = source
            meta = node.get("meta", {})
            if not previous or previous.get("meta") != meta or previous["$source"] != node["$source"]:
                update["meta"] = [{"path": path, "value": meta}]
            if not cached:
                update.pop("values")
            updates.append(update)
        for path in self.sent.keys() - nodes.keys():
            _, old = self.sent.pop(path)
            fmt = next((v[-1] for k, v in reversed(self.rules.items()) if v and matches(k, path)), "delta")
            if fmt == "full":
                signalk._set_path(
                    full,
                    path,
                    {"value": None, "timestamp": signalk.iso_time(time.time()), "$source": old["$source"]},
                )
                continue
            updates.append(
                {
                    "timestamp": signalk.iso_time(time.time()),
                    "$source": old["$source"],
                    "values": [{"path": path, "value": None}],
                }
            )
        if updates:
            yield {"context": tree["self"], "updates": updates}
        if full:
            full["uuid"] = vessel(tree)["uuid"]
            yield {**tree, "vessels": {full["uuid"]: full}}


class Upgraded(Response):
    def __call__(self, environ, start_response):
        if "gunicorn.socket" in environ:
            raise StopIteration
        return []


def serve(db, config):
    from simple_websocket import ConnectionClosed, Server

    mode = request.args.get("subscribe", "self")
    if not config["sk_stream"]:
        return "", 404
    cached = request.args.get("sendCachedValues", "true")
    if (
        mode not in ("self", "none", "all")
        or cached not in ("true", "false")
        or set(request.args) - {"subscribe", "sendCachedValues"}
    ):
        return "", 501
    if not slots.acquire(False):
        return "", 503
    ws = None
    try:
        # Never hold a SQLite snapshot while waiting on the socket.
        db.rollback()
        ws = Server.accept(request.environ, ping_interval=20, max_message_size=32768)
        sub = Subscriptions(mode != "none")
        greeting = None
        while ws.connected:
            db.execute("BEGIN")
            cfg = settings.load(db)
            if not cfg["sk_stream"] or api.access_status(cfg, "signalk", request.remote_addr) != 200:
                ws.close(1008)
                break
            now = time.time()
            tree, _, data = signalk.model(db, cfg, now)
            db.rollback()
            current = hello(tree, cfg, now)
            if greeting is None:
                greeting = current
                ws.send(json.dumps(current))
            elif any(current[k] != greeting[k] for k in ("self", "roles")):
                ws.close(1001)
                break
            for message in sub.messages(tree, data, time.monotonic(), cached=cached == "true"):
                ws.send(json.dumps(message))
            cached = "true"
            msg = ws.receive(timeout=0.25)
            if msg is not None:
                try:
                    sub.change(json.loads(msg), tree["self"])
                except (ValueError, TypeError, RecursionError):
                    ws.close(1008, "Invalid subscription")
    except (ConnectionClosed, OSError):
        pass
    finally:
        slots.release()
        if ws and ws.connected:
            ws.close()
    return Upgraded()
