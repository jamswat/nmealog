# Set up your instruments and logging

Each page under **Settings** saves separately. Click **Save settings** before switching pages. The collector picks up changes within a few seconds. You can see what changed in **Maintenance → Activity log**.

In **General**, give the vessel a name and choose a display timezone such as `Europe/Berlin`. Times are stored in UTC. Vessel identifiers and dimensions are optional. Change your password under **Account** unless [deployment credentials](operations.md#deployment-with-docker) control the login.

## Choose a GPS and compass

First add each TCP feed under **Devices**. A feed can carry several types of readings. If two instruments share a single multiplexed connection, nmealog treats them as one source.

In **Settings → Instruments**, choose a source for each group. Here Aurora uses the bridge GPS for position, keeps a second GPS in reserve and always takes heading from the gyro.

![Position set to Prefer in order with two GPS receivers, and heading fixed to Gyro compass](images/instruments.png)

| Choice | What happens when a reading is missing |
|---|---|
| Automatic | nmealog uses the first available source in device ID order. |
| Prefer in order | It tries the devices you picked in order, then any other eligible device. Use **Move up** to change the order. |
| Fixed device | The reading disappears until that device supplies it again. |

**Live** means the device is currently supplying that group. Selection happens per reading. For example, a GPS can supply speed while another supplies position. GNSS diagnostics follow the selected position receiver when possible.

An invalid reading, a disconnect or an expired value can trigger a switch immediately. A preferred source must recover for 30 seconds before nmealog switches back. Check **Events** to see when a source changed.

| Reading group | Default expiry |
|---|---|
| Position and GNSS | 60 seconds |
| Heading, motion, wind, depth, steering and propulsion | 30 seconds |
| Other environmental readings | 5 minutes |

You can set each expiry from 1 to 3,600 seconds. Connection settings work separately. By default, nmealog allows 5 seconds to connect, warns after 30 seconds of silence and reconnects after 60 seconds.

Without JavaScript, edit `priority_<group>` directly. Leave it blank for automatic selection, enter `2,1` for a preference order or `!2` to require device 2.

## Recording

**Logging enabled** controls the recording of sentences, positions and instrument samples. Pause it to keep watching live readings without adding to that history. Events continue. If you only need tracks and instrument samples, leave logging on and clear **Store every sentence**.

| Setting | Default | Range |
|---|---|---|
| Store every sentence | On | On or off |
| Store sentences with bad checksums | Off | On or off |
| Position and sample interval | 30 seconds | 1–86,400 seconds |
| Raw sentence history | 1 hour | 0–876,000 hours |
| Position history | No age limit | 0–36,500 days |
| Instrument history | 30 days | 0–36,500 days |
| Event history | 90 days | 1–3,650 days, up to 50,000 events |
| Database size limit | 1,024 MiB | 0–100,000 MiB |

Zero removes the corresponding age or size limit. Other limits still apply. [Maintenance and backups](operations.md#retention-the-size-cap-and-disk-space) explains what gets deleted first.

**History → Analysis** uses the preceding speed for each interval. The default underway threshold is 1 knot. Gaps longer than three sample intervals are excluded. Short outages may show up only in **Events**.

## Maps

Choose a background under **Settings → Maps**. Tracks work without internet access.

- **OpenStreetMap** is the default. The browser requests tiles from `tile.openstreetmap.org`.
- **No background** draws the track alone.
- **Offline MBTiles** reads a local raster file. Put a licensed `map.mbtiles` in `./maps` before starting Compose, or set `NMEALOG_MAP_DIR` to its directory and recreate the web container. A native install looks in `maps/` under the data directory. Use PNG, JPEG or WebP tiles in TMS row order.
- **Custom tile URL** uses an XYZ template such as `http://tiles.local/{z}/{x}/{y}.png`. Check the provider’s attribution requirements.

## Alerts

**Events** records outages, recovery, source changes and storage problems. To forward alerts, enter a webhook URL under **Settings → Alerts**. Choose a minimum severity (default `warning`) and optionally list categories such as `connection,fix,storage`. Leave categories blank for all. Save, then use **Events → Test webhook**.

Use a trusted HTTPS destination. URLs appear in the database, backups and settings log. Keep credentials out of the URL. Set `NMEALOG_WEBHOOK_TOKEN` in the environment and recreate the services to send a bearer token. Anyone who can change the destination can redirect that token.

Each request contains `vessel`, `id`, `timestamp`, `device`, `category`, `severity` and `message`. Delivery uses a 100-item queue, three attempts and a four-second timeout. Shutdown or sustained failure can lose pending notifications. Check the local event log if delivery fails.

## Share data

- For dashboards and other apps, [choose which API feeds each network can read](api.md#enabling-the-api).
- For Signal K clients, [configure discovery, streaming or forwarding](api.md#signal-k).
- For equipment that expects raw NMEA 0183, [set up the LAN relay](lan-relay.md).
