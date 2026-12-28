# Settings reference

All settings are stored in the database (`settings` table) and changed in **Settings** in the web UI. The collector reloads them every few seconds, so changes apply without a restart. Values that are not set keep their default. Changes are recorded in the activity log.

First-run setup stores the administrator name and password hash in the database. Setting both `NMEALOG_USER` and `NMEALOG_PASSWORD_HASH` overrides them and disables password changes through the UI. Removing the override restores the database login or first-run setup. Data location, web binding, proxy trust, cookie security and the optional authentication bypass are deployment settings. See [operations.md](operations.md).

| Setting | Key | Default | Allowed | Group | What it does |
|---|---|---|---|---|---|
| Enable read-only API | `api_enabled` | off | on / off | API | Master switch for selected feeds without Basic Auth. |
| Allowed networks | `api_allowed_subnets` | empty | comma-separated IPv4 networks | API | Empty allows all clients. Use network addresses such as `192.168.1.0/24`. IPv6 clients cannot match a configured list. |
| Feed enabled | `api_<feed>_enabled` | vessel and signalk only | on / off | API access | [Feed list and upgrade notes](api.md#enabling-the-api). Other keys use locations, devices, positions, measurements, sentences, events and metrics. |
| Feed networks | `api_<feed>_subnets` | empty | comma-separated IPv4 networks | API access | Empty inherits the global list. A configured list further limits access. |
| Logging enabled | `logging_enabled` | on | on / off | Logging | When off, devices stay connected and live values update, but no sentence or position history is written. |
| Store every sentence | `store_sentences` | on | on / off | Logging | Keep each received sentence with its parsed fields. Turn off to keep only positions and live values. |
| Store sentences with bad checksums | `store_invalid` | off | on / off | Logging | Bad checksums usually mean line noise or a wiring fault. |
| Position sample interval | `position_interval_s` | 30 | 1 to 86400 s | Logging | Seconds between stored positions for each device. |
| Keep sentences for | `sentence_retention_hours` | 1 | 0 to 876000 hours | Storage | Older sentences are deleted. 0 = keep forever. |
| Keep positions for | `position_retention_days` | 0 | 0 to 36500 days | Storage | Older positions are deleted. 0 = keep forever. |
| Maximum database size | `max_db_size_mb` | 1024 | 0 to 100000 MB | Storage | When exceeded, the oldest sentences are deleted first, then measurements, then positions. 0 = no limit. |
| Automatic pruning and size limit | `auto_maintenance` | on | on / off | Maintenance | Apply the retention and size settings on a schedule. |
| Maintenance check interval | `maintenance_interval_min` | 5 | 1 to 10080 min | Maintenance | - |
| Automatic backups | `auto_backup` | on | on / off | Maintenance | Take a consistent database backup on a schedule. |
| Backup interval | `backup_interval_h` | 24 | 1 to 8760 h | Maintenance | - |
| Backups to keep | `backup_keep` | 14 | 1 to 1000 | Maintenance | Older backups beyond this count are deleted. |
| Connect timeout | `connect_timeout_s` | 5 | 1 to 60 s | Connection | - |
| Reconnect after silence of | `idle_timeout_s` | 60 | 5 to 3600 s | Connection | Reconnect if a device sends nothing for this long. |
| Show device as silent after | `stale_after_s` | 30 | 1 to 3600 s | Connection | - |
| Display timezone | `display_tz` | UTC | text | Display | IANA name, for example Europe/London. Data is always stored in UTC. |
| Advertise positions on the LAN | `relay_enabled` | off | on / off | LAN relay | Serves the chosen device's sentences on a TCP port and advertises them over mDNS as _nmea-0183._tcp. Anyone on the local network can read them, including position. Off by default. |
| Source device | `relay_device_id` | None | a device, or None | LAN relay | The device whose valid sentences are relayed. Choose none to disable. |
| TCP port | `relay_port` | 10110 | 1 to 65535 | LAN relay | The port clients connect to. 10110 is the conventional NMEA port. |
| Advertise over mDNS | `relay_advertise` | on | on / off | LAN relay | Lets Linux (GeoClue, Gnome Maps), Mac and other clients find the relay without typing an address. |
| Advertised name | `relay_name` | nmealog | text | LAN relay | Shown to clients browsing for NMEA services. |

Notes:

- **Retention** and **size cap** are applied by the automatic maintenance job. The manual buttons on the Maintenance page apply the same rules immediately.
- **Size cap** deletes the oldest sentences first, then measurements, then positions, until the database file is under the limit. Free pages are then returned to the disk.
- **LAN relay** settings take effect when the collector notices the change (within a few seconds). Changing the port or advertise option restarts the relay. Changing only the source device does not.


## Vessel and instruments

Set the optional name, MMSI, seven-digit IMO number, VHF callsign, overall length and beam in metres. The database supplies a stable UUID. Devices lists the numeric source IDs.

Each source group (`position`, `heading`, `motion`, `depth`, `wind`, `environment`) has a `priority_` and `timeout_` setting. Leave priority blank to use ascending device IDs. Enter `2,1` to prefer device 2, then 1, then other eligible devices. Use `!2` to require device 2 exclusively. Selection takes place per measurement. GPS diagnostics follow the selected receiver when available. Loss of validity, expiry or disconnection triggers fallback. A higher-priority source must recover for 30 seconds before automatic return. Enable **Follow selected GPS** for the raw relay to follow this selection.

## History and monitoring

- `measurement_retention_days` defaults to 30. Zero removes the age limit. Instrument readings use the position sampling interval. Pausing logging leaves live data and operational events enabled.
- `event_retention_days` defaults to 90 with a 50,000-event maintenance ceiling.
- `underway_kn` defaults to 1 knot. Time and average speed use the preceding recorded speed for each interval. Distance uses great-circle segments. Gaps over three intervals are excluded. Availability, disconnects and error percentages are sampled estimates. Short outages may only appear in Events.
- Check **Events** for recent transitions. The checksum warning threshold is at least five invalid sentences and over 5% invalid in a minute. Set `webhook` to an HTTP(S) URL, `severity` to info, warning (default) or error, and optional comma-separated `categories` such as `connection,fix,storage,maintenance,overload`. Blank URL disables delivery. See [operations](operations.md) for deployment details.

## Map and discovery

Use `map_mode` values `osm` (default), `none`, `mbtiles` or `xyz`. Set `tiles` to a complete URL such as `http://tiles.local/{z}/{x}/{y}.png` for XYZ mode. Supply the tile provider's required attribution when deploying third-party tiles. Set `sk_url` to the reachable server origin and enable `sk_advertise` for optional Signal K LAN discovery.
