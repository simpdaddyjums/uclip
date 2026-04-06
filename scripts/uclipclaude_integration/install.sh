#!/bin/bash
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
CONFIG_FILE="$SCRIPT_DIR/config.py"
cd "$SCRIPT_DIR"

echo ""
echo "================================================"
echo "  UClip-Claude Integration Installer"
echo "================================================"
echo ""

# --- Check dependencies ---
echo "Checking dependencies..."
if ! command -v ffmpeg &> /dev/null; then
    echo ""
    echo "  [ERROR] ffmpeg is not installed."
    echo "  macOS:   brew install ffmpeg"
    echo "  Linux:   sudo apt install ffmpeg"
    echo "  Windows: Download from ffmpeg.org"
    exit 1
fi
echo "  [OK] ffmpeg found: $(which ffmpeg)"

if ! command -v ffprobe &> /dev/null; then
    echo "  [ERROR] ffprobe is not installed (should come with ffmpeg)."
    exit 1
fi
echo "  [OK] ffprobe found: $(which ffprobe)"

if ! command -v python3 &> /dev/null; then
    echo "  [ERROR] python3 is not installed."
    exit 1
fi
echo "  [OK] python3 found: $(python3 --version)"
echo ""

# --- Create virtual environment ---
if [ ! -d "venv" ]; then
    echo "Creating virtual environment..."
    python3 -m venv venv
    echo "  [OK] Virtual environment created"
else
    echo "  [OK] Virtual environment already exists"
fi

# Activate venv (cross-platform)
if [ -f "venv/bin/activate" ]; then
    source venv/bin/activate
elif [ -f "venv/Scripts/activate" ]; then
    source venv/Scripts/activate
fi

pip install --quiet --upgrade pip
if [ -f "requirements.txt" ]; then
    pip install --quiet -r requirements.txt 2>/dev/null || true
fi
echo ""

# --- Interactive setup ---
echo "================================================"
echo "  Configuration"
echo "================================================"
echo ""
echo "Answer the following questions to set up your config."
echo "Press Enter to skip any option and leave it at the default."
echo ""

# Use Python for config updates (cross-platform, no sed dependency)
update_config() {
    local key="$1"
    local value="$2"
    local is_string="$3"

    if [ -n "$value" ]; then
        python3 -c "
import re, sys
key = sys.argv[1]
value = sys.argv[2]
is_string = sys.argv[3] == 'true'
with open('$CONFIG_FILE', 'r') as f:
    content = f.read()
if is_string:
    replacement = f'{key} = \"{value}\"'
else:
    replacement = f'{key} = {value}'
content = re.sub(rf'^{re.escape(key)} = .*', replacement, content, flags=re.MULTILINE)
with open('$CONFIG_FILE', 'w') as f:
    f.write(content)
" "$key" "$value" "$is_string"
    fi
}

update_config_list() {
    local key="$1"
    local value="$2"

    if [ -n "$value" ]; then
        python3 -c "
import re, sys
key = sys.argv[1]
raw = sys.argv[2]
tags = [t.strip().upper() for t in raw.split(',') if t.strip()]
pylist = '[' + ', '.join('\"' + t + '\"' for t in tags) + ']'
with open('$CONFIG_FILE', 'r') as f:
    content = f.read()
content = re.sub(rf'^{re.escape(key)} = .*', f'{key} = {pylist}', content, flags=re.MULTILINE)
with open('$CONFIG_FILE', 'w') as f:
    f.write(content)
" "$key" "$value"
    fi
}

# 1. Scan directory
echo "1) Scan Directory"
echo "   Path to your UClip downloads folder on this machine."
echo "   This should match the volume mount in your docker-compose.yml."
echo "   Example: /path/to/your/downloads"
read -p "   Path: " scan_dir
update_config "SCAN_DIRECTORY" "$scan_dir" "true"
echo ""

# 2. Scan interval
echo "2) Scan Interval"
echo "   How often to check for new tagged videos (in minutes)."
echo "   Default: 5"
read -p "   Minutes [5]: " scan_interval
update_config "SCAN_INTERVAL_MINUTES" "$scan_interval" "false"
echo ""

# 3. Watch tags
echo "3) Watch Tags"
echo "   Tags to look for in filenames. Comma-separated."
echo "   These should match tags set in the UClip web GUI."
echo "   Default: CLIP"
read -p "   Tags [CLIP]: " watch_tags
update_config_list "WATCH_TAGS" "$watch_tags"
echo ""

# 4. Clip duration (fallback)
echo "4) Fallback Clip Duration Range (seconds)"
echo "   Only used for plain [CLIP] tags without parameters."
echo "   When AI Clipping is enabled in UClip, each video gets"
echo "   its own settings via the tag (e.g. [CLIP-3-15-60])."
echo "   Min: 1-300, Max: 1-300"
echo "   Default: 30 - 90"
read -p "   Min [30]: " clip_min
read -p "   Max [90]: " clip_max
update_config "CLIP_DURATION_MIN" "$clip_min" "false"
update_config "CLIP_DURATION_MAX" "$clip_max" "false"
echo ""

# 5. Clips per video (fallback)
echo "5) Fallback Clips Per Video"
echo "   Only used for plain [CLIP] tags without parameters."
echo "   Default: 3"
read -p "   Count [3]: " clips_count
update_config "CLIPS_PER_VIDEO" "$clips_count" "false"
echo ""

# 6. Clips output directory
echo "6) Clips Output Directory"
echo "   Where to save generated clips."
echo "   Leave empty to save in a 'clips' subfolder under each channel."
echo "   Example: /path/to/downloads/ChannelName/clips/"
read -p "   Path [channel/clips/]: " clips_dir
update_config "CLIPS_OUTPUT_DIR" "$clips_dir" "true"
echo ""

# 7. Run mode
echo "7) Run Mode"
echo "   foreground: Shows live status dashboard in the terminal"
echo "   background: Runs silently, logs to file only"
echo "   Default: foreground"
read -p "   Mode [foreground]: " run_mode
if [ -n "$run_mode" ]; then
    run_mode=$(echo "$run_mode" | tr '[:upper:]' '[:lower:]')
    update_config "RUN_MODE" "$run_mode" "true"
fi
echo ""

# 8. Log level
echo "8) Log Level"
echo "   Options: DEBUG, INFO, WARNING, ERROR"
echo "   Default: INFO"
read -p "   Level [INFO]: " log_level
if [ -n "$log_level" ]; then
    log_level=$(echo "$log_level" | tr '[:lower:]' '[:upper:]')
    update_config "LOG_LEVEL" "$log_level" "true"
fi
echo ""

# 9. FFmpeg threads
echo "9) FFmpeg CPU Threads"
echo "   Limits CPU usage during audio analysis."
echo "   1 = minimal system impact, 0 = use all cores"
echo "   Default: 1"
read -p "   Threads [1]: " ffmpeg_threads
update_config "FFMPEG_THREADS" "$ffmpeg_threads" "false"
echo ""

# 10. Peak threshold
echo "10) Audio Peak Detection Threshold (dB)"
echo "    Moments louder than this are flagged as peaks."
echo "    Default: -10.0"
read -p "    Threshold [-10.0]: " peak_db
update_config "PEAK_THRESHOLD_DB" "$peak_db" "false"
echo ""

# --- Create required files ---
if [ ! -f "$SCRIPT_DIR/clip_instructions.json" ]; then
    echo "[]" > "$SCRIPT_DIR/clip_instructions.json"
    echo "  [OK] Created clip_instructions.json"
fi
mkdir -p "$SCRIPT_DIR/logs"

# --- Done ---
echo "================================================"
echo "  Installation complete!"
echo "================================================"
echo ""
echo "  Your configuration has been saved to:"
echo "  $CONFIG_FILE"
echo ""
echo "  You can change any setting later by editing that file."
echo ""
echo "  Next steps:"
echo "    ./start.sh              Start the scanner (uses configured run mode)"
echo "    ./start.sh -b           Force background mode"
echo "    ./start.sh -f           Force foreground mode"
echo "    ./stop.sh               Stop the scanner"
echo ""
echo "  Logs are written to: $SCRIPT_DIR/logs/scanner.log"
echo ""
echo "  Note: You also need a Claude scheduled task for AI clipping."
echo "  See CLAUDE_TASK_SETUP.md for instructions."
echo ""
