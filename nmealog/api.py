"""Native read API. Signal K selection is authoritative for fresh vessel readings."""

import ipaddress
import json
import math
import time

from flask import abort, request

from . import signalk
from .db import get_meta
from .settings import API_GROUPS

PREFIX = "/api/v1"


ROUTE_GROUP = {
    PREFIX + "/" + route: key for key, _, routes, _ in API_GROUPS if key != "signalk" for route in routes
}


def allowed(networks, client):
    if not networks:
        return True
    try:
        address = ipaddress.IPv4Address(client)
        # Parse the complete list before matching so corrupt settings fail closed.
        ranges = [ipaddress.IPv4Network(item.strip()) for item in networks.split(",")]
        return any(address in network for network in ranges)
    except ValueError:
        return False


def access_status(settings, group, client):
    if not settings["api_enabled"] or (group != "index" and not settings[f"api_{group}_enabled"]):
        return 404
    if not allowed(settings["api_allowed_subnets"], client) or (
        group != "index" and not allowed(settings[f"api_{group}_subnets"], client)
    ):
        return 403
    return 200


def check_args(*allowed):
    for key in request.args:
        if key not in allowed or len(request.args.getlist(key)) != 1:
            abort(400, f"Unsupported or repeated parameter: {key}")
    for key in ("device", "limit", "before", "max_points"):
        if key in request.args:
            raw = request.args[key]
            if not raw.isascii() or not raw.isdecimal() or len(raw) > 19 or not 0 < int(raw) < 2**63:
                abort(400, f"{key} must be a positive integer")
    for key in ("since", "until"):
        if key in request.args:
            try:
                value = float(request.args[key])
            except ValueError:
                abort(400, f"{key} must be a Unix timestamp")
            if not math.isfinite(value):
                abort(400, f"{key} must be finite")
    if float(request.args.get("since", "-inf")) > float(request.args.get("until", "inf")):
        abort(400, "since must not exceed until")


def native_value(value, unit):
    if unit == "rad":
        return math.degrees(value), "deg"
    if unit == "rad/s":
        return math.degrees(value) * 60, "deg/min"
    if unit == "m/s":
        return value * 3600 / 1852, "kn"
    if unit == "K":
        return value - 273.15, "degC"
    if unit == "Hz":
        return value * 60, "rpm"
    if unit == "Pa":
        return value / 100, "hPa"
    if unit == "ratio":
        return value * 100, "%"
    return value, unit or None


def measurement(path, node, device):
    value, unit = native_value(node["value"], node.get("units"))
    result = {
        "value": value,
        "unit": "deg" if path == "position" else unit,
        "receivedAt": signalk.iso_time(node["received_at"]) if node.get("received_at") is not None else None,
        "expiresAt": signalk.iso_time(node["expires_at"]) if node.get("expires_at") is not None else None,
        "valid": node.get("valid"),
        "source": {"deviceId": device["id"], "deviceName": device["name"], "sentence": node.get("sentence")},
    }

    if "fresh" in node:
        result.update(fresh=node["fresh"], staleReason=node["reason"])
    return result


def devices(db):
    return {
        r["id"]: {
            "id": r["id"],
            "name": r["name"],
            "enabled": bool(r["enabled"]),
            "host": r["host"],
            "port": r["port"],
            "state": r["state"] or "idle",
            "lastSeen": signalk.iso_time(r["last_seen"]) if r["last_seen"] else None,
            "lastError": r["last_error"],
            "sentencesOk": r["sentences_ok"] or 0,
            "sentencesBad": r["sentences_bad"] or 0,
            "bytesIn": r["bytes_in"] or 0,
        }
        for r in db.execute(
            "SELECT d.id,d.name,d.host,d.port,d.enabled,s.state,s.last_seen,s.last_error,s.sentences_ok,s.sentences_bad,s.bytes_in FROM devices d LEFT JOIN device_status s ON s.device_id=d.id ORDER BY d.id"
        )
    }


def vessel(db, s, now, readings, inventory):
    fresh = {did: {k: v for k, v in nodes.items() if v["fresh"]} for did, nodes in readings.items()}
    state = signalk.select_sources(db, s, now, fresh)
    result = {}
    for path in sorted(set().union(*(set(nodes) for nodes in readings.values()))):
        selected = state.get(path, {}).get("id")
        if selected is None:
            # Never displace a live fallback with stale data from a preferred device.
            options = {did: nodes[path] for did, nodes in readings.items() if path in nodes}
            priority = s["priority_" + signalk.group(path)]
            if priority.startswith("!"):
                selected = int(priority[1:])
                if selected not in options:
                    continue
            else:
                selected = max(options, key=lambda did: options[did]["received_at"])
        result[path] = measurement(path, readings[selected][path], inventory[selected])
    return {"id": get_meta(db, "vessel_uuid"), "name": s["vessel_name"], "measurements": result}


def history_item(table, r):
    item = {
        "id": r["record_id"],
        "deviceId": r["device_id"],
        "deviceName": r["device_name"],
        "receivedAt": signalk.iso_time(r["received_at"]),
    }
    if table == "sentences":
        item.update(
            sentence=r["sentence"],
            talker=r["talker"],
            raw=r["raw"],
            fields=json.loads(r["fields"]),
            checksumOk=None if r["checksum_ok"] is None else bool(r["checksum_ok"]),
        )
    elif table == "events":
        item.update(category=r["category"], severity=r["severity"], message=r["detail"])
    else:
        payload = json.loads(r["payload"])
        payload.pop("_sk", None)
        metadata = payload.pop("_meta", {})
        item["status"] = {k: payload.pop(k, None) for k in ("ok", "bad", "connected", "fix")}
        device = {"id": r["device_id"], "name": r["device_name"]}
        item["measurements"] = {}
        for path, value in payload.items():
            meta = metadata.get(path)
            if meta is None:
                # Earlier samples only stored SI values and a sampling timestamp.
                node = {"value": value, "units": signalk.units_for(path)}
            else:
                sentence, received, expires, unit = meta
                node = {
                    "value": value,
                    "sentence": sentence,
                    "received_at": received,
                    "expires_at": expires,
                    "units": unit,
                    "valid": True,
                }
            item["measurements"][path] = measurement(path, node, device)
    return item


def register(app, get_db, settings, filters, respond, epoch):
    @app.get(PREFIX + "/")
    def index():
        check_args()
        config = settings()
        return {
            "version": 1,
            "endpoints": [
                path.removeprefix(PREFIX + "/").replace("<int:device_id>", "{id}")
                for path, group in ROUTE_GROUP.items()
                if access_status(config, group, request.remote_addr) == 200
            ],
        }

    @app.get(PREFIX + "/devices")
    def device_list():
        check_args()
        db = get_db()
        return respond({"devices": list(devices(db).values())}, epoch(db))

    @app.get(PREFIX + "/current")
    @app.get(PREFIX + "/devices/<int:device_id>/current")
    @app.get(PREFIX + "/vessel")
    def current(device_id=None):
        check_args("include_stale")
        include = request.args.get("include_stale", "false")
        if include not in ("true", "false"):
            abort(400, "include_stale must be true or false")
        db = get_db()
        now = time.time()
        s = settings()
        inventory = devices(db)
        if device_id is not None and device_id not in inventory:
            abort(404, "Unknown device")
        readings = signalk.instruments(db, s, now, include_stale=include == "true")
        if request.path.endswith("/vessel"):
            body = vessel(db, s, now, readings, inventory)
        else:
            for did, device in inventory.items():
                device["measurements"] = {
                    path: measurement(path, node, device) for path, node in readings.get(did, {}).items()
                }
            body = inventory[device_id] if device_id is not None else {"devices": list(inventory.values())}
        return respond(body, epoch(db))

    @app.get(PREFIX + "/events", defaults={"table": "events"})
    @app.get(PREFIX + "/measurements", defaults={"table": "measurements"})
    @app.get(PREFIX + "/sentences", defaults={"table": "sentences"})
    def history(table):
        extra = {"events": ["severity", "category"], "sentences": ["sentence"], "measurements": []}[table]
        check_args("device", "since", "until", "before", "limit", *extra)
        limit = int(request.args.get("limit", 100))
        if limit > 1000:
            abort(400, "limit must be at most 1000")
        where, args = filters(request.args, table)
        if "before" in request.args:
            where += f" AND {table}.rowid < ?"
            args.append(int(request.args["before"]))
        if table == "events":
            for key in extra:
                if key in request.args:
                    where += f" AND {key}=?"
                    args.append(request.args[key])
        rows = (
            get_db()
            .execute(
                f"SELECT {table}.rowid record_id,{table}.*,d.name device_name FROM {table} LEFT JOIN devices d ON d.id={table}.device_id WHERE {where} ORDER BY {table}.rowid DESC LIMIT ?",
                (*args, limit + 1),
            )
            .fetchall()
        )
        items = [history_item(table, r) for r in rows[:limit]]
        return respond({"items": items, "nextBefore": items[-1]["id"] if len(rows) > limit else None}, None)
