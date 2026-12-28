import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from nmealog import maintenance, monitoring, settings, signalk
from nmealog.collector import DeviceSpec, DeviceWorker, Shared, Writer
from nmealog.config import Config
from nmealog.db import connect, get_meta, init_db, set_meta
from nmealog.reports import summarize
from nmealog.simulator import Simulator, sentence
from nmealog.web import create_app


@pytest.fixture
def setup(tmp_path):
    cfg = Config(tmp_path, allow_no_auth=True)
    app = create_app(cfg)
    with closing(connect(cfg.db_path)) as db:
        for i in (1, 2):
            db.execute(
                "INSERT INTO devices(id,name,host,port,enabled,created_at,updated_at) VALUES (?,?, 'localhost', ?,1,1,1)",
                (i, f"GPS {i}", 4000 + i),
            )
            db.execute("INSERT INTO device_status(device_id,state,updated_at) VALUES (?,'connected',1)", (i,))
        yield cfg, db, app.test_client()


def legacy(db):
    for table in ("measurements", "fixes", "events"):
        db.execute(f"DROP TABLE {table}")
    set_meta(db, "schema_version", "1")
    settings.save(
        db,
        {
            "position_interval_s": 10,
            "position_retention_days": 5,
            "max_db_size_mb": 64,
            "display_tz": "Europe/Berlin",
        },
    )
    db.execute("INSERT INTO settings VALUES('sentence_retention_days','7',1)")


def test_concurrent_upgrade(setup):
    cfg, db, _ = setup
    legacy(db)

    def start(_):
        with closing(connect(cfg.db_path)) as c:
            init_db(c)

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(start, range(2)))
    s = settings.load(db)
    assert [
        s[k]
        for k in (
            "position_interval_s",
            "sentence_retention_hours",
            "position_retention_days",
            "max_db_size_mb",
        )
    ] == [30, 1, 0, 1024]
    assert s["display_tz"] == "Europe/Berlin"
    copies = list((cfg.data_dir / "recovery").glob("*.sqlite3"))
    assert len(copies) == 1 and maintenance.validate_database(copies[0], legacy=True) == 1
    settings.save(db, {"position_interval_s": 9})
    init_db(db)
    assert settings.load(db)["position_interval_s"] == 9


def test_upgrade_backup_failure(setup, monkeypatch):
    _, db, _ = setup
    legacy(db)

    def fail(*args):
        raise OSError("no space")

    monkeypatch.setattr(maintenance, "create_backup", fail)
    with pytest.raises(OSError):
        init_db(db)
    assert get_meta(db, "schema_version") == "1"
    assert settings.load(db)["position_interval_s"] == 10


def test_legacy_restore(setup):
    import re

    cfg, db, client = setup
    token = re.search('name="csrf" value="([^"]+)"', client.get("/maintenance").text)[1]
    source = maintenance.create_backup(db, cfg.backup_dir, 1)
    with closing(connect(source)) as copy:
        legacy(copy)
    response = client.post(
        f"/maintenance/backups/{source.name}/restore",
        data={"csrf": token, "confirm": "RESTORE"},
        follow_redirects=True,
    )
    assert "Database restored" in response.text
    assert settings.load(db)["display_tz"] == "Europe/Berlin"
    assert maintenance.validate_database(source, legacy=True) == 1


def test_failover_and_recovery():
    def choose(active, prev, t, order="1,2"):
        return signalk.choose(active, order, prev, t)

    initial = choose([1, 2], {}, 0)
    fallback = choose([2], initial, 1)
    assert fallback["id"] == 2
    waiting = choose([1, 2], fallback, 2)
    assert choose([1, 2], waiting, 31)["id"] == 2
    assert choose([1, 2], waiting, 32)["id"] == 1
    assert choose([2], initial, 3, "!1")["id"] is None


def test_live_paused_and_lost_fix(setup):
    cfg, db, client = setup
    settings.save(
        db,
        {
            "api_enabled": True,
            "api_devices_enabled": True,
            "api_locations_enabled": True,
            "logging_enabled": False,
        },
    )
    shared = Shared(settings.load(db))
    shared.writer = Writer(cfg.db_path, shared)
    worker = DeviceWorker(DeviceSpec(1, "gps", "localhost", 4001), cfg.db_path, shared)
    shared.writer.start()

    def flush():
        before = shared.writer.metrics()["flushes"]
        worker._flush()
        for _ in range(100):
            if shared.writer.metrics()["flushes"] > before:
                return
            time.sleep(0.01)
        pytest.fail("flush timeout")

    try:
        for line in Simulator(no_fix_every=0).step():
            worker._handle_line(line.encode())
        flush()
        assert client.get("/api/v1/current.geojson").json["features"]
        assert db.execute("SELECT COUNT(*) FROM positions").fetchone()[0] == 0
        worker._handle_line(
            sentence("GPGGA,135123.00,5436.6107,N,00554.7198,W,0,12,0.8,31.5,M,53.7,M,,").encode()
        )
        flush()
        assert not client.get("/api/v1/current.geojson").json["features"]
        assert client.get("/signalk/v1/api/vessels/self/navigation/position").status_code == 404
    finally:
        shared.writer.stop()
        shared.writer.join(3)


def test_events_delivery_retries(setup, monkeypatch):
    cfg, db, _ = setup
    settings.save(db, {"webhook": "http://localhost/test"})
    calls = []

    def send(url, event):
        calls.append(event)
        if len(calls) == 1:
            raise OSError("offline")

    monkeypatch.setattr(monitoring, "deliver", send)
    monitor = monitoring.Monitor(db, cfg)
    try:
        for _ in range(2):
            monitor.change("fix", 1, "lost")
        for _ in range(150):
            if len(calls) == 2:
                break
            time.sleep(0.01)
        assert len(calls) == 2 and calls[0] == calls[1]
        assert db.execute("SELECT count(*) FROM events WHERE category='fix'").fetchone()[0] == 1
    finally:
        monitor.close()


def test_tiles_and_reports(setup):
    cfg, db, client = setup
    settings.save(db, {"map_mode": "mbtiles"})
    folder = cfg.data_dir / "maps"
    folder.mkdir()
    with closing(sqlite3.connect(folder / "map.mbtiles", isolation_level=None)) as tiles:
        tiles.execute("CREATE TABLE tiles(zoom_level,tile_column,tile_row,tile_data)")
        tiles.execute("INSERT INTO tiles VALUES(2,1,3,?)", (b"\x89PNGtest",))
    assert client.get("/tiles/2/1/0").mimetype == "image/png"
    assert client.get("/tiles/2/1/1").status_code == 404
    rows = []
    for t, lon, speed in [(1, 0, 10), (31, 1 / 60, 0), (61, 1 / 60, 1), (301, 2, 0)]:
        rows.append(
            {
                "name": "A",
                "device_id": 1,
                "received_at": t,
                "latitude": 0,
                "longitude": lon,
                "speed_kn": speed,
            }
        )
        db.execute(
            "INSERT INTO positions(device_id,received_at,latitude,longitude,speed_kn,source) VALUES(1,?,0,?,?,'GGA')",
            (t, lon, speed),
        )
        db.execute(
            "INSERT INTO measurements VALUES(1,?,?)",
            (t, json.dumps({"fix": True, "connected": True, "ok": t, "bad": 0, "headingTrue": 1})),
        )
    stats = summarize(rows, [], 90, 1)["A"]
    assert stats["distance"] == pytest.approx(1, abs=0.01)
    assert stats["underway"] == stats["stationary"] == 30
    assert stats["gaps"] == 1
    assert client.get("/export.gpx").data.count(b"<trkseg>") == 2
    assert "headingTrue" in client.get("/analysis").text


def test_expiry_boundary_and_unlimited_positions(setup):
    cfg, db, _ = setup
    now = time.time()
    for age in [3599, 3600, 3601]:
        db.execute(
            "INSERT INTO sentences(device_id,received_at,talker,sentence,checksum_ok,raw,fields) VALUES(1,?,'GP','HDT',1,'x','{}')",
            (now - age,),
        )
    db.execute("INSERT INTO positions(device_id,received_at,latitude,longitude,source) VALUES(1,1,1,1,'GGA')")
    result = maintenance.apply_retention(db, cfg.db_path, settings.load(db), now)
    assert result["sentences"] == 1 and result["positions"] == 0


def test_discovery_and_expiry(setup, monkeypatch):
    _cfg, db, client = setup
    assert client.get("/signalk").status_code == 404
    settings.save(
        db,
        {
            "api_enabled": True,
            "api_devices_enabled": True,
            "api_locations_enabled": True,
            "api_allowed_subnets": "10.0.0.0/8",
        },
    )
    assert client.get("/signalk/").status_code == 403
    settings.save(db, {"api_allowed_subnets": "", "timeout_position": 5})
    now = time.time()
    db.execute("INSERT INTO fixes VALUES(1,?,52,1,'GGA',1,4,50,12,1,1)", (now,))
    path = "/signalk/v1/api/vessels/self"
    response = client.get(path)
    assert response.json["navigation"]["position"]["value"]["latitude"] == 52
    monkeypatch.setattr(time, "time", lambda: now + 7)
    stale = client.get(path, headers={"If-None-Match": response.headers["ETag"]})
    assert stale.status_code == 200 and "navigation" not in stale.json
    assert not client.get("/api/v1/current.geojson").json["features"]
    assert "position" not in client.get("/api/v1/current").json["devices"][0]["measurements"]
    pos = client.get("/api/v1/current?include_stale=true").json["devices"][0]["measurements"]["position"]
    assert not pos["fresh"] and pos["valid"] and pos["staleReason"] == "expired"


def test_mdns_records_and_withdrawal(setup, monkeypatch):
    import zeroconf

    cfg, db, _ = setup
    records = []

    class Publisher:
        def register_service(self, info):
            records.append(info)

        def unregister_all_services(self):
            records.clear()

        def close(self):
            pass

    monkeypatch.setattr(zeroconf, "Zeroconf", Publisher)
    settings.save(db, {"sk_advertise": True, "api_enabled": True, "sk_url": "http://192.168.10.5:8090"})
    monitor = monitoring.Monitor(db, cfg)
    try:
        tree = signalk.model(db, monitor.s, time.time())[0]
        monitor.advertise(tree)
        assert {r.type for r in records} == {
            "_http._tcp.local.",
            "_signalk-http._tcp.local.",
            "_signalk-ws._tcp.local.",
        }
        assert records[0].properties[b"txtvers"] == b"1" and records[0].port == 8090
        monitor.s["api_signalk_enabled"] = False
        monitor.advertise(tree)
        assert not records
        monitor.s["api_signalk_enabled"] = True
        monitor.advertise(tree)
        assert records
        monitor.s["api_enabled"] = False
        monitor.advertise(tree)
        assert not records
    finally:
        monitor.close()


def test_native_selection_and_reconnect(setup):
    _, db, c = setup
    settings.save(
        db,
        {
            "api_enabled": True,
            "api_devices_enabled": True,
            "api_locations_enabled": True,
            "priority_heading": "1,2",
            "timeout_heading": 10,
        },
    )
    now = time.time()
    for did, age in [(1, 20), (2, 1)]:
        db.execute("INSERT INTO latest VALUES (?,'HDT','heading','180',?)", (did, now - age))

    def read(path):
        return c.get("/api/v1/" + path).get_json()["measurements"]

    assert read("devices/1/current") == {}
    old = read("devices/1/current?include_stale=true")["headingTrue"]
    assert old["staleReason"] == "expired" and old["valid"] and not old["fresh"]
    live = read("vessel?include_stale=true")["headingTrue"]
    assert live["source"] == {"deviceId": 2, "deviceName": "GPS 2", "sentence": "HDT"}
    assert live["value"] == 180 and live["unit"] == "deg" and live["fresh"]
    assert live["expiresAt"] > live["receivedAt"]
    settings.save(db, {"priority_heading": "!1"})
    assert read("vessel") == {}
    assert read("vessel?include_stale=true")["headingTrue"] == old
    db.execute("UPDATE device_status SET connected_at=?", (now,))
    assert read("devices/2/current") == {}
    assert read("devices/2/current?include_stale=true")["headingTrue"]["staleReason"] == "previousConnection"


def test_native_history(setup):
    cfg, db, c = setup

    def get(path):
        return c.get("/api/v1/" + path)

    assert get("sentences").status_code == 404
    settings.save(
        db,
        {
            "api_enabled": True,
            "api_measurements_enabled": True,
            "api_sentences_enabled": True,
            "api_events_enabled": True,
            "api_devices_enabled": True,
        },
    )
    now = time.time()
    db.execute("INSERT INTO latest VALUES (1,'HDT','heading','180',?)", (now - 1,))
    shared = Shared(settings.load(db))
    shared.writer = Writer(cfg.db_path, shared)
    monitor = monitoring.Monitor(db, cfg)
    try:
        monitor.tick(shared, now)
    finally:
        monitor.close()
    sample = get("measurements?device=1").get_json()["items"][0]
    saved = sample["measurements"]["headingTrue"]
    assert saved["receivedAt"] < sample["receivedAt"] and "fresh" not in saved
    assert saved["value"] == 180 and saved["source"]["sentence"] == "HDT"
    db.execute("INSERT INTO measurements VALUES(1,1,?)", (json.dumps({"headingTrue": 0}),))
    legacy = get("measurements?until=1").get_json()["items"][0]["measurements"]["headingTrue"]
    assert legacy["unit"] == "deg" and legacy["receivedAt"] is None
    for i in range(1, 4):
        db.execute("INSERT INTO sentences VALUES (?,1,?,'GP','HDT',1,'raw','{}')", (i, i))
    page = get("sentences?limit=1&since=2&sentence=hdt").get_json()
    assert page["nextBefore"] == 3 and page["items"][0]["fields"] == {}
    assert get("sentences?before=3&since=2").get_json()["items"][0]["id"] == 2
    db.execute("INSERT INTO events VALUES(NULL,2,1,'test','warning','detail')")
    assert get("events?severity=warning&category=test").get_json()["items"][0]["message"] == "detail"
    for path in (
        "events?limit=1001",
        "sentences?since=nan",
        "current?include_stale=1",
        "measurements?device=1&device=2",
    ):
        assert get(path).status_code == 400 and get(path).is_json
    assert get("devices/99/current").status_code == 404


def test_access_defaults_and_boundaries(setup):
    _, db, c = setup
    settings.save(db, {"api_enabled": True})
    assert c.get("/api/v1/").json["endpoints"] == ["vessel"]
    assert c.get("/signalk").status_code == 200
    for key, _, routes, enabled in settings.API_GROUPS:
        if key == "signalk":
            continue
        for route in routes:
            path = "/api/v1/" + route.replace("<int:device_id>", "1")
            assert c.get(path).status_code == (200 if enabled else 404)
    settings.save(
        db,
        {
            "api_allowed_subnets": "10.0.0.0/8",
            "api_sentences_enabled": True,
            "api_sentences_subnets": "10.0.1.0/24,192.168.0.0/16",
            "api_signalk_enabled": False,
        },
    )

    def read(path, addr):
        return c.get(path, environ_overrides={"REMOTE_ADDR": addr}, headers={"X-Forwarded-For": "10.0.1.5"})

    for path in ("/signalk", "/signalk/", "/signalk/v1/api/", "/signalk/v1/api/vessels/self"):
        assert read(path, "10.0.1.5").status_code == 404
    assert read("/api/v1/", "10.0.2.1").json["endpoints"] == ["vessel"]
    assert read("/api/v1/", "10.0.1.5").json["endpoints"] == ["vessel", "sentences"]
    assert read("/api/v1/sentences", "10.0.1.5").status_code == 200
    for addr in ("10.0.2.1", "192.168.1.1", "::1"):
        assert read("/api/v1/sentences", addr).status_code == 403
    with pytest.raises(settings.ValidationError):
        settings.save(db, {"api_sentences_subnets": "10.0.0.1/8", "api_enabled": False})
    db.execute(
        "UPDATE settings SET value=? WHERE key='api_sentences_subnets'", (json.dumps("10.0.0.0/8,bad"),)
    )
    assert read("/api/v1/sentences", "10.0.1.5").status_code == 403
    assert read("/api/v1/vessel", "10.0.1.5").status_code == 200


def test_access_aliases(setup):
    _, db, c = setup
    for key, _, routes, _ in settings.API_GROUPS:
        settings.save(
            db, {"api_enabled": True, f"api_{key}_enabled": True, f"api_{key}_subnets": "10.0.0.0/8"}
        )
        for route in routes:
            path = route if key == "signalk" else "/api/v1/" + route.replace("<int:device_id>", "1")
            assert c.head(path).status_code == 403
            assert c.get(path, environ_overrides={"REMOTE_ADDR": "10.1.2.3"}).status_code == 200
        settings.save(db, {f"api_{key}_enabled": False})
        assert c.get(path).status_code == 404


def test_snapshot_boundaries_and_retention(setup):
    cfg, db, client = setup
    now = int(time.time()) + 0.123456
    settings.save(
        db, {"api_enabled": True, "sk_snapshot": True, "vessel_name": "Original", "timeout_heading": 10}
    )
    db.execute("INSERT INTO latest VALUES (1,'HDT','heading','45',?)", (now - 1,))
    db.execute("INSERT INTO fixes VALUES(2,?,52,1,'GGA',1,4,50,12,1,1)", (now - 1,))
    shared = Shared(settings.load(db))
    shared.writer = Writer(cfg.db_path, shared)
    monitor = monitoring.Monitor(db, cfg)
    try:
        monitor.tick(shared, now)
    finally:
        monitor.close()
    url = "/signalk/v1/snapshot/vessels/self"

    def read(offset):
        return client.get(url, query_string={"time": signalk.iso_time(now + offset)})

    assert read(0).status_code == 404
    settings.save(
        db,
        {
            "api_positions_enabled": True,
            "api_measurements_enabled": True,
            "api_positions_subnets": "10.0.0.0/8",
            "vessel_name": "Changed",
        },
    )
    assert read(0).status_code == 403
    settings.save(db, {"api_positions_subnets": ""})
    assert client.get(url).status_code == 400
    assert read(-1).status_code == 400
    assert read(31).status_code == 400
    assert read(0).json["name"] == "Original"
    assert read(0).json["navigation"]["headingTrue"]["sentence"] == "HDT"
    assert "headingTrue" not in read(10).json["navigation"]
    assert "position" in read(10).json["navigation"]
    assert "_sk" not in client.get("/api/v1/measurements").text
    maintenance.clear_device(db, 2)
    assert "position" not in read(0).json["navigation"]


def test_delta_policies(setup):
    from nmealog import stream

    _, db, c = setup
    now = time.time()
    settings.save(db, {"api_enabled": True, "sk_role": "aux", "sk_url": "https://boat.local"})
    assert c.get("/signalk").json["endpoints"]["v1"]["signalk-ws"] == "wss://boat.local/signalk/v1/stream"
    db.execute("INSERT INTO latest VALUES (1,'HDT','heading','45',?)", (now,))
    db.execute("INSERT INTO latest VALUES (1,'HDT','_talker','HE',?)", (now,))
    s = settings.load(db)
    tree, _, data = signalk.model(db, s, now)
    assert stream.hello(tree, s, now)["roles"] == ["master", "aux"]
    sub = stream.Subscriptions(False)

    def send(t):
        return list(sub.messages(tree, data, t))

    assert send(1) == []
    sub.change({"subscribe": [{"path": "navigation.*", "policy": "ideal", "period": 500}]}, tree["self"])
    update = send(2)[0]["updates"][0]
    assert update["source"]["talker"] == "HE"
    assert update["meta"][0]["value"]["units"] == "rad"
    assert not send(2.2)
    assert "meta" not in send(2.6)[0]["updates"][0]
    sub.change({"unsubscribe": [{"path": "*"}]}, tree["self"])
    assert not send(3)
    sub.change(
        {"subscribe": [{"path": "navigation.headingTrue", "policy": "fixed", "format": "full"}]}, tree["self"]
    )
    assert "vessels" in send(4)[0]
    assert not send(4.5)
    assert send(5)
    instant = stream.Subscriptions()
    initial = next(instant.messages(tree, data, 0, cached=False))["updates"][0]
    assert "meta" in initial and "values" not in initial
    expired, _, empty = signalk.model(db, s, now + 100)
    stale = next(instant.messages(expired, empty, 1))["updates"][0]
    assert stale["values"] == [{"path": "navigation.headingTrue", "value": None}]
    assert not list(instant.messages(expired, empty, 2))
    assert "vessels" in next(sub.messages(expired, empty, 6))
    with pytest.raises(ValueError):
        sub.change({"put": {"path": "navigation.headingTrue", "value": 2}}, tree["self"])
    settings.save(db, {"sk_stream": False})
    assert "signalk-ws" not in c.get("/signalk").json["endpoints"]["v1"]


def test_forward_to_delta_receiver(setup):
    import socket

    cfg, db, _ = setup
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(4)
        settings.save(db, {"sk_forward_host": "127.0.0.1", "sk_forward_port": listener.getsockname()[1]})
        shared = Shared(settings.load(db))
        shared.writer = Writer(cfg.db_path, shared)
        now = time.time()
        db.execute("INSERT INTO latest VALUES (1,'HDT','heading','45',?)", (now,))
        monitor = monitoring.Monitor(db, cfg)
        try:
            monitor.tick(shared, now)
            with listener.accept()[0] as peer:
                peer.settimeout(4)
                with peer.makefile("rb") as file:
                    line = file.readline()
                    assert line.endswith(b"\r\n")
                    assert json.loads(line)["updates"][0]["source"]["sentence"] == "HDT"
        finally:
            monitor.close()
