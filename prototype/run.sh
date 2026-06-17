#!/usr/bin/env bash
# Launch the Claude Code history viewer and open it in the browser.
set -e
PORT="${1:-8765}"
cd "$(dirname "$0")"
python3 server.py --port "$PORT" &
SERVER_PID=$!
sleep 1
open "http://localhost:$PORT" 2>/dev/null || true
trap 'kill $SERVER_PID 2>/dev/null' EXIT
wait $SERVER_PID
