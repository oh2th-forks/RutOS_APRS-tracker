# RutOS APRS Tracker

A SmartBeaconing APRS-IS position tracker that runs directly on a **Teltonika RUTX50** (or other RutOS/OpenWrt router with built-in GPS), using its own `gpsctl` CLI tool. No extra hardware, no PC, no third-party Python packages required.

Position reports are sent over IP to the APRS-IS network (e.g. `rotate.aprs2.net:14580`). The tracker does **not** transmit on RF — if you also want RF coverage, feed the APRS-IS stream through a local iGate.

## How it works

The tracker polls the router's GPS every few seconds and applies the classic **SmartBeaconing** algorithm to decide when to transmit:

- Slow/stationary → beacon every ~30 minutes
- Highway speed → beacon every ~60 seconds
- Speed in between → linearly interpolated
- Sharp corner → early beacon triggered (corner-pegging), so tracks look clean on a map without flooding the channel

This is the same approach used by Xastir, APRSdroid, UI-View, and others (originally described by Tony Russell AE6YL / Steve Dimse K4HG).

## Requirements

- Teltonika RUTX50 or similar RutOS router with built-in GPS
- GPS enabled: **Services → GPS → General** (external antenna recommended)
- Python 3 installed: `opkg update && opkg install python3-light`
- A working mobile data / internet connection (beacons go to APRS-IS over TCP)
- A valid amateur radio callsign and its APRS-IS passcode

## Files

```
aprs_smartbeacon.py       main tracker script
config.conf               your settings (callsign, timing, server, …)
init.d/aprs_smartbeacon   procd service script (RutOS / OpenWrt)
install.sh                installs everything to /etc/aprs_smartbeacon/
uninstall.sh              removes the service and script
```

## Installation

1. Copy this folder to your router:
   ```sh
   scp -r RutOS_APRS-tracker root@<router-ip>:/root/
   ```

2. SSH in and run the installer:
   ```sh
   cd /root/RutOS_APRS-tracker
   sh install.sh
   ```

3. Edit the config — at minimum set your **callsign**:
   ```sh
   vi /etc/aprs_smartbeacon/config.conf
   ```
   ```
   CALLSIGN=OH2LAK-9        # your callsign-SSID (-9 = mobile/car)
   COMMENT=My RUTX50        # free text in every packet
   ```
   Leave `PASSCODE=` empty and the script calculates it from your callsign automatically.

4. Test before going live:
   ```sh
   # Show raw gpsctl output and parsed values — no network, no transmit
   python3 /etc/aprs_smartbeacon/aprs_smartbeacon.py --diagnose

   # Build a real packet, print it, never connect to APRS-IS
   python3 /etc/aprs_smartbeacon/aprs_smartbeacon.py --dry-run --once
   ```

5. Enable and start the service:
   ```sh
   /etc/init.d/aprs_smartbeacon enable
   /etc/init.d/aprs_smartbeacon start
   ```

6. Watch the log:
   ```sh
   tail -f /var/log/aprs_smartbeacon.log
   ```
   After a minute or two your callsign should appear on [aprs.fi](https://aprs.fi).

## Configuration reference

All settings are in `/etc/aprs_smartbeacon/config.conf`, plain `KEY=VALUE`:

| Key | Default | Description |
|---|---|---|
| `CALLSIGN` | `N0CALL-9` | Your callsign-SSID. **Must be set.** |
| `PASSCODE` | *(empty)* | APRS-IS passcode. Empty = auto-calculated. |
| `SYMBOL_TABLE` | `/` | APRS symbol table (`/` = primary) |
| `SYMBOL_CODE` | `>` | APRS symbol code (`>` = car) |
| `COMMENT` | `RUTX50 SmartBeacon` | Free text appended to every packet |
| `SERVER` | `rotate.aprs2.net` | APRS-IS server |
| `PORT` | `14580` | APRS-IS port |
| `POLL_INTERVAL` | `5` | GPS poll interval (seconds) |
| `LOW_SPEED_KMH` | `4` | Speed at/below which SLOW_RATE_S applies |
| `HIGH_SPEED_KMH` | `90` | Speed at/above which FAST_RATE_S applies |
| `SLOW_RATE_S` | `1800` | Beacon interval at slow/stationary speed |
| `FAST_RATE_S` | `60` | Beacon interval at high speed |
| `TURN_THRESHOLD_DEG` | `25` | Minimum heading change to trigger corner beacon |
| `INCLUDE_ALTITUDE` | `1` | Append `/A=` altitude to packet (1/0) |
| `LOG_FILE` | `/var/log/aprs_smartbeacon.log` | Log file path |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, or `WARNING` |
| `STATIC_LAT` / `STATIC_LON` | *(empty)* | Fixed test position (skips gpsctl) |

### Presets for different use cases

| Use case | `LOW_SPEED_KMH` | `HIGH_SPEED_KMH` | `SLOW_RATE_S` | `FAST_RATE_S` |
|---|---|---|---|---|
| Car / rover (default) | 4 | 90 | 1800 | 60 |
| Hiking / on foot | 2 | 15 | 900 | 90 |
| Boat | 2 | 40 | 1800 | 90 |

### Common APRS symbols

| Symbol | Table | Code |
|---|---|---|
| Car | `/` | `>` |
| Truck / 4x4 | `/` | `k` |
| Jeep | `/` | `j` |
| Bicycle | `/` | `b` |
| Boat | `/` | `Y` |
| House | `/` | `-` |

Full symbol chart: [aprs.org/symbols](http://www.aprs.org/symbols.html)

## Startup delay

RutOS starts services early in the boot sequence, before the mobile data connection is established. The installer sets up a 30-second startup delay (`start.sh` wrapper) so the tracker waits for the network before attempting to connect to APRS-IS. If your router takes longer to connect, increase the `sleep` value in `/etc/aprs_smartbeacon/start.sh`.

## Notes

- Tested on RUTX50 with RutOS firmware R_00.07.x. The `gpsctl` flag `-S` (speed in knots) and `-r` (track made good, true) are used — verify they exist on your firmware with `gpsctl --help`.
- The passcode auto-calculation uses the standard public APRS-IS algorithm tied to your base callsign (SSID stripped). It only works for your own validated amateur callsign.
- No third-party Python packages are required — only the standard library. This is intentional for reliability on OpenWrt/RutOS where `pip` can be unreliable across firmware versions.

## License

MIT — do whatever you want with it, 73!
