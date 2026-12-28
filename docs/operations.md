# Operations

## Deployment with Docker

```sh
cd nmealog
docker compose build
```

On first load you will be prompted to create an administrator username and password through the web UI. No environment variables are required.

Optionally create `.env` (do not commit it; it is in `.gitignore`) to set the web port or enable secure cookies:

```sh
NMEALOG_SECURE_COOKIES=1        # when served over HTTPS through nginx
NMEALOG_WEB_PORT=8090           # optional; default 8090
```

To pre-configure credentials via environment variables instead of the web setup (for automation), set these in `.env`:

```sh
NMEALOG_PASSWORD_HASH='scrypt:...'
NMEALOG_USER=admin
```

Generate a password hash with:
```sh
docker compose run --rm --no-deps --entrypoint python web -m nmealog hash-password
```
The hash contains `$`, so keep single quotes when you put it in `.env`.

Start:

```sh
docker compose up -d
docker compose ps                  # both services should show "healthy"
docker compose logs -f collector
```

The services:

| Service | What it runs | Network |
|---|---|---|
| `collector` | device connections, parsing, storage, LAN relay, backups | host (needed for LAN access and mDNS) |
| `web` | the web UI, through gunicorn | bridge, published on `127.0.0.1:${NMEALOG_WEB_PORT}` |
| `simulator` | optional fake NMEA source (`--profile sim`) | bridge |

Both services share the `nmealog-data` volume. `docker compose down` keeps it; `docker compose down -v` deletes all data, including backups.

Port 8080 is a common clash. If `docker compose up` reports *port is already allocated*, set `NMEALOG_WEB_PORT` to a free port.

### Without Docker

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
export NMEALOG_DATA_DIR=./data
python -m nmealog collector &
gunicorn -b 127.0.0.1:8000 "nmealog.web:create_app()"
```

On first load the web UI will prompt you to create an administrator account. To pre-configure credentials via environment variables instead, add `NMEALOG_PASSWORD_HASH` and `NMEALOG_USER` to the `export` line (see above for how to generate the hash).

## nginx

The web container listens only on localhost. nginx provides HTTPS and the public address, with its own Basic auth (use the same password so the browser asks once):

```nginx
location /nmealog/ {
    auth_basic "nmealog";
    auth_basic_user_file /etc/nginx/htpasswd-nmealog;
    proxy_pass http://127.0.0.1:8090/;      # trailing slash strips /nmealog/
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-Host $host;
    proxy_set_header X-Forwarded-Prefix /nmealog;
    client_max_body_size 2048m;              # backup uploads
    proxy_read_timeout 300s;                # vacuum and integrity checks
}
```

Create the password file with `htpasswd -c /etc/nginx/htpasswd-nmealog admin`.

Security notes:

- The app trusts `X-Forwarded-*` headers, which is only safe while port 8090 is bound to localhost. Do not publish it.
- Do not expose `/health` or `/api/positions` to the internet. The internal map and dashboard endpoints require the web login. Versioned APIs and Signal K discovery have separate IP controls.
- Default map tiles come from `tile.openstreetmap.org`, so browsers need internet access for the background map. The positions themselves stay on the server.

## Backups and restore

Backups are SQLite files made with the online backup API, so they are consistent even while the collector writes. They are stored in `/data/backups` (in the volume) as `nmealog-YYYYMMDD-HHMMSS.sqlite3`.

- **Automatic:** controlled by *Automatic backups*, *Backup interval* and *Backups to keep*.
- **Manual:** Maintenance → Create backup now.
- **Download:** Maintenance → Backups → Download. Keep a copy off the ship's computer.
- **Restore:** type `RESTORE` next to the backup and press Restore. The current state is backed up first (the new backup appears in the list). Schema 1 backups are migrated privately before restore. Unsupported versions are refused.
- **Restore from upload:** Maintenance → Restore from file.

To copy the database off the host without the UI:

```sh
docker compose exec collector python -c "import sqlite3; s=sqlite3.connect('/data/nmealog.sqlite3'); d=sqlite3.connect('/data/copy.sqlite3'); s.backup(d); d.close()"
docker cp nmealog-collector-1:/data/copy.sqlite3 .
```

## Retention, the size cap and disk space

- Sentences and positions older than their retention period are deleted by the automatic maintenance job (default every 5 minutes, with a separate minute check for sentences).
- The size cap deletes the oldest sentences, then instrument samples, then the oldest positions, when the database file exceeds the limit.
- Deleted pages are returned to the disk with `incremental_vacuum`, which does not lock the database. A full VACUUM is only needed to shrink the file after large deletions in older databases, and it needs free disk space about equal to the database size.
- Check disk space on the Maintenance page. The status page warns below 1 GB free.

## Performance

The **Performance** section near the top of the Maintenance page shows whether the collector is keeping up with the incoming NMEA stream, as measured by the single database writer in the collector process:

- **Sentences and positions per second** over the last 60 seconds, and **bytes per second** received from the devices.
- **Rows waiting to be written** — the writer's backlog. It should hover near zero. If it stays above zero the collector cannot write fast enough, and at 20 000 pending rows the oldest data is dropped (the page warns when this happens).
- **Write time** (average and worst flush in milliseconds) and how many rows were written since the collector started.

The metrics come from the collector's 10-second heartbeat, so they are read-only and add no query load. If the collector is not running, the page says so and shows no fresh numbers.

## Growth estimate

The Maintenance page projects how fast the database grows:

1. It counts the rows written in the last 24 hours (or since the first row if that is shorter). It needs at least one hour of data.
2. It works out rows per day for sentences, measurements and positions.
3. It works out bytes per row from the database itself, using the `dbstat` virtual table, which measures each table and its indexes. If the SQLite build lacks `dbstat`, it falls back to an estimate based on the average sentence length plus fixed overhead, and says so.
4. Growth per day is rows per day times bytes per row. Steady-state size is growth per day times the retention period. If a table has no retention, its steady state is shown as unbounded.
5. Against the size cap it shows the number of days until the cap is reached, or, if the cap is already reached, how many days of data are kept once it is.

The estimate uses the recent rate, so it changes when the ship's activity or the number of devices changes. Logging paused means the sentence rate is zero and the estimate reflects that.

## Health and troubleshooting

| Symptom | Where to look |
|---|---|
| "The collector is not running" | `docker compose logs collector`; the collector writes a heartbeat every 10 s |
| Device says *connect failed* | Terminal server reachable? Port right? Use **Test connection** on the device |
| Device says *sent N bytes but no valid NMEA* | Output format or baud rate on the device, or binary output (see the notes in the README) |
| Clock warning | GPS time differs from the server clock by more than 5 s; check NTP on the server |
| Relay "cannot listen" | Another process uses the port (`ss -ltnp`) |
| Relay advertised but clients do not see it | Multicast blocked on the network (some Wi-Fi APs), or the collector is not on host networking |
| Map is blank | Browser cannot reach tile.openstreetmap.org; positions list still shows in the status line |
| Every login fails | Credentials created through the web UI were forgotten (the database was replaced); or if using env vars, the password hash in `.env` was not single-quoted, so compose replaced the `$` parts |

Health endpoint: `GET /health` returns `{"ok": true}` when the database is readable. The Docker healthchecks run `python -m nmealog healthcheck collector` and `healthcheck web`.


## Compose smoke test

From the repository root run `python3 tests/compose_smoke.py` with Docker Compose, Python requests and free loopback ports 18090, 4001 and 14001. This builds a separate image, starts the simulator profile in a unique project, exercises schema migration, creates an administrator and two receivers, stops the primary to verify failover, checks web health, position ingestion and collector heartbeat, then tests backup and restore. It recreates the containers to check persistence and removes the test containers and volume on exit. Set `SMOKE_IMAGE` to use an existing local image.

Verify nginx forwarding, LAN and mDNS interoperability, and sustained load separately in the deployment environment.


## Upgrading from v1

1. Download an independent backup and stop both v1 services before starting v2. Keep the data volume. Allow free space for a full recovery copy plus normal backups, WAL growth and restore staging.
2. Run `docker compose up -d --build`. The two services serialize schema upgrades. A validated copy is saved under `/data/recovery` before modifying a v1 database. If backup creation or validation fails, resolve the reported problem before retrying.
3. Migration **overwrites custom values** for the size cap (1,024 MiB), raw retention (one hour), position history interval (30 seconds) and position age limit (unlimited). Automatic maintenance can remove existing raw history immediately. Other settings are preserved. Changes after migration survive restarts.
4. Verify the heartbeat, device states, preferred sources and [updated API clients](api.md). Download the recovery file from the volume with `docker compose cp collector:/data/recovery ./recovery`. Roll back by stopping both services and using the v1 backup in a separate clean v1 volume. Never run v1 against an upgraded database.

Backups include the raw history present when created, credentials and settings. Protect them accordingly. They age out according to backup count independently of live retention. The default 14 snapshots may require about 14 GiB at the default cap, plus recovery copies. Uploads are limited to 2 GiB including form overhead. Larger snapshots can be placed directly in the backup directory with a valid backup filename. Restore resets live feeds until new data arrives.

## Offline use and notifications

Put a licensed raster `map.mbtiles` in `./maps` or set `NMEALOG_MAP_DIR` to a directory readable by the web container. Compose mounts the directory read-only at `/data/maps`. For native installations use `maps/map.mbtiles` under the data directory. PNG, JPEG and WebP tiles use TMS row order. Choose **mbtiles** in Settings. Choose **none** for track-only operation. No automatic tile downloading is performed.

Webhook payloads include `vessel`, `id`, `timestamp`, `device`, `category`, `severity` and `message`. Use a trusted HTTPS destination when sending sensitive information. Configure the optional bearer credential through `NMEALOG_WEBHOOK_TOKEN` and recreate both services. Anyone able to change the destination can direct that token to another receiver. URLs are stored in the database, backups and settings log. Never embed credentials in URLs. Use **Events → Test webhook**. Delivery is best effort with three attempts, a four-second timeout and a 100-item memory queue. Shutdown or sustained failure can lose pending notifications. Monitor the local log independently.

For a repeatable accelerated four-device check run `python3 -m pytest -q tests/test_load.py`. The simulator also accepts `--no-fix-for` and `--no-fix-every` in simulated seconds. Use zero for the latter to disable fix outages. Test actual receiver timing, nginx forwarding, multicast discovery and prolonged load on your own network.
