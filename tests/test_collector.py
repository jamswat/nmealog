import json
import socket
import threading
import time

import pytest

from nmealog import settings
from nmealog.collector import (
    COMBINED_SOLUTION_MAX_AGE_S,
    SKY_MAX_AGE_S,
    SPEED_COURSE_MAX_AGE_S,
    Collector,
    DeviceSpec,
    DeviceWorker,
    Shared,
)
from nmealog.config import Config
from nmealog.db import connect, init_db
from nmealog.simulator import Simulator, sentence, serve


def _wait(predicate, timeout=15.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.1)
    return False


@pytest.fixture
def sim_server():
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    stop = threading.Event()
    box = {"counters": {}, "drop": 0.0}

    def start(sim=None, drop_after=0.0):
        box["drop"] = drop_after
        t = threading.Thread(
            target=serve,
            args=(listener, sim or Simulator(seed=1, bad_rate=0.2, no_fix_every=0), 20.0, stop),
            kwargs={"drop_after": drop_after, "counters": box["counters"]},
            daemon=True,
        )
        t.start()
        box.setdefault("threads", []).append(t)
        return t

    yield port, start, box["counters"]
    stop.set()
    for t in box.get("threads", []):
        t.join(timeout=5)
    listener.close()


@pytest.fixture
def cfg(tmp_path):
    c = Config(data_dir=tmp_path)
    c.ensure_dirs()
    return c


def _add_device(cfg, port, name="sim", enabled=1):
    conn = connect(cfg.db_path)
    init_db(conn)
    now = time.time()
    cur = conn.execute("INSERT INTO devices(name, host, port, enabled, created_at, updated_at) "
                       "VALUES (?, '127.0.0.1', ?, ?, ?, ?)", (name, port, enabled, now, now))
    device_id = cur.lastrowid
    conn.execute("INSERT INTO device_status(device_id, state, updated_at) VALUES (?, 'idle', ?)",
                 (device_id, now))
    conn.close()
    return device_id


def _run_collector(cfg):
    stop = threading.Event()
    collector = Collector(cfg, stop)
    t = threading.Thread(target=collector.run, daemon=True)
    t.start()
    return stop, t


def test_collects_parses_and_stores(sim_server, cfg):
    port, start, _ = sim_server
    device_id = _add_device(cfg, port)
    start()
    stop, t = _run_collector(cfg)
    try:
        conn = connect(cfg.db_path)
        assert _wait(lambda: conn.execute(
            "SELECT COUNT(*) FROM positions WHERE device_id = ?", (device_id,)).fetchone()[0] >= 1)
        assert _wait(lambda: conn.execute(
            "SELECT sentences_ok FROM device_status WHERE device_id = ?", (device_id,)).fetchone()[0] > 30)
        sentence_types = {r[0] for r in conn.execute(
            "SELECT DISTINCT sentence FROM sentences WHERE device_id = ?", (device_id,))}
        assert {"GGA", "RMC", "HDT"} <= sentence_types
        assert conn.execute("SELECT COUNT(*) FROM latest WHERE device_id = ? AND sentence = 'GGA'",
                            (device_id,)).fetchone()[0] > 0
        status = conn.execute("SELECT state, sentences_bad, bytes_in, gps_time FROM device_status "
                              "WHERE device_id = ?", (device_id,)).fetchone()
        assert status["state"] == "connected"
        assert status["sentences_bad"] > 0  # bad_rate=0.2 injects corrupted lines
        assert status["bytes_in"] > 0
        assert status["gps_time"] is not None
        assert conn.execute("SELECT COUNT(*) FROM sentences WHERE checksum_ok = 0").fetchone()[0] == 0
        conn.close()
    finally:
        stop.set()
        t.join(timeout=15)


def _bare_worker(tmp_path):
    """A worker that is not started; enough to exercise _handle_line directly."""
    shared = Shared(settings.defaults())
    return DeviceWorker(DeviceSpec(1, "unit", "127.0.0.1", 1), tmp_path / "unused.sqlite3", shared)


def test_vtg_enriches_a_position_without_speed(tmp_path):
    worker = _bare_worker(tmp_path)
    worker._handle_line(sentence("GPVTG,107.3,T,108.1,M,7.039,N,13.036,K,D").encode())
    worker._handle_line(sentence("GPGLL,5331.7091,N,00308.2345,W,163112.00,A,D").encode())
    assert len(worker.pending_positions) == 1
    row = worker.pending_positions[0]
    assert row[4] == "GLL"
    assert row[6] == pytest.approx(7.039)
    assert row[7] == pytest.approx(107.3)


def test_stale_vtg_does_not_enrich_a_position(tmp_path):
    worker = _bare_worker(tmp_path)
    worker._handle_line(sentence("GPVTG,107.3,T,108.1,M,7.039,N,13.036,K,D").encode())
    worker._motion_at -= SPEED_COURSE_MAX_AGE_S + 1
    worker._handle_line(sentence("GPGLL,5331.7091,N,00308.2345,W,163112.00,A,D").encode())
    row = worker.pending_positions[0]
    assert row[6] is None
    assert row[7] is None


def test_invalid_vtg_does_not_enrich_a_position(tmp_path):
    worker = _bare_worker(tmp_path)
    worker._handle_line(sentence("GPVTG,107.3,T,108.1,M,7.039,N,13.036,K,N").encode())
    worker._handle_line(sentence("GPGLL,5331.7091,N,00308.2345,W,163112.00,A,D").encode())
    row = worker.pending_positions[0]
    assert row[6] is None
    assert row[7] is None


def test_rmc_keeps_its_own_speed_when_vtg_differs(tmp_path):
    worker = _bare_worker(tmp_path)
    worker._handle_line(sentence("GPVTG,107.3,T,108.1,M,7.039,N,13.036,K,D").encode())
    worker._handle_line(sentence(
        "GPRMC,163113.00,A,5331.7087,N,00308.2314,W,5.0,108.1,261026,0.8,W,D"
    ).encode())
    row = worker.pending_positions[0]
    assert row[4] == "RMC"
    assert row[6] == pytest.approx(5.0)


def test_satellites_in_view_are_summed_across_talkers(tmp_path):
    worker = _bare_worker(tmp_path)
    worker._handle_line(sentence("GPGSV,1,1,08,01,40,083,46").encode())
    worker._handle_line(sentence("GLGSV,1,1,05,65,20,100,40").encode())
    assert worker.pending_latest[("GSV", "num_sv_in_view")][0] == "13"


def test_satellites_in_view_from_a_silent_talker_expires(tmp_path):
    worker = _bare_worker(tmp_path)
    worker._handle_line(sentence("GPGSV,1,1,08,01,40,083,46").encode())
    worker._handle_line(sentence("GLGSV,1,1,05,65,20,100,40").encode())
    talker_count, at = worker._gsv_counts["GL"]
    worker._gsv_counts["GL"] = (talker_count, at - SKY_MAX_AGE_S - 1)
    worker._handle_line(sentence("GPGSV,1,1,08,01,40,083,46").encode())
    assert worker.pending_latest[("GSV", "num_sv_in_view")][0] == "8"


def test_combined_gn_dop_takes_priority_over_constellation_dop(tmp_path):
    worker = _bare_worker(tmp_path)
    worker._handle_line(sentence("GNGSA,A,3,04,05,,09,12,,,24,,,,,2.5,1.3,2.1").encode())
    worker._handle_line(sentence("GPGSA,A,3,04,05,,09,12,,,24,,,,,9.9,8.8,7.7").encode())
    assert worker.pending_latest[("GSA", "hdop")][0] == "1.3"
    assert worker.pending_latest[("GSA", "pdop")][0] == "2.5"


def test_constellation_dop_is_used_when_no_fresh_gn_dop(tmp_path):
    worker = _bare_worker(tmp_path)
    worker._handle_line(sentence("GNGSA,A,3,04,05,,09,12,,,24,,,,,2.5,1.3,2.1").encode())
    worker._combined_dop_at -= COMBINED_SOLUTION_MAX_AGE_S + 1
    worker._handle_line(sentence("GPGSA,A,3,04,05,,09,12,,,24,,,,,9.9,8.8,7.7").encode())
    assert worker.pending_latest[("GSA", "hdop")][0] == "8.8"


def test_gns_position_reaches_the_pending_position_batch(tmp_path):
    worker = _bare_worker(tmp_path)
    worker._handle_line(sentence(
        "GNGNS,122310.00,3722.5581,N,12202.2199,W,ANNN,08,1.0,11.0,10.0,,"
    ).encode())
    assert len(worker.pending_positions) == 1
    row = worker.pending_positions[0]
    assert row[4] == "GNS"
    assert row[8] == 8


def test_disabled_device_gets_no_worker(sim_server, cfg):
    port, start, _ = sim_server
    device_id = _add_device(cfg, port, enabled=0)
    start()
    stop, t = _run_collector(cfg)
    try:
        time.sleep(3)
        conn = connect(cfg.db_path)
        assert conn.execute("SELECT COUNT(*) FROM sentences WHERE device_id = ?", (device_id,)).fetchone()[0] == 0
        conn.close()
    finally:
        stop.set()
        t.join(timeout=15)


def test_logging_paused_updates_live_values_only(sim_server, cfg):
    port, start, _ = sim_server
    device_id = _add_device(cfg, port)
    conn = connect(cfg.db_path)
    settings.save(conn, {"logging_enabled": "off"})
    conn.close()
    start()
    stop, t = _run_collector(cfg)
    try:
        conn = connect(cfg.db_path)
        assert _wait(lambda: conn.execute(
            "SELECT COUNT(*) FROM latest WHERE device_id = ?", (device_id,)).fetchone()[0] > 0)
        assert conn.execute("SELECT COUNT(*) FROM sentences").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM positions").fetchone()[0] == 0
        conn.close()
    finally:
        stop.set()
        t.join(timeout=15)


def test_reconnects_after_device_drops_connection(sim_server, cfg):
    port, start, counters = sim_server
    device_id = _add_device(cfg, port)
    start(drop_after=1.5)
    stop, t = _run_collector(cfg)
    try:
        assert _wait(lambda: counters.get("connections", 0) >= 3, timeout=20)
        conn = connect(cfg.db_path)
        last_error_at = conn.execute("SELECT last_error_at FROM device_status WHERE device_id = ?",
                                     (device_id,)).fetchone()[0]
        conn.close()
        assert last_error_at is not None  # drops are recorded even after a successful reconnect
    finally:
        stop.set()
        t.join(timeout=15)


def test_unreachable_device_is_retried_and_reported(cfg):
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    listener.close()  # nothing listening now
    device_id = _add_device(cfg, port)
    stop, t = _run_collector(cfg)
    try:
        conn = connect(cfg.db_path)
        assert _wait(lambda: conn.execute(
            "SELECT state FROM device_status WHERE device_id = ?", (device_id,)).fetchone()[0] == "retrying")
        error = conn.execute("SELECT last_error FROM device_status WHERE device_id = ?",
                             (device_id,)).fetchone()[0]
        assert error.startswith("connect failed")
        conn.close()
    finally:
        stop.set()
        t.join(timeout=15)


def test_relay_forwards_only_the_selected_device(sim_server, cfg):
    port, start, _ = sim_server
    device_id = _add_device(cfg, port)
    _add_device(cfg, port, name="other")
    conn = connect(cfg.db_path)
    relay_port = socket.create_server(("127.0.0.1", 0)).getsockname()[1]
    settings.save(conn, {"relay_enabled": "on", "relay_device_id": str(device_id),
                         "relay_port": str(relay_port), "relay_advertise": "off"})
    conn.close()
    start()
    stop, t = _run_collector(cfg)
    try:
        client = None
        end = time.monotonic() + 10
        while client is None and time.monotonic() < end:
            try:
                client = socket.create_connection(("127.0.0.1", relay_port), timeout=5)
            except OSError:
                time.sleep(0.2)
        assert client is not None
        client.settimeout(5)
        received = b""
        while received.count(b"\n") < 20:
            chunk = client.recv(65536)
            if not chunk:
                break
            received += chunk
        lines = received.decode("ascii").splitlines()
        assert len(lines) >= 20
        assert all(l.startswith(("$", "!")) for l in lines)
        conn = connect(cfg.db_path)
        heartbeat = conn.execute("SELECT value FROM meta WHERE key = 'collector_heartbeat'").fetchone()
        conn.close()
        assert heartbeat is not None
        client.close()
    finally:
        stop.set()
        t.join(timeout=15)


def test_heartbeat_reports_performance_metrics(sim_server, cfg):
    port, start, _ = sim_server
    _add_device(cfg, port)
    start()
    stop, t = _run_collector(cfg)
    try:
        conn = connect(cfg.db_path)

        def has_perf():
            row = conn.execute("SELECT value FROM meta WHERE key = 'collector_heartbeat'").fetchone()
            if not row:
                return False
            perf = json.loads(row[0]).get("perf") or {}
            return perf.get("rows_written_total", 0) > 0

        assert _wait(has_perf, timeout=20)
        perf = json.loads(conn.execute(
            "SELECT value FROM meta WHERE key = 'collector_heartbeat'").fetchone()[0])["perf"]
        conn.close()
        for key in ("pending_rows", "rows_written_total", "flushes", "sentences_per_s",
                    "positions_per_s", "bytes_per_s", "flush_ms_avg", "flush_ms_max", "window_s"):
            assert key in perf, f"heartbeat perf is missing {key!r}: {perf}"
        assert perf["rows_written_total"] > 0
        assert perf["flushes"] > 0
        assert perf["flush_ms_avg"] >= 0
        assert perf["pending_rows"] >= 0
    finally:
        stop.set()
        t.join(timeout=15)


def test_worker_methods_do_not_shadow_thread_internals():
    # threading.Thread keeps internals with these names, and they differ between Python versions.
    # A method called _handle broke the worker on Python 3.13 while passing on 3.14.
    internals = {"_handle", "_started", "_target", "_args", "_kwargs", "_name", "_daemonic", "_stderr",
                 "_context", "_ident", "_native_id", "_tstate_lock", "_is_stopped", "_initialized",
                 "_invoke_excepthook", "_os_thread_handle", "_bootstrap", "_set_tstate_lock", "_stop"}
    from nmealog.relay import NmeaRelay
    for cls in (DeviceWorker, NmeaRelay):
        own = {n for n in vars(cls) if n.startswith("_") and not n.startswith("__")}
        own |= {n for n in cls.__init__.__code__.co_names if n.startswith("_")}
        assert not (own & internals), f"{cls.__name__} shadows threading.Thread internals"


def test_combined_gn_fix_takes_priority_over_single_constellation_fix(tmp_path):
    worker = _bare_worker(tmp_path)
    worker._handle_line(sentence("GNGNS,122310.00,3722.5581,N,12202.2199,W,ANNN,08,1.0,11.0,10.0,,").encode())
    worker._last_position_at = 0.0
    worker._handle_line(sentence("GPGGA,135123.00,5436.6107,N,00554.7198,W,2,12,0.8,31.5,M,53.7,M,,").encode())
    assert [row[4] for row in worker.pending_positions] == ["GNS"]


def test_single_constellation_fix_is_used_when_no_fresh_gn_fix(tmp_path):
    worker = _bare_worker(tmp_path)
    worker._handle_line(sentence("GNGNS,122310.00,3722.5581,N,12202.2199,W,ANNN,08,1.0,11.0,10.0,,").encode())
    worker._combined_pos_at -= COMBINED_SOLUTION_MAX_AGE_S + 1
    worker._last_position_at = 0.0
    worker._handle_line(sentence("GPGGA,135123.00,5436.6107,N,00554.7198,W,2,12,0.8,31.5,M,53.7,M,,").encode())
    assert [row[4] for row in worker.pending_positions] == ["GNS", "GGA"]


def test_long_line_discarded(cfg):
    from nmealog.collector import Writer

    did = _add_device(cfg, 4001)
    shared = Shared(settings.defaults())
    shared.writer = Writer(cfg.db_path, shared)
    worker = DeviceWorker(DeviceSpec(did, "gps", "localhost", 4001), cfg.db_path, shared)
    normal = sentence("GPHDT,123.4,T").encode()
    long_line = sentence("PTEST," + "x" * 520).encode()
    reader, sender = socket.socketpair()
    with reader, sender:
        sender.sendall(long_line + normal)
        sender.shutdown(socket.SHUT_WR)
        worker._read(reader)
    worker._flush()
    shared.writer.start()
    shared.writer.stop()
    shared.writer.join(5)
    db = connect(cfg.db_path)
    assert db.execute("SELECT sentences_bad FROM device_status").fetchone()[0] == 1
    assert [row[0] for row in db.execute("SELECT raw FROM sentences")] == [normal.decode().strip()]
    db.close()


@pytest.mark.parametrize("fail_first", [False, True])
def test_writer_overload_and_recovery(cfg, monkeypatch, fail_first):
    import sqlite3

    from nmealog import collector
    from nmealog.web import create_app

    did = _add_device(cfg, 4001)
    manager = Collector(cfg)
    manager.shared = Shared(settings.defaults())
    writer = collector.Writer(cfg.db_path, manager.shared)
    manager.shared.writer = writer
    monkeypatch.setattr(collector, "MAX_PENDING", 2)
    started, release = threading.Event(), threading.Event()
    real_transaction = collector.transaction

    def delayed(conn):
        if not started.is_set():
            started.set()
            assert release.wait(5)
            if fail_first:
                raise sqlite3.OperationalError("busy")
        return real_transaction(conn)

    def submit(index):
        row = (did, index, "GP", "HDT", 1, str(index), "{}")
        writer.submit(collector.FlushJob(did, [row], [], []))

    monkeypatch.setattr(collector, "transaction", delayed)
    writer.start()
    try:
        submit(1)
        assert started.wait(5)
        for index in range(2, 6):
            submit(index)
        assert writer.metrics()["pending_rows"] == 3  # two waiting plus one in flight
        release.set()
        assert _wait(lambda: writer.metrics()["pending_rows"] == 0)
        assert manager.shared.storage_error is None
        db = connect(cfg.db_path)
        assert [r[0] for r in db.execute("SELECT raw FROM sentences ORDER BY id")] == (
            ["4", "5"] if fail_first else ["1", "4", "5"])
        manager._heartbeat(db, time.time())
        db.close()
        client = create_app(Config(cfg.data_dir, allow_no_auth=True)).test_client()
        assert b"Rows waiting to be written</td><td>0" in client.get("/maintenance").data
    finally:
        release.set()
        writer.stop()
        writer.join(5)


@pytest.mark.parametrize("operation", ["apply_retention", "create_backup"])
def test_manager_recovers_after_storage_error(cfg, monkeypatch, operation, caplog):
    import sqlite3

    from nmealog import collector

    manager = Collector(cfg)
    attempts = []
    original = manager._maintenance

    def fail(*args):
        raise (OSError if operation == "create_backup" else sqlite3.OperationalError)("storage failure")

    def tick(*args):
        attempts.append(1)
        if len(attempts) == 2:
            manager.stop_event.set()
            return
        original(*args)

    monkeypatch.setattr(collector, "TICK_S", 0.01)
    monkeypatch.setattr(collector.maintenance, operation, fail)
    monkeypatch.setattr(manager, "_maintenance", tick)
    manager.run()
    assert len(attempts) == 2 and "storage failure" in caplog.text


def test_writer_retries_retained_batch(cfg, monkeypatch):
    import sqlite3

    from nmealog import collector

    did = _add_device(cfg, 4001)
    writer = collector.Writer(cfg.db_path, Shared(settings.defaults()))
    real_transaction = collector.transaction

    def fail_once(conn):
        monkeypatch.setattr(collector, "transaction", real_transaction)
        raise sqlite3.OperationalError("busy")

    monkeypatch.setattr(collector, "transaction", fail_once)
    row = (did, 1, "GP", "HDT", 1, "retry", "{}")
    writer.submit(collector.FlushJob(did, [row], [], []))
    writer.start()
    writer.stop()
    writer.join(5)
    assert not writer.is_alive()
    assert writer.metrics()["pending_rows"] == 0
    assert writer.shared.storage_error is None
    db = connect(cfg.db_path)
    assert db.execute("SELECT raw FROM sentences").fetchone()[0] == "retry"
    db.close()


def test_join_stream_mid_sentence(tmp_path):
    from unittest.mock import Mock

    worker = _bare_worker(tmp_path)
    worker._maybe_flush = Mock()
    sock = Mock()
    sock.recv.side_effect = [b"123,N*00\r\n" + sentence("GPHBT,10,A,1").strip().encode() + b"\r\nbad\n", b""]
    assert worker._read(sock) == "closed by device"
    assert worker.ok_delta == worker.bad_delta == 1
    assert worker.pending_latest[("HBT", "sequence")][0] == "1"
