# =============================================================================
# UClip-Claude Integration Configuration
# =============================================================================
# Edit these variables to match your setup, or re-run ./install.sh

# Path to your UClip downloads directory (the host-side mount).
# This should match the volume mount path in your docker-compose.yml.
# Example: "/home/user/downloads" or "/mnt/storage/videos"
SCAN_DIRECTORY = ""

# How often the scanner checks for new tagged videos (in minutes).
# Default: 5
SCAN_INTERVAL_MINUTES = 5

# Tags to watch for in filenames. Videos with these tags will be
# queued for Claude analysis and auto-clipping.
# Example: ["CLIP"] will match files containing "[CLIP]" in the name.
WATCH_TAGS = ["CLIP"]

# Fallback clip duration range in seconds.
# Only used for plain [CLIP] tags without parameters.
# When AI Clipping is enabled in UClip, each video gets its own
# settings via the tag (e.g. [CLIP-3-15-60]).
CLIP_DURATION_MIN = 30
CLIP_DURATION_MAX = 90

# Fallback clips per video.
# Only used for plain [CLIP] tags without parameters.
CLIPS_PER_VIDEO = 3

# Where to save generated clips. Leave empty to save in a "clips" subfolder
# under each channel's directory (e.g., downloads/ChannelName/clips/).
CLIPS_OUTPUT_DIR = ""

# Run mode: "foreground" shows live status in terminal, "background" runs silently.
RUN_MODE = "foreground"

# Logging level: DEBUG, INFO, WARNING, ERROR
LOG_LEVEL = "INFO"

# Path to ffmpeg binary. Leave empty to use system default.
FFMPEG_PATH = ""

# Audio analysis settings
# Volume sampling interval in seconds (lower = more detail but larger files)
AUDIO_SAMPLE_INTERVAL = 1.0

# Peak detection threshold in dB (moments louder than this are flagged)
PEAK_THRESHOLD_DB = -10.0

# Max CPU threads for FFmpeg analysis (1 = minimal impact, 0 = auto/all cores)
FFMPEG_THREADS = 1
