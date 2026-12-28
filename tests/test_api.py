"""Tests for the Signal K, GeoJSON and Current-state API endpoints."""

from __future__ import annotations

import json
import time
from email.utils import formatdate, parsedate_to_datetime

import pytest
from werkzeug.security import generate_password_hash

from nmealog import settings
from nmealog.config import Config
from nmealog.db import connect
from nmealog.signalk import SIGNALK_VERSION
from nmealog.web import create_app

PASSWORD = "correct horse"
AUTH = {"Authorization": "Basic " + __import__("base64").b64encode(f"admin:{PASSWORD}".encode()).decode()}


def _enable_api(conn):
    settings.save(
        conn, {"api_enabled": True, **{f"api_{group}_enabled": True for group, *_ in settings.API_GROUPS}}
    )


def _add_device(conn, name: str = "gps", host: str = "10.0.0.1", port: int = 4001):
    now = time.time()
    conn.execute(
        "INSERT INTO devices(id, name, host, port, enabled, notes, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, 1, '', ?, ?)",
        (1, name, host, port, now, now),
    )
    conn.execute(
        "INSERT INTO device_status(device_id, state, updated_at) VALUES (?, 'connected', ?)",
        (1, now),
    )


def _add_position(
    conn,
    device_id: int = 1,
    lat: float = 50.775,
    lon: float = -1.295,
    source: str = "GGA",
    ts: float | None = None,
):
    ts = ts or time.time()
    conn.execute(
        "INSERT OR REPLACE INTO fixes VALUES(?,?,?,?,?,1,8.5,90,8,0.9,1)", (device_id, ts, lat, lon, source)
    )
    conn.execute(
        "INSERT INTO positions(device_id, received_at, latitude, longitude, source, "
        "fix_quality, speed_kn, course_true, satellites, hdop) VALUES (?, ?, ?, ?, ?, 1, 8.5, 90.0, 8, 0.9)",
        (device_id, ts, lat, lon, source),
    )


def _add_latest(conn, device_id: int, sentence: str, field: str, value: str, ts: float | None = None):
    ts = ts or time.time()
    conn.execute(
        "INSERT OR REPLACE INTO latest(device_id, sentence, field, value, received_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (device_id, sentence, field, value, ts),
    )


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def cfg(tmp_path):
    return Config(data_dir=tmp_path, user="admin", password_hash=generate_password_hash(PASSWORD))


@pytest.fixture
def app(cfg):
    a = create_app(cfg)
    a.config["TESTING"] = True
    conn = connect(cfg.db_path)
    _enable_api(conn)
    _add_device(conn)
    _add_position(conn)
    _add_latest(conn, 1, "GGA", "latitude", "5030.1234")
    _add_latest(conn, 1, "GGA", "longitude", "00117.4567")
    _add_latest(conn, 1, "GGA", "gps_qual", "1")
    _add_latest(conn, 1, "GGA", "num_sats", "8")
    _add_latest(conn, 1, "GGA", "horizontal_dil", "0.9")
    _add_latest(conn, 1, "RMC", "spd_over_grnd", "8.5")
    _add_latest(conn, 1, "RMC", "true_course", "90.0")
    _add_latest(conn, 1, "VTG", "spd_over_grnd_kts", "8.5")
    _add_latest(conn, 1, "VTG", "true_track", "90.0")
    _add_latest(conn, 1, "HDT", "heading", "180.5")
    _add_latest(conn, 1, "ROT", "rate_of_turn", "0.5")
    conn.close()
    return a


@pytest.fixture
def client(app):
    return app.test_client()


# ---------------------------------------------------------------------------
# Signal K
# ---------------------------------------------------------------------------


class TestSignalK:
    def test_api_root(self, client):
        resp = client.get("/signalk/v1/api/")
        assert resp.status_code == 200
        assert resp.mimetype == "application/vnd.signalk+json"
        data = resp.get_json()
        assert data["version"] == SIGNALK_VERSION
        assert data["self"].startswith("vessels.urn:mrn:signalk:uuid:")
        discovery = client.get("/signalk").get_json()
        assert discovery["server"]["id"] == "nmealog"
        assert discovery["endpoints"]["v1"]["version"] == SIGNALK_VERSION

    def test_vessels_list(self, client):
        data = client.get("/signalk/v1/api/vessels/").get_json()
        assert len(data) == 1
        assert next(iter(data)) == next(iter(data.values()))["uuid"]

    def test_self_vessel_has_navigation(self, client):
        resp = client.get("/signalk/v1/api/vessels/self/")
        assert resp.status_code == 200
        data = resp.get_json()
        assert "navigation" in data
        nav = data["navigation"]

        # Position
        assert "position" in nav
        pos = nav["position"]
        assert "value" in pos
        assert "latitude" in pos["value"]
        assert "longitude" in pos["value"]
        assert "$source" in pos
        assert "timestamp" in pos
        assert "pgn" not in pos

    def test_position_path(self, client):
        resp = client.get("/signalk/v1/api/vessels/self/navigation/position")
        assert resp.status_code == 200
        data = resp.get_json()
        assert "value" in data
        assert "latitude" in data["value"]
        assert "longitude" in data["value"]
        assert "pgn" not in data

    def test_heading_path(self, client):
        resp = client.get("/signalk/v1/api/vessels/self/navigation/headingTrue")
        assert resp.status_code == 200
        data = resp.get_json()
        assert "value" in data
        assert "pgn" not in data
        assert data["meta"]["description"] == "Heading (True)"

    def test_speed_path(self, client):
        resp = client.get("/signalk/v1/api/vessels/self/navigation/speedOverGround")
        assert resp.status_code == 200
        data = resp.get_json()
        assert "value" in data
        # Speed should be converted to m/s
        assert abs(data["value"] - 8.5 * 0.514444) < 0.001
        assert data["meta"]["units"] == "m/s"

    def test_rate_of_turn_path(self, client):
        resp = client.get("/signalk/v1/api/vessels/self/navigation/rateOfTurn")
        assert resp.status_code == 200
        data = resp.get_json()
        assert "value" in data
        # 0.5 deg/min  → rad/s
        expected = 0.5 * 3.14159 / 180 / 60
        assert abs(data["value"] - expected) < 0.001
        assert data["meta"]["units"] == "rad/s"

    def test_gnss_path(self, client):
        resp = client.get("/signalk/v1/api/vessels/self/navigation/gnss")
        assert resp.status_code == 200
        data = resp.get_json()
        assert "methodQuality" in data
        assert "satellites" in data
        assert "horizontalDilution" in data

    def test_unknown_vessel_returns_404(self, client):
        resp = client.get("/signalk/v1/api/vessels/nonexistent-vessel/")
        assert resp.status_code == 404

    def test_unknown_path_returns_404(self, client):
        resp = client.get("/signalk/v1/api/vessels/self/navigation/doesnotexist")
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# GeoJSON
# ---------------------------------------------------------------------------


class TestGeoJSON:
    def test_positions_json(self, client):
        resp = client.get("/api/v1/positions")
        assert resp.status_code == 200
        data = resp.get_json()
        assert "items" in data
        assert len(data["items"]) > 0
        assert "receivedAt" in data["items"][0]

    def test_positions_geojson_mimetype(self, client):
        resp = client.get("/api/v1/positions.geojson")
        assert resp.status_code == 200
        assert resp.mimetype == "application/geo+json"

    def test_positions_geojson_structure(self, client):
        resp = client.get("/api/v1/positions.geojson")
        data = resp.get_json()
        assert data["type"] == "FeatureCollection"
        assert "features" in data
        assert len(data["features"]) > 0
        feat = data["features"][0]
        assert feat["type"] == "Feature"
        assert feat["geometry"]["type"] == "Point"
        # GeoJSON uses [longitude, latitude] order per RFC 7946
        assert len(feat["geometry"]["coordinates"]) == 2
        assert "deviceName" in feat["properties"]
        assert "receivedAt" in feat["properties"]
        assert "speedKn" in feat["properties"]

    def test_geojson_via_format_param(self, client):
        resp = client.get("/api/v1/positions?format=geojson")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["type"] == "FeatureCollection"

    def test_position_time_filter(self, client, cfg):
        """Add historical positions then query with since."""
        conn = connect(cfg.db_path)
        _add_position(conn, ts=time.time() - 3600)
        _add_position(conn, ts=time.time() - 7200)
        conn.close()
        now = time.time()
        since = now - 4000  # should include the most recent position
        resp = client.get(f"/api/v1/positions.geojson?since={since}")
        data = resp.get_json()
        assert len(data["features"]) > 0

    def test_position_limit(self, client, cfg):
        """Insert many positions and check limit works."""
        conn = connect(cfg.db_path)
        for i in range(10):
            _add_position(conn, lat=50.0 + i * 0.01, ts=time.time() - i * 10)
        conn.close()
        resp = client.get("/api/v1/positions?limit=3")
        data = resp.get_json()
        assert len(data["items"]) <= 3

    def test_position_device_filter(self, client, cfg):
        resp = client.get("/api/v1/positions.geojson?device=1")
        data = resp.get_json()
        assert len(data["features"]) > 0
        for f in data["features"]:
            assert f["properties"]["deviceId"] == 1


# ---------------------------------------------------------------------------
# Current state
# ---------------------------------------------------------------------------


class TestCurrent:
    def test_device_contract(self, client):
        devices = client.get("/api/v1/current").json["devices"]
        assert len(devices) == 1
        assert devices[0] == client.get("/api/v1/devices/1/current").json
        info = client.get("/api/v1/devices").json["devices"][0]
        assert info["id"] == 1 and info["state"] == "connected"
        assert "measurements" not in info

    def test_vessel(self, client):
        readings = client.get("/api/v1/vessel").json["measurements"]
        assert readings == client.get("/api/v1/current").json["devices"][0]["measurements"]
        assert readings["position"]["value"] == {"latitude": 50.775, "longitude": -1.295}
        assert readings["position"]["source"]["sentence"] == "GGA"
        assert readings["headingTrue"]["value"] == pytest.approx(180.5)
        assert readings["headingTrue"]["unit"] == "deg"
        assert readings["speedOverGround"]["unit"] == "kn"
        assert readings["speedOverGround"]["value"] == pytest.approx(8.5, rel=0.00001)
        assert readings["rateOfTurn"]["value"] == pytest.approx(0.5)
        for node in readings.values():
            assert node["fresh"] and node["valid"] and node["staleReason"] is None
            assert node["expiresAt"] > node["receivedAt"]


# ---------------------------------------------------------------------------
# GeoJSON validation with the geojson library
# ---------------------------------------------------------------------------


class TestGeoJSONLibrary:
    """Validate GeoJSON output using the *geojson* Python library."""

    def test_valid_geojson_feature_collection(self, client):
        resp = client.get("/api/v1/positions.geojson")
        import geojson

        fc = geojson.loads(resp.get_data(as_text=True))
        assert fc.is_valid, fc.errors()

    def test_geojson_feature_properties(self, client):
        resp = client.get("/api/v1/positions.geojson")
        import geojson

        fc = geojson.loads(resp.get_data(as_text=True))
        for feature in fc["features"]:
            props = feature["properties"]
            assert "deviceId" in props
            assert "deviceName" in props
            assert "receivedAt" in props
            assert "speedKn" in props is not None


# ---------------------------------------------------------------------------
# API access control
# ---------------------------------------------------------------------------


class TestAPIAccessControl:
    def test_api_disabled_returns_404(self, tmp_path):
        """When api_enabled is False, API paths should return 404."""
        cfg = Config(data_dir=tmp_path, user="admin", password_hash=generate_password_hash(PASSWORD))
        app = create_app(cfg)
        app.config["TESTING"] = True
        client = app.test_client()
        resp = client.get("/api/v1/current")
        assert resp.status_code == 404

    def test_api_enabled_does_not_require_basic_auth(self, client):
        """API endpoints should skip Basic Auth."""
        resp = client.get("/api/v1/current", headers={})  # no auth header
        assert resp.status_code == 200

    def test_api_subnet_restriction(self, tmp_path):
        """When subnets are set, a disallowed IP gets 403."""
        cfg = Config(data_dir=tmp_path, user="admin", password_hash=generate_password_hash(PASSWORD))
        app = create_app(cfg)
        app.config["TESTING"] = True
        client = app.test_client()

        # Enable API with a restrictive subnet
        conn = connect(cfg.db_path)
        now = time.time()
        for key, value in (
            ("api_enabled", True),
            ("api_devices_enabled", True),
            ("api_allowed_subnets", "10.0.0.0/8"),
        ):
            conn.execute(
                "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES (?, ?, ?)",
                (key, json.dumps(value), now),
            )
        conn.close()

        # Remote address is 127.0.0.1 by default in test client → should be blocked
        resp = client.get("/api/v1/current")
        assert resp.status_code == 403

    def test_api_subnet_allowed(self, tmp_path):
        """When subnets include 127.0.0.0/8, loopback is allowed."""
        cfg = Config(data_dir=tmp_path, user="admin", password_hash=generate_password_hash(PASSWORD))
        app = create_app(cfg)
        app.config["TESTING"] = True
        client = app.test_client()

        conn = connect(cfg.db_path)
        now = time.time()
        for key, value in (
            ("api_enabled", True),
            ("api_devices_enabled", True),
            ("api_allowed_subnets", "127.0.0.0/8"),
        ):
            conn.execute(
                "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES (?, ?, ?)",
                (key, json.dumps(value), now),
            )
        conn.close()

        resp = client.get("/api/v1/current")
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Signal K content type
# ---------------------------------------------------------------------------


class TestSignalKContentType:
    def test_signalk_mimetype(self, client):
        resp = client.get("/signalk/v1/api/")
        assert resp.mimetype == "application/vnd.signalk+json"

    def test_api_v1_mimetype_json(self, client):
        resp = client.get("/api/v1/current")
        assert resp.mimetype == "application/json"


class TestConditionalRequests:
    """Last-Modified / If-Modified-Since (304) on the API endpoints."""

    def test_304_when_unchanged(self, client):
        r1 = client.get("/api/v1/current")
        assert r1.status_code == 200
        lm = r1.headers.get("Last-Modified")
        assert lm
        assert r1.cache_control.no_cache and r1.cache_control.private
        r2 = client.get("/api/v1/current", headers={"If-Modified-Since": lm})
        assert r2.status_code == 304
        assert r2.get_data() == b""

    def test_200_when_data_is_newer(self, client):
        r1 = client.get("/api/v1/current")
        lm = r1.headers["Last-Modified"]
        older = formatdate(parsedate_to_datetime(lm).timestamp() - 3600, usegmt=True)
        r2 = client.get("/api/v1/current", headers={"If-Modified-Since": older})
        assert r2.status_code == 200

    def test_positions_and_signalk_get_last_modified(self, client):
        for path in ("/api/v1/positions", "/signalk/v1/api/vessels/self/"):
            resp = client.get(path)
            assert resp.status_code == 200, path
            assert resp.headers.get("Last-Modified"), path
            stale = client.get(path, headers={"If-Modified-Since": resp.headers["Last-Modified"]})
            assert stale.status_code == 304, path


class TestThinnedTrack:
    def _fill(self, cfg, count: int, start: float):
        conn = connect(cfg.db_path)
        for i in range(count):
            _add_position(conn, lat=50.0 + i * 0.0001, ts=start + i * 10)
        conn.close()

    def test_max_points_thins_and_spans_the_window(self, client, cfg):
        start = time.time() - 10_000
        self._fill(cfg, 1000, start)
        data = client.get("/api/v1/positions?max_points=100").get_json()
        points = data["items"]
        assert 90 <= len(points) <= 110
        from datetime import datetime

        times = [datetime.fromisoformat(p["receivedAt"]).timestamp() for p in points]
        # Newest first, and the thinned track still reaches the start and end.
        assert times == sorted(times, reverse=True)
        assert times[0] >= start + 990 * 10
        assert times[-1] <= start + 110 * 10

    def test_max_points_leaves_small_results_untouched(self, client, cfg):
        start = time.time() - 1000
        self._fill(cfg, 20, start)
        full = client.get("/api/v1/positions").get_json()["items"]
        thinned = client.get("/api/v1/positions?max_points=100").get_json()["items"]
        assert len(thinned) == len(full)

    def test_max_points_applies_to_geojson(self, client, cfg):
        start = time.time() - 10_000
        self._fill(cfg, 500, start)
        data = client.get("/api/v1/positions.geojson?max_points=50").get_json()
        assert len(data["features"]) <= 55

    def test_max_points_rejects_bad_values(self, client):
        assert client.get("/api/v1/positions?max_points=0").status_code == 400
        assert client.get("/api/v1/positions?max_points=20001").status_code == 400
        assert client.get("/api/v1/positions?max_points=abc").status_code == 400


def test_current_geojson_and_signalk_self(client, cfg):
    import geojson

    db = connect(cfg.db_path)
    db.execute("INSERT INTO devices(name, host, port, created_at, updated_at) VALUES ('Zulu','z',2,0,0)")
    now = time.time()
    db.execute("INSERT INTO device_status(device_id,state,updated_at) VALUES (2,'connected',0)")
    _add_position(db, 2, ts=now - 2)
    _add_position(db, 2, lat=-33, lon=151, ts=now)
    url = "/api/v1/current.geojson"
    response = client.get(url)
    assert response.mimetype == "application/geo+json"
    assert geojson.loads(response.text).is_valid
    data = response.get_json()
    assert set(data) == {"type", "features"}
    assert data["type"] == "FeatureCollection"
    first, second = data["features"]
    assert first["properties"]["deviceId"] == 1
    assert second["geometry"] == {"type": "Point", "coordinates": [151, -33]}
    assert second["properties"]["deviceName"] == "Zulu"
    assert client.get(url + "?device=2").get_json()["features"] == [second]
    assert client.get(url + "?device=99").get_json()["features"] == []
    headers = {"If-Modified-Since": response.headers["Last-Modified"]}
    assert client.get(url, headers=headers).status_code == 304
    from nmealog import settings

    settings.save(db, {"priority_position": "2,1"})
    tree = client.get("/signalk/v1/api/").get_json()
    alias = tree["vessels"][tree["self"].split(".", 1)[1]]
    direct = client.get("/signalk/v1/api/vessels/self/").get_json()
    assert direct == alias
    assert direct["navigation"]["position"]["value"]["latitude"] == -33
    db.execute("DELETE FROM fixes")
    assert client.get(url).get_json()["features"] == []
    db.close()


@pytest.mark.parametrize("endpoint", ["current.geojson", "metrics"])
def test_api_restrictions(client, cfg, endpoint):
    from nmealog import settings

    db = connect(cfg.db_path)
    settings.save(db, {"api_allowed_subnets": "10.0.0.0/8"})
    assert client.get("/api/v1/" + endpoint).status_code == 403
    settings.save(db, {"api_enabled": False})
    assert client.get("/api/v1/" + endpoint).status_code == 404
    db.close()


def test_metrics_cache(client, monkeypatch):
    from nmealog import maintenance

    assert client.get("/api/v1/metrics").status_code == 200
    monkeypatch.setattr(maintenance, "db_stats", lambda *args: pytest.fail("uncached stats"))
    assert client.get("/api/v1/metrics").status_code == 200


def test_official_schemas(client, cfg):
    from contextlib import closing
    from pathlib import Path

    from jsonschema import Draft4Validator, FormatChecker
    from lxml import etree
    from referencing import Registry, Resource

    from nmealog import settings

    fixtures = Path(__file__).parent / "fixtures"
    root = fixtures / "sk" / "schemas"
    registry = Registry()
    for path in root.rglob("*.json"):
        schema = json.loads(path.read_text())
        if "id" in schema:
            registry = registry.with_resource(schema["id"].rstrip("#"), Resource.from_contents(schema))
    db = connect(cfg.db_path)
    settings.save(
        db,
        {
            "vessel_mmsi": "235123456",
            "vessel_name": "Test",
            "vessel_imo": "1234567",
            "vessel_callsign": "A1",
            "vessel_length": "36",
            "vessel_beam": "8",
        },
    )
    db.execute(
        "INSERT INTO devices(id,name,host,port,enabled,created_at,updated_at) VALUES (2,'backup','host',2,1,1,1)"
    )
    db.execute("INSERT INTO device_status(device_id,state,updated_at) VALUES (2,'connected',0)")
    _add_position(db, 2, lat=21, lon=-153)
    now = time.time()
    for sentence, fields in {
        "MWV": {"R:reference": "R", "R:wind_angle": "45"},
        "ZDA": {"utc_datetime": "2026-02-10T12:34:56.000Z"},
        "RPM": {"source": "E", "engine_no": "1", "speed": "1800", "status": "A"},
        "RSA": {"rsa_starboard": "10", "rsa_starboard_status": "A"},
        "VBW": {"lon_water_spd": "1", "trans_water_spd": "2", "data_validity_water_spd": "A"},
        "VLW": {"trip_distance_reset": "2", "trip_distance_reset_miles": "N"},
    }.items():
        for field, value in fields.items():
            _add_latest(db, 1, sentence, field, value, now)
    db.close()
    engine = client.get("/api/v1/vessel").json["measurements"]["propulsion.engine1.revolutions"]
    assert (engine["value"], engine["unit"]) == (1800, "rpm")
    assert client.get("/signalk/v1/api/vessels/self/propulsion/engine1/revolutions/value").json == 30
    for path, name in [("/signalk", "discovery"), ("/signalk/v1/api/", "signalk")]:
        schema = json.loads((root / (name + ".json")).read_text())
        validator = Draft4Validator(schema, registry=registry, format_checker=FormatChecker())
        validator.validate(client.get(path).get_json())
    from nmealog import signalk, stream

    with closing(connect(cfg.db_path)) as db:
        cfg_values = settings.load(db)
        tree, _, data = signalk.model(db, cfg_values, time.time())
        for name, message in (
            ("hello", stream.hello(tree, cfg_values, time.time())),
            ("delta", next(stream.Subscriptions().messages(tree, data, 0))),
        ):
            schema = json.loads((root / (name + ".json")).read_text())
            Draft4Validator(schema, registry=registry, format_checker=FormatChecker()).validate(message)
    doc = etree.fromstring(client.get("/export.gpx", headers=AUTH).data)
    etree.XMLSchema(etree.parse(str(fixtures / "gpx.xsd"))).assertValid(doc)
    for path in ("/analysis", "/events", "/api/dashboard"):
        assert client.get(path, headers=AUTH).status_code == 200
