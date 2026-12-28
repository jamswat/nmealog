"""Runtime settings, stored in the database and edited from the web UI."""

from __future__ import annotations

import ipaddress
import json
import re
import sqlite3
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .db import log_action


class ValidationError(ValueError):
    def __init__(self, errors: dict[str, str]):
        super().__init__("; ".join(errors.values()))
        self.errors = errors


@dataclass(frozen=True)
class Setting:
    key: str
    label: str
    kind: str  # "bool", "int" or "text"
    default: Any
    group: str
    help: str = ""
    minimum: int | None = None
    maximum: int | None = None
    unit: str = ""


GROUPS = ("position", "heading", "motion", "depth", "wind", "environment", "steering", "propulsion")

# Key, label, public routes, enabled when the master switch is first turned on.
API_GROUPS = (
    ("vessel", "Live vessel", ("vessel",), True),
    ("signalk", "Signal K", ("/signalk", "/signalk/v1/api/"), True),
    ("locations", "Live locations", ("current.geojson",), False),
    (
        "devices",
        "Device details and readings",
        ("devices", "current", "devices/<int:device_id>/current"),
        False,
    ),
    ("positions", "Position history", ("positions", "positions.geojson"), False),
    ("measurements", "Measurement history", ("measurements",), False),
    ("sentences", "Raw sentences", ("sentences",), False),
    ("events", "Event log", ("events",), False),
    ("metrics", "System metrics", ("metrics",), False),
)

SETTINGS: tuple[Setting, ...] = (
    Setting(
        "logging_enabled",
        "Logging enabled",
        "bool",
        True,
        "Logging",
        "When off, devices stay connected and live values update, but no sentence or position history is written.",
    ),
    Setting(
        "store_sentences",
        "Store every sentence",
        "bool",
        True,
        "Logging",
        "Keep each received sentence with its parsed fields. Turn off to keep only positions and live values.",
    ),
    Setting(
        "store_invalid",
        "Store sentences with bad checksums",
        "bool",
        False,
        "Logging",
        "Bad checksums usually mean line noise or a wiring fault.",
    ),
    Setting(
        "position_interval_s",
        "Position sample interval",
        "int",
        30,
        "Logging",
        "Seconds between stored positions for each device.",
        1,
        86400,
        "s",
    ),
    Setting(
        "sentence_retention_hours",
        "Keep sentences for",
        "int",
        1,
        "Storage",
        "Older sentences are deleted. 0 = keep forever.",
        0,
        876000,
        "hours",
    ),
    Setting(
        "position_retention_days",
        "Keep positions for",
        "int",
        0,
        "Storage",
        "Older positions are deleted. 0 = keep forever.",
        0,
        36500,
        "days",
    ),
    Setting(
        "max_db_size_mb",
        "Maximum database size",
        "int",
        1024,
        "Storage",
        "When exceeded, the oldest sentences are deleted first, then the oldest positions. 0 = no limit.",
        0,
        100000,
        "MB",
    ),
    Setting(
        "auto_maintenance",
        "Automatic pruning and size limit",
        "bool",
        True,
        "Maintenance",
        "Apply the retention and size settings on a schedule.",
    ),
    Setting(
        "maintenance_interval_min",
        "Maintenance check interval",
        "int",
        30,
        "Maintenance",
        "",
        1,
        10080,
        "min",
    ),
    Setting(
        "auto_backup",
        "Automatic backups",
        "bool",
        True,
        "Maintenance",
        "Take a consistent database backup on a schedule.",
    ),
    Setting("backup_interval_h", "Backup interval", "int", 24, "Maintenance", "", 1, 8760, "h"),
    Setting(
        "backup_keep",
        "Backups to keep",
        "int",
        14,
        "Maintenance",
        "Older backups beyond this count are deleted.",
        1,
        1000,
    ),
    Setting("connect_timeout_s", "Connect timeout", "int", 5, "Connection", "", 1, 60, "s"),
    Setting(
        "idle_timeout_s",
        "Reconnect after silence of",
        "int",
        60,
        "Connection",
        "Reconnect if a device sends nothing for this long.",
        5,
        3600,
        "s",
    ),
    Setting("stale_after_s", "Show device as silent after", "int", 30, "Connection", "", 1, 3600, "s"),
    Setting(
        "display_tz",
        "Display timezone",
        "text",
        "UTC",
        "Display",
        "IANA name, for example Europe/London. Data is always stored in UTC.",
    ),
    Setting(
        "relay_enabled",
        "Advertise positions on the LAN",
        "bool",
        False,
        "LAN relay",
        "Serves the chosen device's sentences on a TCP port and advertises them over mDNS as "
        "_nmea-0183._tcp. Anyone on the local network can read them, including position. Off by default.",
    ),
    Setting(
        "relay_device_id",
        "Source device",
        "device",
        0,
        "LAN relay",
        "The device whose valid sentences are relayed. Choose none to disable.",
        0,
        2**31 - 1,
    ),
    Setting(
        "relay_port",
        "TCP port",
        "int",
        10110,
        "LAN relay",
        "The port clients connect to. IANA registers port 10110 for NMEA 0183.",
        1,
        65535,
    ),
    Setting(
        "relay_advertise",
        "Advertise over mDNS",
        "bool",
        True,
        "LAN relay",
        "Lets Linux (GeoClue, Gnome Maps), Mac and other clients find the relay without typing an address.",
    ),
    Setting(
        "relay_name",
        "Advertised name",
        "text",
        "nmealog",
        "LAN relay",
        "Shown to clients browsing for NMEA services.",
    ),
    Setting(
        "measurement_retention_days",
        "Instrument history",
        "int",
        30,
        "Storage",
        "0 keeps until size limit",
        0,
        36500,
        "days",
    ),
    Setting(
        "event_retention_days", "Event history", "int", 90, "Storage", "At most 50000 events", 1, 3650, "days"
    ),
    Setting("underway_kn", "Underway threshold", "int", 1, "Logging", "Minimum speed", 1, 100, "kn"),
    *(
        Setting("vessel_" + key, label, "text", "", "Vessel", "Optional")
        for key, label in [
            ("name", "Name"),
            ("mmsi", "MMSI"),
            ("imo", "IMO number"),
            ("callsign", "Call sign"),
            ("length", "Length (m)"),
            ("beam", "Beam (m)"),
        ]
    ),
    *(
        Setting(
            "priority_" + g,
            g.title() + " sources",
            "text",
            "",
            "Sources",
            "Device IDs in priority order, comma separated. Blank for auto, !ID for manual.",
        )
        for g in GROUPS
    ),
    *(
        Setting(
            "timeout_" + g,
            g.title() + " expiry",
            "int",
            {"position": 60, "environment": 300}.get(g, 30),
            "Sources",
            "Maximum age",
            1,
            3600,
            "s",
        )
        for g in GROUPS
    ),
    Setting("relay_auto", "Follow selected GPS", "bool", False, "LAN relay", "Overrides fixed source"),
    Setting("map_mode", "Map background", "text", "osm", "Map", "osm, xyz, mbtiles or none"),
    Setting("tiles", "XYZ template", "text", "", "Map", "HTTP(S) URL with {z}, {x}, {y}"),
    Setting(
        "webhook",
        "Event webhook",
        "text",
        "",
        "Alerts",
        "Blank disables delivery. Keep credentials out of the URL.",
    ),
    Setting("severity", "Minimum severity", "text", "warning", "Alerts", "info, warning or error"),
    Setting(
        "categories", "Event categories", "text", "", "Alerts", "Comma separated event types, blank for all"
    ),
    Setting(
        "api_enabled",
        "Enable read-only API",
        "bool",
        False,
        "API",
        "The API bypasses Basic Auth. Turning this off disables all feeds and Signal K discovery.",
    ),
    Setting(
        "api_allowed_subnets",
        "Allowed networks",
        "text",
        "",
        "API",
        "Applies to every feed. Enter comma-separated IPv4 networks, e.g. 192.168.1.0/24,10.0.0.5/32. Blank allows any client.",
    ),
    *(
        setting
        for key, label, routes, enabled in API_GROUPS
        for setting in (
            Setting(
                f"api_{key}_enabled",
                label,
                "bool",
                enabled,
                "API access",
                ", ".join(routes).replace("<int:device_id>", "{id}"),
            ),
            Setting(f"api_{key}_subnets", label + " networks", "text", "", "API access"),
        )
    ),
    Setting(
        "sk_role",
        "Vessel identity role",
        "text",
        "main",
        "Signal K",
        "Choose auxiliary if another master is primary.",
    ),
    Setting(
        "sk_stream",
        "Live WebSocket stream",
        "bool",
        True,
        "Signal K",
        "Uses Signal K access rules. Up to four clients per web worker.",
    ),
    Setting(
        "sk_snapshot",
        "Record and serve Signal K snapshots",
        "bool",
        False,
        "Signal K",
        "Requires logging. Uses measurement retention and extra storage. Readers must also have position and measurement history access.",
    ),
    Setting(
        "sk_forward_host",
        "Forward deltas to host",
        "text",
        "",
        "Signal K",
        "Optional independent TCP output. Blank disables it. Use a trusted network only, even when the API is off.",
    ),
    Setting(
        "sk_forward_port",
        "Delta receiver port",
        "int",
        8375,
        "Signal K",
        "Plain TCP receiver accepting Signal K deltas",
        1,
        65535,
    ),
    Setting(
        "sk_advertise",
        "Advertise Signal K",
        "bool",
        False,
        "Signal K",
        "Requires API and Signal K access. Advertisements are visible across the LAN regardless of HTTP restrictions.",
    ),
    Setting(
        "sk_url",
        "Public Signal K origin",
        "text",
        "",
        "Signal K",
        "Reachable origin such as http://192.168.1.5:8090",
    ),
)

BY_KEY = {s.key: s for s in SETTINGS}
_TRUE = {"1", "true", "on", "yes"}


def coerce(setting: Setting, raw: Any) -> Any:
    if setting.kind == "bool":
        if isinstance(raw, bool):
            return raw
        return str(raw).strip().lower() in _TRUE
    if setting.kind in ("int", "device"):
        if isinstance(raw, bool):
            raise ValueError(f"{setting.label} must be a whole number")
        try:
            value = int(str(raw).strip())
        except ValueError:
            raise ValueError(f"{setting.label} must be a whole number") from None
        if setting.minimum is not None and value < setting.minimum:
            raise ValueError(f"{setting.label} must be at least {setting.minimum}")
        if setting.maximum is not None and value > setting.maximum:
            raise ValueError(f"{setting.label} must be at most {setting.maximum}")
        return value
    value = str(raw).strip()
    patterns = {
        "sk_role": "main|aux",
        "sk_forward_host": r"[a-zA-Z0-9.-]+",
        "map_mode": "osm|xyz|mbtiles|none",
        "severity": "info|warning|error",
        "vessel_mmsi": "[2-7][0-9]{8}",
        "vessel_imo": "[0-9]{7}",
        "vessel_length": r"[0-9]+(?:[.][0-9]+)?",
        "vessel_beam": r"[0-9]+(?:[.][0-9]+)?",
        "sk_url": r"https?://[a-zA-Z0-9.-]+(?::[0-9]+)?",
        "webhook": r"https?://[^ ]+",
        "tiles": r"https?://[^ ]+",
    }
    if setting.key.startswith("priority_"):
        patterns[setting.key] = r"![1-9][0-9]*|[1-9][0-9]*(?:, *[1-9][0-9]*)*"
    if (
        setting.key in patterns
        and (value or setting.key in ("map_mode", "severity", "sk_role"))
        and not re.fullmatch(patterns[setting.key], value)
    ):
        raise ValueError(f"Invalid {setting.label}")
    if setting.key in ("vessel_length", "vessel_beam") and value and not 0 < float(value) <= 1000:
        raise ValueError("Dimensions must be positive and no greater than 1000 m")
    if setting.key in ("tiles", "webhook", "sk_url") and value:
        parts = urlsplit(value)
        if not parts.hostname or parts.username is not None or parts.port == 0:
            raise ValueError("Use a valid HTTP(S) URL without credentials")
    if setting.key == "tiles" and value and not all(token in value for token in ("{x}", "{y}", "{z}")):
        raise ValueError("Include {z}, {x} and {y}")
    if setting.key.startswith("priority_") and len(value) > 512:
        raise ValueError("Source list too long")
    if setting.key == "display_tz":
        if not value:
            raise ValueError(f"{setting.label} is required")
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(f"Unknown timezone: {value}") from None
    return value


def defaults() -> dict[str, Any]:
    return {s.key: s.default for s in SETTINGS}


def load(conn: sqlite3.Connection) -> dict[str, Any]:
    values = defaults()
    for row in conn.execute("SELECT key, value FROM settings"):
        setting = BY_KEY.get(row[0])
        if setting is None:
            continue
        try:
            values[setting.key] = coerce(setting, json.loads(row[1]))
        except (ValueError, TypeError):
            pass
    return values


def save(conn: sqlite3.Connection, raw: dict[str, Any], actor: str = "web") -> list[str]:
    """Validate and store the settings in raw. Missing keys keep their current value."""
    current = load(conn)
    values: dict[str, Any] = {}
    errors: dict[str, str] = {}
    for setting in SETTINGS:
        if setting.key not in raw:
            values[setting.key] = current[setting.key]
            continue
        try:
            values[setting.key] = coerce(setting, raw[setting.key])
            # Validate on save only. Invalid legacy restrictions must fail closed.
            if setting.key.startswith("api_") and setting.key.endswith("_subnets") and values[setting.key]:
                for subnet in values[setting.key].split(","):
                    ipaddress.IPv4Network(subnet.strip())
        except ValueError as exc:
            errors[setting.key] = str(exc)
    if values.get("sk_advertise") and not values.get("sk_url"):
        errors["sk_url"] = "Specify the reachable Signal K origin for LAN advertisement"
    if values.get("map_mode") == "xyz" and not values.get("tiles"):
        errors["tiles"] = "Specify the tile template"
    if errors:
        raise ValidationError(errors)

    changed = [k for k in values if values[k] != current[k]]
    if not changed:
        return []
    now = time.time()
    conn.execute("BEGIN IMMEDIATE")
    try:
        for key in changed:
            conn.execute(
                "INSERT INTO settings(key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (key, json.dumps(values[key]), now),
            )
        detail = "; ".join(f"{k}: {current[k]} -> {values[k]}" for k in changed)
        log_action(conn, actor, "settings", detail)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return changed
