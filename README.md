# nmealog

nmealog records NMEA 0183 instruments connected through TCP, combines them into a single vessel dashboard and keeps a local SQLite history. It can publish live positions and instrument readings through read-only Signal K 1.8.4 REST, GeoJSON, JSON and a LAN relay.

**Upgrading from v1?** Read the [upgrade guide](docs/operations.md#upgrading-from-v1) first. Migration overwrites four storage settings, including custom values. With automatic maintenance enabled, raw sentences older than one hour will be pruned.

<img width="1460" height="658" alt="image" src="https://github.com/user-attachments/assets/c731728a-8cd8-44f8-866e-13f6bba6fabc" />

## Features

- **Dashboard** shows fresh readings, selected sources and fallback status. Use Settings to configure priorities or lock a source.
- **Analysis** shows historical graphs, distance, speed and instrument availability. Export GPX or CSV and view tracks offline with a local raster map.
- **Events** records outages, recovery, source changes and storage problems. Optional HTTP webhooks forward selected alerts.

- **Collection:** one persistent connection per device, with reconnect and backoff. Checksums are checked. Known sentences are parsed in full (GGA, GNS, RMC, GLL, VTG, GSA, GSV, ZDA, HDT, THS, HDG, HDM, ROT, DBT, DPT, MWV, MDA, DTM and more); unknown and proprietary sentences are kept with generic field names.
- **Storage:** every sentence with its parsed fields, positions from valid fixes at a set interval, and the latest value of every field per device.
- **Retention and size cap:** keep one hour of raw sentences and 30 days of instrument samples. Positions are recorded every 30 seconds with no age limit. The default 1 GiB cap prioritises position history.
- **Web UI:** status, track table, [map](docs/operations.md) (OpenStreetMap), sentence browser, device management with a connection test, settings, maintenance.
- **Maintenance:** prune, size cap, reclaim, checkpoint, optimize, integrity check, vacuum, delete by date, scheduled and manual backups, download, restore, activity log, and a [growth estimate](docs/operations.md#growth-estimate) with days until the size cap.
- **LAN relay:** optional. Re-serves one device's sentences on TCP port 10110 and advertises them over mDNS as `_nmea-0183._tcp`, so GeoClue, and some and similar clients pick up the position. **Off by default**, because it publishes the position to the whole network. See [docs/lan-relay.md](docs/lan-relay.md).
- **Runtime settings** are editable in the UI and take effect without a restart. Deployment options and optional login overrides come from the environment. See [docs/settings.md](docs/settings.md).
<img width="1202" height="918" alt="image" src="https://github.com/user-attachments/assets/38108b63-7a25-4eb3-986c-16d3088e03b7" />
<img width="1134" height="611" alt="image" src="https://github.com/user-attachments/assets/e67524cb-7bf8-467e-9fd0-fbfe2ed9688a" />

## Documentation

| Document | For |
|---|---|
| [docs/operations.md](docs/operations.md) | deploying with Docker, nginx, backups and restore, retention and disk space, troubleshooting |
| [docs/settings.md](docs/settings.md) | every setting, its default and its limits |
| [docs/lan-relay.md](docs/lan-relay.md) | the `_nmea-0183._tcp` relay, its security, and how to test it |
| [docs/api.md](docs/api.md) | Signal K, vessel and device readings, tracks, samples, raw sentences, events and metrics |
| [docs/architecture.md](docs/architecture.md) | processes, data flow, schema, retention algorithm, security, tests |

## Quick start (Docker)

```sh
cd nmealog
docker compose build
docker compose up -d
```

Open `http://127.0.0.1:8090` (or put nginx, or your reverse proxy of choice in front; see [operations](docs/operations.md#nginx)).

On first load you will be prompted to create an administrator username and password. Once set, you will need to sign in with those credentials on every visit.

In **Devices**, add the GPS, gyro, etc. Use **Test connection** on each one first to see the raw lines it sends.

To try the system without a ship ;) - run `docker compose --profile sim up -d` and add a device with host `127.0.0.1`, port `4001`. The simulator publishes this port on host loopback and starts with about 30 seconds without a GPS fix. The web container has its own loopback, so check collector status for this device.

## Local development

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
pytest
```

Layout:

```
nmealog/
  nmealog/        application code
    collector.py  device connections, parsing, batched writes, manager
    relay.py      LAN relay and mDNS advertising
    nmea.py       checksums, pynmea2 parsing, generic fallback
    maintenance.py retention, size cap, backups, restore, growth estimate
    settings.py   setting definitions, validation, storage
    web.py        Flask app: auth, CSRF, pages, JSON API
    simulator.py  NMEA TCP simulator for testing
    templates/ static/
  tests/          pytest suite and a captured live GPS sample
  docs/           documentation
  Dockerfile, docker-compose.yml, requirements*.txt
```

