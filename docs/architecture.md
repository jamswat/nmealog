# Architecture

## Processes

- **Collector** (`python -m nmealog collector`). One manager thread and one thread per enabled device. Each device thread holds one TCP connection to its terminal server. The manager reloads devices and settings every 2 seconds, starts and stops device threads to match, runs the LAN relay if enabled, writes a heartbeat every 10 seconds, and runs the automatic maintenance and backup schedule.
- **Web** (gunicorn, one worker with threads). Server-rendered HTML, the map and versioned read-only APIs, and manual maintenance actions. Each request opens its own SQLite connection.

The two processes share only the SQLite database file (WAL mode) and the backups directory. The web UI never talks to the collector directly; it changes the database, and the collector picks the change up.

## Data flow

```
terminal server :4001 ──TCP──► device thread ──parse──► batch (1 s)
                                    │                      │
                                    │                      ├─► sentences (raw + parsed fields JSON)
                                    │                      ├─► positions (valid fixes, every N s)
                                    │                      ├─► latest (last value per sentence + field)
                                    │                      └─► device_status (counters, GPS time)
                                    └─► LAN relay (optional) ──TCP :10110 / mDNS
```

Each device thread:

- reads bytes with a 1-second timeout, so it can notice shutdown and idle time;
- splits lines on `\n`, drops any line over 512 bytes (NMEA sentences are at most 82 characters);
- validates the checksum; a bad checksum is counted and not used for positions or live values;
- parses with pynmea2 for known talker sentences, and falls back to generic field names (`field_0`, ...) for anything else, including proprietary `$P...` and AIS `!...` sentences (THS uses named fallback fields);
- takes a position only from a valid fix (GGA quality > 0, GNS mode indicator not N, RMC or GLL status A), rejects latitude and longitude out of range, and rejects exactly 0,0;
- fills a missing position speed/course from a fresh VTG or RMC sentence (up to 10 seconds old);
- writes in batches in one transaction every second, to limit fsyncs. A single writer retries transient SQLite failures. During slow writes and retries it drops the oldest whole waiting batches until both waiting history rows and waiting jobs are at most 20,000 each. The job limit also bounds status-only traffic. Maintenance counts waiting sentence and position rows plus the batch in flight. Dropped rows leave the count immediately.

Reconnection uses exponential backoff from 1 s up to 60 s. A device that sends nothing for `idle_timeout_s` is reconnected. A device that closes the connection is reconnected after 1 s.

## Database

Schema version 2, created on first start. `auto_vacuum=INCREMENTAL` is set on new files, so space can be reclaimed without a full VACUUM.

| Table | Contents | Key indexes |
|---|---|---|
| `meta` | schema version, heartbeat, last maintenance and backup times | primary key |
| `settings` | one row per setting (JSON value) | primary key |
| `devices` | name, host, port, enabled, notes | unique name |
| `device_status` | state, last seen, last error, counts, bytes received, GPS time, clock offset | primary key device |
| `sentences` | received time (UTC epoch), talker, sentence type, checksum result, raw text, parsed fields as JSON | time; device + type + time |
| `fixes` | last validated live fix and validity per instrument | device |
| `measurements` | sampled values, connection and error counters | time |
| `events` | timestamp, severity, category, device and details | time |
| `positions` | received time, latitude, longitude, source, fix quality, speed, course, satellites, HDOP | time |
| `latest` | last value per device, sentence type and field | primary key (WITHOUT ROWID) |
| `maintenance_log` | who changed what, when | none |

Times are stored as UTC epoch seconds. Display uses the timezone in settings.

## Retention and size cap

The collector checks sentence age every minute when automatic maintenance is enabled. Full maintenance runs every five minutes by default. It prunes expired records and enforces the cap in chunks of up to 5,000 rows, removing sentences first, then measurements, then positions. The cap uses allocated SQLite pages less reusable free pages. WAL frames blocked by readers, backups and offline tiles can increase total disk consumption beyond this limit.

The device writer updates the latest fix in the same transaction as the live fields, independently of historical sampling. The manager evaluates source selection every two seconds and persists changes and recovery timers. Web requests reuse the selector. The manager records operational events and samples instrument values. A separate bounded queue handles outgoing webhooks.

## Maintenance actions

All actions from the Maintenance page run in the web process, except the scheduled ones, which run in the collector. Restore uses the SQLite backup API to copy the uploaded or chosen file into the live database, and the collector refreshes its workers. Restore pins a private hard link to the source before validation and safety backup creation. Retention can then unlink the original name safely. SQLite opens the source read-only. Backup publication and pruning share an advisory file lock across processes. The backup volume must support hard links and file locking.

## Web security

- On first start the web app opens setup until an administrator name and Werkzeug password hash are stored in the database. HTTP Basic Auth protects the management UI. Health and static assets are public. The versioned APIs have separate IP controls.
- `NMEALOG_PASSWORD_HASH` overrides database credentials and requires `NMEALOG_USER` at startup. The password page explains the override. `NMEALOG_ALLOW_NO_AUTH` explicitly disables UI authentication.
- Every POST requires a CSRF token from the session cookie. The session key is generated once and stored in the data volume with mode 0600.
- Destructive actions need a typed confirmation (`DELETE`, `RESTORE`).
- Backup names are checked against a fixed pattern, so downloads and deletes cannot reach outside the backups directory.
- Uploads are capped at 2 GiB.
- Device hosts are validated as IPv4 addresses or host names; ports as 1 to 65535.

## Vendored front-end code

- `static/leaflet.js` and `static/leaflet.css`: Leaflet 1.9.4, copied from unpkg. Update by replacing both files.
- `static/map.js`: the map page script. It builds popups with `textContent`, not HTML, so position data cannot inject markup.

## Tests

Run `python3 -m pytest --collect-only -q` for the current test count.

- `test_nmea.py`: checksums, typed and generic parsing, position rules, the captured live GPS file (`tests/fixtures/live_gps_gbaships.nmea`).
- `test_settings.py`: defaults, validation, storage, logging of changes.
- `test_maintenance.py`: retention, size cap (oldest first), clearing a device, backups and their retention, restore, rejection of bad files, growth estimate.
- `test_collector.py`: a local simulator, writer overload and recovery, parsing and storage, disabled devices, paused logging, reconnects, unreachable devices, relay forwarding, and a guard against method names that clash with `threading.Thread` internals.
- `test_relay.py`: fan-out to several clients, removal of disconnected clients, port conflicts, advertising.
- `test_web.py`: auth, CSRF, validation, device and settings changes, maintenance actions, backup download and restore, CSV export, map and API, the device test page.
- `test_api.py` and `test_signalk.py` cover API restrictions, conditional requests, GeoJSON validation and vessel selection.
- Run the [Compose smoke test](operations.md#compose-smoke-test) separately to exercise the container deployment.
