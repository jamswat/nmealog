"""Run directly from the repository root with Docker Compose and requests."""

import json
import os
import re
import secrets
import subprocess
import tempfile
import time
from pathlib import Path

import requests
from simple_websocket import Client


def smoke():
    project = "nmealog-smoke-" + secrets.token_hex(5)
    image = os.environ.get("SMOKE_IMAGE", project)
    env = dict(
        os.environ,
        NMEALOG_USER="",
        NMEALOG_PASSWORD_HASH="",
        NMEALOG_SECURE_COOKIES="0",
        NMEALOG_WEB_PORT="18090",
        NMEALOG_WEBHOOK_TOKEN="",
    )
    with tempfile.TemporaryDirectory() as work:
        env["NMEALOG_MAP_DIR"] = work
        override = Path(work) / "override.yml"
        override.write_text(
            "services:\n"
            + "".join(f"  {service}:\n    image: {image}\n" for service in ("web", "collector", "simulator"))
            + f"""  secondary:
    image: {image}
    command: ["python","-m","nmealog","simulate","--port","4001","--rate","4"]
    ports: ["127.0.0.1:14001:4001"]
"""
        )

        def compose(*args):
            subprocess.run(
                [
                    "docker",
                    "compose",
                    "-p",
                    project,
                    "-f",
                    "docker-compose.yml",
                    "-f",
                    str(override),
                    "--profile",
                    "sim",
                    *args,
                ],
                env=env,
                check=True,
            )

        session = requests.Session()
        session.auth = ("admin", secrets.token_hex(12))
        base = "http://127.0.0.1:18090"

        def get(path):
            response = session.get(base + path, timeout=5)
            response.raise_for_status()
            return response

        def post(page, path, **fields):
            token = re.search('name="csrf" value="([^"]+)"', get(page).text)[1]
            response = session.post(base + path, data=dict(fields, csrf=token), timeout=10)
            response.raise_for_status()
            return response.text

        def wait_for(path, check):
            for _ in range(60):
                try:
                    if check(get(path).json()):
                        return
                except requests.RequestException:
                    pass
                time.sleep(1)
            compose("logs", "--tail", "20", "collector", "simulator")
            print(get("/api/dashboard").text[:1500])
            raise AssertionError(path)

        try:
            if "SMOKE_IMAGE" not in os.environ:
                compose("build", "web")
            # Exercise the migration in both services against an isolated legacy layout.
            compose(
                "run",
                "--rm",
                "--no-deps",
                "web",
                "python",
                "-c",
                """
from nmealog.db import connect,init_db,set_meta
db=connect('/data/nmealog.sqlite3')
init_db(db)
for table in ('measurements','fixes','events'):
    db.execute('DROP TABLE '+table)
set_meta(db,'schema_version','1')
db.execute("INSERT INTO settings VALUES ('position_interval_s','60',1)")
db.close()
""",
            )
            compose("up", "-d", "--no-build")
            wait_for("/health", lambda data: data["ok"])
            post("/setup", "/setup", username="admin", password=session.auth[1], confirm=session.auth[1])
            assert 'name="position_interval_s" value="30"' in get("/settings?section=recording").text
            post("/devices", "/devices", name="SmokeGPS", host="127.0.0.1", port=4001, enabled="on")
            wait_for("/api/positions", lambda data: data["points"])
            post("/devices", "/devices", name="BackupGPS", host="127.0.0.1", port=14001, enabled="on")
            post(
                "/settings",
                "/settings",
                api_enabled="on",
                api_locations_enabled="on",
                api_vessel_enabled="on",
                api_signalk_enabled="on",
                sk_stream="on",
                api_sentences_enabled="on",
                logging_enabled="on",
                store_sentences="on",
                auto_maintenance="on",
                auto_backup="on",
                priority_position="1,2",
                map_mode="none",
            )
            wait_for("/api/v1/current.geojson", lambda data: len(data["features"]) == 2)
            path = "/signalk/v1/api/vessels/self/navigation/position"
            assert get(path).json()["$source"] == "nmealog.1"
            assert get("/api/v1/vessel").json()["measurements"]["position"]["source"]["deviceId"] == 1
            assert get("/api/v1/sentences?limit=1").json()["items"][0]["raw"]
            socket = Client.connect(
                get("/signalk").json()["endpoints"]["v1"]["signalk-ws"] + "?subscribe=none"
            )
            try:
                assert json.loads(socket.receive(timeout=5))["roles"] == ["master", "main"]
                socket.send(
                    json.dumps({"context": "vessels.self", "subscribe": [{"path": "navigation.position"}]})
                )
                update = json.loads(socket.receive(timeout=5))["updates"][0]
                assert update["values"][0]["path"] == "navigation.position"
                assert update["source"]["sentence"]
            finally:
                socket.close()
            compose("stop", "simulator")
            wait_for(path, lambda data: data["$source"] == "nmealog.2")
            assert get("/api/v1/vessel").json()["measurements"]["position"]["source"]["deviceId"] == 2
            compose("start", "simulator")
            assert get("/analysis").ok
            assert get("/export.gpx").content.startswith(b"<?xml")
            compose("exec", "-T", "collector", "python", "-m", "nmealog", "healthcheck", "collector")
            page = post("/maintenance", "/maintenance/backup")
            restore = re.search(r'/maintenance/backups/[^/"]+/restore', page)[0]
            post("/devices", "/devices", name="AfterBackup", host="127.0.0.1", port=4002)
            assert "AfterBackup" in get("/devices").text
            assert "Database restored" in post("/maintenance", restore, confirm="RESTORE")
            compose("up", "-d", "--no-build", "--force-recreate")
            wait_for("/health", lambda data: data["ok"])
            devices = get("/devices").text
            assert "SmokeGPS" in devices and "AfterBackup" not in devices
            assert get("/api/positions").json()["points"]
        finally:
            compose("down", "-v")


if __name__ == "__main__":
    smoke()
