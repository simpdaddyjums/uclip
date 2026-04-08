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
- Rate limit delay indicator in queue view
- Speed/throttle controls to avoid YouTube rate limiting
- Per-channel scan intervals (hourly, daily, weekly, etc.)
- Date filters: download videos after, before, or between specific dates
- Dark cyberpunk-themed UI
- Optional: AI-powered auto-clipping via Claude integration
- Whisper transcription with progress tracking, queue management, and retry
- Hey Claude mode: in-video voice commands to trigger clips
- Clip adjuster: fine-tune clip start/end times with video player and timeline sliders
- YouTube cookie authentication for age-restricted or bot-blocked videos
- Share clips via expiring public links
- Reclip: re-run AI clipping on completed downloads
- Filter clips by channel or Hey Claude status

## Quick Start

### 1. Clone the repo
```bash
git clone https://github.com/YOUR_USERNAME/uclip.git
cd uclip
```

### 2. Configure
```bash
cp docker-compose.example.yml docker-compose.yml
```

Edit `docker-compose.yml` and set:
- **Port**: Change `5050:5000` if needed
- **Download path**: Change `/path/to/your/downloads` to where you want videos saved
- **Secret key**: Change to a random string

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
| `SECRET_KEY` | `change-me-in-production` | Flask secret key |
| `TZ` | `America/Los_Angeles` | Container timezone |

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
    2024-01-15_Video Title.en.vtt          # YouTube transcript
    2024-01-15_Video Title.whisper.vtt     # Whisper transcript (if no YouTube one)
    2024-01-15_Video Title.transcript.txt  # Compact transcript for Claude
    2024-01-15_Video Title.analysis.txt    # Audio analysis for Claude
    clips/                                 # AI-generated clips
      2024-01-15_Video Title_clip1_Funny_Moment.mp4
      [HC] 2024-01-15_Video Title_clip2_Hey_Claude_Clip.mp4  # Hey Claude clip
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
Per-channel setting to automatically delete video files after N days (based on download date, not publish date). Options: 7, 14, 30, 60, 90, 180, 365 days. Only deletes source video files — clips are never auto-deleted.

### Per-Channel Scan Interval
Each channel can have its own scan frequency (1h, 3h, 6h, 12h, daily, every 2 days, weekly) or use the global interval from Settings. Channels are skipped during background checks if they were scanned more recently than their configured interval.

### Date Filters
Per-channel date filtering controls which videos get downloaded:
- **Download all after date**: Only videos uploaded after the specified date
- **Download all before date**: Only videos uploaded before the specified date
- **Download between dates**: Only videos uploaded within the date range

When a date filter is active, scans fetch full metadata per video (slower than normal scans) but show a live progress bar. Videos with unknown upload dates are skipped when filtering is active.

### Rate Limit Delay
When "Sleep Between Downloads" is configured in Settings, the queue tab shows a banner indicating the delay. During an active delay, it shows the countdown (e.g. "Waiting 30s (rate limit delay)"). When not actively waiting, it shows the configured delay so you know what to expect.

### YouTube Authentication
Upload YouTube cookies in Settings > YouTube Authentication to bypass "Sign in to confirm you're not a bot" errors. The cookies file (Netscape format) is used by yt-dlp for all downloads. Upload a new file to replace existing cookies, or delete them to revert to unauthenticated downloads.

## AI Clipping (Optional)

UClip can integrate with Claude (Anthropic's AI) to automatically identify funny/entertaining moments in videos and create clips.

### Requirements
- Claude Code CLI installed on the host (for the scheduled task that analyzes videos)

### Setup
1. Enable AI Clipping in Settings > Claude Integration
2. Create a Claude scheduled task that reads the clip queue and writes clip instructions (the scanner runs inside the container automatically)

### How It Works
1. Tag videos with `[CLIP]` (manually or via channel auto-clip setting)
2. Scanner generates audio analysis + compact transcript
3. If no YouTube transcript exists, Whisper generates one locally (base model, CPU)
4. Claude reads the transcript, identifies best moments
5. Scanner cuts clips with FFmpeg (re-encoded for frame-accurate cuts)
6. Clips appear in the Clips tab

### Tag Format
When AI Clipping is enabled, tags encode clip parameters:
- `[CLIP-3-15-60]` = 3 clips, 15s min, 60s max
- Parameters are set per-channel or per-download in the GUI

### Whisper Transcription
When a video has no YouTube transcript available, UClip uses faster-whisper (base model, CPU, int8) to generate one locally. Features:
- Progress bar showing transcription progress with estimated completion
- Transcription queue with reordering (move to top)
- Cancel active transcriptions
- Failed transcriptions with error categories and retry
- Remove videos from AI processing (persists across container restarts)
- Configurable priority threshold: videos longer than X minutes are pushed to the end of the transcription queue
- Whisper model is loaded once and cached in memory

### Hey Claude Mode
When enabled per-video or per-channel, Claude listens for "Hey Claude" voice commands spoken in the video transcript. This lets content creators or viewers direct Claude to clip specific moments in real time.

How it works:
- Speaker says "Hey Claude, clip that" → Claude grabs ~60 seconds before the command
- Speaker says "Hey Claude, grab the last 2 minutes" → Claude uses the specified duration
- Hey Claude clips bypass normal duration limits (capped at 5 minutes unless explicitly asked for more)
- Hey Claude clips are extra — they don't count against the normal clip count
- Clips triggered by Hey Claude are tagged with a purple "Hey Claude" badge in the Clips tab
- Detection is lenient with transcription errors ("hey Cloud", "a Claude", etc.)

Enable it via:
- Per-video: Check "Hey Claude mode" in the download form under AI Clip options
- Per-channel: Check "Hey Claude mode" in channel settings under AI Clip options

### Clip Adjuster
Fine-tune any clip's start and end times after it's been cut:
1. Click **Adjust** on any clip card in the Clips tab
2. The full source video loads in a player with a timeline
3. Drag the cyan handles or use the number inputs to set exact start/end times
4. Click **Preview selection** to play just the selected range
5. Click **Save adjusted clip** to re-cut — the modal closes immediately and the clip shows "Processing..." until done

### Clip End Buffer
A configurable buffer (default 2 seconds) is added after each clip's end timestamp so clips don't cut before the punchline. Adjustable in Settings under "Clip End Buffer."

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
- `GET /api/clips` - List clips (supports `?sort=`, `?order=`, `?search=`)
- `GET /api/clips/play?path=...` - Stream clip (supports range requests)
- `GET /api/clips/thumbnail?path=...` - Get clip thumbnail
- `GET /api/clips/source?path=...` - Stream source video for a clip (for adjuster)
- `GET /api/clips/source-info?path=...` - Get source video info (path, duration)
- `POST /api/clips/recut` - Re-cut clip with new times `{"clip_path": "...", "start": 10, "end": 45}`
- `POST /api/clips/repair` - Fix all clips missing faststart (moov atom)
- `POST /api/clips/delete` - Delete clip `{"path": "..."}`

### Sharing
- `POST /api/clips/share` - Create a share link for a clip `{"clip_path": "...", "expires_hours": 48}`
- `GET /api/clips/shares` - List all active share links
- `DELETE /api/clips/shares/:id` - Revoke a share link

### Cookies
- `POST /api/settings/cookies` - Upload YouTube cookies file (multipart form)
- `DELETE /api/settings/cookies` - Delete stored cookies

### Reclip
- `POST /api/downloads/:id/reclip` - Re-run AI clipping on a completed download

### AI Queue
- `GET /api/ai/status` - Scanner state, Whisper progress, pending/failed lists
- `GET /api/ai/log` - Activity log
- `POST /api/ai/scan` - Trigger AI scan
- `POST /api/ai/whisper-cancel` - Cancel active Whisper transcription
- `POST /api/ai/whisper/move-top` - Move video to top of Whisper queue
- `POST /api/ai/queue/remove` - Remove video from AI processing
- `POST /api/ai/queue/readd` - Re-add removed video
- `POST /api/ai/queue/move-top` - Move video to top of AI clip queue
- `GET /api/ai/removed` - List videos removed from AI processing

### Settings
- `GET /api/settings` - Get all settings
- `PUT /api/settings` - Update settings

### Channel Scanning
- `POST /api/channels/:id/check` - Scan channel (async with progress when date filter active)
- `GET /api/channels/:id/scan-progress` - Poll scan progress

### Channel Settings Reference

Each channel has independent settings saved via the **Save** button:

| Setting | Description |
|---------|-------------|
| Auto-download new | Queue new uploads automatically (first scan seeds existing videos as skipped, then downloads only new uploads going forward) |
| Download all videos | Queue entire backlog |
| Include streams | Also scan the /streams tab |
| Quality | Per-channel quality override |
| Scan every | Per-channel check interval (or use global) |
| Auto-delete | Delete videos after N days (videos only, not clips) |
| Auto-tag | Tags applied to all downloads from this channel |
| Date filter | Only download videos after/before/between dates |
| AI Clip | Enable AI-powered clip generation |
| Hey Claude mode | Listen for "Hey Claude" voice commands in videos |

## Tech Stack

- **Backend**: Python 3.12, Flask, yt-dlp, FFmpeg, faster-whisper, Node.js
- **Database**: SQLite (WAL mode)
- **Frontend**: Vanilla HTML/CSS/JS
- **Container**: Docker with docker-compose

## Disclaimer

This tool uses [yt-dlp](https://github.com/yt-dlp/yt-dlp) to download videos from YouTube and is not officially supported or endorsed by YouTube. Use at your own risk.

## License

MIT
