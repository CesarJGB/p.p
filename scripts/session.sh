#!/usr/bin/env bash
# Start/stop the persistent capture+control session.
set -euo pipefail
cd "$(dirname "$0")/.."
case "${1:-start}" in
  start)
    pkill -f "live_sessio[n].py" 2>/dev/null || true
    sleep 0.5
    rm -f artifacts/STOP
    mkdir -p logs
    PYTHONPATH=src setsid .venv/bin/python scripts/live_session.py \
      --port 7801 --max-size 1024 --max-fps 12 --bitrate 900000 \
      > logs/session.log 2>&1 < /dev/null &
    for i in $(seq 1 40); do
      if .venv/bin/python scripts/ctl.py ping >/dev/null 2>&1; then echo "session up"; exit 0; fi
      sleep 0.5
    done
    echo "session failed to start"; tail -20 logs/session.log; exit 1
    ;;
  stop)
    .venv/bin/python scripts/ctl.py quit >/dev/null 2>&1 || true
    pkill -f "live_sessio[n].py" 2>/dev/null || true
    echo "session stopped"
    ;;
  *)
    echo "usage: $0 {start|stop}"; exit 2;;
esac
