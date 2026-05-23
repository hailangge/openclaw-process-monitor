#!/usr/bin/env bash
set -euo pipefail
LOG=${OPENCLAW_THERMAL_EVENT_WATCH_LOG:-${OPENCLAW_PROCESS_MONITOR_HOME:-$HOME/.openclaw}/logs/openclaw-thermal-event-watch.log}
THERMAL=${OPENCLAW_THERMAL_WATCHDOG:-${OPENCLAW_PROCESS_MONITOR_INSTALL_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}/scripts/openclaw-thermal-watchdog.py}
mkdir -p "$(dirname "$LOG")"
echo "$(date --iso-8601=seconds) thermal event monitor starting" >> "$LOG"
udevadm monitor --kernel --subsystem-match=thermal | while IFS= read -r line; do
  [ -n "$line" ] || continue
  echo "$(date --iso-8601=seconds) event: $line" >> "$LOG"
  case "$line" in
    KERNEL*) ;;
    *) continue ;;
  esac
  OPENCLAW_THERMAL_WATCHDOG_TRIGGER_SOURCE="kernel-thermal-event" \
  OPENCLAW_THERMAL_WATCHDOG_TRIGGER_DETAIL="$line" \
    /usr/bin/env python3 "$THERMAL" >> "$LOG" 2>&1 || true
done
