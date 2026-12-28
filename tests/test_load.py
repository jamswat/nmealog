"""Accelerated four-device writer and retention exercise."""

import time
import tracemalloc

from nmealog import maintenance, settings
from nmealog.collector import MAX_PENDING, DeviceSpec, DeviceWorker, Shared, Writer
from nmealog.db import connect, init_db
from nmealog.simulator import Simulator


def test_accelerated_devices(tmp_path):
    path = tmp_path / "test.sqlite3"
    db = connect(path)
    init_db(db)
    shared = Shared(settings.defaults())
    shared.writer = writer = Writer(path, shared)
    devices = []
    for i in range(1, 5):
        db.execute(
            "INSERT INTO devices(id,name,host,port,created_at,updated_at) VALUES(?,?, 'localhost', ?,1,1)",
            (i, str(i), 5000 + i),
        )
        db.execute("INSERT INTO device_status(device_id,state,updated_at) VALUES (?,'connected',1)", (i,))
        devices.append(DeviceWorker(DeviceSpec(i, str(i), "localhost", 5000 + i), path, shared))
    sim = Simulator(seed=42, no_fix_every=0, bad_rate=0)
    writer.start()
    tracemalloc.start()
    try:
        for tick in range(360):
            batch = sim.step()
            for device in devices:
                for line in batch:
                    device._handle_line(line.encode())
                device._flush()
            if tick % 60 == 0:
                assert writer.metrics()["pending_rows"] <= MAX_PENDING + 20
                maintenance.checkpoint_wal(db)
        writer.stop()
        writer.join(15)
        assert not writer.is_alive()
        assert writer.metrics()["pending_rows"] == 0 and writer.drops == 0
        assert tracemalloc.get_traced_memory()[1] < 64 * 1024**2
        assert db.execute("SELECT COUNT(*) FROM fixes").fetchone()[0] == 4
        assert db.execute("SELECT COUNT(*) FROM sentences").fetchone()[0] > 8000
        before = maintenance.db_file_bytes(path)
        removed = maintenance.apply_retention(db, path, shared.settings, time.time() + 3700)
        assert removed["sentences"] > 8000
        assert db.execute("SELECT COUNT(*) FROM positions").fetchone()[0] >= 4
        assert maintenance.db_file_bytes(path) < before
    finally:
        tracemalloc.stop()
        writer.stop()
        writer.join(5)
        db.close()
