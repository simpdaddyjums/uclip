# UClip

Self-hosted YouTube video downloader with a web GUI, automatic channel monitoring, transcript downloads, and optional AI-powered clip generation via Claude.

## Features

- Download videos from YouTube channels automatically
- Download individual videos by URL (to server or directly to browser)
- Download auto-generated transcripts with timestamps
- Organize downloads by channel: `ChannelName/YYYY-MM-DD_Title.mp4`
- Per-channel quality settings (Best, 1080p, 720p, 480p, Audio)
- Tag videos for organization or AI clipping
- Auto-delete old videos after configurable number of days
- Include livestreams/streams from channels
- Schedule channel checks (interval or specific time/frequency)
- Download queue with progress, retry, priority, sort, bulk actions
- Speed/throttle controls to avoid YouTube rate limiting
- Dark cyberpunk-themed UI
- Optional: AI-powered auto-clipping via Claude integration

## Quick Start

### 1. Using Docker Hub (easiest)
```bash
mkdir uclip && cd uclip
```

Create a `docker-compose.yml`:
```yaml
services:
  uclip:
    image: jimjamjum/uclip:latest
    ports:
      - "5050:5000"
    volumes:
      - ./data:/app/data
      - /path/to/your/downloads:/downloads
    environment:
      - DOWNLOAD_DIR=/downloads
      - DATABASE_PATH=/app/data/uclip.db
      - SECRET_KEY=change-me-to-something-random
    restart: unless-stopped
```

### Or build from source
```bash
git clone https://github.com/simpdaddyjums/uclip.git
cd uclip
```

### 2. Configure

Edit `docker-compose.yml` and set:
- **Port**: Change `5050:5000` if needed
- **Download path**: Change `/path/to/your/downloads` to where you want videos saved
- **Secret key**: Not currently used, reserved for future user authentication. Set to any random string.

### 3. Build and run
```bash
docker compose build
docker compose up -d
```

### 4. Open the GUI
Navigate to `http://localhost:5050`

## Configuration

All configuration is done through the web GUI under the Settings tab.

### Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `DOWNLOAD_DIR` | `/downloads` | Video download directory inside the container |
| `DATABASE_PATH` | `/app/data/uclip.db` | SQLite database path |
| `SECRET_KEY` | `change-me-in-production` | Not currently used. Reserved for future authentication. |

### Volume Mounts

| Container Path | Description |
|---------------|-------------|
| `/app/data` | Database persistence (bind mount required) |
| `/downloads` | Video storage (bind mount to your desired location) |

### Quality Presets

| Preset | Description |
|--------|-------------|
| `best` | Highest quality video + audio available |
| `1080p` | Max 1080p video + best audio |
| `720p` | Max 720p video + best audio |
| `480p` | Max 480p video + best audio |
| `audio` | Audio only, extracted as MP3 |

## File Organization

```
downloads/
  ChannelName/
    2024-01-15_Video Title.mp4
    2024-01-15_Video Title.en.vtt      # Transcript
    clips/                              # AI-generated clips
      2024-01-15_Video Title_clip1_Funny Moment.mp4
```

## Settings

### Channel Check Schedule
- **Simple interval**: Check every X hours
- **Scheduled**: Pick frequency (6h, 12h, daily, every other day, weekly, monthly) and time of day

### Speed & Throttle Workarounds
YouTube throttles bulk downloads. These settings help:
- **Minimum Download Speed (KB/s)**: Aborts and retries if speed drops below threshold
- **Max Download Speed (MB/s)**: Rate limit to fly under YouTube's radar
- **Sleep Between Downloads**: Pause between downloads
- **Randomize sleep**: Varies sleep duration for natural patterns

### Auto-Delete
Per-channel setting to automatically delete video files after N days (based on download date, not publish date). Options: 7, 14, 30, 60, 90, 180, 365 days.

## AI Clipping (Optional)

UClip can integrate with Claude (Anthropic's AI) to automatically identify funny/entertaining moments in videos and create clips. This is entirely optional — UClip works as a full video downloader without it.

### How the Three Components Connect

```
┌─────────────────────────────────────────────────────────┐
│  UClip Docker Container (web GUI)                       │
│  - You tag a video with [CLIP] in the GUI               │
│  - The tag gets added to the actual filename on disk     │
│  - e.g. "My Video.mp4" → "My Video [CLIP-3-15-60].mp4" │
└──────────────────────┬──────────────────────────────────┘
                       │ Videos saved to shared download directory
                       ▼
┌─────────────────────────────────────────────────────────┐
│  Python Scanner Script (runs on your host machine)      │
│  - Scans the download directory for files with [CLIP]   │
│  - Generates audio analysis (.analysis.txt) via FFmpeg  │
│  - Converts transcript (.vtt → .transcript.txt)         │
│  - Adds video to clip_queue.txt for Claude              │
│  - After Claude analyzes: cuts clips with FFmpeg         │
│  - Removes [CLIP] tag from filename when done           │
└──────────┬──────────────────────────────┬───────────────┘
           │ Writes clip_queue.txt        │ Reads clip_instructions.json
           ▼                              ▲
┌─────────────────────────────────────────────────────────┐
│  Claude Scheduled Task (runs every ~10 minutes)         │
│  - Reads clip_queue.txt to find videos to analyze       │
│  - Reads .transcript.txt (primary: finds funny moments) │
│  - Reads .analysis.txt (secondary: audio peaks/silence) │
│  - Writes clip timestamps to clip_instructions.json     │
└─────────────────────────────────────────────────────────┘
```

**Key concept:** The three components communicate through the filesystem. UClip tags files, the scanner reads those tagged files and writes queue files, Claude reads the queue and writes instructions, the scanner reads instructions and cuts clips. No direct API calls between them.

### Requirements
- **UClip** running in Docker (this project)
- **Claude Code CLI** installed on the host machine (https://claude.ai/code)
- **Python 3** on the host machine
- **FFmpeg** on the host machine (`brew install ffmpeg` / `sudo apt install ffmpeg`)
- The download directory must be accessible from both Docker and the host

### Setup Step by Step

#### 1. Enable AI Clipping in UClip
Open the UClip web GUI, go to **Settings > Claude Integration**, and check **"Enable AI Clipping"**. Set your default clip count, min/max seconds. Optionally check **"Show Clips tab"** to browse generated clips.

#### 2. Install the Scanner Script
The scanner runs on your host machine (not inside Docker) because it needs access to FFmpeg and the filesystem.

```bash
cd scripts/uclipclaude_integration
./install.sh
```

The installer will:
- Check for ffmpeg, ffprobe, python3
- Create a Python virtual environment
- Walk you through configuration (scan directory, intervals, etc.)
- Create required files

**Important:** Set the scan directory to the same path you mounted as the download volume in `docker-compose.yml`.

#### 3. Start the Scanner
```bash
# Foreground (live dashboard showing status)
./start.sh

# Background (silent, logs to file)
./start.sh -b

# Stop
./stop.sh
```

The scanner runs continuously, checking for new tagged videos every few minutes.

#### 4. Create the Claude Scheduled Task
In Claude Code, create a scheduled task that reads the clip queue and writes clip instructions. Full setup instructions and the exact prompt to use are in:

```
scripts/uclipclaude_integration/CLAUDE_TASK_SETUP.md
```

This includes:
- The Claude permissions needed (`~/.claude/settings.json`)
- The full prompt to use for the scheduled task
- How to test it

#### 5. Set Up Channels or Tag Videos
Two ways to tag videos for clipping:

**Per channel (automatic):** On the Channels tab, check **"AI Clip"** on a channel. Set clips count, min/max seconds. All new downloads from that channel will be auto-tagged.

**Per video (manual):** On the Download tab, check **"AI Clip this video"** before downloading. Or click **"+ tag"** on any video in the Queue tab and type `CLIP`.

#### 6. Watch It Work
1. A tagged video appears in the download directory with `[CLIP-3-15-60]` in its filename
2. The scanner detects it, generates audio analysis and a compact transcript
3. The scanner adds it to `clip_queue.txt`
4. Claude's scheduled task reads the queue, analyzes the transcript for funny moments
5. Claude writes clip timestamps to `clip_instructions.json`
6. The scanner reads the instructions and cuts clips with FFmpeg (lossless, instant)
7. Clips are saved to `ChannelName/clips/` and the `[CLIP]` tag is removed from the original
8. Clips appear in the Clips tab in the UClip GUI

### Tag Format
When AI Clipping is enabled in UClip settings, tags encode clip parameters:
- `[CLIP]` — uses fallback defaults from the scanner's `config.py`
- `[CLIP-3-15-60]` — 3 clips, 15 second minimum, 60 second maximum
- `[CLIP-5-5-30]` — 5 clips, 5 second minimum, 30 second maximum
- Format: `[CLIP-{count}-{min_seconds}-{max_seconds}]`

### File Communication

| File | Created By | Read By | Purpose |
|------|-----------|---------|---------|
| `[CLIP-X-Y-Z]` in filename | UClip | Scanner | Signals a video needs clipping |
| `.analysis.txt` | Scanner (FFmpeg) | Claude | Audio peaks and silence periods |
| `.transcript.txt` | Scanner | Claude | Compact dialogue with timestamps |
| `clip_queue.txt` | Scanner | Claude | List of videos waiting for analysis |
| `clip_instructions.json` | Claude | Scanner | Timestamps and titles for clips |

### Scanner Live Dashboard
When running in foreground mode, the scanner shows a live status display:
```
=====================================================
  UClip-Claude Integration Scanner
=====================================================
  Status:           RUNNING
  Scan directory:   /path/to/downloads
  Watch tags:       CLIP
  Scan interval:    5 min
-------------------------------------------------------
  Tagged videos found:     2
  In clip queue:           1
  Pending instructions:    0
-------------------------------------------------------
  Last scan:        16:45:23
  Next scan in:     3m 12s
-------------------------------------------------------
  Clip settings:    Uses UClip portal settings
                    per video when available.
  Fallback:         3 clips, 30-90s
                    (used for plain [CLIP] tags)
=====================================================
```

## API

UClip exposes a REST API. All endpoints return JSON.

### Channels
- `GET /api/channels` - List channels
- `POST /api/channels` - Add channel `{"url": "..."}`
- `PUT /api/channels/:id` - Update channel settings
- `DELETE /api/channels/:id` - Remove channel
- `POST /api/channels/:id/check` - Scan for new videos

### Downloads
- `POST /api/download` - Queue download(s) `{"url": "...", "quality": "1080p"}`
- `POST /api/download/direct` - Download directly to browser
- `GET /api/downloads` - List downloads (supports `?status=`, `?sort=`, `?order=`, `?tag=`)
- `DELETE /api/downloads/:id` - Delete download + files
- `POST /api/downloads/:id/retry` - Retry failed download
- `POST /api/downloads/:id/prioritize` - Move to top of queue
- `PUT /api/downloads/:id/tags` - Update tags
- `GET /api/downloads/:id/file` - Download video file
- `GET /api/downloads/:id/transcript` - Download transcript
- `POST /api/downloads/clear` - Bulk delete `{"status": "completed"}`

### Clips
- `GET /api/clips` - List clips (supports `?sort=`, `?order=`)
- `GET /api/clips/play?path=...` - Stream clip
- `GET /api/clips/thumbnail?path=...` - Get clip thumbnail
- `POST /api/clips/delete` - Delete clip `{"path": "..."}`

### Settings
- `GET /api/settings` - Get all settings
- `PUT /api/settings` - Update settings

## Tech Stack

- **Backend**: Python 3.12, Flask, yt-dlp, FFmpeg
- **Database**: SQLite (WAL mode)
- **Frontend**: Vanilla HTML/CSS/JS
- **Container**: Docker with docker-compose

## License

MIT
