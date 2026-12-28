"""Collector: one persistent TCP connection per device, parsed and written to SQLite in batches."""

from __future__ import annotations

import json
import logging
import os
import socket
import sqlite3
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import maintenance, marine, monitoring
from . import settings as app_settings
from .config import Config
from .db import connect, get_meta, init_db, log_action, set_meta, transaction
from .nmea import Parsed, as_float, parse_line, sentence_valid
from .relay import NmeaRelay

log = logging.getLogger("nmealog.collector")

MAX_LINE_BYTES = 512  # NMEA 0183 sentences are at most 82 characters
RECV_TIMEOUT_S = 1.0
FLUSH_INTERVAL_S = 1.0
MAX_PENDING = 20000
RECONNECT_MAX_S = 60.0
HEARTBEAT_INTERVAL_S = 10.0
TICK_S = 2.0
WAL_CHECKPOINT_INTERVAL_S = 60.0
WAL_CHECKPOINT_MIN_BYTES = 32 * 1024 * 1024
PERF_WINDOW_S = 60.0  # sliding window for the throughput rates on the Maintenance page
PERF_FLUSH_HISTORY = 100
SPEED_COURSE_MAX_AGE_S = 10.0  # VTG/RMC speed may enrich a position sentence without speed
COMBINED_SOLUTION_MAX_AGE_S = 10.0  # a fresh GN (combined) solution overrides single-constellation ones
SKY_MAX_AGE_S = 30.0  # a talker's GSV satellites-in-view count expires after this
_GSA_DOP_FIELDS = ("pdop", "hdop", "vdop")


@dataclass(frozen=True)
class DeviceSpec:
    id: int
    name: str
    host: str
    port: int


@dataclass(frozen=True)
class FlushJob:
    """One device's pending batch, handed to the single writer thread."""

    device_id: int
    sentences: list[tuple]
    positions: list[tuple]
    latest: list[tuple]
    fix: tuple | None = None
    ok_delta: int = 0
    bad_delta: int = 0
    bytes_delta: int = 0
    last_seen: float | None = None
    gps_time: float | None = None
    clock_offset: float | None = None

    def row_count(self) -> int:
        return len(self.sentences) + len(self.positions)


class Writer(threading.Thread):
    """Single-owner database writer.

    Device workers hand their pending batches to this one thread, and one
    connection writes them sequentially.  SQLite only allows one writer at a
    time anyway, so a single writer removes the lock contention that several
    per-device connections would otherwise fight over every second.
    """

    def __init__(self, db_path, shared: Shared):
        super().__init__(name="db-writer", daemon=True)
        self.db_path = db_path
        self.shared = shared
        self._stop_event = threading.Event()
        self.drops = 0
        self._queued_rows = 0
        self._pending: deque[FlushJob] = deque()
        self.conn: sqlite3.Connection | None = None
        # Performance metrics, read by the manager thread for the heartbeat.
        self._stats_lock = threading.Condition()
        self._pending_rows = 0  # rows queued but not yet written
        self._rows_written = 0  # sentences + positions this run
        self._bytes_received = 0  # device bytes buffered this run
        self._flush_counts = 0
        self._flush_times: deque[float] = deque(maxlen=PERF_FLUSH_HISTORY)
        self._samples: deque[tuple[float, int, int, int]] = deque()  # (time, sentences, positions, bytes)

    def submit(self, job: FlushJob) -> None:
        with self._stats_lock:
            self._pending_rows += job.row_count()
            self._queued_rows += job.row_count()
            self._pending.append(job)
            self._trim()
            self._stats_lock.notify()

    def stop(self) -> None:
        with self._stats_lock:
            self._stop_event.set()
            self._stats_lock.notify()

    def run(self) -> None:
        self.conn = connect(self.db_path)
        try:
            while True:
                with self._stats_lock:
                    self._stats_lock.wait_for(lambda: self._pending or self._stop_event.is_set())
                    if not self._pending:
                        break
                    job = self._pending.popleft()
                    self._queued_rows -= job.row_count()
                self._write(job)
        finally:
            self.conn.close()

    def _write(self, job: FlushJob) -> None:
        started = time.monotonic()
        try:
            with transaction(self.conn):
                if job.fix == ():
                    self.conn.execute("UPDATE fixes SET valid=0 WHERE device_id=?", (job.device_id,))
                elif job.fix:
                    self.conn.execute("INSERT OR REPLACE INTO fixes VALUES(?,?,?,?,?,?,?,?,?,?,1)", job.fix)
                if job.sentences:
                    self.conn.executemany(
                        "INSERT INTO sentences(device_id, received_at, talker, sentence, checksum_ok, raw, fields) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        job.sentences,
                    )
                if job.positions:
                    self.conn.executemany(
                        "INSERT INTO positions(device_id, received_at, latitude, longitude, source, "
                        "fix_quality, speed_kn, course_true, satellites, hdop) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        job.positions,
                    )
                if job.latest:
                    self.conn.executemany(
                        "INSERT INTO latest(device_id, sentence, field, value, received_at) VALUES (?, ?, ?, ?, ?) "
                        "ON CONFLICT(device_id, sentence, field) DO UPDATE SET "
                        "value = excluded.value, received_at = excluded.received_at",
                        job.latest,
                    )
                self.conn.execute(
                    "UPDATE device_status SET sentences_ok = sentences_ok + ?, "
                    "sentences_bad = sentences_bad + ?, bytes_in = bytes_in + ?, "
                    "last_seen = COALESCE(?, last_seen), gps_time = COALESCE(?, gps_time), "
                    "clock_offset_s = COALESCE(?, clock_offset_s), updated_at = ? WHERE device_id = ?",
                    (
                        job.ok_delta,
                        job.bad_delta,
                        job.bytes_delta,
                        job.last_seen,
                        job.gps_time,
                        job.clock_offset,
                        time.time(),
                        job.device_id,
                    ),
                )
            self.shared.storage_error = None
            self._record_success(job, started)
        except sqlite3.IntegrityError as exc:
            # Usually the device was deleted while this batch was in flight.
            log.warning(
                "writer: dropped %s sentences for device %s: %s", len(job.sentences), job.device_id, exc
            )
            with self._stats_lock:
                self._pending_rows -= job.row_count()
        except sqlite3.Error as exc:
            log.error("writer: write failed, keeping batch: %s", exc)
            self.shared.storage_error = str(exc)
            with self._stats_lock:
                self._pending.appendleft(job)
                self._queued_rows += job.row_count()
                self._trim()
            time.sleep(0.25)  # Back off even when only status updates are queued.

    def _record_success(self, job: FlushJob, started: float) -> None:
        with self._stats_lock:
            self._pending_rows -= job.row_count()
            self._rows_written += job.row_count()
            self._bytes_received += job.bytes_delta
            self._flush_counts += 1
            self._flush_times.append((time.monotonic() - started) * 1000.0)
            self._samples.append((time.monotonic(), len(job.sentences), len(job.positions), job.bytes_delta))
            cutoff = time.monotonic() - PERF_WINDOW_S
            while self._samples and self._samples[0][0] < cutoff:
                self._samples.popleft()

    def metrics(self) -> dict[str, Any]:
        """Snapshot of write performance for the heartbeat. Called from the manager thread."""
        with self._stats_lock:
            now = time.monotonic()
            cutoff = now - PERF_WINDOW_S
            sentences = positions = bytes_in = 0
            first: float | None = None
            for ts, s, p, b in self._samples:
                if ts >= cutoff:
                    sentences += s
                    positions += p
                    bytes_in += b
                    first = ts if first is None else min(first, ts)
            span_s = now - first if first is not None else 0.0
            flush_times = list(self._flush_times)
            pending = self._pending_rows
            rows_written = self._rows_written
            bytes_total = self._bytes_received
            flushes = self._flush_counts
        return {
            "pending_rows": pending,
            "dropped_batches": self.drops,
            "rows_written_total": rows_written,
            "bytes_total": bytes_total,
            "flushes": flushes,
            "sentences_per_s": sentences / span_s if span_s > 0 else 0.0,
            "positions_per_s": positions / span_s if span_s > 0 else 0.0,
            "bytes_per_s": bytes_in / span_s if span_s > 0 else 0.0,
            "flush_ms_avg": sum(flush_times) / len(flush_times) if flush_times else 0.0,
            "flush_ms_max": max(flush_times) if flush_times else 0.0,
            "window_s": round(span_s, 1),
        }

    def _trim(self) -> None:
        """Bound waiting rows and status-only jobs under the condition lock."""
        while self._queued_rows > MAX_PENDING or len(self._pending) > MAX_PENDING:
            self.drops += 1
            dropped = self._pending.popleft()
            self._queued_rows -= dropped.row_count()
            self._pending_rows -= dropped.row_count()
            log.warning("writer: backlog full, dropped batch for device %s", dropped.device_id)


class Shared:
    """State shared by the manager and the device workers."""

    def __init__(self, settings: dict[str, Any]):
        self.settings = settings
        self.storage_error: str | None = None
        self.relay: NmeaRelay | None = None
        self.relay_source_id = 0
        self.writer: Writer | None = None


class DeviceWorker(threading.Thread):
    def __init__(self, spec: DeviceSpec, db_path, shared: Shared):
        super().__init__(name=f"device-{spec.id}", daemon=True)
        self.spec = spec
        self.db_path = db_path
        self.shared = shared
        self._stop_event = threading.Event()
        self.conn: sqlite3.Connection | None = None
        self._last_flush = 0.0
        self._last_position_at = 0.0
        self._fix_details = None
        self._reset_motion()
        self._reset_sky()
        self._reset_pending()

    def _reset_motion(self) -> None:
        self._motion_speed_kn: float | None = None
        self._motion_course_true: float | None = None
        self._motion_at = 0.0

    def _reset_sky(self) -> None:
        self._gsv_counts: dict[str, tuple[int, float]] = {}  # talker → (satellites in view, at)
        self._combined_dop_at = 0.0
        self._combined_pos_at = 0.0

    def _reset_pending(self) -> None:
        self.pending_fix = None
        self.pending_sentences: list[tuple] = []
        self.pending_positions: list[tuple] = []
        self.pending_latest: dict[tuple[str, str], tuple[str, float]] = {}
        self.ok_delta = 0
        self.bad_delta = 0
        self.bytes_delta = 0
        self.last_seen: float | None = None
        self.gps_time: float | None = None
        self.clock_offset: float | None = None

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        self.conn = connect(self.db_path)
        try:
            self.conn.execute(
                "INSERT OR IGNORE INTO device_status(device_id, state, updated_at) VALUES (?, 'connecting', ?)",
                (self.spec.id, time.time()),
            )
            self._run_forever()
        except Exception:
            log.exception("%s: worker crashed", self.spec.name)
        finally:
            self._flush()
            self._status(state="stopped")
            self.conn.close()

    def _run_forever(self) -> None:
        spec = self.spec
        delay = 1.0
        while not self._stop_event.is_set():
            self._status(state="connecting")
            try:
                sock = socket.create_connection(
                    (spec.host, spec.port),
                    timeout=self.shared.settings["connect_timeout_s"],
                )
            except OSError as exc:
                self._status(state="retrying", last_error=f"connect failed: {exc}", last_error_at=time.time())
                log.warning("%s: connect to %s:%s failed: %s", spec.name, spec.host, spec.port, exc)
                self._stop_event.wait(delay)
                delay = min(delay * 2, RECONNECT_MAX_S)
                continue

            delay = 1.0
            self._reset_motion()
            self._reset_sky()
            log.info("%s: connected to %s:%s", spec.name, spec.host, spec.port)
            # Keep diagnostics across reconnects. Only post-connect samples qualify as fresh.
            self._fix_details = None
            self._status(state="connected", connected_at=time.time(), last_error=None)
            reason = self._read(sock)
            sock.close()
            self._flush()
            if not self._stop_event.is_set():
                log.warning("%s: disconnected: %s", spec.name, reason)
                self._status(state="retrying", last_error=reason, last_error_at=time.time())
                self._stop_event.wait(1.0)

    def _read(self, sock: socket.socket) -> str:
        sock.settimeout(RECV_TIMEOUT_S)
        buf = bytearray()
        first_line = True
        discarding = False
        last_data = time.monotonic()
        while not self._stop_event.is_set():
            idle_limit = self.shared.settings["idle_timeout_s"]
            try:
                chunk = sock.recv(4096)
            except TimeoutError:
                if time.monotonic() - last_data > idle_limit:
                    return f"no data for {idle_limit} s"
                self._maybe_flush()
                continue
            except OSError as exc:
                return f"connection error: {exc}"
            if not chunk:
                return "closed by device"
            last_data = time.monotonic()
            self.bytes_delta += len(chunk)
            buf.extend(chunk)
            while True:
                nl = buf.find(b"\n")
                if nl < 0:
                    break
                line = bytes(buf[:nl])
                del buf[: nl + 1]
                # Joining a continuous stream can start halfway through a sentence.
                partial = first_line and not line.lstrip().startswith((b"$", b"!"))
                first_line = False
                if discarding or partial:
                    discarding = False
                elif len(line) > MAX_LINE_BYTES:
                    self.bad_delta += 1
                else:
                    self._handle_line(line)
            if len(buf) > MAX_LINE_BYTES:
                if not discarding:
                    self.bad_delta += 1
                discarding = True
                buf.clear()
            self._maybe_flush()
        return "stopped"

    def _handle_line(self, raw: bytes) -> None:
        text = raw.decode("ascii", errors="replace").strip()
        if not text:
            return
        now = time.time()
        try:
            parsed: Parsed = parse_line(text)
        except ValueError:
            self.bad_delta += 1
            return
        self.last_seen = now
        settings = self.shared.settings
        store = settings["logging_enabled"]

        if parsed.checksum_ok is False:
            self.bad_delta += 1
            if store and settings["store_invalid"]:
                self._queue_sentence(now, parsed, text)
            return

        self.ok_delta += 1
        relay = self.shared.relay
        if relay is not None and self.spec.id == self.shared.relay_source_id:
            relay.publish(text)
        if parsed.gps_time is not None:
            self.gps_time = parsed.gps_time
            self.clock_offset = now - parsed.gps_time

        self._update_motion(parsed, now)

        # Keep alternating wind references and engine numbers independently.
        prefix = marine.channel(parsed.sentence, parsed.fields)
        if parsed.talker:
            self.pending_latest[(parsed.sentence, prefix + "_talker")] = (parsed.talker, now)
        for field, value in parsed.fields.items():
            if (
                parsed.sentence == "GSA"
                and field in _GSA_DOP_FIELDS
                and not self._take_gsa_dop(parsed.talker, now)
            ):
                continue
            if parsed.sentence == "GSV" and field == "num_sv_in_view":
                continue
            self.pending_latest[(parsed.sentence, prefix + field)] = (value, now)
        if parsed.sentence == "GSV":
            self._update_satellites_in_view(parsed.talker, parsed.fields.get("num_sv_in_view"), now)

        if store and settings["store_sentences"]:
            self._queue_sentence(now, parsed, text)

        pos = parsed.position
        if pos is not None and not self._take_position(parsed.talker, now):
            pos = None
        if (
            parsed.sentence in ("GGA", "GNS", "RMC", "GLL", "RMA")
            and parsed.position is None
            and (parsed.talker == "GN" or now - self._combined_pos_at > COMBINED_SOLUTION_MAX_AGE_S)
        ):
            self._fix_details = None
            self.pending_fix = ()
        if pos is not None:
            speed_kn, course_true = self._position_motion(pos, now)
            if pos.source in ("GGA", "GNS"):
                self._fix_details = (now, pos.fix_quality, pos.satellites, pos.hdop)
            quality, satellites, hdop = pos.fix_quality, pos.satellites, pos.hdop
            if self._fix_details and now - self._fix_details[0] < 2:
                _, quality, satellites, hdop = self._fix_details
            self.pending_fix = (
                self.spec.id,
                now,
                pos.latitude,
                pos.longitude,
                pos.source,
                quality,
                speed_kn,
                course_true,
                satellites,
                hdop,
            )
            if store and now - self._last_position_at >= settings["position_interval_s"]:
                self._last_position_at = now
                self.pending_positions.append(self.pending_fix)

    def _update_motion(self, parsed: Parsed, now: float) -> None:
        """Remember the latest speed and course for position sentences without them."""
        sentence = parsed.sentence
        if sentence not in ("VTG", "RMC", "RMA") or not sentence_valid(sentence, parsed.fields):
            return
        if sentence == "VTG":
            speed = as_float(parsed.fields.get("spd_over_grnd_kts"))
            if speed is None:
                kmph = as_float(parsed.fields.get("spd_over_grnd_kmph"))
                speed = kmph / 1.852 if kmph is not None else None
            course = as_float(parsed.fields.get("true_track"))
        else:
            speed = as_float(parsed.fields.get("spd_over_grnd"))
            course = as_float(parsed.fields.get("crse_over_grnd" if sentence == "RMA" else "true_course"))
        if speed is None and course is None:
            return
        if speed is not None:
            self._motion_speed_kn = speed
        if course is not None:
            self._motion_course_true = course
        self._motion_at = now

    def _take_gsa_dop(self, talker: str, now: float) -> bool:
        """Return whether a GSA's DOP values should be stored.

        A GN (combined) GSA describes the position solution, so it takes priority
        over per-constellation GSA sentences while it is fresh.
        """
        if talker == "GN":
            self._combined_dop_at = now
            return True
        return now - self._combined_dop_at > COMBINED_SOLUTION_MAX_AGE_S

    def _take_position(self, talker: str, now: float) -> bool:
        """Return whether a position fix should be stored.

        A GN (combined) fix takes priority over single-constellation fixes while
        it is fresh, so alternating GP/GN sentences do not make the track jump.
        """
        if talker == "GN":
            self._combined_pos_at = now
            return True
        return now - self._combined_pos_at > COMBINED_SOLUTION_MAX_AGE_S

    def _update_satellites_in_view(self, talker: str, count: str | None, now: float) -> None:
        """Store the satellites in view summed over all GSV talkers (GP, GL, GA, GB, ...)."""
        value = as_float(count)
        if value is not None:
            self._gsv_counts[talker] = (int(value), now)
        self._gsv_counts = {t: v for t, v in self._gsv_counts.items() if now - v[1] <= SKY_MAX_AGE_S}
        total = sum(c for c, _ in self._gsv_counts.values())
        self.pending_latest[("GSV", "num_sv_in_view")] = (str(total), now)

    def _position_motion(self, pos, now: float) -> tuple[float | None, float | None]:
        """Fill missing position speed/course from a fresh VTG or RMC sentence."""
        if not self._motion_at or now - self._motion_at > SPEED_COURSE_MAX_AGE_S:
            return pos.speed_kn, pos.course_true
        speed = pos.speed_kn if pos.speed_kn is not None else self._motion_speed_kn
        course = pos.course_true if pos.course_true is not None else self._motion_course_true
        return speed, course

    def _queue_sentence(self, now: float, parsed: Parsed, text: str) -> None:
        checksum = None if parsed.checksum_ok is None else int(parsed.checksum_ok)
        self.pending_sentences.append(
            (
                self.spec.id,
                now,
                parsed.talker,
                parsed.sentence,
                checksum,
                text,
                json.dumps(parsed.fields, separators=(",", ":")),
            )
        )

    def _maybe_flush(self) -> None:
        if time.monotonic() - self._last_flush >= FLUSH_INTERVAL_S:
            self._flush()

    def _flush(self) -> None:
        self._last_flush = time.monotonic()
        has_work = (
            self.pending_sentences
            or self.pending_positions
            or self.pending_latest
            or self.ok_delta
            or self.bad_delta
            or self.bytes_delta
            or self.last_seen
        )
        if not has_work:
            return
        writer = self.shared.writer
        if writer is None:
            # No writer yet (startup) or already gone (shutdown): drop the batch.
            self._reset_pending()
            return
        writer.submit(
            FlushJob(
                device_id=self.spec.id,
                fix=self.pending_fix,
                sentences=self.pending_sentences,
                positions=self.pending_positions,
                latest=[(self.spec.id, s, f, v, t) for (s, f), (v, t) in self.pending_latest.items()],
                ok_delta=self.ok_delta,
                bad_delta=self.bad_delta,
                bytes_delta=self.bytes_delta,
                last_seen=self.last_seen,
                gps_time=self.gps_time,
                clock_offset=self.clock_offset,
            )
        )
        self._reset_pending()

    def _status(self, **fields: Any) -> None:
        fields["updated_at"] = time.time()
        assignments = ", ".join(f"{k} = ?" for k in fields)
        try:
            self.conn.execute(
                f"UPDATE device_status SET {assignments} WHERE device_id = ?",
                (*fields.values(), self.spec.id),
            )
        except sqlite3.Error as exc:
            log.warning("%s: could not update status: %s", self.spec.name, exc)


class Collector:
    def __init__(self, cfg: Config, stop_event: threading.Event | None = None):
        self.cfg = cfg
        self.stop_event = stop_event or threading.Event()
        self.workers: dict[int, DeviceWorker] = {}
        self.shared: Shared | None = None
        self.writer: Writer | None = None

    def run(self) -> None:
        self.cfg.ensure_dirs()
        conn = connect(self.cfg.db_path)
        init_db(conn)
        self.shared = Shared(app_settings.load(conn))
        self.writer = Writer(self.cfg.db_path, self.shared)
        self.shared.writer = self.writer
        self.writer.start()
        log.info("collector started, database %s", self.cfg.db_path)
        last_heartbeat = 0.0
        last_wal_check = 0.0
        restored = get_meta(conn, "restore_epoch")
        monitor = monitoring.Monitor(conn, self.cfg)
        relay_key = None
        try:
            while not self.stop_event.is_set():
                try:
                    if restored != get_meta(conn, "restore_epoch"):
                        for worker in self.workers.values():
                            worker.stop()
                        monitor.close()
                        monitor = monitoring.Monitor(conn, self.cfg)
                        restored = get_meta(conn, "restore_epoch")
                    self.shared.settings = app_settings.load(conn)
                    relay_key = self._sync_relay(self.shared.settings, relay_key)
                    self._reconcile(conn)
                    now = time.time()
                    if now - last_wal_check >= WAL_CHECKPOINT_INTERVAL_S:
                        last_wal_check = now
                        self._maybe_checkpoint(conn)
                    if now - last_heartbeat >= HEARTBEAT_INTERVAL_S:
                        self._heartbeat(conn, now)
                        last_heartbeat = now
                    selected = monitor.tick(self.shared, now)
                    if self.shared.settings["relay_auto"]:
                        self.shared.relay_source_id = selected
                    self._maintenance(conn, self.shared.settings, now)
                    monitor.change("maintenance", None, "ok", "info")

                except (sqlite3.Error, OSError) as exc:
                    log.exception("manager storage error")
                    monitor.change("maintenance", None, str(exc), "error")
                self.stop_event.wait(TICK_S)
        finally:
            for worker in self.workers.values():
                worker.stop()
            for worker in self.workers.values():
                worker.join(timeout=10)
            self.workers.clear()
            monitor.close()
            self._stop_relay()
            if self.writer is not None:
                self.writer.stop()
                self.writer.join(timeout=10)
            conn.close()
            log.info("collector stopped")

    def _maybe_checkpoint(self, conn: sqlite3.Connection) -> None:
        """Keep the WAL bounded between maintenance runs; never blocks writers."""
        try:
            wal = Path(f"{self.cfg.db_path}-wal")
            if wal.exists() and wal.stat().st_size >= WAL_CHECKPOINT_MIN_BYTES:
                maintenance.checkpoint_wal(conn)
        except OSError:
            pass

    def _sync_relay(self, settings: dict[str, Any], current_key):
        """Start, restart or stop the LAN relay when its settings change. Returns the active key."""
        key = None
        if settings["relay_enabled"]:
            key = (settings["relay_port"], settings["relay_advertise"], settings["relay_name"])
        if not settings["relay_auto"]:
            self.shared.relay_source_id = settings["relay_device_id"]
        if key == current_key:
            return current_key
        self._stop_relay()
        if key is not None:
            port, advertise, name = key
            self.shared.relay = NmeaRelay(port, advertise, name)
            self.shared.relay.start()
            log.info("LAN relay enabled on port %s", port)
        else:
            log.info("LAN relay disabled")
        return key

    def _stop_relay(self) -> None:
        if self.shared.relay is not None:
            self.shared.relay.stop()
            self.shared.relay.join(timeout=5)
            self.shared.relay = None

    def _reconcile(self, conn: sqlite3.Connection) -> None:
        rows = conn.execute("SELECT id, name, host, port, enabled FROM devices").fetchall()
        wanted = {r["id"]: DeviceSpec(r["id"], r["name"], r["host"], r["port"]) for r in rows if r["enabled"]}
        for device_id, worker in list(self.workers.items()):
            spec = wanted.get(device_id)
            if spec is None or spec != worker.spec or not worker.is_alive():
                worker.stop()
                worker.join(timeout=10)
                del self.workers[device_id]
        for device_id, spec in wanted.items():
            if device_id not in self.workers:
                worker = DeviceWorker(spec, self.cfg.db_path, self.shared)
                worker.start()
                self.workers[device_id] = worker

    def _heartbeat(self, conn: sqlite3.Connection, now: float) -> None:
        perf = self.shared.writer.metrics() if self.shared.writer is not None else None
        payload = {
            "ts": now,
            "pid": os.getpid(),
            "workers": sorted(w.spec.name for w in self.workers.values() if w.is_alive()),
            "storage_error": self.shared.storage_error,
            "relay": self.shared.relay.status() if self.shared.relay else None,
            "perf": perf,
        }
        set_meta(conn, "collector_heartbeat", json.dumps(payload))

    def _maintenance(self, conn: sqlite3.Connection, settings: dict[str, Any], now: float) -> None:
        if (
            settings["auto_maintenance"]
            and settings["sentence_retention_hours"]
            and now - getattr(self, "last_expiry", 0) >= 60
        ):
            maintenance._delete_all_matching(
                conn, "sentences", "received_at < ?", (now - settings["sentence_retention_hours"] * 3600,)
            )
            self.last_expiry = now
        if (
            settings["auto_maintenance"]
            and now - float(get_meta(conn, "last_maintenance_at", "0"))
            >= settings["maintenance_interval_min"] * 60
        ):
            set_meta(conn, "last_maintenance_at", str(now))
            removed = maintenance.apply_retention(conn, self.cfg.db_path, settings, now)
            if any(removed.values()):
                detail = ", ".join(f"{k} {v}" for k, v in removed.items())
                log_action(conn, "auto", "prune", detail)
                log.info("maintenance removed %s", detail)

        if (
            settings["auto_backup"]
            and now - float(get_meta(conn, "last_backup_at", "0")) >= settings["backup_interval_h"] * 3600
        ):
            try:
                path = maintenance.create_backup(conn, self.cfg.backup_dir, settings["backup_keep"])
            except (OSError, sqlite3.Error) as exc:
                raise OSError(f"Automatic backup failed: {exc}") from exc
            set_meta(conn, "last_backup_at", str(now))
            log_action(conn, "auto", "backup", path.name)
            log.info("backup written to %s", path)
