# API Reference

Start with `GET /api/v1/vessel` for current readings from the selected instruments. Use `GET /api/v1/` to list native routes. The alpha JSON contract changed in place. Clients using the old `values` or position arrays must switch to `measurements` and `items`. Signal K retains its own standard format.

## Enabling the API

The API bypasses Basic Auth and starts **off**. In Settings → API, set **Allowed networks** before turning on **Enable read-only API**. A blank global list permits any reachable client. Use comma-separated IPv4 networks, such as `192.168.10.0/24,10.8.0.0/24`.

Under **API access**, select each feed to share. Leave its network field blank to inherit the global list. A client must match **both lists** when a feed has its own restriction. Save to apply the policy to the next HTTP request. This affects the public API independently of logging, the authenticated UI and the TCP relay.

| Feed | Routes under /api/v1/ unless absolute | Default with API on |
|---|---|---|
| Live vessel | `vessel`, including optional stale values | On |
| Signal K | `/signalk` and the REST tree | On |
| Live locations | `current.geojson` | Off |
| Device details and readings | `devices`, `current`, `devices/{id}/current`, including host and port | Off |
| Position history | `positions`, `positions.geojson` | Off |
| Measurement history | `measurements` | Off |
| Raw sentences | `sentences` | Off |
| Event log | `events` | Off |
| System metrics | `metrics` | Off |

**Upgrading** preserves the master switch and global list. Previously enabled installations must opt back into feeds marked off. Disabled feeds return 404. An enabled feed blocked by network rules returns 403. The native index only lists routes available to the caller.

For example, set the global list to `192.168.10.0/24`. Leave Live vessel unrestricted within that network. Enable Raw sentences with `192.168.10.42/32` to let only that workstation read raw messages. For a position-only display, enable Live locations alone. Multiple feeds can include position data.

Signal K advertisement requires both API and Signal K switches. HTTP network filters cannot hide multicast announcements from other LAN listeners.

### Reverse proxy

Standalone deployments ignore forwarded headers by default. When upgrading behind nginx, set `NMEALOG_TRUST_PROXY=1` only if a single trusted proxy overwrites `X-Forwarded-For` with the client address and clients cannot connect directly. Compose defaults to 1 for the loopback binding behind nginx. Set it to 0 for direct access. See [operations](operations.md).

---

## 1. Signal K 1.8.4 REST

Use [discovery and REST traversal](https://signalk.org/specification/1.8.4/doc/rest_api.html) to read the current [full model](https://signalk.org/specification/1.8.4/doc/data_model.html). This implementation provides read-only HTTP access. It does not expose PUT, streaming, subscriptions or historical snapshots.

### Migrating clients from nmealog v1

| Request | Response |
|---|---|
| `GET /signalk` | Discovery document with server identity and `endpoints.v1.signalk-http` |
| `GET /signalk/v1/api/` | Full model with version, self, vessels and sources |
| `GET /signalk/v1/api/self` | Local context string beginning with `vessels.urn:mrn:signalk:uuid:` |
| `GET /signalk/v1/api/vessels` | Object keyed by persistent vessel URN, without the previous wrapper |
| `GET /signalk/v1/api/vessels/self` | Same vessel as the canonical URN URL, even during receiver changes |
| `GET /signalk/v1/api/sources` | Instrument metadata indexed by bus and source ID |

Append slash-separated keys to read descendants such as `vessels/self/navigation/position/value/latitude`. Missing nodes return 404. Replace old per-device URNs with the local alias. For separate receiver feeds use `/api/v1/current`. Signal K has its own feed permissions. Prefer ETag validation for subsecond changes.

### Populated Signal K paths

| NMEA source | Signal K path | Units |
|-------------|---------------|-------|
| GGA / GNS / RMC / GLL | `navigation.position.value` (latitude, longitude) | deg |
| GGA / GNS | `navigation.gnss.antennaAltitude.value` | m |
| GGA / GNS | `navigation.gnss.geoidalSeparation.value` | m |
| VTG / RMC | `navigation.speedOverGround.value` | m/s |
| VTG / RMC | `navigation.courseOverGroundTrue.value` | rad |
| GGA / GNS | `navigation.gnss.methodQuality.value` | enum (see below) |
| GGA / GNS | `navigation.gnss.satellites.value` | count |
| GGA / GNS / GSA | `navigation.gnss.horizontalDilution.value` | — |
| GSA | `navigation.gnss.positionDilution.value` | — |
| HDG | `navigation.headingCompass.value` (raw sensor reading) | rad |
| HDG + deviation | `navigation.headingMagnetic.value` (derived) | rad |
| HDG + deviation + variation | `navigation.headingTrue.value` (derived) | rad |
| HDT / THS | `navigation.headingTrue.value` | rad |
| HDM | `navigation.headingMagnetic.value` | rad |
| HDG | `navigation.magneticDeviation.value` | rad |
| HDG / RMC | `navigation.magneticVariation.value` | rad |
| ROT | `navigation.rateOfTurn.value` | rad/s |
| DBT / DPT | `environment.depth.belowTransducer.value` | m |
| MDA | `environment.outside.pressure.value` | Pa |
| MDA | `environment.outside.temperature.value` | K |
| MDA | `environment.water.temperature.value` | K |
| MDA | `environment.outside.relativeHumidity.value` | ratio |
| MDA | `environment.outside.dewPointTemperature.value` | K |
| MDA | `environment.wind.directionTrue.value` / `directionMagnetic` | rad |
| MDA | `environment.wind.speedTrue.value` | m/s |
| MWV (`R`) | `environment.wind.angleApparent.value` / `speedApparent` | rad / m/s |
| MWV (`T`) | `environment.wind.angleTrueWater.value` / `speedTrue` | rad / m/s |

Read `value`, `$source`, `timestamp`, `meta.description` and, where applicable, `meta.units`. Competing fresh measurements appear under `values`, keyed by source. The selected value follows configured priorities. NMEA 0183 measurements no longer expose synthetic NMEA 2000 PGNs.

- **Units.** All angles are radians and all speeds metres per second, as Signal K requires. Relative wind angles (`angleApparent`, `angleTrueWater`) are signed: negative to port, positive to starboard. HDG variation and deviation are signed too: East is positive and West is negative.
- **Position** comes from the latest validated live fix. Raw NMEA latitude and longitude are never published, because they are in degrees and minutes. While a combined `GN` fix is fresh, single-constellation fixes (`GP`, `GL`) are not stored, so the track does not jump between solutions.
- **Headings.** The HDG heading is the raw compass reading, published as `headingCompass`. Magnetic heading is that reading plus the signed deviation, and true heading is magnetic plus the signed variation, as the NMEA 0183 HDG notes describe. A derived value is only published when its inputs are present.
- **Freshness.** Expired measurements and disconnected sources drop out of the model. Default timeouts are 60 seconds for position and GNSS, 300 for general environment, and 30 for heading, motion, wind and depth.
- **`methodQuality`** uses the Signal K enum: `no GPS`, `GNSS Fix`, `DGNSS fix`, `Precise GNSS`, `RTK fixed integer`, `RTK float`, `Estimated (DR) mode`, `Manual input`, `Simulator mode`, `Error`.
- **Status flags.** A sentence's own status is respected. Data from an RMC with status `V` or a mode other than `A`/`D`, a VTG with mode `N`, a ROT with status `V`, or a THS with status `V` is not published. A GNS or GGA with no fix still reports `methodQuality` as `no GPS`.
- For satellites in view, request the original GSV messages with `/api/v1/sentences?sentence=GSV`.
- **GSA dilution** uses the combined `GN` solution when one is current, and the per-constellation sentence otherwise.

### Example

```sh
curl http://nmealog-host:8090/signalk/v1/api/vessels/self/navigation/position
```

```json
{
  "value": { "latitude": 50.775, "longitude": -1.295 },
  "$source": "nmealog.1",
  "timestamp": "2024-01-15T12:00:00.000Z",
  "meta": {"description": "Position"}
}
```

---

## 2. Position history

`GET /api/v1/positions` returns an object with an `items` array of track points. Each point has `id`, `deviceId`, `deviceName`, `receivedAt`, `latitude`, `longitude`, `sentence`, `speedKn`, `courseDeg`, `satellites`, `hdop` and `fixQuality`. Coordinates use decimal degrees. Optional fields may be null. Use `/api/v1/positions.geojson` for a FeatureCollection.

### Query parameters

| Parameter | Type | Description |
|-----------|------|-------------|
| `device` | int | Filter by device id |
| `since` | float | Unix epoch, inclusive lower bound |
| `until` | float | Unix epoch, inclusive upper bound |
| `limit` | int | Max rows (default 20000, max 20000) |
| `max_points` | int | Thin the result to about this many points, evenly over the time range. The newest fix in each time slice is kept, per device. Range 1–20000; omit for every row. |
| `format` | str | `"geojson"` to force GeoJSON output |

### Example (GeoJSON)

```sh
curl 'http://nmealog-host:8090/api/v1/positions.geojson?since=1730000000&device=1'
```

```json
{
  "type": "FeatureCollection",
  "features": [
    {
      "type": "Feature",
      "geometry": {
        "type": "Point",
        "coordinates": [-1.295, 50.775]
      },
      "properties": {
        "deviceId": 1,
        "deviceName": "GPS",
        "receivedAt": "2024-10-27T12:00:00.000Z",
        "source": "GGA",
        "fixQuality": 1,
        "speedKn": 8.5,
        "courseTrue": 90.0,
        "satellites": 8,
        "hdop": 0.9
      }
    }
  ]
}
```

Coordinates are **[longitude, latitude]** per RFC 7946.

### Consuming with Python

```python
import geojson
import requests

r = requests.get("http://nmealog-host:8090/api/v1/positions.geojson")
fc = geojson.loads(r.text)
assert fc["type"] == "FeatureCollection"
for feature in fc["features"]:
    lon, lat = feature["geometry"]["coordinates"]
    print(lat, lon, feature["properties"]["speedKn"])
```

---

## 3. Live readings

| GET route | Result |
|---|---|
| `/api/v1/vessel` | One vessel with its UUID, name and selected measurements |
| `/api/v1/devices` | A `devices` array with connection details, status and counters |
| `/api/v1/current` | The same array with a `measurements` object on each device |
| `/api/v1/devices/2/current` | A single device object, or 404 for an unknown ID |
| `/api/v1/current.geojson?device=2` | Fresh valid fixes as GeoJSON points. Omit `device` for all receivers |

Example vessel response with one reading

```json
{
  "id": "144b6c66-4b13-42bb-af6e-f438d52fb7a4",
  "name": "Aurora",
  "measurements": {
    "headingTrue": {
      "value": 180,
      "unit": "deg",
      "receivedAt": "2026-03-01T10:00:00.000Z",
      "expiresAt": "2026-03-01T10:00:30.000Z",
      "valid": true,
      "fresh": true,
      "staleReason": null,
      "source": {"deviceId": 2, "deviceName": "Compass", "sentence": "HDT"}
    }
  }
}
```

Keys are flat. Read `measurements["environment.water.temperature"]` directly. The `position` value groups `latitude` and `longitude` from one fix. Native units include `deg`, `deg/min`, `kn`, `m`, `degC`, `hPa` and `%`. Unitless readings can have a null unit. Times are UTC. Receipt time comes from the collector.

By default, missing or unusable readings are omitted. Treat a missing key as unavailable and clear any previous display. The vessel uses Signal K source priorities and failover per reading. Different measurements can come from different receivers. A manual selection restricts that reading to the chosen device.

Add `?include_stale=true` to a JSON live reading route to inspect saved values. A fresh fallback takes precedence. Without one, automatic selection returns the most recently received available candidate. A reading can be valid but stale. Reasons include `expired`, `invalid`, `disabled`, `disconnected`, `previousConnection` and `clockSkew`. Expiry excludes a value from live use. SQLite can retain the latest reading across reconnects and raw history pruning. A new connection must supply new data before it counts as live.

Default expiry is 60 seconds for position and GNSS, 300 seconds for environmental readings and 30 seconds for heading, motion, wind and depth. Change these in Settings → Sources. Stop using cached values at `expiresAt` even if polling fails. A disconnect or invalid fix can invalidate them earlier. Use ETags for conditional requests.

## 4. Saved history

| GET route | Contents | Additional filters |
|---|---|---|
| `/api/v1/measurements` | Periodic numeric readings by device and a `status` object with connected, fix, ok and bad | — |
| `/api/v1/sentences` | Raw message, parsed fields, talker, sentence and checksum result | `sentence=GGA` |
| `/api/v1/events` | Category, severity and message | `category=fix&severity=warning` |

All three return `items` in descending record ID order. Use `device`, inclusive Unix seconds `since` and `until`, and `limit` (default 100, maximum 1000). To continue, pass `nextBefore` as `before` with the same filters. Stop when it is null. An empty page has `{"items":[],"nextBefore":null}`. Invalid filters return HTTP 400 with an `error` message.

Each record carries `id`, `deviceId`, `deviceName` and `receivedAt`. For measurement history this outer time is when the collector sampled the device. Each nested measurement preserves its own receipt time, expiry and provenance. Historical readings omit `fresh` and `staleReason`. Earlier samples have null metadata where it was never recorded. Use position history for tracks and sentence history for individual messages.

With logging enabled, sampling defaults to every 30 seconds. Raw history defaults to one hour in the live database. Scheduled cleanup, separate retention settings and storage limits determine what remains available. Recovery backups can contain older messages.

## 5. Metrics

`GET /api/v1/metrics` exposes server time and version, collector heartbeat and performance, relay and storage errors when available, database counts and sizes, disk space, selected settings and growth estimates. Enable System metrics and restrict it to monitoring hosts.

Each web process caches database statistics and growth estimates for 30 seconds. Heartbeat and settings are read on every request.

## Client libraries

### GeoJSON

- **Python**: [`geojson`](https://pypi.org/project/geojson/) — validate and manipulate FeatureCollections.
- **JavaScript**: Leaflet, Mapbox, turf.js — all natively consume GeoJSON.

### Signal K

- **Python**: Use the `requests` library to fetch JSON and navigate the resource
  tree.  No full Signal K client library is required for these read-only
  endpoints.
- **JavaScript / Node**: The [`signalk-client`](https://npmjs.com/package/signalk-client)
  package can connect to any Signal K server.

---

## Security notes

- The API is **off by default**.  You must explicitly enable it in Settings.
- Access control is **IP‑based via allowed CIDR subnets**.  No password or token
  is required — the trust model is "the network is the firewall."
- When behind nginx, set `NMEALOG_TRUST_PROXY=1` (the default in
  docker-compose) so the real client IP is extracted from `X-Forwarded-For`.
- The web UI's HTTP Basic Auth and CSRF protection **do not** apply to the API
  endpoints.