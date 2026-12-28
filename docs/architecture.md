# How nmealog works

Two processes share a SQLite database in WAL mode. The **collector** owns the instrument connections. The **web** process serves the UI and APIs through Gunicorn. Saving a setting writes it to SQLite. The collector reads changes every two seconds.

## Follow a reading

1. Each enabled device has a worker thread and a TCP connection. The worker splits input into lines, drops lines over 512 bytes and checks the checksum. It retries failed connections with backoff up to 60 seconds.
2. `nmea.py` uses pynmea2 for known sentences. `fields.py` adds names for repeated groups and uses [pynmeagps](https://pypi.org/project/pynmeagps/) definitions for additional standard and proprietary messages. Unrecognised columns keep numbered keys. Bad checksums count as errors and never update live readings. The optional [LAN relay](lan-relay.md) receives valid lines before they reach the database.
3. Workers submit batches about once a second. A single writer commits each batch in one transaction, including live fields and fixes. It retries transient SQLite errors and bounds the backlog by dropping whole waiting batches. See [write queue behaviour](operations.md#growth-estimate).
4. `marine.py` converts compound readings using fields from the same observation. `signalk.py` checks validity, connection state and expiry for each reading. The manager saves selection changes and recovery timers. The dashboard, native JSON, Signal K and monitoring all use this selection logic.
5. The manager samples instruments, records events and runs scheduled maintenance. Separate workers handle webhook delivery and optional Signal K forwarding. Web requests handle manual maintenance.

A valid GGA, GNS, RMC or GLL fix can update live position between recorded track points. The collector rejects out-of-range coordinates and the exact pair `0,0`. It can fill missing speed or course from VTG or RMC data up to ten seconds old. A fresh combined GN solution takes priority over individual constellations.

## Database

Schema version 2 uses UTC epoch seconds. The configured display timezone affects the UI. New databases use incremental vacuum to return unused pages to disk.

| Tables | What they keep |
|---|---|
| `devices`, `device_status` | Connection settings, state, counters, last error, GPS time and clock offset |
| `latest`, `fixes` | Last fields per device and sentence, and the most recent fix with its validity flag |
| `sentences` | Individual lines, checksums, talker and parsed fields |
| `positions` | Sampled track points with course, speed and fix details |
| `measurements` | Numeric samples, status counters, original observation times and optional Signal K snapshot data |
| `events`, `maintenance_log` | Operational changes, settings edits and maintenance actions |
| `settings`, `meta` | Runtime options, vessel UUID, source selection, schema version, collector heartbeat and job timestamps |

Pruning history leaves the latest readings intact. A reconnect requires fresh input before previous values can appear as live. See [recording settings](settings.md#recording) and [storage limits](operations.md#retention-the-size-cap-and-disk-space).

## Web and recovery

The UI uses server-rendered Flask templates and plain JavaScript. Leaflet 1.9.4 is bundled locally. Update its CSS and JavaScript together. The dashboard polls every two seconds. Signal K WebSockets release the database read transaction before waiting on a client.

HTTP Basic Auth protects the management pages after setup. POST requests require a session CSRF token. The session key lives in the data volume with mode 0600. Static assets and health checks are public. The [read-only APIs](api.md#enabling-the-api) have their own network rules.

Backups use SQLite’s online backup API. Backup publication and pruning share an advisory file lock. Restore keeps a private hard link to the source during validation and safety backup creation, so the file survives pruning. The backup volume must support both file locking and hard links. See [restore instructions](operations.md#backups-and-restore).

## Tests

From the repository root, use a Python environment with local socket access.

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements-dev.txt
python -m pytest -q
```

The suite covers parsing, simulated receivers, failover, storage, recovery, permissions, forwarding and the web UI. The [validation fixtures](../tests/fixtures/README.md) include Signal K 1.8.4 and GPX schemas. For an accelerated four-device run, use `python -m pytest -q tests/test_load.py`.

### Compose smoke test

Run `python tests/compose_smoke.py` with Docker Compose and free loopback ports 18090, 4001 and 14001. It builds an isolated stack, migrates a legacy database, subscribes over WebSocket, stops the primary GPS to check failover and restores a backup. It recreates containers to check persistence and removes the test stack and volume on exit. Set `SMOKE_IMAGE` to reuse a local image.

Check proxy headers, multicast discovery and sustained receiver traffic separately on the deployment network.
