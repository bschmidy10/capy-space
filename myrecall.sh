#!/bin/bash
# Start, stop and open Capy Space on macOS (and Linux). The counterpart of myrecall.ps1's start / stop / open.
#   ./myrecall.sh start     run the server in the background (log: data/console.log)
#   ./myrecall.sh run       run it in this terminal (Ctrl+C stops it)
#   ./myrecall.sh stop      stop it (and the model servers it started)
#   ./myrecall.sh status    is it running?
#   ./myrecall.sh open      open the web UI in your browser
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
PY="$ROOT/venv/bin/python"
APP="$ROOT/app/myrecall.py"
PORT="$("$PY" -c 'import json,sys
try: print(int(json.load(open(sys.argv[1])).get("web_port", 18200)))
except Exception: print(18200)' "$ROOT/config.json" 2>/dev/null || echo 18200)"
pids() { pgrep -f "$APP" || true; }
url() { echo "http://127.0.0.1:$PORT/?t=$(cat "$ROOT/data/token.txt")"; }

case "${1:-}" in
  start)
    if [ -n "$(pids)" ]; then echo "Capy Space is already running."; exit 0; fi
    mkdir -p "$ROOT/data"
    nohup "$PY" "$APP" >> "$ROOT/data/console.log" 2>&1 &
    for _ in $(seq 1 30); do
      if [ -f "$ROOT/data/token.txt" ] && curl -s -o /dev/null "http://127.0.0.1:$PORT/"; then echo "Capy Space started."; exit 0; fi
      sleep 1
    done
    echo "Capy Space didn't answer yet; see $ROOT/data/console.log and data/myrecall.log"; exit 1 ;;
  run)
    exec "$PY" "$APP" ;;
  stop)
    p="$(pids)"
    if [ -z "$p" ]; then echo "Capy Space isn't running."; exit 0; fi
    kill -TERM $p   # Capy saves meeting notes and stops its model servers on the way out
    for _ in $(seq 1 15); do [ -z "$(pids)" ] && { echo "Stopped."; exit 0; }; sleep 1; done
    kill -KILL $p 2>/dev/null || true; echo "Stopped (forced)." ;;
  status)
    if [ -n "$(pids)" ]; then echo "running (pid $(pids | tr '\n' ' '))"; else echo "not running"; fi ;;
  open)
    u="$(url)"
    if command -v open >/dev/null; then open "$u"; else xdg-open "$u"; fi ;;
  *)
    echo "usage: $0 start|run|stop|status|open"; exit 2 ;;
esac
