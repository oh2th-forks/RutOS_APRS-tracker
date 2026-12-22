#!/usr/bin/env python3
"""
aprs_smartbeacon.py
--------------------
SmartBeaconing APRS-IS tracker for Teltonika RUTX50 (RutOS).

Reads the router's internal GPS via the built-in `gpsctl` CLI tool and
sends position reports to APRS-IS using a variable beacon rate (the
classic "SmartBeaconing" approach: beacon often while moving fast or
turning a corner, rarely while slow or stationary).

No third-party Python packages required - only the standard library,
so it runs on the minimal python3-light package available through
RutOS's Package Manager.

Author: written for Erik / OH2LAK
"""

import argparse
import json
import logging
import logging.handlers
import math
import os
import socket
import subprocess
import sys
import time

DEFAULT_CONFIG_PATH = "/etc/aprs_smartbeacon/config.conf"

# ---------------------------------------------------------------------
# Config handling (plain KEY=VALUE file, no extra modules required)
# ---------------------------------------------------------------------

CONFIG_SCHEMA = {
    "CALLSIGN": str,
    "PASSCODE": str,
    "DESTINATION": str,
    "SYMBOL_TABLE": str,
    "SYMBOL_CODE": str,
    "COMMENT": str,
    "SERVER": str,
    "PORT": int,
    "POLL_INTERVAL": float,
    "GPSCTL_PATH": str,
    "LOW_SPEED_KMH": float,
    "HIGH_SPEED_KMH": float,
    "SLOW_RATE_S": float,
    "FAST_RATE_S": float,
    "TURN_THRESHOLD_DEG": float,
    "TURN_SLOPE": float,
    "MIN_TURN_TIME_S": float,
    "MIN_BEACON_INTERVAL_S": float,
    "LOG_FILE": str,
    "LOG_LEVEL": str,
    "LOG_MAX_BYTES": int,
    "LOG_BACKUPS": int,
    "INCLUDE_ALTITUDE": int,
    "STATIC_LAT": str,
    "STATIC_LON": str,
    "TELEMETRY_ENABLED": int,
    "GSMCTL_PATH": str,
    "TELEMETRY_INTERVAL_S": float,
    "TELEMETRY_DEFS_INTERVAL_S": float,
    "TELEMETRY_SEQ_FILE": str,
    "OPERATOR_STATUS_COOLDOWN_S": float,
}

DEFAULTS = {
    "CALLSIGN": "N0CALL-9",
    "PASSCODE": "",
    "DESTINATION": "APZRUT",
    "SYMBOL_TABLE": "/",
    "SYMBOL_CODE": ">",
    "COMMENT": "RUTX50 SmartBeacon",
    "SERVER": "rotate.aprs2.net",
    "PORT": 14580,
    "POLL_INTERVAL": 5,
    "GPSCTL_PATH": "gpsctl",
    "LOW_SPEED_KMH": 4,
    "HIGH_SPEED_KMH": 90,
    "SLOW_RATE_S": 1800,
    "FAST_RATE_S": 60,
    "TURN_THRESHOLD_DEG": 25,
    "TURN_SLOPE": 410,
    "MIN_TURN_TIME_S": 15,
    "MIN_BEACON_INTERVAL_S": 20,
    "LOG_FILE": "/var/log/aprs_smartbeacon.log",
    "LOG_LEVEL": "INFO",
    "LOG_MAX_BYTES": 1000000,
    "LOG_BACKUPS": 3,
    "INCLUDE_ALTITUDE": 1,
    "STATIC_LAT": "",
    "STATIC_LON": "",
    "TELEMETRY_ENABLED": 0,
    "GSMCTL_PATH": "gsmctl",
    "TELEMETRY_INTERVAL_S": 300,
    "TELEMETRY_DEFS_INTERVAL_S": 21600,
    "TELEMETRY_SEQ_FILE": "/etc/aprs_smartbeacon/telemetry_seq",
    "OPERATOR_STATUS_COOLDOWN_S": 60,
}


def load_config(path):
    cfg = dict(DEFAULTS)
    if not os.path.exists(path):
        logging.warning("Config file %s not found, using built-in defaults", path)
        return cfg
    with open(path, "r") as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip()
            if key not in CONFIG_SCHEMA:
                continue
            caster = CONFIG_SCHEMA[key]
            if value == "":
                cfg[key] = "" if caster is str else cfg.get(key, DEFAULTS.get(key))
                continue
            try:
                cfg[key] = caster(value)
            except ValueError:
                logging.warning("Could not parse %s=%s, keeping default", key, value)
    return cfg


# ---------------------------------------------------------------------
# APRS-IS passcode (the standard public checksum algorithm used by
# aprs.org and every common APRS client/tool to self-generate a
# passcode for a given callsign).
# ---------------------------------------------------------------------

def aprs_passcode(callsign):
    call = callsign.split("-")[0].upper()
    code = 0x73E2
    for i, ch in enumerate(call):
        shift = 8 if (i % 2 == 0) else 0
        code ^= ord(ch) << shift
    return code & 0x7FFF


# ---------------------------------------------------------------------
# LTE/5G stats access via gsmctl (for telemetry)
# ---------------------------------------------------------------------

def _gsmctl(gsmctl_path, flag, timeout=5):
    try:
        out = subprocess.run(
            [gsmctl_path, flag],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        text = out.stdout.strip()
        if out.returncode != 0:
            logging.debug("gsmctl %s exited %d: %s", flag, out.returncode, text or out.stderr.strip())
            return ""
        # Some firmware versions print a plain-text error message to
        # stdout with exit code 0 (e.g. "ERROR: Couldn't retrieve data
        # N/A") instead of failing properly - catch that here so it
        # never gets treated as a real value (operator name, etc).
        if text.upper().startswith("ERROR"):
            logging.debug("gsmctl %s returned an error string: %s", flag, text)
            return ""
        return text
    except Exception as exc:  # noqa: BLE001
        logging.debug("gsmctl %s failed: %s", flag, exc)
        return ""


def _parse_kv_block(text):
    """Parse lines like 'RSRP: -98' into a dict."""
    out = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, _, val = line.partition(":")
        out[key.strip().upper()] = val.strip()
    return out


def format_mcc_mnc(operator_num):
    """gsmctl -f returns MCC+MNC concatenated with no separator (e.g.
    "23003" or "230030"). MCC is always exactly 3 digits by spec, so the
    split point is never ambiguous regardless of whether the MNC itself
    is 2 or 3 digits - the remainder after the first 3 characters is
    always exactly the real MNC. Returns e.g. "230/03" or "230/030".
    Falls back to the raw string unchanged if it doesn't look like a
    plausible MCC+MNC (not all-digits, or too short)."""
    if not operator_num:
        return operator_num
    digits = operator_num.strip()
    if not digits.isdigit() or len(digits) < 4:
        return operator_num
    return f"{digits[:3]}/{digits[3:]}"


def collect_lte_stats(gsmctl_path):
    """Read a small set of LTE/5G stats for telemetry. Returns dict with
    possibly-None values - degrades gracefully if gsmctl/modem unavailable."""
    conn_type = _gsmctl(gsmctl_path, "-t") or None
    operator_name = _gsmctl(gsmctl_path, "-o") or None
    operator_num = format_mcc_mnc(_gsmctl(gsmctl_path, "-f") or None)
    signal_block = _parse_kv_block(_gsmctl(gsmctl_path, "-q"))
    raw_temp = _gsmctl(gsmctl_path, "-c")

    def _f(key):
        try:
            return float(signal_block[key])
        except (KeyError, ValueError):
            return None

    temp_c = None
    try:
        # gsmctl -c returns tenths of a degree C
        temp_c = float(raw_temp) / 10.0
    except (ValueError, TypeError):
        pass

    return {
        "conn_type": conn_type,
        "operator_name": operator_name,
        "operator_num": operator_num,
        "rsrp_dbm": _f("RSRP"),
        "rsrq_db": _f("RSRQ"),
        "sinr_db": _f("SINR"),
        "temp_c": temp_c,
    }


# ---------------------------------------------------------------------
# GPS access via gpsctl
# ---------------------------------------------------------------------

def _gpsctl(gpsctl_path, flag, timeout=5):
    try:
        out = subprocess.run(
            [gpsctl_path, flag],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return out.stdout.strip()
    except Exception as exc:  # noqa: BLE001 - we want any failure to degrade gracefully
        logging.debug("gpsctl %s failed: %s", flag, exc)
        return ""


def read_gps_fix(gpsctl_path):
    """Return a dict with the current GPS fix, or None if no usable fix."""
    raw_lat = _gpsctl(gpsctl_path, "-i")
    raw_lon = _gpsctl(gpsctl_path, "-x")
    raw_speed = _gpsctl(gpsctl_path, "-S")  # --speedkn: speed over ground in knots
    raw_status = _gpsctl(gpsctl_path, "-s")
    raw_alt = _gpsctl(gpsctl_path, "-a")
    raw_acc = _gpsctl(gpsctl_path, "-u")
    raw_course = _gpsctl(gpsctl_path, "-r")  # --tmgtrue: track made good (degrees True)

    try:
        lat = float(raw_lat)
        lon = float(raw_lon)
    except ValueError:
        logging.debug("No numeric lat/lon from gpsctl (lat=%r lon=%r)", raw_lat, raw_lon)
        return None

    if lat == 0.0 and lon == 0.0:
        return None

    fix_ok = raw_status.strip().lower() in ("1", "true", "yes", "ok", "valid", "fixed")

    try:
        speed_kn = float(raw_speed)
    except ValueError:
        speed_kn = 0.0

    try:
        alt_m = float(raw_alt)
    except ValueError:
        alt_m = None

    try:
        accuracy = float(raw_acc)
    except ValueError:
        accuracy = None

    try:
        gps_course = float(raw_course)
        if gps_course < 0 or gps_course >= 360:
            gps_course = None
    except (ValueError, TypeError):
        gps_course = None

    return {
        "lat": lat,
        "lon": lon,
        "speed_kn": speed_kn,   # gpsctl -S returns knots directly
        "fix": fix_ok,
        "alt_m": alt_m,
        "accuracy": accuracy,
        "time": time.time(),
        "raw_status": raw_status,
        "gps_course": gps_course,
    }


def diagnose_gps(gpsctl_path):
    print("Raw gpsctl output (run this once on the real router to confirm the")
    print("output format for your firmware before relying on it as a service):\n")
    for flag, label in [
        ("-i", "latitude"),
        ("-x", "longitude"),
        ("-S", "speed (knots, --speedkn)"),
        ("-v", "speed (km/h, --speed, for reference)"),
        ("-s", "fix status"),
        ("-a", "altitude"),
        ("-u", "accuracy"),
        ("-r", "track made good true (--tmgtrue, used for course)"),
        ("-g", "angle (--angle, not used)"),
        ("-e", "datetime"),
    ]:
        val = _gpsctl(gpsctl_path, flag)
        print(f"  gpsctl {flag:<3} ({label:35s}) -> {val!r}")
    print()
    fix = read_gps_fix(gpsctl_path)
    print("Parsed fix:", fix)


# ---------------------------------------------------------------------
# Bearing / heading
# ---------------------------------------------------------------------

def bearing_deg(lat1, lon1, lat2, lon2):
    """Initial great-circle bearing from point 1 to point 2, in degrees (0-360)."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dlambda = math.radians(lon2 - lon1)
    y = math.sin(dlambda) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(dlambda)
    theta = math.atan2(y, x)
    return (math.degrees(theta) + 360.0) % 360.0


def haversine_m(lat1, lon1, lat2, lon2):
    r = 6371000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def heading_delta(a, b):
    """Smallest absolute angular difference between two headings, in degrees."""
    d = abs(a - b) % 360.0
    return d if d <= 180.0 else 360.0 - d


# ---------------------------------------------------------------------
# SmartBeaconing decision logic
# ---------------------------------------------------------------------

class SmartBeacon:
    def __init__(self, cfg):
        self.cfg = cfg
        self.last_beacon_time = 0.0
        self.last_beacon_heading = None

    def desired_rate(self, speed_kmh):
        low = self.cfg["LOW_SPEED_KMH"]
        high = self.cfg["HIGH_SPEED_KMH"]
        slow_rate = self.cfg["SLOW_RATE_S"]
        fast_rate = self.cfg["FAST_RATE_S"]
        if speed_kmh <= low:
            return slow_rate
        if speed_kmh >= high:
            return fast_rate
        # interpolate: rate shrinks as speed grows
        rate = fast_rate * (high / speed_kmh)
        return min(slow_rate, max(fast_rate, rate))

    def corner_threshold(self, speed_kmh):
        # Classic SmartBeaconing formula: threshold = turn_min + turn_slope/speed.
        # At low speed the slope term dominates (large threshold -> corner
        # beaconing effectively disabled, rely on the slow-rate timer instead).
        # At high speed the threshold relaxes down towards TURN_THRESHOLD_DEG.
        if speed_kmh <= 0.5:
            return 180.0
        threshold = self.cfg["TURN_THRESHOLD_DEG"] + (self.cfg["TURN_SLOPE"] / speed_kmh)
        return min(180.0, threshold)

    def should_beacon(self, now, speed_kmh, heading):
        since_last = now - self.last_beacon_time
        if since_last < self.cfg["MIN_BEACON_INTERVAL_S"]:
            return False, "min_interval_floor"

        rate = self.desired_rate(speed_kmh)
        if since_last >= rate:
            return True, "time"

        if (
            heading is not None
            and self.last_beacon_heading is not None
            and since_last >= self.cfg["MIN_TURN_TIME_S"]
        ):
            turn = heading_delta(heading, self.last_beacon_heading)
            if turn >= self.corner_threshold(speed_kmh):
                return True, "corner"

        return False, "wait"

    def mark_sent(self, now, heading):
        self.last_beacon_time = now
        if heading is not None:
            self.last_beacon_heading = heading


# ---------------------------------------------------------------------
# APRS packet construction
# ---------------------------------------------------------------------

def deg_to_aprs_lat(lat):
    hemi = "N" if lat >= 0 else "S"
    lat = abs(lat)
    degrees = int(lat)
    minutes = (lat - degrees) * 60.0
    return f"{degrees:02d}{minutes:05.2f}{hemi}"


def deg_to_aprs_lon(lon):
    hemi = "E" if lon >= 0 else "W"
    lon = abs(lon)
    degrees = int(lon)
    minutes = (lon - degrees) * 60.0
    return f"{degrees:03d}{minutes:05.2f}{hemi}"


def build_position_packet(cfg, fix, heading):
    callsign = cfg["CALLSIGN"]
    lat_str = deg_to_aprs_lat(fix["lat"])
    lon_str = deg_to_aprs_lon(fix["lon"])
    sym_table = cfg["SYMBOL_TABLE"] or "/"
    sym_code = cfg["SYMBOL_CODE"] or ">"

    course = int(round(heading)) if heading is not None else 0
    speed_kn = int(round(fix.get("speed_kn") or 0.0))  # already in knots from gpsctl -S
    course_speed = f"{course % 360:03d}/{max(0, min(999, speed_kn)):03d}"

    comment = cfg.get("COMMENT", "")
    if cfg.get("INCLUDE_ALTITUDE") and fix.get("alt_m") is not None:
        alt_ft = int(round(fix["alt_m"] * 3.28084))
        comment = f"/A={max(0, min(999999, alt_ft)):06d}{comment}"

    body = f"!{lat_str}{sym_table}{lon_str}{sym_code}{course_speed}{comment}"
    destination = cfg.get("DESTINATION") or "APRS"
    packet = f"{callsign}>{destination},TCPIP*:{body}"
    return packet


# ---------------------------------------------------------------------
# APRS-IS connection
# ---------------------------------------------------------------------

class AprsIsConnection:
    def __init__(self, cfg):
        self.cfg = cfg
        self.sock = None

    def connect(self):
        self.close()
        server = self.cfg["SERVER"]
        port = self.cfg["PORT"]
        logging.info("Connecting to APRS-IS %s:%s", server, port)
        try:
            sock = socket.create_connection((server, port), timeout=15)
        except OSError as exc:
            logging.error("TCP connect to %s:%s failed: %s", server, port, exc)
            raise
        sock.settimeout(15)
        self.sock = sock
        self._file = sock.makefile("r", encoding="ascii", errors="ignore")

        passcode = self.cfg.get("PASSCODE") or ""
        if not str(passcode).strip():
            passcode = str(aprs_passcode(self.cfg["CALLSIGN"]))
            logging.info("Auto-calculated passcode for %s: %s", self.cfg["CALLSIGN"], passcode)

        # Read banner (first line from server)
        try:
            banner = self._file.readline().strip()
            logging.info("APRS-IS banner: %s", banner)
        except socket.timeout:
            logging.warning("No banner received from APRS-IS server")

        # Send login
        login = f"user {self.cfg['CALLSIGN']} pass {passcode} vers RUTX50-SmartBeacon 1.0\r\n"
        logging.debug("Sending login: %s", login.strip())
        try:
            self.sock.sendall(login.encode("ascii", "ignore"))
        except OSError as exc:
            logging.error("Failed to send login: %s", exc)
            raise

        # Read logresp (second line from server - confirms verified/unverified)
        try:
            logresp = self._file.readline().strip()
            logging.info("APRS-IS logresp: %s", logresp)
            if "unverified" in logresp.lower():
                self.close()
                raise ValueError(
                    f"APRS-IS login UNVERIFIED for {self.cfg['CALLSIGN']} - "
                    f"check PASSCODE in config.conf "
                    f"(correct passcode for this callsign: {aprs_passcode(self.cfg['CALLSIGN'])})"
                )
            elif "verified" in logresp.lower():
                logging.info("APRS-IS login verified OK for %s", self.cfg["CALLSIGN"])
            else:
                logging.warning("Unexpected logresp (no 'verified'/'unverified'): %s", logresp)
        except socket.timeout:
            logging.warning("No logresp received from APRS-IS server")

    def drain(self):
        """Read and discard what the server has sent since the last call.

        APRS-IS keeps sending to a connected client (keepalive "#" lines
        every ~20 s, and any filtered traffic). Unread, it fills the socket's
        receive queue until the server can't deliver and resets the
        connection. Reading it here also notices a connection the server
        has closed, so the next send reconnects first instead of failing.
        """
        if self.sock is None:
            return
        try:
            self.sock.setblocking(False)
            while True:
                try:
                    data = self.sock.recv(4096)
                except (BlockingIOError, InterruptedError):
                    break
                if not data:
                    logging.warning("APRS-IS server closed the connection")
                    self.close()
                    return
                for line in data.decode("ascii", "ignore").splitlines():
                    if line.strip():
                        logging.debug("APRS-IS: %s", line.strip())
        except OSError as exc:
            logging.warning("APRS-IS connection lost (%s)", exc)
            self.close()
            return
        self.sock.settimeout(15)

    def send_packet(self, packet):
        self.drain()
        if self.sock is None:
            self.connect()
        try:
            self.sock.sendall((packet + "\r\n").encode("ascii", "ignore"))
            logging.info("Sent: %s", packet)
        except OSError as exc:
            logging.warning("Send failed (%s), reconnecting once", exc)
            self.connect()  # raises ValueError if unverified
            self.sock.sendall((packet + "\r\n").encode("ascii", "ignore"))
            logging.info("Sent (after reconnect): %s", packet)

    def close(self):
        if hasattr(self, "_file") and self._file is not None:
            try:
                self._file.close()
            except OSError:
                pass
            self._file = None
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None


# ---------------------------------------------------------------------
# APRS telemetry (LTE/5G stats as analog channels)
#
# APRS telemetry channels are transmitted as single bytes (0-255), so
# each real-world value is mapped through a linear equation:
#   actual = a*raw^2 + b*raw + c   (we only ever use b=1, a=0: actual = raw + c)
# i.e. raw = actual - c. The receiving client (aprs.fi etc.) re-applies
# the same equation (broadcast once via an EQNS message) to recover the
# real value for display/graphing.
#
# Channels used here:
#   1: RSRP (dBm)   range ~-140..-44   -> c=-140 (raw = dBm+140, 0..96)
#   2: RSRQ (dB)    range ~-20..0      -> c=-20  (raw = dB+20,   0..20)
#   3: SINR (dB)    range ~-20..30     -> c=-20  (raw = dB+20,   0..50)
#   4: Temp (C)     range ~-40..120    -> c=-40  (raw = C+40,    0..160)
#   5: unused (reserved, sent as 0)
#   Digital bits: bit0 = is 5G (NSA or SA), bit1 = is 5G-SA specifically
# ---------------------------------------------------------------------

TELEMETRY_EQNS = {
    "RSRP": (0, 1, -140),
    "RSRQ": (0, 1, -20),
    "SINR": (0, 1, -20),
    "Temp": (0, 1, -40),
}


def _clamp_byte(v):
    return max(0, min(255, int(round(v))))


def get_router_model_name(api_path="/sbin/api", timeout=5):
    """Return router model name via RutOS API, or None on failure."""
    try:
        out = subprocess.run(
            [api_path, "GET", "/system/device/status"],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if out.returncode != 0:
            logging.debug(
                "%s GET /system/device/status exited %d: %s",
                api_path,
                out.returncode,
                out.stdout.strip() or out.stderr.strip(),
            )
            return None

        payload = json.loads(out.stdout)
        model_name = (
            payload.get("http_body", {})
            .get("data", {})
            .get("board", {})
            .get("model", {})
            .get("name")
        )
        if isinstance(model_name, str):
            model_name = model_name.strip()
            if model_name:
                return model_name
    except Exception as exc:  # noqa: BLE001
        logging.debug("Could not read router model name from %s: %s", api_path, exc)

    return None


def get_modem_capabilities(api_path="/sbin/api", timeout=5):
    """Return basic modem capability flags from RutOS API, or None on failure."""
    try:
        out = subprocess.run(
            [api_path, "GET", "/modems/status"],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if out.returncode != 0:
            logging.debug(
                "%s GET /modems/status exited %d: %s",
                api_path,
                out.returncode,
                out.stdout.strip() or out.stderr.strip(),
            )
            return None

        payload = json.loads(out.stdout)
        modems = payload.get("http_body", {}).get("data", [])
        if not isinstance(modems, list) or not modems:
            return None

        modem = next((m for m in modems if isinstance(m, dict) and m.get("primary")), None)
        if modem is None:
            modem = next((m for m in modems if isinstance(m, dict)), None)
        if modem is None:
            return None

        conntype = str(modem.get("conntype") or "").upper()
        ntype = str(modem.get("ntype") or "").upper()
        service_modes = modem.get("service_modes")
        mode_keys = []
        if isinstance(service_modes, dict):
            mode_keys = [str(k).upper() for k in service_modes.keys()]

        has_5g = (
            "5G" in conntype
            or "NR" in conntype
            or "5G" in ntype
            or "NR" in ntype
            or any("5G" in k or "NR" in k for k in mode_keys)
        )

        return {"has_5g": bool(has_5g)}
    except Exception as exc:  # noqa: BLE001
        logging.debug("Could not read modem capabilities from %s: %s", api_path, exc)
        return None


def load_telemetry_seq(path):
    """Persisted telemetry sequence counter, so a restart doesn't reset
    to T#000 (which aprs.fi and other clients reject as a duplicate if
    they already saw that sequence number recently)."""
    try:
        with open(path, "r") as fh:
            return int(fh.read().strip()) % 1000
    except (OSError, ValueError):
        return 0


def save_telemetry_seq(path, seq):
    try:
        with open(path, "w") as fh:
            fh.write(str(seq % 1000))
    except OSError as exc:
        logging.debug("Could not persist telemetry sequence to %s: %s", path, exc)


def build_operator_status_packet(cfg, operator_key):
    """A plain APRS status packet (data type '>') carrying the current
    mobile operator name + MCC/MNC as free text. Sent only when the
    operator changes, separate from position beacons and telemetry -
    shows up in aprs.fi's station info / message history, not tied to
    any numeric telemetry channel."""
    return f"{cfg['CALLSIGN']}>{cfg.get('DESTINATION') or 'APRS'},TCPIP*:>{operator_key}"


def build_telemetry_data_packet(cfg, seq, stats, digital_profile="5g"):
    """T#sequence,val1,val2,val3,val4,val5,bbbbbbbb"""
    def raw(value, key):
        if value is None:
            return 0
        _, _, c = TELEMETRY_EQNS[key]
        return _clamp_byte(value - c)

    v1 = raw(stats.get("rsrp_dbm"), "RSRP")
    v2 = raw(stats.get("rsrq_db"), "RSRQ")
    v3 = raw(stats.get("sinr_db"), "SINR")
    v4 = raw(stats.get("temp_c"), "Temp")
    v5 = 0

    conn_type = (stats.get("conn_type") or "").upper()
    if digital_profile == "lte":
        is_lte = 1 if ("LTE" in conn_type or "4G" in conn_type) else 0
        is_lte_a = 1 if ("LTE-A" in conn_type or "4G+" in conn_type or "+" in conn_type) else 0
        bits = f"{is_lte}{is_lte_a}000000"
    else:
        is_5g = 1 if "5G" in conn_type else 0
        is_5g_sa = 1 if "5G-SA" in conn_type or "SA" == conn_type else 0
        bits = f"{is_5g}{is_5g_sa}000000"

    seq = seq % 1000

    # Free-text comment after the bitfield (allowed by the APRS telemetry
    # spec): operator name + MCC/MNC, since those don't fit into a single
    # 0-255 telemetry byte the way the numeric channels do.
    comment_parts = []
    if stats.get("operator_name"):
        comment_parts.append(stats["operator_name"])
    if stats.get("operator_num"):
        comment_parts.append(stats["operator_num"])
    comment = " ".join(comment_parts)

    body = f"T#{seq:03d},{v1},{v2},{v3},{v4},{v5},{bits}"
    if comment:
        body = f"{body},{comment}"
    return f"{cfg['CALLSIGN']}>{cfg.get('DESTINATION') or 'APRS'},TCPIP*:{body}"


def build_telemetry_defs_packets(cfg, device_name=None, digital_labels=("5G", "5G-SA")):
    """PARM/UNIT/EQNS/BITS messages - tell the receiving client what the
    channels mean and how to decode them. Sent rarely (defaults to
    every 6h) since they're only needed once per client/session."""
    call = cfg["CALLSIGN"]
    destination = cfg.get("DESTINATION") or "APRS"
    # Pad callsign to 9 chars as required by the APRS message spec
    call_padded = f"{call:<9.9s}"

    bit1_label, bit2_label = digital_labels
    parm = f":{call_padded}:PARM.RSRP,RSRQ,SINR,Temp,unused,{bit1_label},{bit2_label}"
    unit = f":{call_padded}:UNIT.dBm,dB,dB,C,n/a,{bit1_label},{bit2_label}"
    eqns_parts = []
    for key in ("RSRP", "RSRQ", "SINR", "Temp"):
        a, b, c = TELEMETRY_EQNS[key]
        eqns_parts.append(f"{a},{b},{c}")
    eqns_parts.append("0,1,0")  # channel 5 (Operator index): raw value as-is, no scaling
    eqns = f":{call_padded}:EQNS.{','.join(eqns_parts)}"

    # BITS definition: 8 sense characters (1 = bit's PARM label applies
    # when set) followed by a project title. Without this, aprs.fi shows
    # a generic "11111111" placeholder on the Telemetry definitions page
    # instead of reflecting our actual two used bits - this is purely a
    # one-time label, separate from the live 0/1 values sent in each T#
    # data packet (those have always been correct).
    model_title = (device_name or "Router").replace(",", " ").strip()
    bits_def = f":{call_padded}:BITS.11000000,{model_title}"

    # NOTE the explicit ":" before {parm}/{unit}/{eqns}/{bits_def} below:
    # this is the standard single TNC2 header/info delimiter (same as used
    # for position packets). parm/unit/eqns/bits_def themselves *also*
    # start with ":" - that second colon is the APRS message-format data
    # type identifier, not a delimiter. Both colons are required; APRS
    # clients reject the packet as malformed without the first one
    # (confirmed via aprs.fi raw packet log).
    return [
        f"{call}>{destination},TCPIP*:{parm}",
        f"{call}>{destination},TCPIP*:{unit}",
        f"{call}>{destination},TCPIP*:{eqns}",
        f"{call}>{destination},TCPIP*:{bits_def}",
    ]


# ---------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------

def setup_logging(cfg):
    level = getattr(logging, str(cfg.get("LOG_LEVEL", "INFO")).upper(), logging.INFO)
    handlers = [logging.StreamHandler(sys.stdout)]
    log_file = cfg.get("LOG_FILE")
    if log_file:
        try:
            max_bytes = max(0, int(cfg.get("LOG_MAX_BYTES") or 0))
            backups = max(0, int(cfg.get("LOG_BACKUPS") or 0))
            if max_bytes and backups:
                # Rotates to LOG_FILE.1 ... LOG_FILE.<LOG_BACKUPS>
                handlers.append(logging.handlers.RotatingFileHandler(
                    log_file, maxBytes=max_bytes, backupCount=backups))
            else:
                handlers.append(logging.FileHandler(log_file))
        except OSError as exc:
            print(f"Could not open log file {log_file}: {exc}", file=sys.stderr)
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=handlers,
    )


def run(cfg, dry_run=False, once=False):
    smart = SmartBeacon(cfg)
    conn = None if dry_run else AprsIsConnection(cfg)
    prev_fix = None

    telemetry_enabled = bool(cfg.get("TELEMETRY_ENABLED"))
    telemetry_seq = load_telemetry_seq(cfg["TELEMETRY_SEQ_FILE"]) if telemetry_enabled else 0
    router_model_name = get_router_model_name() if telemetry_enabled else None
    modem_caps = get_modem_capabilities() if telemetry_enabled else None
    telemetry_digital_profile = "5g"
    telemetry_digital_labels = ("5G", "5G-SA")
    if telemetry_enabled and modem_caps and not modem_caps.get("has_5g"):
        telemetry_digital_profile = "lte"
        telemetry_digital_labels = ("LTE", "LTE-A")
    if telemetry_enabled and router_model_name:
        logging.info("Detected router model for telemetry labels: %s", router_model_name)
    if telemetry_enabled:
        logging.info(
            "Telemetry digital bits profile: %s (%s, %s)",
            telemetry_digital_profile,
            telemetry_digital_labels[0],
            telemetry_digital_labels[1],
        )
    last_telemetry_sent = 0.0
    last_defs_sent = 0.0
    last_operator_status = ""
    last_operator_status_sent = 0.0

    static_lat = cfg.get("STATIC_LAT") or ""
    static_lon = cfg.get("STATIC_LON") or ""
    use_static = bool(str(static_lat).strip()) and bool(str(static_lon).strip())

    while True:
        if use_static:
            fix = {
                "lat": float(static_lat),
                "lon": float(static_lon),
                "speed_kn": 0.0,
                "fix": True,
                "alt_m": None,
                "accuracy": None,
                "time": time.time(),
            }
        else:
            fix = read_gps_fix(cfg["GPSCTL_PATH"])

        if fix is None or not fix.get("fix", True):
            logging.warning("No valid GPS fix this cycle, skipping")
            prev_fix = None
        else:
            heading = None
            if prev_fix is not None:
                moved_m = haversine_m(prev_fix["lat"], prev_fix["lon"], fix["lat"], fix["lon"])
                if moved_m >= 3.0:
                    heading = bearing_deg(prev_fix["lat"], prev_fix["lon"], fix["lat"], fix["lon"])
                else:
                    heading = smart.last_beacon_heading
            # Fallback: use GPS-reported course when we have no calculated heading
            if heading is None and fix.get("gps_course") is not None:
                heading = fix["gps_course"]
                logging.debug("Using GPS-reported course %.1f (no calculated heading yet)", heading)

            speed_kmh = (fix.get("speed_kn") or 0.0) * 1.852
            now = time.time()
            send, reason = smart.should_beacon(now, speed_kmh, heading)
            logging.debug(
                "fix=%.5f,%.5f speed=%.1fkm/h heading=%s -> beacon=%s (%s)",
                fix["lat"], fix["lon"], speed_kmh, heading, send, reason,
            )

            if send:
                packet = build_position_packet(cfg, fix, heading)
                if dry_run:
                    print(packet)
                else:
                    try:
                        conn.send_packet(packet)
                        logging.info("Sent (%s): %s", reason, packet)
                        smart.mark_sent(now, heading)
                    except Exception as exc:  # noqa: BLE001
                        logging.error("Failed to send beacon: %s", exc)

            prev_fix = fix

        # ---- Telemetry (LTE/5G stats), independent of position beacons ----
        if telemetry_enabled:
            now = time.time()

            if now - last_defs_sent >= cfg["TELEMETRY_DEFS_INTERVAL_S"]:
                defs_packets = build_telemetry_defs_packets(
                    cfg,
                    router_model_name,
                    telemetry_digital_labels,
                )
                if dry_run:
                    for p in defs_packets:
                        print(p)
                else:
                    try:
                        for p in defs_packets:
                            conn.send_packet(p)
                        logging.info("Sent telemetry PARM/UNIT/EQNS definitions")
                        last_defs_sent = now
                    except Exception as exc:  # noqa: BLE001
                        logging.error("Failed to send telemetry definitions: %s", exc)

            if now - last_telemetry_sent >= cfg["TELEMETRY_INTERVAL_S"]:
                stats = collect_lte_stats(cfg["GSMCTL_PATH"])

                packet = build_telemetry_data_packet(
                    cfg,
                    telemetry_seq,
                    stats,
                    telemetry_digital_profile,
                )
                if dry_run:
                    print(packet)
                else:
                    try:
                        conn.send_packet(packet)
                        logging.debug("Telemetry stats: %s", stats)
                    except Exception as exc:  # noqa: BLE001
                        logging.error("Failed to send telemetry: %s", exc)
                telemetry_seq = (telemetry_seq + 1) % 1000
                if not dry_run:
                    save_telemetry_seq(cfg["TELEMETRY_SEQ_FILE"], telemetry_seq)
                last_telemetry_sent = now

                # Operator name as a separate APRS status packet, sent only
                # when it actually changes (e.g. crossing a border while
                # roaming), with a cooldown so flapping between two towers
                # at a border doesn't spam the channel.
                operator_key = " ".join(
                    p for p in (stats.get("operator_name"), stats.get("operator_num")) if p
                )
                cooldown_ok = (now - last_operator_status_sent) >= cfg["OPERATOR_STATUS_COOLDOWN_S"]
                if operator_key and operator_key != last_operator_status and cooldown_ok:
                    status_packet = build_operator_status_packet(cfg, operator_key)
                    if dry_run:
                        print(status_packet)
                    else:
                        try:
                            conn.send_packet(status_packet)
                        except Exception as exc:  # noqa: BLE001
                            logging.error("Failed to send operator status: %s", exc)
                    last_operator_status = operator_key
                    last_operator_status_sent = now

        if once:
            break
        if conn is not None:
            conn.drain()
        time.sleep(max(1.0, cfg["POLL_INTERVAL"]))


def main():
    parser = argparse.ArgumentParser(description="SmartBeaconing APRS-IS tracker for RUTX50")
    parser.add_argument("--config", default=DEFAULT_CONFIG_PATH, help="Path to config.conf")
    parser.add_argument("--diagnose", action="store_true", help="Print raw gpsctl output and exit")
    parser.add_argument("--dry-run", action="store_true", help="Build packets but never send to APRS-IS")
    parser.add_argument("--once", action="store_true", help="Run a single poll/decide cycle then exit")
    args = parser.parse_args()

    cfg = load_config(args.config)
    setup_logging(cfg)

    if args.diagnose:
        diagnose_gps(cfg["GPSCTL_PATH"])
        return

    if cfg["CALLSIGN"] == DEFAULTS["CALLSIGN"]:
        logging.warning(
            "CALLSIGN is still the placeholder %s - edit %s before going on the air!",
            DEFAULTS["CALLSIGN"], args.config,
        )

    try:
        run(cfg, dry_run=args.dry_run, once=args.once)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
