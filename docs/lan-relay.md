# Share NMEA 0183 on the local network

Use the relay when another program needs the original NMEA sentences from one instrument. For a combined view of several instruments, use [Signal K](api.md#signal-k).

**The relay is off by default.** Anyone who can reach its TCP port can read the stream, including position and speed. The API allowlists do not apply. Use a trusted network.

## Set it up

1. Check that the source is receiving data under **Devices**.
2. Open **Settings → LAN relay** and enable **Advertise positions on the LAN**.
3. Choose one source device, or enable **Follow selected GPS** to switch with the vessel’s active position receiver. In automatic mode the stream goes quiet if no receiver has a usable fix.
4. Save the settings. Point the client at the collector’s LAN address and TCP port `10110`, or use mDNS discovery if **Advertise over mDNS** is on. The default advertised name is `nmealog`.

The relay keeps running when logging is paused. It sends valid sentences with CRLF line endings and skips failed checksums. Up to 50 clients can listen. Slow clients may disconnect, and a full 2,000-sentence queue drops excess data.

## Ports and discovery

The device port and the relay port serve different purposes. For example, nmealog can read a GPS on TCP port `4001` and share that same stream with clients on TCP port `10110`.

[IANA registers `nmea-0183`](https://www.iana.org/assignments/service-names-port-numbers?search=nmea) on port `10110` for both TCP and UDP. nmealog uses TCP. It doesn’t send UDP broadcasts or speak NMEA OneNet. If you change the relay port, the mDNS record advertises the port you chose.

With discovery enabled, nmealog publishes `_nmea-0183._tcp.local.`. As in [Evert Pot’s GeoClue example](https://evertpot.com/broadcasting-gps-on-local-network/), clients discover the service over multicast and then open a TCP connection to receive sentences. You don’t need a separate Avahi service file.

## Check the connection

From another computer on the boat, replace the example address with the collector’s address.

```sh
nc 192.168.10.5 10110
```

If sentences arrive but discovery fails, check whether the Wi-Fi network allows multicast. The supplied Compose file already uses host networking for the collector. You can browse the service on Linux with `avahi-browse -rt _nmea-0183._tcp` or on macOS with `dns-sd -B _nmea-0183._tcp`.

If you get no connection, check `docker compose logs collector` for a port conflict. An mDNS error alone leaves the TCP listener running.

For GeoClue on Linux, enable the following in `/etc/geoclue/geoclue.conf` and restart the service with `sudo systemctl restart geoclue`.

```ini
[network-nmea]
enable=true
```
