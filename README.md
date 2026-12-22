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

## Installing on a USB stick instead

A RutOS firmware update can reset the internal filesystem, and the default log
in `/var/log` is in RAM. To keep the tracker, its log and its telemetry sequence
number across both, run it from a USB stick instead of `install.sh`. The stick
is mounted by its **volume label** at a fixed path, `/usr/local/mnt/usb`, from
the RutOS custom script (RutOS's own mount point depends on the device).

Don't run `install.sh` and don't enable `/etc/init.d/aprs_smartbeacon` in this
setup: the tracker would then run twice.

1. Copy the program and config to the stick (mounted by step 4, or by hand for now):
   ```sh
   mkdir -p /usr/local/mnt/usb/aprs_smartbeacon /usr/local/mnt/usb/logs
   cp aprs_smartbeacon.py config.conf /usr/local/mnt/usb/aprs_smartbeacon/
   chmod +x /usr/local/mnt/usb/aprs_smartbeacon/aprs_smartbeacon.py
   ```

2. In `/usr/local/mnt/usb/aprs_smartbeacon/config.conf`, set your callsign as in
   [Installation](#installation), and put the log and the sequence file on the stick:
   ```
   LOG_FILE=/usr/local/mnt/usb/logs/aprs_smartbeacon.log
   TELEMETRY_SEQ_FILE=/usr/local/mnt/usb/aprs_smartbeacon/telemetry_seq
   ```

3. Create the start wrapper, with the same 30-second wait for mobile data as
   `install.sh` makes (see [Startup delay](#startup-delay)):
   ```sh
   cat > /usr/local/mnt/usb/aprs_smartbeacon/start.sh << 'EOF'
   #!/bin/sh
   sleep 30
   exec python3 /usr/local/mnt/usb/aprs_smartbeacon/aprs_smartbeacon.py --config /usr/local/mnt/usb/aprs_smartbeacon/config.conf
   EOF
   chmod +x /usr/local/mnt/usb/aprs_smartbeacon/start.sh
   ```

4. Start it at boot from **System → Maintenance → Custom Scripts** (stored as
   `/etc/rc.local`, kept over firmware updates). Replace its contents with this,
   setting `USB_LABEL` to your stick's volume label:
   ```sh
   #!/bin/sh
   USB_LABEL="MYSTICK"
   USB_MOUNT="/usr/local/mnt/usb"
   LOG="/tmp/custom_script.log"

   DEV=$(block info | grep "LABEL=\"$USB_LABEL\"" | cut -d: -f1)
   [ -n "$DEV" ] || { echo "[$(date)] USB $USB_LABEL not found" >> "$LOG"; exit 0; }
   CUR=$(mount | grep "^$DEV " | awk '{print $3}')
   if [ "$CUR" != "$USB_MOUNT" ]; then
       [ -n "$CUR" ] && umount "$DEV"
       mkdir -p "$USB_MOUNT" && mount "$DEV" "$USB_MOUNT" >> "$LOG" 2>&1
   fi
   mount | grep -q " $USB_MOUNT " || { echo "[$(date)] USB mount failed" >> "$LOG"; exit 0; }

   if [ -f "$USB_MOUNT/aprs_smartbeacon/start.sh" ]; then
       sh "$USB_MOUNT/aprs_smartbeacon/start.sh" > /dev/null 2>> "$LOG" &
   fi

   exit 0
   ```
   Other programs on the same stick, such as
   [ble2mqtt-rutos](https://github.com/oh2th/ble2mqtt-rutos), start from the
   same script after the mount, each in the background.

5. Test with `--dry-run --once` as above (with `--config
   /usr/local/mnt/usb/aprs_smartbeacon/config.conf`), then start it without
   rebooting:
   ```sh
   ( sh /usr/local/mnt/usb/aprs_smartbeacon/start.sh > /dev/null 2>> /tmp/custom_script.log < /dev/null & )
   tail -f /usr/local/mnt/usb/logs/aprs_smartbeacon.log
   ```
   RutOS has neither `nohup` nor `setsid`; the subshell keeps the tracker
   running after you log out. To stop it, `kill` its python process. To update
   it, copy the new `aprs_smartbeacon.py` over the old one, stop the tracker and
   start it again: the telemetry sequence carries on from its file.

## Configuration reference

All settings are in `/etc/aprs_smartbeacon/config.conf`, plain `KEY=VALUE`:

| Key | Default | Description |
|---|---|---|
| `CALLSIGN` | `N0CALL-9` | Your callsign-SSID. **Must be set.** |
| `PASSCODE` | *(empty)* | APRS-IS passcode. Empty = auto-calculated. |
| `DESTINATION` | `APZRUT` | APRS destination/device identifier — see below |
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
| `LOG_MAX_BYTES` | `1000000` | Rotate the log at this size (bytes); 0 = never rotate |
| `LOG_BACKUPS` | `3` | Old log files kept (`LOG_FILE.1` …); 0 = never rotate |
| `STATIC_LAT` / `STATIC_LON` | *(empty)* | Fixed test position (skips gpsctl) |
| `TELEMETRY_ENABLED` | `0` | Send LTE/5G stats as APRS telemetry (1/0) — see below |
| `GSMCTL_PATH` | `gsmctl` | Path to the gsmctl binary |
| `TELEMETRY_INTERVAL_S` | `300` | How often to send a telemetry data packet |
| `TELEMETRY_DEFS_INTERVAL_S` | `21600` | How often to (re-)send PARM/UNIT/EQNS definitions |
| `TELEMETRY_SEQ_FILE` | `/etc/aprs_smartbeacon/telemetry_seq` | Where the telemetry sequence number is persisted — see below |
| `OPERATOR_STATUS_COOLDOWN_S` | `60` | Minimum seconds between operator-change status packets — see below |

### Presets for different use cases

| Use case | `LOW_SPEED_KMH` | `HIGH_SPEED_KMH` | `SLOW_RATE_S` | `FAST_RATE_S` |
|---|---|---|---|---|
| Car / rover (default) | 4 | 90 | 1800 | 60 |
| Hiking / on foot | 2 | 15 | 900 | 90 |
| Boat | 2 | 40 | 1800 | 90 |

### Device identifier (aprs.fi "Device" field)

aprs.fi and other APRS clients show a "Device" line on the station info page - this comes from the AX.25 **destination** field in every packet (the part right after `>` in `OH2LAK-10>XXXXXX,TCPIP*:...`), not from anything in the position/comment data. aprs.org maintains an official list of these identifiers ("Tocalls"), one per piece of APRS software/hardware - sending the generic literal `APRS` (the old placeholder this tracker used to send) doesn't match anything on that list, so it shows up as "Unknown".

The `APZxxx` block (3 letters/digits after `APZ`) is reserved by aprs.org specifically for experimental and homebrew software, exactly this use case - no registration needed. The default here is `DESTINATION=APZRUT`. If you fork this into something with wider distribution under its own name, consider applying for a real Tocall at [aprs.org](http://aprs.org/aprs11/tocalls.txt) instead - but for personal/small-scale use, `APZxxx` is the normal and expected choice.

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

## LTE/5G telemetry (optional)

The tracker can also send LTE/5G modem stats - RSRP, RSRQ, SINR, modem temperature, and 5G/5G-SA flags - as standard **APRS telemetry**, independent of and alongside the position beacons. This shows up as a graphable "Telemetry" tab on [aprs.fi](https://aprs.fi) and in most APRS client software, without any custom decoding needed on the receiving end.

To enable, set in `config.conf`:
```
TELEMETRY_ENABLED=1
GSMCTL_PATH=gsmctl
TELEMETRY_INTERVAL_S=300
```

How it works: real-world values (e.g. RSRP in dBm) don't fit in APRS telemetry's single-byte (0-255) channels, so each value is shifted into range with a fixed offset, and a one-time `EQNS` definition packet tells the receiving client how to shift it back for display. You don't need to do anything for this - it's automatic. The definition packets (`PARM`/`UNIT`/`EQNS`) are sent once at startup and then re-sent periodically (default every 6h, `TELEMETRY_DEFS_INTERVAL_S`) so new viewers can still decode the channels.

| Channel | Value | Range |
|---|---|---|
| 1 | RSRP (dBm) | -140 to -44 |
| 2 | RSRQ (dB) | -20 to 0 |
| 3 | SINR (dB) | -20 to 30 |
| 4 | Modem temperature (°C) | -40 to 120 |
| 5 | unused | - |
| bit 0 | On 5G (NSA or SA) | 0/1 |
| bit 1 | On 5G-SA specifically | 0/1 |

The operator name and MCC/MNC (e.g. "Tele2 244/12") are appended as free text after the digital bitfield - this is allowed by the APRS telemetry spec for exactly this purpose, since text doesn't fit into the fixed numeric channels. It shows up in aprs.fi's raw packet view and in any client that displays telemetry comments. MCC/MNC is formatted as `MCC/MNC` (e.g. `244/12`) rather than the raw concatenated digits `gsmctl -f` returns - MCC is always exactly 3 digits, so the split is unambiguous regardless of whether the MNC itself is 2 or 3 digits.

Requires `gsmctl` (built into RutOS) - if the modem is briefly unreachable, that cycle's telemetry is simply skipped and logged, never crashes the tracker.

### Operator status packets

The current mobile operator name + MCC/MNC is also sent as its own plain APRS status packet (data type `>`, the same kind any station can send as a free-text status line) whenever it actually changes - e.g. roaming across a border. This is separate from telemetry: it's not a graphable channel, just a readable text update, visible in aprs.fi's station info / message history for OH2LAK-10.

It's only sent on a real change, not every telemetry cycle, and `OPERATOR_STATUS_COOLDOWN_S` (default 60s) prevents it from firing repeatedly if the modem flaps between two towers near a border.

### Telemetry sequence file

Each telemetry data packet carries a sequence number (`T#000`, `T#001`, ... wrapping back to `T#000` after `T#999`). aprs.fi and other clients track recently-seen sequence numbers per station and reject repeats as a "Duplicate telemetry sequence" warning - so the counter needs to survive service restarts, not reset to 0 every time.

This is handled automatically: the current sequence number is written to `TELEMETRY_SEQ_FILE` (default `/etc/aprs_smartbeacon/telemetry_seq`) after every telemetry packet sent, and read back on startup. `/etc` is on persistent overlay storage on RutOS, so this survives reboots too.

The file format is intentionally trivial - just the plain decimal number, no newline needed:
```sh
cat /etc/aprs_smartbeacon/telemetry_seq
# e.g.: 42
```

You normally never need to touch this file. If you ever do want to manually set/reset it (e.g. after restoring a config backup, to avoid replaying an old sequence number aprs.fi has already seen), set it to the **next** number to send - i.e. one higher than the last `T#nnn` you saw in the log/aprs.fi, not the same number:
```sh
# if the last packet sent was T#004, set this to 5 (not 4 - that would
# resend the same number and aprs.fi will flag it as a duplicate)
echo -n "5" > /etc/aprs_smartbeacon/telemetry_seq
```
A missing or corrupt file is treated the same as `0` - the tracker never crashes because of it.

## Startup delay

RutOS starts services early in the boot sequence, before the mobile data connection is established. `install.sh` sets up a `start.sh` wrapper with a 30-second startup delay, so the tracker waits for the network before attempting to connect to APRS-IS - without this it crashes immediately and procd gives up after 6 rapid restarts ("crash loop" in `logread`). If your router takes longer to connect, increase the `sleep` value in `/etc/aprs_smartbeacon/start.sh` and restart the service.

## Notes

- Tested on RUTX50 with RutOS firmware R_00.07.x. The `gpsctl` flag `-S` (speed in knots) and `-r` (track made good, true) are used — verify they exist on your firmware with `gpsctl --help`.
- The passcode auto-calculation uses the standard public APRS-IS algorithm tied to your base callsign (SSID stripped). It only works for your own validated amateur callsign.
- No third-party Python packages are required — only the standard library. This is intentional for reliability on OpenWrt/RutOS where `pip` can be unreliable across firmware versions.

## License

MIT — do whatever you want with it, 73!
