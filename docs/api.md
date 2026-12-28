# Read data from nmealog

Use [live JSON](#live-readings) for a dashboard, [position history](#position-history) for tracks, [saved history](#saved-history) for troubleshooting or [Signal K](#signal-k) for marine clients.

## Enabling the API

The API starts **off**. It bypasses the web login. In **Settings → API access**, enter your allowed IPv4 networks before turning on **Enable read-only API**. Separate networks with commas. A blank global list allows any client that can reach the server.

Choose which feeds to share and save. Leave a feed’s network field blank to inherit the global list. A client must match both lists if you enter an additional restriction.

| Feed | Routes under /api/v1/ unless absolute | Default with API on |
|---|---|---|
| Live vessel | `vessel`, including optional stale values | On |
| Signal K | `/signalk` and the REST and WebSocket endpoints | On |
| Live locations | `current.geojson` | Off |
| Device details and readings | `devices`, `current`, `devices/{id}/current`, including host and port | Off |
| Position history | `positions`, `positions.geojson` | Off |
| Measurement history | `measurements` | Off |
| Raw sentences | `sentences` | Off |
| Event log | `events` | Off |
| System metrics | `metrics` | Off |

In this example, the whole `192.168.10.0/24` network can read live vessel data and Signal K. Only the monitoring computer at `192.168.10.42` can read metrics.

![Feed switches and network restrictions for the onboard network and one monitoring computer](images/access.png)

Try these requests on the host if the allowlist includes the caller. For a LAN client, substitute the address of your [reverse proxy](operations.md#nginx).

```sh
curl http://127.0.0.1:8090/api/v1/
curl http://127.0.0.1:8090/api/v1/vessel
```

The index lists native routes available to the caller. A disabled feed returns 404. A network restriction returns 403.

**Upgrading an existing client?** The master switch and global list carry over. Re-enable any feeds marked off above. The native format changed under `/api/v1`. Switch from `values` to `measurements` and read track points from `items`.

## Live readings

| GET route | Result |
|---|---|
| `/api/v1/vessel` | One vessel with its UUID, name and selected measurements |
| `/api/v1/devices` | A `devices` array with connection details, status and counters |
| `/api/v1/current` | The same array with a `measurements` object on each device |
| `/api/v1/devices/2/current` | A single device object, or 404 for an unknown ID |
| `/api/v1/current.geojson?device=2` | Fresh valid fixes as GeoJSON points. Omit `device` for all receivers |

A vessel reporting only true heading would return this response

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

Read dotted keys directly, for example `measurements["environment.water.temperature"]`. Position keeps latitude and longitude together. Native units include `deg`, `deg/min`, `kn`, `m`, `degC`, `hPa`, `rpm` and `%`. A unitless value can have a null unit.

### Can I still use this reading?

- `receivedAt` is when the collector received the reading, in UTC. Stop displaying it as live at `expiresAt`, even if your next poll fails. A disconnect or invalid fix can make it unusable sooner.
- By default a missing key means there’s no usable reading. Clear the old value. Each reading can come from a different [selected instrument](settings.md#choose-a-gps-and-compass).
- Add `?include_stale=true` to a live JSON request to inspect the last known value. A fresh backup takes priority. If none is fresh, automatic selection returns the most recent candidate. Fixed selection stays with the chosen device.
- A reading can be valid but stale. Check `fresh` and `staleReason`. Reasons include `expired`, `invalid`, `disabled`, `disconnected`, `previousConnection` and `clockSkew`. The latest value can survive raw history cleanup and reconnects. A device must send new data after reconnecting.

Use `If-None-Match` with the ETag from the previous request to check for changes.

## Position history

`GET /api/v1/positions` returns an object with an `items` array of track points. Each point has `id`, `deviceId`, `deviceName`, `receivedAt`, `latitude`, `longitude`, `sentence`, `speedKn`, `courseDeg`, `satellites`, `hdop` and `fixQuality`. Coordinates use decimal degrees. Optional fields may be null. Use `/api/v1/positions.geojson` for a FeatureCollection.

### Query parameters

| Parameter | Type | Description |
|-----------|------|-------------|
| `device` | int | Filter by device id |
| `since` | float | Unix epoch, inclusive lower bound |
| `until` | float | Unix epoch, inclusive upper bound |
| `limit` | int | Max rows (default 20000, max 20000) |
| `max_points` | int | Thin the result to about this many points, evenly over the time range. The newest fix in each time slice is kept, per device. Range 1–20,000. Omit to keep all points up to the limit. |
| `format` | str | `"geojson"` to force GeoJSON output |

GeoJSON coordinates are **[longitude, latitude]**. For example, to request up to a day of track data for device 1, use `/api/v1/positions.geojson?device=1&since=1730073600&until=1730159999`. Each feature includes the device, time and fix details. GeoJSON calls the sentence `source` and the course `courseTrue`.

## Saved history

| GET route | Contents | Additional filters |
|---|---|---|
| `/api/v1/measurements` | Periodic numeric readings by device and a `status` object with connected, fix, ok and bad | — |
| `/api/v1/sentences` | Raw message, parsed fields, talker, sentence and checksum result | `sentence=GGA` |
| `/api/v1/events` | Category, severity and message | `category=fix&severity=warning` |

All three return `items` in descending record ID order. Use `device`, inclusive Unix seconds `since` and `until`, and `limit` (default 100, maximum 1000). To continue, pass `nextBefore` as `before` with the same filters. Stop when it is null. An empty page has `{"items":[],"nextBefore":null}`. Invalid filters return HTTP 400 with an `error` message.

For example, `GET /api/v1/sentences?sentence=ALR` shows alarms from any talker. Look in `fields` for `alarm_id`, `condition`, `acknowledged` and `description`. The ID is a string so it keeps any leading zeros. Use `sentence=HBT` for heartbeat status and sequence numbers. Both are available in sentence history while raw logging is enabled.

The parser recognises 157 sentence identifiers plus selected manufacturer formats. Repeated groups have numbered names such as `waypoint_1` in RTE or `id_2` in XDR. Unknown columns use their zero-based position, such as `field_0`. Empty columns are omitted. Use `raw` for the exact sentence. AIS messages (VDM and VDO) expose fragment information, channel, payload and fill bits. nmealog doesn’t assemble AIS targets.

Only the [mapped readings](#populated-signal-k-paths) appear as live measurements. For example, a waypoint in WPL won’t move the vessel’s position.

Each record carries `id`, `deviceId`, `deviceName` and `receivedAt`. For measurement history this outer time is when the collector sampled the device. Each nested measurement preserves its own receipt time, expiry and provenance. Historical readings omit `fresh` and `staleReason`. Earlier samples have null metadata where it was never recorded. Use position history for tracks and sentence history for individual messages.

See [Recording](settings.md#recording) for sampling and retention defaults.

## Metrics

`GET /api/v1/metrics` exposes server time and version, collector heartbeat and performance, relay and storage errors when available, database counts and sizes, disk space, selected settings and growth estimates. Enable System metrics and restrict it to monitoring hosts.

Each web process caches database statistics and growth estimates for 30 seconds. Heartbeat and settings are read on every request.

## Signal K

Use [discovery and REST traversal](https://signalk.org/specification/1.8.4/doc/rest_api.html) to read the current [full model](https://signalk.org/specification/1.8.4/doc/data_model.html). nmealog implements Signal K 1.8.4. It translates NMEA 0183 data and serves one vessel over REST and WebSockets. PUT, equipment control and history playback are unsupported.

### Connect a client

Enter the server address in your client or start with `GET /signalk`. For automatic discovery, set **Public Signal K origin** to a reachable address such as `https://boat.local` and turn on **Advertise Signal K** under **Settings → API access**. The API and Signal K switches must both be on. Network filters limit HTTP requests, but anyone on the LAN may see multicast announcements.

Leave **Vessel identity role** at primary master if nmealog supplies the vessel’s main identity. Choose auxiliary master if another master is primary. Check discovery from another machine with `avahi-browse -rt _signalk-http._tcp`.

### HTTP endpoints

| Request | Response |
|---|---|
| `GET /signalk` | Discovery document with server identity and `endpoints.v1.signalk-http` |
| `GET /signalk/v1/api/` | Full model with version, self, vessels and sources |
| `GET /signalk/v1/api/self` | Local context string beginning with `vessels.urn:mrn:signalk:uuid:` |
| `GET /signalk/v1/api/vessels` | Object keyed by persistent vessel URN |
| `GET /signalk/v1/api/vessels/self` | Same vessel as the canonical URN URL, even during receiver changes |
| `GET /signalk/v1/api/sources` | Instrument metadata indexed by bus and source ID |

Append slash-separated keys to read descendants such as `vessels/self/navigation/position/value/latitude`. Missing nodes return 404. For separate receiver feeds use `/api/v1/current`. Use ETags to detect subsecond changes.

### WebSocket subscriptions

Use the `signalk-ws` URL in discovery when present. The [streaming API](https://signalk.org/specification/1.8.4/doc/streaming_api.html) at `/signalk/v1/stream` sends a hello with version, time, identity and roles, followed by selected live readings. The default `subscribe=self` and `subscribe=all` cover the single vessel. Use `sendCachedValues=false` to skip initial cached values.

For example, connect with `?subscribe=none` and send this [subscription](https://signalk.org/specification/1.8.4/doc/subscription_protocol.html).

```json
{"context":"vessels.self","subscribe":[{"path":"navigation.position","policy":"instant"},{"path":"navigation.headingTrue","policy":"fixed","period":1000}]}
```

- Send `{"context":"*","unsubscribe":[{"path":"*"}]}` to clear subscriptions. A path can include wildcard segments. Later matching rules take precedence.
- Choose `instant` for changes, `fixed` for periodic samples or `ideal` for both. The default period is 1000 ms. The server checks committed readings every 250 ms, so rapid changes can coalesce. It supports `minPeriod` in milliseconds and `format` of `delta` (default) or `full`.
- Initial deltas carry metadata including expiry in seconds. Subsequent deltas include metadata when it changes. Sources include the sentence and matching talker when known. A null delta clears an unavailable reading.
- Limits are four open streams per worker, 128 rules per connection and 32 KiB per incoming message. Connections use the Signal K network rules and close if permissions are revoked. Reconnect after a role or identity change.

### Historical snapshots

Enable logging and **Record and serve Signal K snapshots**. Access requires Signal K, measurement history and position history, including each feed's network rules. Use a timezone-qualified timestamp, for example `GET /signalk/v1/snapshot/vessels/self/navigation?time=2026-03-01T10:00:00Z`. The same paths as the REST model are available under the snapshot root.

Snapshots use the latest recorded selection and vessel configuration at or before the requested time, within one recorded sampling interval. Readings expired at the requested time are omitted. Missing samples and invalid times return 400. Snapshots follow measurement cleanup, consume extra database space and only cover periods when recording was enabled.

### Forward readings to another server

Set **Forward deltas to host** and **Delta receiver port** under **Settings → API access**. The destination must accept CRLF-delimited Signal K JSON over TCP and recognise this vessel’s context. The default destination port is 8375. A blank host disables forwarding.

Forwarding works independently of the API switch and sends unencrypted data. Use a trusted network. Check **Events** for connection errors. The sender retries after failures and skips intermediate samples during outages.

### Populated Signal K paths

| NMEA source | Signal K path | Units |
|-------------|---------------|-------|
| GGA / GNS / RMC / GLL / RMA | `navigation.position.value` (latitude, longitude) | deg |
| RMC / ZDA | `navigation.datetime.value` | UTC |
| VTG | `navigation.courseOverGroundMagnetic.value` | rad |
| VHW | `navigation.speedThroughWater.value` | m/s |
| VBW | `navigation.speedThroughWaterLongitudinal.value` / `speedThroughWaterTransverse` | m/s |
| VLW | `navigation.log.value` / `navigation.trip.log.value` | m |
| RSA | `steering.rudderAngle.value` | rad |
| RPM (engine 1) | `propulsion.engine1.revolutions.value` | Hz |
| GGA / GNS | `navigation.gnss.differentialAge.value` / `differentialReference` | s / station ID |
| GGA / GNS | `navigation.gnss.antennaAltitude.value` | m |
| GGA / GNS | `navigation.gnss.geoidalSeparation.value` | m |
| VTG / RMC / RMA | `navigation.speedOverGround.value` | m/s |
| VTG / RMC / RMA | `navigation.courseOverGroundTrue.value` | rad |
| GGA / GNS | `navigation.gnss.methodQuality.value` | enum (see below) |
| GGA / GNS | `navigation.gnss.satellites.value` | count |
| GGA / GNS / GSA | `navigation.gnss.horizontalDilution.value` | — |
| GSA | `navigation.gnss.positionDilution.value` | — |
| HDG | `navigation.headingCompass.value` (raw sensor reading) | rad |
| HDG + deviation | `navigation.headingMagnetic.value` (derived) | rad |
| HDG + deviation + variation | `navigation.headingTrue.value` (derived) | rad |
| HDT / THS / VHW | `navigation.headingTrue.value` | rad |
| HDM / VHW | `navigation.headingMagnetic.value` | rad |
| HDG | `navigation.magneticDeviation.value` | rad |
| HDG / RMC / RMA | `navigation.magneticVariation.value` | rad |
| ROT | `navigation.rateOfTurn.value` | rad/s |
| DBT / DPT | `environment.depth.belowTransducer.value` | m |
| DBK / DPT with negative offset | `environment.depth.belowKeel.value` | m |
| DBS / DPT with positive offset | `environment.depth.belowSurface.value` | m |
| MDA / MMB / XDR | `environment.outside.pressure.value` | Pa |
| MDA / MTA / XDR | `environment.outside.temperature.value` | K |
| MDA / MTW / XDR | `environment.water.temperature.value` | K |
| MDA / XDR | `environment.outside.relativeHumidity.value` | ratio |
| MDA | `environment.outside.dewPointTemperature.value` | K |
| MDA / MWD | `environment.wind.directionTrue.value` / `directionMagnetic` | rad |
| MDA / MWD | `environment.wind.speedTrue.value` | m/s |
| MWV (`R`) / VWR | `environment.wind.angleApparent.value` / `speedApparent` | rad / m/s |
| MWV (`T`) / VWT | `environment.wind.angleTrueWater.value` / `speedTrue` | rad / m/s |

Engine numbers and the two MWV wind references expire independently. RPM requires an engine source (`E`) and valid status. XDR requires a recognised sensor name and matching units. For example, `C,15,C,WATER` supplies water temperature, while `C,85,C,ENGINE` stays in sentence history.

Each reading carries `value`, `$source`, `timestamp` and a description. Instrument readings include the originating sentence and `meta.timeout` in seconds. Where several receivers supply a fresh value, `values` lists them by source. The main value follows the same selection as the dashboard.

- Position uses decimal degrees. Other angles use radians. Wind angles relative to the bow are negative to port and positive to starboard.
- For HDG, magnetic heading equals compass heading plus deviation. True heading adds variation. East is positive. Derived readings require all inputs.
- A combined GN fix or dilution reading takes priority over individual constellations. A receiver without a fix can still report `methodQuality` as `no GPS`. To see the original satellite visibility messages, request `/api/v1/sentences?sentence=GSV`.
