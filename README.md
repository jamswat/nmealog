# nmealog

nmealog records NMEA 0183 data from instruments on your boat. Connect a GPS, gyro compass or other instrument over TCP and see their readings together in a browser, or over a [JSON, GeoJSON or Signal K API](docs/api.md). The log stays on your computer in SQLite.


![Aurora’s dashboard showing position, speed, course, heading, depth and wind from five simulated instruments](docs/images/dashboard.png)

*The screenshots use simulated data. On Aurora, the GPS reports a course of 247° while the gyro reports a heading of 249°. The label below each reading tells you which instrument supplied it and how old it is.*

## Get started with Docker

**Upgrading from v1?** [Back up first](docs/operations.md#upgrading-from-v1). The upgrade resets four storage settings and can remove raw sentences older than an hour.

From the repository root, run

```sh
docker compose up -d --build
```

1. Open [nmealog](http://127.0.0.1:8090) on the same computer and create an administrator account.
2. In **Devices**, give your instrument a name and enter its host and TCP port. Add one device for each TCP feed.
3. Open **Dashboard**. Check **Last seen** to see whether data is arriving. A GPS can be connected for a while before it gets a fix.

### Try it without instruments

Run `docker compose --profile sim up -d --build` and add a device with host `127.0.0.1` and port `4001`. Give the simulator about 30 seconds to get its first fix.

Check **Dashboard** for this test. The collector can reach the simulator on the host’s loopback address. **Test connection** runs inside the web container, where the same address points to the web container itself.

## Review a trip

Open **History → Analysis**, pick a device and choose **Last hour**. Switch to **Map** to see where you went or **Track** to inspect individual fixes. The time range follows you between views. Use **Export GPX** for a chartplotter or **Export CSV** for a spreadsheet.

![An hour of simulated sailing with distance, speed and course graphs for Bridge GPS](docs/images/analysis.png)

By default, nmealog samples positions and instruments every 30 seconds. It keeps raw sentences for an hour and instrument samples for 30 days. Tracks have no age limit, but the 1 GiB database cap can eventually remove the oldest points. [How storage and backups work](docs/operations.md#retention-the-size-cap-and-disk-space).

## Where to go next

- [Choose a backup GPS, set up offline maps or send alerts](docs/settings.md)
- [Read live data and history with JSON, GeoJSON or Signal K](docs/api.md)
- [Share raw NMEA sentences on the local network](docs/lan-relay.md)
- [Run nmealog, upgrade, restore a backup or troubleshoot a connection](docs/operations.md)
- [Understand the code and run the tests](docs/architecture.md)
