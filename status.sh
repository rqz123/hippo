#!/usr/bin/env bash
REPO="$(cd "$(dirname "$0")" && pwd)"

if [ ! -f "$REPO/.env" ]; then
  echo "ERROR: .env not found."
  exit 1
fi

set -a
# shellcheck disable=SC1091
source "$REPO/.env"
set +a

GW="${GATEWAY_PORT:-8000}"
OC="${OURCENTS_PORT:-8001}"
TH="${THREAD_PORT:-8002}"
BN="${BRAIN_PORT:-8003}"

UNITS=""
[ -f "$HOME/.config/systemd/user/hippo.target" ] && UNITS=1

# Memory of everything serving a port (the uvicorn process and its children), in MB
mem_mb() {
    local pids
    pids=$(lsof -ti ":$1" -sTCP:LISTEN 2>/dev/null | tr '\n' ' ')
    [ -z "$pids" ] && return
    for p in $pids; do echo "$p"; pgrep -P "$p"; done | sort -u | xargs -r ps -o rss= -p 2>/dev/null \
        | awk '{s += $1} END {if (s) printf "%d", s / 1024}'
}

TOTAL_MB=0
check() {
    local name=$1 port=$2 url=$3 unit=$4 mb extra=""
    mb=$(mem_mb "$port")
    [ -n "$mb" ] && { extra="  ${mb} MB"; TOTAL_MB=$((TOTAL_MB + mb)); }
    [ -n "$UNITS" ] && extra="$extra  [systemd: $(systemctl --user is-active "$unit" 2>/dev/null)]"
    if curl -sf --max-time 2 "$url" > /dev/null 2>&1; then
        echo "  ✓ ${name}  :${port}${extra}"
    else
        echo "  ✗ ${name}  :${port}  (not responding)${extra}"
    fi
}

echo "Hippo Platform — Service Status"
echo ""
check "gateway " "$GW" "http://127.0.0.1:${GW}/health" hippo-gateway
check "ourcents" "$OC" "http://127.0.0.1:${OC}/api/ourcents/health" hippo-ourcents
check "thread  " "$TH" "http://127.0.0.1:${TH}/api/thread/health" hippo-thread
check "brain   " "$BN" "http://127.0.0.1:${BN}/api/brain/health" hippo-brain
echo "  Hippo memory: ${TOTAL_MB} MB   (free for new work: $(awk '/MemAvailable/ {printf "%d", $2/1024}' /proc/meminfo) MB)"
[ -n "$UNITS" ] && echo "  Autostart: hippo.target $(systemctl --user is-enabled hippo.target 2>/dev/null)"

echo ""
echo "Channels:"
CH=$(curl -sf --max-time 3 "http://127.0.0.1:${GW}/api/channels/status" 2>/dev/null)
if [ -n "$CH" ]; then
    echo "$CH" | python3 -c 'import json,sys
for k, v in json.load(sys.stdin).items():
    print("  %s %-9s %s" % ("✓" if v.get("ok") else "✗", k, v.get("detail", "")))'
else
    echo "  ? gateway not reachable"
fi
