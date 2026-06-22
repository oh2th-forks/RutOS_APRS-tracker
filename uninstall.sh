#!/bin/sh
# uninstall.sh - removes aprs_smartbeacon from a RUTX50
set -e

INITD_PATH=/etc/init.d/aprs_smartbeacon
INSTALL_DIR=/etc/aprs_smartbeacon

if [ -x "$INITD_PATH" ]; then
	"$INITD_PATH" stop || true
	"$INITD_PATH" disable || true
	rm -f "$INITD_PATH"
fi

echo "Keeping $INSTALL_DIR/config.conf in case you want to reinstall later."
echo "Remove the script but not the config:"
rm -f "$INSTALL_DIR/aprs_smartbeacon.py" "$INSTALL_DIR/config.conf.new"

echo "Done. To remove the config too: rm -rf $INSTALL_DIR"
