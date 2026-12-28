"""Signal K data model transformation for nmealog.

Maps NMEA sentences to the Signal K resource tree as defined in the
Signal K specification v1.8.4 (https://signalk.org/specification/1.8.4/doc/).

Position, GNSS, heading, depth, wind and weather values are populated when
the device sends the corresponding NMEA 0183 sentences.  All angles are in
radians, as the specification requires.
"""

from __future__ import annotations

import json
import math
import sqlite3
import time
from datetime import UTC, datetime
from typing import Any

from .db import get_meta, set_meta
from .nmea import as_float, sentence_valid

__all__ = [
    "SIGNALK_VERSION",
    "build_vessel",
    "fetch_latest",
    "field_to_signalk",
    "iso_time",
    "model",
]

SIGNALK_VERSION = "1.8.4"


# Values of navigation.gnss.methodQuality (Signal K 1.8.4 enum).  GGA quality
# codes 0-8 index this tuple directly.
_METHOD_QUALITY = (
    "no GPS",
    "GNSS Fix",
    "DGNSS fix",
    "GNSS Fix",  # GGA 3 is PPS mode, which has no Signal K equivalent of its own
    "RTK fixed integer",
    "RTK float",
    "Estimated (DR) mode",
    "Manual input",
    "Simulator mode",
)
# GNS mode indicators, one per constellation.  The first usable indicator wins.
_GNS_METHOD_QUALITY = {
    "A": "GNSS Fix",
    "D": "DGNSS fix",
    "P": "Precise GNSS",
    "R": "RTK fixed integer",
    "F": "RTK float",
    "E": "Estimated (DR) mode",
    "M": "Manual input",
    "S": "Simulator mode",
}


def _gga_method_quality(value: Any) -> str:
    quality = int(value)
    if not 0 <= quality < len(_METHOD_QUALITY):
        return "Error"
    return _METHOD_QUALITY[quality]


def _gns_method_quality(value: Any) -> str:
    for ch in str(value).strip().upper():
        if ch in _GNS_METHOD_QUALITY:
            return _GNS_METHOD_QUALITY[ch]
    return "no GPS"


def _radians(value: Any) -> float:
    return math.radians(float(value))


# ---------------------------------------------------------------------------
# NMEA → Signal K field mapping
# ---------------------------------------------------------------------------
# Each entry: (sentence, field) → dict with:
#   path       – Signal K dotted path (without "navigation." prefix)
#   attr       – which part of the path gets the value ("value" or "value.*")
#   pgn        – NMEA 2000 PGN number (0 when unknown)
#   description
#   converter  – callable to transform the raw string
#   units      – SI unit string (Signal K standard; angles are radians)
#   keep_invalid – publish even when the sentence reports no valid fix

SignalKMap = dict[str, Any]

_FIELD_MAP: dict[tuple[str, str], SignalKMap] = {
    # --- Position (GGA) ---
    ("GGA", "altitude"): {
        "ctx": "gnss.antennaAltitude",
        "pgn": 129029,
        "description": "GNSS Antenna Altitude",
        "units": "m",
        "converter": float,
    },
    ("GGA", "gps_qual"): {
        "ctx": "gnss.methodQuality",
        "pgn": 129029,
        "description": "GNSS Method Quality",
        "units": "",
        "converter": _gga_method_quality,
        "keep_invalid": True,  # quality 0 is reported as "no GPS"
    },
    ("GGA", "num_sats"): {
        "ctx": "gnss.satellites",
        "pgn": 129029,
        "description": "GNSS Satellites",
        "units": "",
        "converter": int,
    },
    ("GGA", "horizontal_dil"): {
        "ctx": "gnss.horizontalDilution",
        "pgn": 129029,
        "description": "GNSS Horizontal Dilution",
        "units": "",
        "converter": float,
    },
    # --- Position (GNS) ---
    ("GGA", "geo_sep"): {
        "ctx": "gnss.geoidalSeparation",
        "pgn": 129029,
        "description": "GNSS Geoidal Separation",
        "units": "m",
        "converter": float,
    },
    ("GNS", "geo_sep"): {
        "ctx": "gnss.geoidalSeparation",
        "pgn": 129029,
        "description": "GNSS Geoidal Separation",
        "units": "m",
        "converter": float,
    },
    ("GNS", "altitude"): {
        "ctx": "gnss.antennaAltitude",
        "pgn": 129029,
        "description": "GNSS Antenna Altitude",
        "units": "m",
        "converter": float,
    },
    ("GNS", "mode_indicator"): {
        "ctx": "gnss.methodQuality",
        "pgn": 129029,
        "description": "GNSS Method Quality",
        "units": "",
        "converter": _gns_method_quality,
        "keep_invalid": True,  # all-N mode is reported as "no GPS"
    },
    ("GNS", "num_sats"): {
        "ctx": "gnss.satellites",
        "pgn": 129029,
        "description": "GNSS Satellites",
        "units": "",
        "converter": int,
    },
    ("GNS", "hdop"): {
        "ctx": "gnss.horizontalDilution",
        "pgn": 129029,
        "description": "GNSS Horizontal Dilution",
        "units": "",
        "converter": float,
    },
    # --- GNSS dilution (GSA) ---
    ("GSA", "hdop"): {
        "ctx": "gnss.horizontalDilution",
        "pgn": 129029,
        "description": "GNSS Horizontal Dilution",
        "units": "",
        "converter": float,
    },
    ("GSA", "pdop"): {
        "ctx": "gnss.positionDilution",
        "pgn": 129029,
        "description": "GNSS Position Dilution",
        "units": "",
        "converter": float,
    },
    # --- Position (RMC) ---
    ("RMC", "spd_over_grnd"): {
        "ctx": "speedOverGround",
        "pgn": 129026,
        "description": "Speed Over Ground",
        "units": "m/s",
        "converter": lambda v: float(v) * (1852 / 3600),  # kn → m/s
    },
    ("RMC", "true_course"): {
        "ctx": "courseOverGroundTrue",
        "pgn": 129026,
        "description": "Course Over Ground (True)",
        "units": "rad",
        "converter": _radians,
    },
    # --- Position (GLL) ---
    ("VTG", "true_track"): {
        "ctx": "courseOverGroundTrue",
        "pgn": 129026,
        "description": "Course Over Ground (True)",
        "units": "rad",
        "converter": _radians,
    },
    ("VTG", "spd_over_grnd_kts"): {
        "ctx": "speedOverGround",
        "pgn": 129026,
        "description": "Speed Over Ground",
        "units": "m/s",
        "converter": lambda v: float(v) * (1852 / 3600),
    },
    # --- Heading (HDT) ---
    ("HDT", "heading"): {
        "ctx": "headingTrue",
        "pgn": 127250,
        "description": "Heading (True)",
        "units": "rad",
        "converter": _radians,
    },
    # --- Heading (THS) ---
    ("THS", "heading"): {
        "ctx": "headingTrue",
        "pgn": 127250,
        "description": "Heading (True)",
        "units": "rad",
        "converter": _radians,
    },
    # --- Heading (HDM) ---
    ("HDM", "heading"): {
        "ctx": "headingMagnetic",
        "pgn": 127250,
        "description": "Heading (Magnetic)",
        "units": "rad",
        "converter": _radians,
    },
    # --- Heading (HDG) ---
    # The HDG heading is the raw compass reading.  Magnetic and true headings are
    # derived from it, using deviation and variation, in build_vessel.
    ("HDG", "heading"): {
        "ctx": "headingCompass",
        "pgn": 127250,
        "description": "Heading (Compass)",
        "units": "rad",
        "converter": _radians,
    },
    ("HDG", "deviation"): {
        "ctx": "magneticDeviation",
        "pgn": 127250,
        "description": "Magnetic Deviation",
        "units": "rad",
        "converter": _radians,
    },
    ("RMC", "mag_variation"): {
        "ctx": "magneticVariation",
        "pgn": 127250,
        "description": "Magnetic Variation",
        "units": "rad",
        "converter": _radians,
    },
    ("HDG", "variation"): {
        "ctx": "magneticVariation",
        "pgn": 127250,
        "description": "Magnetic Variation",
        "units": "rad",
        "converter": _radians,
    },
    # --- Rate of Turn (ROT) ---
    ("ROT", "rate_of_turn"): {
        "ctx": "rateOfTurn",
        "pgn": 127251,
        "description": "Rate of Turn",
        "units": "rad/s",
        "converter": lambda v: float(v) * math.pi / 180 / 60,  # deg/min → rad/s
    },
    # --- Depth (DBT, DPT) ---
    ("DBT", "depth_meters"): {
        "ctx": "environment.depth.belowTransducer",
        "pgn": 128267,
        "description": "Depth Below Transducer",
        "units": "m",
        "converter": float,
    },
    ("DPT", "depth"): {
        "ctx": "environment.depth.belowTransducer",
        "pgn": 128267,
        "description": "Depth Below Transducer",
        "units": "m",
        "converter": float,
    },
    # --- Weather and wind (MDA) ---
    ("MDA", "b_pressure_bar"): {
        "ctx": "environment.outside.pressure",
        "pgn": 130314,
        "description": "Outside Pressure",
        "units": "Pa",
        "converter": lambda v: float(v) * 100000.0,  # bar → Pa
    },
    ("MDA", "air_temp"): {
        "ctx": "environment.outside.temperature",
        "pgn": 130316,
        "description": "Outside Temperature",
        "units": "K",
        "converter": lambda v: float(v) + 273.15,  # °C → K
    },
    ("MDA", "water_temp"): {
        "ctx": "environment.water.temperature",
        "pgn": 130312,
        "description": "Water Temperature",
        "units": "K",
        "converter": lambda v: float(v) + 273.15,  # °C → K
    },
    ("MDA", "rel_humidity"): {
        "ctx": "environment.outside.relativeHumidity",
        "pgn": 130313,
        "description": "Outside Relative Humidity",
        "units": "ratio",
        "converter": lambda v: float(v) / 100.0,  # percent → ratio
    },
    ("MDA", "dew_point"): {
        "ctx": "environment.outside.dewPointTemperature",
        "pgn": 130316,
        "description": "Outside Dew Point Temperature",
        "units": "K",
        "converter": lambda v: float(v) + 273.15,  # °C → K
    },
    ("MDA", "direction_true"): {
        "ctx": "environment.wind.directionTrue",
        "pgn": 130306,
        "description": "Wind Direction (True)",
        "units": "rad",
        "converter": _radians,
    },
    ("MDA", "direction_magnetic"): {
        "ctx": "environment.wind.directionMagnetic",
        "pgn": 130306,
        "description": "Wind Direction (Magnetic)",
        "units": "rad",
        "converter": _radians,
    },
    ("MDA", "wind_speed_knots"): {
        "ctx": "environment.wind.speedTrue",
        "pgn": 130306,
        "description": "Wind Speed (True)",
        "units": "m/s",
        "converter": lambda v: float(v) * (1852 / 3600),
    },
    ("MDA", "wind_speed_meters"): {
        "ctx": "environment.wind.speedTrue",
        "pgn": 130306,
        "description": "Wind Speed (True)",
        "units": "m/s",
        "converter": float,
    },
}


def field_to_signalk(sentence: str, field: str) -> SignalKMap | None:
    """Return the Signal K mapping for an NMEA (sentence, field) pair, or None."""
    return _FIELD_MAP.get((sentence, field))


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def iso_time(epoch: float) -> str:
    """Format a Unix epoch timestamp as ISO 8601 in UTC."""
    return datetime.fromtimestamp(epoch, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _build_position_node(
    latitude: float,
    longitude: float,
    source_name: str,
    received_at: float,
) -> dict[str, Any]:
    return {
        "value": {"latitude": latitude, "longitude": longitude},
        "$source": f"nmealog.{source_name}",
        "timestamp": iso_time(received_at),
        "pgn": 129025,
        "description": "Position",
        "meta": {"timeout": _timeout_for("position")},
    }


def _set_path(root: dict[str, Any], dotted: str, value: Any) -> None:
    """Set a value in a nested dict from a dotted path like 'gnss.satellites'."""
    parts = dotted.split(".")
    target = root
    for part in parts[:-1]:
        target = target.setdefault(part, {})
    target[parts[-1]] = value


def _sensor_node(
    ctx: str,
    value: Any,
    received_at: float,
    source_label: str,
    pgn: int,
    description: str,
    units: str,
    valid: bool,
) -> dict[str, Any]:
    return {
        "value": value,
        "$source": source_label,
        "timestamp": iso_time(received_at),
        "received_at": received_at,
        "sentence": "MWV",
        "valid": valid,
        "pgn": pgn,
        "description": description,
        "units": units,
        "meta": {"timeout": _timeout_for(ctx)},
    }


# MWV carries its reference and speed units in separate fields, so it cannot be
# represented by the one-field _FIELD_MAP table.
_MWV_REFERENCE_PATHS = {
    "R": ("angleApparent", "speedApparent"),
    "T": ("angleTrueWater", "speedTrue"),
}
_WIND_SPEED_TO_MS = {"N": (1852 / 3600), "M": 1.0, "K": 1000.0 / 3600.0, "S": 0.44704}


def _bow_angle_radians(degrees: float) -> float:
    """Wind angles relative to the bow are signed: negative to port, positive to starboard."""
    return math.radians((degrees + 180.0) % 360.0 - 180.0)


def _apply_mwv(
    navigation: dict[str, Any],
    latest: list[dict[str, Any]],
    device_id: int,
    source_label: str,
    now: float,
    expiry,
    diagnostics=False,
) -> None:
    """Add apparent/true wind from an MWV sentence, honouring its reference and units."""
    rows = {row["field"]: row for row in latest if row["device_id"] == device_id and row["sentence"] == "MWV"}
    if not rows:
        return
    status = rows.get("status")
    valid = status is None or str(status["value"]).strip().upper() == "A"
    if not valid and not diagnostics:
        return
    reference = rows.get("reference")
    paths = _MWV_REFERENCE_PATHS.get(str(reference["value"]).strip().upper()) if reference else None
    if paths is None:
        return
    angle_path, speed_path = paths

    angle = rows.get("wind_angle")
    if angle is not None and now - angle["received_at"] <= expiry(f"environment.wind.{angle_path}"):
        value = as_float(angle["value"])
        if value is not None:
            _set_path(
                navigation,
                f"environment.wind.{angle_path}",
                _sensor_node(
                    f"environment.wind.{angle_path}",
                    _bow_angle_radians(value),
                    angle["received_at"],
                    source_label,
                    130306,
                    "Wind Angle",
                    "rad",
                    valid,
                ),
            )

    speed = rows.get("wind_speed")
    units = rows.get("wind_speed_units")
    if speed is not None and units is not None:
        factor = _WIND_SPEED_TO_MS.get(str(units["value"]).strip().upper())
        value = as_float(speed["value"])
        ctx = f"environment.wind.{speed_path}"
        if factor is not None and value is not None and now - speed["received_at"] <= expiry(ctx):
            _set_path(
                navigation,
                ctx,
                _sensor_node(
                    ctx,
                    value * factor,
                    speed["received_at"],
                    source_label,
                    130306,
                    "Wind Speed",
                    "m/s",
                    valid,
                ),
            )


# ---------------------------------------------------------------------------
# fetch helpers
# ---------------------------------------------------------------------------


def fetch_latest(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return all rows from the *latest* table, ordered by device."""
    return [
        dict(r)
        for r in conn.execute(
            "SELECT device_id, sentence, field, value, received_at FROM latest ORDER BY device_id"
        ).fetchall()
    ]


# ---------------------------------------------------------------------------
# tree builders
# ---------------------------------------------------------------------------

# Seconds a value stays valid after it was received.  Values older than this are
# left out of the tree.  Slow-changing values get longer limits.
_DEFAULT_TIMEOUT_S = 30.0
_TIMEOUT_BY_PREFIX: tuple[tuple[str, float], ...] = (
    ("position", 60.0),
    ("gnss", 60.0),
    ("environment.outside", 300.0),
    ("environment.water", 300.0),
    ("magneticVariation", 600.0),
    ("magneticDeviation", 600.0),
)

_HEADING_COMPASS = {"pgn": 127250, "description": "Heading (Compass)", "units": "rad"}
_HEADING_MAGNETIC = {"pgn": 127250, "description": "Heading (Magnetic)", "units": "rad"}
_HEADING_TRUE = {"pgn": 127250, "description": "Heading (True)", "units": "rad"}


def _timeout_for(ctx: str) -> float:
    for prefix, seconds in _TIMEOUT_BY_PREFIX:
        if ctx == prefix or ctx.startswith(prefix + "."):
            return seconds
    return _DEFAULT_TIMEOUT_S


def _leaf(
    ctx: str, value: Any, received_at: float, source_label: str, mapping: dict[str, Any]
) -> dict[str, Any]:
    return {
        "value": value,
        "$source": source_label,
        "timestamp": iso_time(received_at),
        "pgn": mapping["pgn"],
        "description": mapping["description"],
        "units": mapping["units"],
        "meta": {"timeout": _timeout_for(ctx)},
    }


def _derived_headings(hdg: dict[str, dict[str, Any]]) -> list[tuple[str, float, float, dict[str, Any]]]:
    """Magnetic and true heading from an HDG sensor reading.

    NMEA 0183 HDG notes: magnetic = sensor reading + deviation (east positive,
    so the signed value is added directly), and true = magnetic + variation.
    The fields are null when unknown, so a derived value needs its inputs.
    Each entry is (context, radians, received_at, mapping).
    """
    heading = hdg.get("heading")
    compass = as_float(heading["value"]) if heading else None
    if heading is None or compass is None:
        return []
    derived = [("headingCompass", math.radians(compass), heading["received_at"], _HEADING_COMPASS)]

    deviation = hdg.get("deviation")
    deviation_deg = as_float(deviation["value"]) if deviation else None
    if deviation is None or deviation_deg is None:
        return derived
    magnetic = (compass + deviation_deg) % 360.0
    magnetic_at = min(heading["received_at"], deviation["received_at"])
    derived.append(("headingMagnetic", math.radians(magnetic), magnetic_at, _HEADING_MAGNETIC))

    variation = hdg.get("variation")
    variation_deg = as_float(variation["value"]) if variation else None
    if variation is None or variation_deg is None:
        return derived
    true = (magnetic + variation_deg) % 360.0
    derived.append(
        ("headingTrue", math.radians(true), min(magnetic_at, variation["received_at"]), _HEADING_TRUE)
    )
    return derived


def build_vessel(
    device_id: int,
    device_name: str,
    latest: list[dict[str, Any]],
    position: dict[str, Any] | None,
    now: float | None = None,
    expiry=None,
    diagnostics=False,
) -> dict[str, Any]:
    """Build a Signal K vessel resource tree for one device.

    Parameters
    ----------
    device_id
        nmealog device id.
    device_name
        Display name of the device.
    latest
        Rows from the *latest* table for this device.
    position
        A validated live fix or None.
    now
        Reference time in epoch seconds for staleness checks.  Defaults to the
        current time.

    Returns
    -------
    A Signal K ``navigation`` subtree.
    """
    now = time.time() if now is None else now
    expiry = expiry or _timeout_for
    navigation: dict[str, Any] = {}
    source_label = f"nmealog.{device_name}"

    # --- position from the latest validated live fix ---
    if position is not None and now - position["received_at"] <= expiry("position"):
        navigation["position"] = _build_position_node(
            position["latitude"],
            position["longitude"],
            device_name,
            position["received_at"],
        )

        navigation["position"].update(
            received_at=position["received_at"],
            sentence=dict(position).get("source"),
            valid=bool(dict(position).get("valid", True)),
        )

    # A sentence's own status fields (RMC status, ROT status, ...) decide whether
    # its data may be published.  Entries flagged keep_invalid still report "no fix".
    device_rows = [row for row in latest if row["device_id"] == device_id]
    by_sentence: dict[str, dict[str, str]] = {}
    for row in device_rows:
        by_sentence.setdefault(row["sentence"], {})[row["field"]] = row["value"]
    valid_sentences = {name for name, fields in by_sentence.items() if sentence_valid(name, fields)}

    # Candidates are (context, value, received_at, mapping).  The newest fresh
    # candidate for each context is published.
    candidates: list[tuple[str, Any, float, dict[str, Any]]] = []
    for row in device_rows:
        mapping = _FIELD_MAP.get((row["sentence"], row["field"]))
        if mapping is None:
            continue
        valid = row["sentence"] in valid_sentences or bool(mapping.get("keep_invalid"))
        if not diagnostics and not valid:
            continue
        try:
            converted = mapping["converter"](row["value"])
        except (ValueError, TypeError):
            continue
        if isinstance(converted, float) and not math.isfinite(converted):
            continue
        candidates.append(
            (
                mapping["ctx"],
                converted,
                row["received_at"],
                dict(mapping, sentence=row["sentence"], valid=valid),
            )
        )
    if "HDG" in valid_sentences:
        hdg = {row["field"]: row for row in device_rows if row["sentence"] == "HDG"}
        candidates.extend(_derived_headings(hdg))

    best: dict[str, tuple[Any, float, dict[str, Any]]] = {}
    for ctx, value, received_at, mapping in candidates:
        if now - received_at > expiry(ctx):
            continue
        if ctx not in best or received_at >= best[ctx][1]:
            best[ctx] = (value, received_at, mapping)

    for ctx, (value, received_at, mapping) in best.items():
        node = navigation
        for part in ctx.split("."):
            node = node.setdefault(part, {})
        node.update(_leaf(ctx, value, received_at, source_label, mapping))
        node.update(
            received_at=received_at, sentence=mapping.get("sentence", "HDG"), valid=mapping.get("valid", True)
        )

    _apply_mwv(navigation, latest, device_id, source_label, now, expiry, diagnostics)

    return navigation


def group(path):
    if path.startswith("environment."):
        return path.split(".")[1] if path.split(".")[1] in ("wind", "depth") else "environment"
    if path.startswith(("heading", "magnetic", "rateOfTurn")):
        return "heading"
    if path.startswith(("speed", "course")):
        return "motion"
    return "position"


def leaves(tree, prefix=""):
    for key, node in tree.items():
        path = prefix + key
        if isinstance(node, dict):
            if "value" in node:
                yield path, node
            else:
                yield from leaves(node, path + ".")


def instruments(db, s, now, *, include_stale=False):
    """Use one freshness decision for REST, the dashboard and the sampler."""
    grouped = {}
    for row in fetch_latest(db):
        grouped.setdefault(row["device_id"], []).append(row)
    result = {}
    for d in db.execute(
        "SELECT d.id,d.enabled,st.state,st.connected_at FROM devices d LEFT JOIN device_status st ON d.id=st.device_id"
    ):
        did = d["id"]
        connected = d["enabled"] and d["state"] == "connected"
        if not connected and not include_stale:
            continue
        start = d["connected_at"] or 0
        rows = grouped.get(did, [])
        fix = db.execute("SELECT * FROM fixes WHERE device_id=?", (did,)).fetchone()
        nodes = {}
        if include_stale:
            diagnostics = build_vessel(
                did, str(did), rows, fix, now, lambda _: float("inf"), diagnostics=True
            )
            nodes.update(leaves(diagnostics))
        live_nodes = {}
        if connected:
            # A fresh alternative always wins over a stale or invalid candidate.
            live = build_vessel(
                did,
                str(did),
                [r for r in rows if r["received_at"] >= start],
                fix if fix and fix["valid"] and fix["received_at"] >= start else None,
                now,
                lambda path: s["timeout_" + group(path)],
            )
            live_nodes = dict(leaves(live))
            nodes.update(live_nodes)
        result[did] = {}
        for path, node in nodes.items():
            expires = node["received_at"] + s["timeout_" + group(path)]
            if not node["valid"]:
                reason = "invalid"
            elif not d["enabled"]:
                reason = "disabled"
            elif not connected:
                reason = "disconnected"
            elif node["received_at"] < start:
                reason = "previousConnection"
            elif node["received_at"] > now:
                reason = "clockSkew"
            elif now >= expires:
                reason = "expired"
            elif path not in live_nodes:
                reason = "invalid"
            else:
                reason = None
            fresh = reason is None
            node["reason"] = reason
            if include_stale or fresh:
                node.update(fresh=fresh, expires_at=expires)
                result[did][path] = node
    return result


def choose(candidates, priority, previous, now):
    """Select a fresh device immediately on loss, but delay automatic failback."""
    manual = priority.startswith("!")
    order = [int(i) for i in priority.lstrip("!").split(",") if i]
    if not manual:
        order += sorted(set(candidates) - set(order))
    since = {str(i): previous.get("since", {}).get(str(i), now) for i in order if i in candidates}
    active = previous.get("id")
    available = [i for i in order if i in candidates]
    chosen = next(
        (i for i in available if active not in available or i == active or now - since[str(i)] >= 30), None
    )
    return {"id": chosen, "since": since}


def select_sources(db, s, now, data, *, commit=False):
    """Apply the same per-reading priorities to both vessel APIs and monitoring."""
    previous = json.loads(get_meta(db, "selection", "{}"))
    state = {}
    paths = set().union(*(set(values) for values in data.values()))
    for path in sorted(paths, key=lambda p: (p != "position", p)):
        options = {did: nodes[path] for did, nodes in data.items() if path in nodes}
        priority = s["priority_" + group(path)]
        # Keep GNSS diagnostics aligned with the actual receiver during failback.
        if path.startswith("gnss.") and state.get("position", {}).get("id") in options:
            priority = "!" + str(state["position"]["id"])
        prior = previous.get(path, {})
        if prior.get("priority") != priority:
            prior = {}
        state[path] = choose(options, priority, prior, now)
        state[path]["priority"] = priority
        state[path]["fallback"] = bool(
            priority and not priority.startswith("!") and state[path]["id"] != int(priority.split(",")[0])
        )
    if commit and state != previous:
        set_meta(db, "selection_at", str(now))
        set_meta(db, "selection", json.dumps(state))
    return state


def model(db, s, now, *, commit=False):
    urn = "urn:mrn:signalk:uuid:" + get_meta(db, "vessel_uuid")
    vessel = {"uuid": urn}
    for key in ("name", "mmsi"):
        if s["vessel_" + key]:
            vessel[key] = s["vessel_" + key]
    if s["vessel_imo"]:
        vessel["registrations"] = {"imo": "IMO " + s["vessel_imo"]}
    if s["vessel_callsign"]:
        vessel["communication"] = {"callsignVhf": s["vessel_callsign"]}
    for key in ("length", "beam"):
        if s["vessel_" + key]:
            v = float(s["vessel_" + key])
            stamp = db.execute("SELECT updated_at FROM settings WHERE key=?", ("vessel_" + key,)).fetchone()[
                0
            ]
            vessel.setdefault("design", {})[key] = {
                "timestamp": iso_time(stamp),
                "$source": "nmealog.config",
                "value": {"overall": v} if key == "length" else v,
            }
    data = instruments(db, s, now)
    state = select_sources(db, s, now, data, commit=commit)
    for path in state:
        options = {did: nodes[path] for did, nodes in data.items() if path in nodes}
        selected = state[path]["id"]
        if selected is None:
            continue
        node = options[selected]
        meta = {"description": node["description"]}
        if node.get("units"):
            meta["units"] = node["units"]
        out = {k: node[k] for k in ("value", "timestamp", "$source")}
        out["meta"] = meta
        if len(options) > 1:
            out["values"] = {
                n["$source"]: {"value": n["value"], "timestamp": n["timestamp"]} for n in options.values()
            }
        _set_path(vessel, path if path.startswith("environment.") else "navigation." + path, out)
    sources = {
        str(r[0]): {"label": r[1], "type": "NMEA0183"}
        for r in db.execute("SELECT id,name FROM devices WHERE enabled")
    }
    sources["config"] = {"label": "Vessel settings"}
    return (
        {
            "version": SIGNALK_VERSION,
            "self": "vessels." + urn,
            "vessels": {urn: vessel},
            "sources": {"nmealog": sources},
        },
        state,
        data,
    )


def units_for(path):
    """Recover the SI unit of samples recorded before metadata was saved."""
    for mapping in _FIELD_MAP.values():
        if mapping["ctx"] == path:
            return mapping["units"]
    if path.startswith(("heading", "magnetic", "environment.wind.angle")):
        return "rad"
    if path.startswith("environment.wind.speed"):
        return "m/s"
    return None
