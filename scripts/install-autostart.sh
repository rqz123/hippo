#!/usr/bin/env bash
# Start Hippo at boot, like earshot-headless: systemd --user units + linger.
#   scripts/install-autostart.sh            install, enable and start hippo.target
#   scripts/install-autostart.sh --remove   stop, disable and remove the units
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
UNITS="$REPO/deploy/systemd"
DEST="$HOME/.config/systemd/user"
NAMES=(hippo.target hippo-gateway.service hippo-ourcents.service hippo-thread.service hippo-brain.service)

if [ "$REPO" != "$HOME/projects/hippo" ]; then
  echo "The units assume the repository at ~/projects/hippo (found $REPO)." >&2
  exit 1
fi

if [ "${1:-}" = "--remove" ]; then
  systemctl --user disable --now hippo.target 2>/dev/null || true
  for n in "${NAMES[@]}"; do rm -f "$DEST/$n"; done
  systemctl --user daemon-reload
  echo "Hippo autostart removed. Start it by hand with ./start.sh."
  exit 0
fi

[ -f "$REPO/.env" ] || { echo "ERROR: $REPO/.env not found." >&2; exit 1; }
mkdir -p "$DEST" "$REPO/.logs" "$REPO/data"

# Processes from the old start.sh (setsid + .pids) would hold the ports and poll Telegram twice.
if [ -f "$REPO/.pids" ]; then
  HIPPO_NO_UNITS=1 "$REPO/stop.sh"
fi

for n in "${NAMES[@]}"; do cp "$UNITS/$n" "$DEST/$n"; done
systemctl --user daemon-reload
systemctl --user enable hippo.target "${NAMES[@]:1}"
systemctl --user restart hippo.target

if [ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null)" != "yes" ]; then
  echo ""
  echo "To start at boot without anyone logging in, run once:  sudo loginctl enable-linger $USER"
fi

echo ""
echo "Hippo starts at boot. Manage it with:"
echo "  systemctl --user status hippo.target      (or ./status.sh)"
echo "  ./start.sh  /  ./stop.sh                  (restart / stop the units)"
