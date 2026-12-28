"""Operational events, source changes and asynchronous external notifications."""

import json
import logging
import os
import queue
import shutil
import socket
import sqlite3
import threading
import time
from http.client import HTTPException
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import __version__, settings, signalk, stream
from .db import get_meta, set_meta

log = logging.getLogger(__name__)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def deliver(url, event):
    headers = {"Content-Type": "application/json"}
    token = os.getenv("NMEALOG_WEBHOOK_TOKEN")
    if token:
        headers["Authorization"] = "Bearer " + token
    req = Request(url, json.dumps(event).encode(), headers)
    with build_opener(NoRedirect).open(req, timeout=4):
        pass


class Monitor:
    def __init__(self, db, cfg):
        self.db = db
        self.cfg = cfg
        self.s = settings.load(db)
        self.states = {}
        self.last_sample = db.execute("SELECT coalesce(max(received_at),0) FROM measurements").fetchone()[0]
        self.jobs = queue.Queue(100)
        self.stop = threading.Event()
        self.delivery = None
        self.ad = None
        self.ad_url = ""
        self.counters = {}
        self.worker = threading.Thread(target=self.send, daemon=True)
        self.worker.start()
        self.change("collector", None, "started", "info")
        self.last_sources = {}
        self.forward = None
        self.outgoing = queue.Queue(1)
        self.forward_error = None

    def forward_loop(self):
        # Conflate updates for slow receivers without blocking the instrument writer.
        sock = None
        target = None
        try:
            while not self.stop.is_set():
                try:
                    dest, tree, data = self.outgoing.get(timeout=1)
                except queue.Empty:
                    continue
                try:
                    if target != dest or sock is None:
                        if sock:
                            sock.close()
                        sock = None
                        target = dest
                        if not dest:
                            self.forward_error = None
                            continue
                        sock = socket.create_connection(dest, timeout=3)
                        sub = stream.Subscriptions()
                    for msg in sub.messages(tree, data, time.monotonic()):
                        sock.sendall(json.dumps(msg).encode() + b"\r\n")
                    self.forward_error = None
                except OSError as exc:
                    if sock:
                        sock.close()
                    sock = None
                    self.forward_error = str(exc)
                    self.stop.wait(5)
        finally:
            if sock:
                sock.close()

    def send(self):
        while True:
            job = self.jobs.get()
            if job is None or self.stop.is_set():
                return
            for attempt in range(3):
                try:
                    deliver(*job)
                    self.delivery = "Delivered"
                    break
                except (OSError, ValueError, RuntimeError, HTTPException) as exc:
                    self.delivery = "Failed: " + type(exc).__name__
                    if self.stop.wait(2**attempt):
                        return

    def change(self, category, did, detail, severity="warning"):
        key = (category, did)
        if self.states.get(key) == detail:
            return
        try:
            now = time.time()
            row = self.db.execute(
                "INSERT INTO events(received_at,device_id,category,severity,detail) VALUES(?,?,?,?,?)",
                (now, did, category, severity, detail),
            )
            self.states[key] = detail
            levels = ["info", "warning", "error"]
            allowed = self.s["categories"].replace(" ", "").split(",")
            if (
                self.s["webhook"]
                and (allowed == [""] or category in allowed)
                and levels.index(severity) >= levels.index(self.s["severity"])
            ):
                event = {
                    "vessel": get_meta(self.db, "vessel_uuid"),
                    "id": row.lastrowid,
                    "timestamp": signalk.iso_time(now),
                    "device": did,
                    "category": category,
                    "severity": severity,
                    "message": detail,
                }
                self.jobs.put_nowait((self.s["webhook"], event))
        except (sqlite3.Error, queue.Full):
            log.exception("Unable to record or queue event")

    def advertise(self, tree):
        url = (
            self.s["sk_url"]
            if self.s["api_enabled"] and self.s["api_signalk_enabled"] and self.s["sk_advertise"]
            else ""
        )
        key = (url, self.s["sk_role"], self.s["sk_stream"], tree["self"])
        if self.ad_url == key:
            return
        self.withdraw()
        if not url:
            return
        try:
            from zeroconf import ServiceInfo, Zeroconf

            origin = urlsplit(url)
            addr = socket.gethostbyname(origin.hostname)
            if addr.startswith("127."):
                raise ValueError("Loopback cannot be advertised")
            self.ad = Zeroconf()
            services = ["_signalk-http._tcp.local.", "_http._tcp.local."]
            if self.s["sk_stream"]:
                services.append("_signalk-ws._tcp.local.")
            for service in services:
                self.ad.register_service(
                    ServiceInfo(
                        service,
                        "nmealog." + service,
                        addresses=[socket.inet_aton(addr)],
                        port=origin.port or (443 if origin.scheme == "https" else 80),
                        properties={
                            "txtvers": "1",
                            "roles": "master," + self.s["sk_role"],
                            "self": tree["self"],
                            "swname": "nmealog",
                            "swvers": __version__,
                        },
                    )
                )
            self.ad_url = key
        except Exception as exc:
            log.exception("Service discovery failed")
            self.withdraw()
            self.change("discovery", None, str(exc))
            self.ad_url = key

    def withdraw(self):
        if self.ad:
            self.ad.unregister_all_services()
            self.ad.close()
        self.ad = None
        self.ad_url = ""

    def tick(self, shared, now):
        self.s = s = shared.settings
        tree, state, data = signalk.model(self.db, s, now, commit=True)
        self.advertise(tree)
        host = s["sk_forward_host"]
        if host and not self.forward:
            self.forward = threading.Thread(target=self.forward_loop, daemon=True)
            self.forward.start()
        if self.forward:
            # There is one producer. Replace any unsent sample when a receiver stalls.
            try:
                self.outgoing.get_nowait()
            except queue.Empty:
                pass
            self.outgoing.put_nowait(((host, s["sk_forward_port"]) if host else None, tree, data))
            self.change(
                "forward", None, self.forward_error or "ok", "warning" if self.forward_error else "info"
            )
        for path in set(state) | {k[0][7:] for k in self.states if k[0].startswith("source.")}:
            active = state.get(path, {}).get("id")
            if path in self.last_sources and active == self.last_sources[path]:
                continue
            previous = self.last_sources.get(path)
            reason = "No eligible source" if not active else "Selected by priority"
            if active and state[path]["fallback"]:
                reason = "Fallback after preferred source loss"
            self.change(
                "source." + path,
                None,
                f"{previous} → {active}. {reason}",
                "warning" if not active or state[path]["fallback"] else "info",
            )
            self.last_sources[path] = active
        sample = s["logging_enabled"] and now - self.last_sample >= s["position_interval_s"]
        for d in self.db.execute(
            "SELECT st.* FROM device_status st JOIN devices d ON d.id=st.device_id WHERE d.enabled"
        ):
            did = d["device_id"]
            connected = d["state"] == "connected"
            self.change("connection", did, d["state"], "info" if connected else "warning")
            silent = connected and now - (d["last_seen"] or d["connected_at"] or now) > s["stale_after_s"]
            self.change("silence", did, "silent" if silent else "clear", "warning" if silent else "info")
            valid = "position" in data.get(did, {})
            if (
                valid
                or ("fix", did) in self.states
                or self.db.execute("SELECT 1 FROM fixes WHERE device_id=?", (did,)).fetchone()
            ):
                self.change("fix", did, "valid" if valid else "lost", "info" if valid else "warning")
            ok, bad = d["sentences_ok"], d["sentences_bad"]
            start, good, errors = self.counters.setdefault(did, (now, ok, bad))
            if now - start >= 60:
                high = bad - errors >= 5 and bad - errors > 0.05 * (ok - good + bad - errors)
                self.change(
                    "checksum",
                    did,
                    "excessive invalid sentences" if high else "clear",
                    "warning" if high else "info",
                )
                self.counters[did] = (now, ok, bad)
            if sample:
                values = {
                    k: v["value"]
                    for k, v in data.get(did, {}).items()
                    if isinstance(v["value"], (int, float))
                }
                # Preserve actual observation times and provenance independently of sample time.
                values["_meta"] = {
                    path: [node["sentence"], node["received_at"], node["expires_at"], node.get("units")]
                    for path, node in data.get(did, {}).items()
                    if path in values
                }
                if s["sk_snapshot"]:
                    values["_sk"] = stream.sample(tree, did, s["position_interval_s"])
                values.update(connected=connected, fix=valid, ok=ok, bad=bad)
                self.db.execute("INSERT INTO measurements VALUES(?,?,?)", (did, now, json.dumps(values)))
        if sample:
            self.last_sample = now
        low = shutil.disk_usage(self.cfg.data_dir).free < 1024**3
        self.change("disk", None, "low" if low else "ok", "error" if low else "info")
        self.change(
            "storage", None, shared.storage_error or "ok", "error" if shared.storage_error else "info"
        )
        if shared.writer.drops:
            self.change("overload", None, f"{shared.writer.drops} batches dropped", "error")
        if self.delivery and self.delivery != get_meta(self.db, "delivery"):
            set_meta(self.db, "delivery", self.delivery)
            self.db.execute(
                "INSERT INTO events(received_at,category,severity,detail) VALUES(?,'delivery',?,?)",
                (now, "info" if self.delivery == "Delivered" else "error", self.delivery),
            )
        return state.get("position", {}).get("id")

    def close(self):
        self.change("collector", None, "stopped", "info")
        self.withdraw()
        self.stop.set()
        try:
            self.jobs.put_nowait(None)
        except queue.Full:
            pass
        self.worker.join(1)
        if self.forward:
            self.forward.join(1)
