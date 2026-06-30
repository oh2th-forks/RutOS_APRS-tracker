#!/bin/sh
# install.sh - installs aprs_smartbeacon onto a Teltonika RUTX50 (RutOS)
#
# Usage (on the router, after copying this whole folder e.g. via scp):
#   sh install.sh
#
set -e

INSTALL_DIR=/etc/aprs_smartbeacon
INITD_PATH=/etc/init.d/aprs_smartbeacon

HERE="$(cd "$(dirname "$0")" && pwd)"

echo "==> Checking for python3 ..."
if ! command -v python3 >/dev/null 2>&1; then
	echo "python3 not found."
	echo "Install it first: System -> Package Manager -> python3 (or python3-light)"
	echo "or via CLI: opkg update && opkg install python3-light"
	exit 1
fi

echo "==> Checking for gpsctl ..."
if ! command -v gpsctl >/dev/null 2>&1; then
	echo "WARNING: gpsctl not found on PATH. Make sure GPS is enabled on this"
	echo "device (Services -> GPS -> General) and that you are running this on"
	echo "the actual RUTX50, not a dev machine."
fi

echo "==> Creating $INSTALL_DIR"
mkdir -p "$INSTALL_DIR"

cp "$HERE/aprs_smartbeacon.py" "$INSTALL_DIR/aprs_smartbeacon.py"
chmod +x "$INSTALL_DIR/aprs_smartbeacon.py"

if [ -f "$INSTALL_DIR/config.conf" ]; then
	echo "==> Existing config.conf found, leaving it untouched."
	echo "    (new default shipped as config.conf.new for reference)"
	cp "$HERE/config.conf" "$INSTALL_DIR/config.conf.new"
else
	cp "$HERE/config.conf" "$INSTALL_DIR/config.conf"
	echo "==> Installed default config to $INSTALL_DIR/config.conf"
fi

cp "$HERE/init.d/aprs_smartbeacon" "$INITD_PATH"
chmod +x "$INITD_PATH"

echo "==> Creating $INSTALL_DIR/start.sh (boot delay wrapper)"
cat > "$INSTALL_DIR/start.sh" << 'STARTSH'
#!/bin/sh
# Wait for the network to come up before connecting to APRS-IS.
# RutOS starts services before mobile data is established; without
# this delay the script crashes immediately and procd gives up after
# 6 rapid crashes (crash loop). Increase the sleep value below if your
# router takes longer than 30s to get a data connection.
sleep 30
exec python3 /etc/aprs_smartbeacon/aprs_smartbeacon.py --config /etc/aprs_smartbeacon/config.conf
STARTSH
chmod +x "$INSTALL_DIR/start.sh"

echo ""
echo "==> Installed."
echo ""
echo "Next steps:"
echo "  1. Edit $INSTALL_DIR/config.conf - set at least CALLSIGN"
echo "     (e.g. CALLSIGN=OH2LAK-9), and check SYMBOL_CODE/COMMENT."
echo "  2. Quick test without touching the real APRS-IS network:"
echo "       python3 $INSTALL_DIR/aprs_smartbeacon.py --config $INSTALL_DIR/config.conf --diagnose"
echo "       python3 $INSTALL_DIR/aprs_smartbeacon.py --config $INSTALL_DIR/config.conf --dry-run --once"
echo "  3. Enable + start the service:"
echo "       $INITD_PATH enable"
echo "       $INITD_PATH start"
echo "     (waits ~30s before actually starting - see start.sh)"
echo "  4. Check it's alive:"
echo "       logread | grep aprs_smartbeacon"
echo "       tail -f /var/log/aprs_smartbeacon.log"
echo ""
