"""Bounded chart series and streaming GPX tracks."""

import json
import math
import sqlite3
from contextlib import closing
from pathlib import Path
from xml.sax.saxutils import escape

from flask import Response, abort, render_template, request, stream_with_context

from .signalk import iso_time


def distance(a, b):
    lat1, lat2 = map(math.radians, (a["latitude"], b["latitude"]))
    dlon = math.radians(b["longitude"] - a["longitude"])
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 6880.13 * math.asin(min(1, math.sqrt(h)))


def tracks(db, bounds):
    where, args = bounds
    return db.execute(
        f"SELECT positions.*,d.name FROM positions JOIN devices d ON device_id=d.id WHERE {where} ORDER BY device_id,received_at",
        args,
    )


def gpx(rows, gap):
    yield '<?xml version="1.0" encoding="UTF-8"?><gpx xmlns="http://www.topografix.com/GPX/1/1" creator="nmealog" version="1.1">'
    prev = None
    for r in rows:
        if prev is None or prev["device_id"] != r["device_id"]:
            if prev is not None:
                yield "</trkseg></trk>"
            yield "<trk><name>" + escape(r["name"]) + "</name><trkseg>"
        elif r["received_at"] - prev["received_at"] > gap:
            yield "</trkseg><trkseg>"
        yield f'<trkpt lat="{r["latitude"]}" lon="{r["longitude"]}"><time>{iso_time(r["received_at"])}</time></trkpt>'
        prev = r
    if prev is not None:
        yield "</trkseg></trk>"
    yield "</gpx>"


def summarize(rows, samples, gap, threshold):
    results = {}

    def stats(r):
        return results.setdefault(
            r["name"],
            {
                "distance": 0,
                "underway": 0,
                "stationary": 0,
                "weighted": 0,
                "maximum": 0,
                "gaps": 0,
                "disconnects": 0,
                "down": 0,
                "connected": 0,
                "fix": 0,
                "total": 0,
                "good": 0,
                "bad": 0,
            },
        )

    prev = None
    for r in rows:
        st = stats(r)
        speed = r["speed_kn"]
        st["maximum"] = max(st["maximum"], speed or 0)
        if prev and r["device_id"] == prev["device_id"]:
            dt = r["received_at"] - prev["received_at"]
            if dt > gap:
                st["gaps"] += 1
            elif dt > 0:
                st["distance"] += distance(prev, r)
                if prev["speed_kn"] is not None:
                    st["underway" if prev["speed_kn"] >= threshold else "stationary"] += dt
                    st["weighted"] += prev["speed_kn"] * dt
        prev = r
    prev = None
    last = {}
    for r in samples:
        st = stats(r)
        data = json.loads(r["payload"])
        if prev and prev["device_id"] == r["device_id"]:
            dt = r["received_at"] - prev["received_at"]
            if 0 < dt <= gap:
                st["total"] += dt
                st["fix"] += dt * last["fix"]
                st["connected"] += dt * last["connected"]
                st["down"] += dt * (not last["connected"])
                st["disconnects"] += int(last["connected"] and not data["connected"])
                for key, out in [("ok", "good"), ("bad", "bad")]:
                    st[out] += max(0, data[key] - last[key])
        prev, last = r, data
    return results


def register(app, get_db, settings, filters, devices, cfg):
    @app.get("/export.gpx")
    def export_gpx():
        bounds = filters(request.args, "positions")

        def stream():
            with closing(sqlite3.connect(cfg.db_path)) as db:
                db.row_factory = sqlite3.Row
                yield from gpx(tracks(db, bounds), gap)

        gap = settings()["position_interval_s"] * 3
        return Response(
            stream_with_context(stream()),
            mimetype="application/gpx+xml",
            headers={"Content-Disposition": "attachment; filename=track.gpx"},
        )

    @app.get("/analysis")
    def analysis():
        db = get_db()
        s = settings()
        where, args = filters(request.args, "measurements")
        gap = s["position_interval_s"] * 3
        samples = db.execute(
            f"SELECT measurements.*,d.name FROM measurements JOIN devices d ON device_id=d.id WHERE {where} ORDER BY device_id,received_at",
            args,
        )
        results = summarize(tracks(db, filters(request.args, "positions")), samples, gap, s["underway_kn"])
        series = {}
        for table, values in [
            ("positions", "speed_kn,course_true,fix_quality,satellites,hdop"),
            ("measurements", "payload"),
        ]:
            where, args = filters(request.args, table)
            start, end = db.execute(
                f"SELECT min(received_at),max(received_at) FROM {table} WHERE {where}", args
            ).fetchone()
            if start is None:
                continue
            step = max(1, (end - start) / 600)
            rows = db.execute(
                f"SELECT d.name,{values},max(received_at) ts FROM {table} JOIN devices d ON d.id=device_id WHERE {where} GROUP BY device_id,CAST((received_at-?)/? AS INTEGER) ORDER BY ts",
                (*args, start, step),
            )
            for row in rows:
                payload = (
                    json.loads(row["payload"])
                    if table == "measurements"
                    else {k: row[k] for k in values.split(",")}
                )
                for key, value in payload.items():
                    if (
                        key
                        in (
                            "_meta",
                            "_sk",
                            "connected",
                            "fix",
                            "ok",
                            "bad",
                            "speedOverGround",
                            "courseOverGroundTrue",
                        )
                        or value is None
                    ):
                        continue
                    label = key.rsplit(".", 1)[-1]
                    if label == "revolutions":
                        label = key + " (rpm)"
                        value *= 60
                    elif key in ("log", "trip.log"):
                        label = key + " (nm)"
                        value /= 1852
                    elif label.startswith(
                        ("heading", "direction", "angle", "magnetic", "courseOverGround", "rudderAngle")
                    ):
                        label += " (°)"
                        value = math.degrees(value)
                    elif label.startswith("speed"):
                        label += " (kn)"
                        if key != "speed_kn":
                            value *= 3600 / 1852
                    elif label.endswith(("temperature", "Temperature")):
                        value -= 273.15
                        label = key + " (°C)"
                    else:
                        label += {
                            "belowTransducer": " (m)",
                            "belowKeel": " (m)",
                            "belowSurface": " (m)",
                            "differentialAge": " (s)",
                            "pressure": " (Pa)",
                            "rateOfTurn": " (rad/s)",
                            "course_true": " (°)",
                            "antennaAltitude": " (m)",
                            "geoidalSeparation": " (m)",
                            "relativeHumidity": " (ratio)",
                        }.get(label, "")
                    points = series.setdefault(row["name"] + " · " + label, [])
                    if points and row["ts"] - points[-1][0] > gap + step:
                        points.append(None)
                    points.append([row["ts"], value])
        return render_template(
            "analysis.html",
            results=results,
            series=series,
            title="Analysis",
            s=s,
            devices=devices(),
            args=request.args,
            export_query=request.query_string.decode(),
        )

    @app.get("/tiles/<int:z>/<int:x>/<int:y>")
    def tiles(z, x, y):
        if settings()["map_mode"] != "mbtiles" or z > 24 or max(x, y) >= 2**z:
            abort(404)
        path = cfg.data_dir / "maps" / "map.mbtiles"
        try:
            with closing(
                sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
            ) as db:
                row = db.execute(
                    "SELECT tile_data FROM tiles WHERE zoom_level=? AND tile_column=? AND tile_row=?",
                    (z, x, 2**z - 1 - y),
                ).fetchone()
        except sqlite3.Error:
            abort(404)
        if not row:
            abort(404)
        blob = row[0]
        for magic, mime in [(b"\x89PNG", "image/png"), (b"\xff\xd8", "image/jpeg"), (b"RIFF", "image/webp")]:
            if blob.startswith(magic):
                return Response(blob, mimetype=mime)
        abort(415)
