#!/bin/bash
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PID_FILE="$SCRIPT_DIR/scanner.pid"

if [ ! -f "$PID_FILE" ]; then
    echo "Scanner is not running (no PID file found)."
    exit 0
fi

PID=$(cat "$PID_FILE")

if kill -0 "$PID" 2>/dev/null; then
    echo "Stopping scanner (PID: $PID)..."
    kill "$PID"
    # Wait up to 10 seconds for graceful shutdown
    for i in $(seq 1 10); do
        if ! kill -0 "$PID" 2>/dev/null; then
            break
        fi
        sleep 1
    done
    # Force kill if still running
    if kill -0 "$PID" 2>/dev/null; then
        echo "Force killing scanner..."
        kill -9 "$PID"
    fi
    echo "Scanner stopped."
else
    echo "Scanner process (PID: $PID) is not running."
fi

rm -f "$PID_FILE"
