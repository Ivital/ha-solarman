#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
cd "$HOME/deye-monitoring-src"
SHA=${1:?main commit}
RELEASE=${2:?release gate run}
INFRA=${3:?infrastructure run}
PYTHON="$HOME/.venvs/rakurs-browser/bin/python"
test -x "$PYTHON"
CSV="${4:-$HOME/RAKURS-V166-WIRE-20261213-152852-IuMUJ7SE/frames.partial.csv}"
test -s "$CSV"
test "$(sha256sum "$CSV" | cut -d" " -f1)" = "371a206d078381bbc8ad4da6279cf1c433875e0796d66de79ef53caac1b890ef"
test "$(git rev-parse origin/main)" = "$SHA"
git show "$SHA:deploy/rakurs/standalone/ops/deploy_v166_web_main.sh" |
    bash -s -- "$SHA" "$RELEASE" "$INFRA"
test "$(git rev-parse HEAD)" = "$SHA"
for service in rakurs-standalone rakurs-poller rakurs-decoder nginx; do
    systemctl is-active "$service.service"
done
LOG=$(mktemp "$HOME/RAKURS-V166-BATTERY_STATS-$(date +%Y%m%d-%H%M%S)-XXXXXXXX.log")
echo "REPORT=$LOG"
systemctl is-active rakurs-alert-monitor.timer
"$PYTHON" -B tests/manual_rakurs_v166_battery_stats.py "$CSV" </dev/tty 2>&1 | tee "$LOG"
git log -1 --format='%H %s'
echo "RAKURS_V166_BATTERY_STATS=PASS G7=OPEN"
