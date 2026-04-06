#!/bin/bash
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

PID_FILE="$SCRIPT_DIR/scanner.pid"

# Check if already running
if [ -f "$PID_FILE" ]; then
    PID=$(cat "$PID_FILE")
    if kill -0 "$PID" 2>/dev/null; then
        echo "Scanner is already running (PID: $PID)"
        echo "Run ./stop.sh first to restart."
        exit 1
    else
        rm -f "$PID_FILE"
    fi
fi

# Check venv exists
if [ ! -d "venv" ]; then
    echo "Virtual environment not found. Run ./install.sh first."
    exit 1
fi

# Check config
SCAN_DIR=$(./venv/bin/python3 -c "from config import SCAN_DIRECTORY; print(SCAN_DIRECTORY)" 2>/dev/null)
if [ -z "$SCAN_DIR" ]; then
    echo "ERROR: SCAN_DIRECTORY is not set in config.py"
    echo "Edit config.py and set the path to your UClip downloads directory."
    exit 1
fi

# Get run mode from config (override with --background/-b or --foreground/-f flags)
RUN_MODE=$(./venv/bin/python3 -c "from config import RUN_MODE; print(RUN_MODE)" 2>/dev/null)
RUN_MODE=${RUN_MODE:-foreground}

if [ "$1" = "--background" ] || [ "$1" = "-b" ]; then
    RUN_MODE="background"
elif [ "$1" = "--foreground" ] || [ "$1" = "-f" ]; then
    RUN_MODE="foreground"
fi

if [ "$RUN_MODE" = "background" ]; then
    echo "Starting scanner in background..."
    echo "  Scan directory: $SCAN_DIR"
    echo "  Logs: $SCRIPT_DIR/logs/scanner.log"
    ./venv/bin/python3 scanner.py >> "$SCRIPT_DIR/logs/scanner_stdout.log" 2>&1 &
    echo "  PID: $!"
    echo ""
    echo "Use ./stop.sh to stop it."
    echo "Tail logs: tail -f $SCRIPT_DIR/logs/scanner.log"
else
    # Run in foreground with live status display
    ./venv/bin/python3 scanner.py
fi
