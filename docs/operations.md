# Run and maintain nmealog

For a new installation, start with the [Docker quick start](../README.md#get-started-with-docker). If you have a v1 database, back it up before starting the new services.

## Upgrading from v1

**The upgrade replaces four settings even if you customised them.** It sets the database cap to 1 GiB, raw sentence retention to one hour, the position interval to 30 seconds and the position age limit to unlimited. Automatic cleanup can remove older raw history immediately.

1. Download a backup, then stop both old services. Keep the data volume. Allow space for a full recovery copy, normal backups, SQLite’s write-ahead log and restore staging.
2. Run `docker compose up -d --build`. The services coordinate the migration. Before changing the database, nmealog saves a validated copy under `/data/recovery`. If this fails, resolve the reported problem before retrying.
3. Check **Dashboard** for device activity, review **Settings → Recording** and verify your [API clients and feed permissions](api.md#enabling-the-api). Copy the recovery files off the host with `docker compose cp collector:/data/recovery ./recovery`.

To roll back, stop both services and restore your original v1 backup into a clean v1 volume. Never run v1 against the upgraded database.

## Deployment with Docker

Compose runs the collector on the host network so it can reach instruments and advertise services on the LAN. The web container listens through `127.0.0.1:8090` on the host. Both share the `nmealog-data` volume.

**Keep the volume.** `docker compose down` preserves it. Adding `-v` deletes the database and backups.

The first visit creates an administrator account. Complete setup before allowing other people to reach the site. To override the database login, generate a password hash after building the image.

```sh
docker compose run --rm --no-deps --entrypoint python web -m nmealog hash-password
```

Put the result in `.env`. Single quotes preserve the dollar signs in the hash.

```dotenv
NMEALOG_USER=admin
NMEALOG_PASSWORD_HASH='scrypt:...'
```

This override disables password changes through the website. Remove both variables to use the database login again. See [.env.example](../.env.example) for port, map directory and cookie settings. Run `docker compose up -d` after changing the environment.

### Without Docker

From the repository root, using Python 3.13 as in the Docker image, run

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
export NMEALOG_DATA_DIR=./data
python -m nmealog collector &
gunicorn --bind 127.0.0.1:8000 --workers 1 --threads 8 "nmealog.web:create_app()"
```

Open `http://127.0.0.1:8000`. Keep both processes running. Each open WebSocket uses a web thread.

## nginx

For access from a tablet or another computer, put a reverse proxy in front of the loopback port. This example serves nmealog at the root of a dedicated HTTPS site, so clients can discover Signal K at `/signalk`. Set `NMEALOG_SECURE_COOKIES=1` when using HTTPS.

```nginx
# Inside the HTTPS server block
location / {
    proxy_pass http://127.0.0.1:8090;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-Host $http_host;
    proxy_set_header X-Forwarded-Prefix "";
    client_max_body_size 2048m;
    proxy_read_timeout 300s;
}
```

For the UI under `/nmealog/` instead, use `location /nmealog/`, end `proxy_pass` with `/` to strip the prefix and set `X-Forwarded-Prefix` to `/nmealog`.

Compose assumes one trusted proxy and defaults `NMEALOG_TRUST_PROXY` to `1`. Standalone installs default to `0`. Trust forwarded headers only when the proxy overwrites them and clients cannot reach the backend directly. For direct access, set the value to `0`. Keep this service on a trusted network. The web login, [API permissions](api.md#enabling-the-api) and [raw relay](lan-relay.md) have different access rules.

## Backups and restore

In **Settings → Automatic maintenance**, automatic backups default to every 24 hours with 14 copies kept. The interval accepts 1–8,760 hours and the count accepts 1–1,000. Backups and cleanup run on independent schedules.

- **Make a copy.** In **Maintenance → Backups**, click **Create backup now**, then **Download**. Keep a copy off the boat’s computer. Each file includes settings, stored credentials and all history present at backup time.
- **Restore a copy.** Type `RESTORE` next to a saved backup or use **Restore from file**. nmealog backs up the current state first, migrates v1 copies privately and rejects unsupported versions. Check device connections and access settings after restore. Live readings resume as new data arrives.
- **Handle large files.** Uploads are limited to 2 GiB including form overhead. Larger files can go directly into `/data/backups` with a name like `nmealog-20260401-120000.sqlite3`. To copy an existing backup directory to the host, run `docker compose cp collector:/data/backups ./saved-backups`.

## Retention, the size cap and disk space

With automatic maintenance on, nmealog checks raw sentence age every minute. Full cleanup runs every 30 minutes by default, configurable from 1 to 10,080 minutes. It applies the [age limits](settings.md#recording), then deletes the oldest raw sentences, instrument samples and finally positions until the live data fits.

The cap counts occupied SQLite pages. Backups, recovery copies, offline maps and the write-ahead log need extra space. Fourteen full backups of a 1 GiB database can use about 14 GiB on their own. The dashboard warns below 1 GiB free.

Use **Reclaim free space** after a large deletion. A full **Vacuum** rebuilds the database and needs roughly another database’s worth of free space.

## Growth estimate

Open **Maintenance → Performance and growth estimates** after at least an hour of logging. The estimate uses up to 24 hours of recent data, including indexes where SQLite supports `dbstat`. Adding a receiver or changing the logging interval changes the estimate. The time to fill the remaining space assumes no pruning.

Watch the write queue during busy periods. A brief backlog is normal. If it keeps growing, look for slow storage or write errors. Above 20,000 waiting history rows or batches, the collector drops the oldest waiting batches.

## Health and troubleshooting

```sh
docker compose ps
docker compose logs --tail 100 collector
curl http://127.0.0.1:8090/health
```

The health URL checks database access. The collector reports its own heartbeat every ten seconds. Check **Dashboard** and **Events** for recent problems.

| What you see | What to check |
|---|---|
| Port already allocated | Set `NMEALOG_WEB_PORT` to a free port and update your proxy. |
| Connection failed | Check the instrument’s address and port. **Devices → Test connection** opens a second connection from the web container. Some instruments only accept one client. |
| Bytes arrive but no valid sentences | Inspect a raw line. Check the serial baud rate and whether the device sends NMEA 0183 text or binary data. |
| Connected but no position | Check for a valid fix, a fixed source selection or an expired reading. The simulator starts without a fix. |
| Clock warning | GPS time and server time differ by more than five seconds. Check time synchronisation. |
| Blank map | Check **History → Track** for recorded points, then check the [map background](settings.md#maps). |
| Login fails after a restore | Check the credentials from the restored database and any environment overrides. |
| API returns 403 or 404 | Check both [network lists and feed switches](api.md#enabling-the-api). Verify the proxy passes the client address. |

For a disposable installation test, see the [Compose smoke test](architecture.md#tests).
