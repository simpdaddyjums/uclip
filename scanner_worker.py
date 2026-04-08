"""
UClip AI Clipping Scanner — runs inside the Docker container.

Background thread that:
1. Scans /downloads for videos with [CLIP] tags
2. Generates audio analysis via FFmpeg
3. Converts VTT transcripts to compact text
4. Maintains clip queue for Claude
5. Processes clip instructions written by Claude
6. Cuts clips with FFmpeg
7. Updates the DB to keep paths in sync
"""

import os
import re
import json
import time
import threading
import subprocess
import logging
from datetime import datetime, timedelta
from collections import deque
from pathlib import Path

from config import DOWNLOAD_DIR, QUALITY_PRESETS
from models import get_db, get_download, update_download

logger = logging.getLogger(__name__)

# --- Configuration (from DB settings) ---
def _get_setting(key, default=''):
    from models import get_setting
    return get_setting(key, default)

# --- Paths ---
DATA_DIR = Path(os.environ.get('DATABASE_PATH', '/app/data/uclip.db')).parent
QUEUE_FILE = DATA_DIR / "clip_queue.txt"
INSTRUCTIONS_FILE = DATA_DIR / "clip_instructions.json"
AI_REMOVED_FILE = DATA_DIR / "ai_removed.txt"
AI_PRIORITY_FILE = DATA_DIR / "ai_priority.txt"
WHISPER_PRIORITY_FILE = DATA_DIR / "whisper_priority.txt"

# --- In-memory activity log for the UI ---
_activity_log = deque(maxlen=200)
_log_lock = threading.Lock()

# --- Scanner state ---
_scanner_state = {
    'running': False,
    'last_scan': None,
    'next_scan': None,
    'tagged_count': 0,
    'queue_count': 0,
    'pending_count': 0,
    'completed_today': 0,
    'scan_interval_min': 5,
    'whisper_active': False,
    'whisper_file': '',
    'whisper_progress': 0,
    'whisper_duration': 0,
    'whisper_pending': [],    # files waiting for Whisper
    'whisper_completed': [],  # recently completed transcriptions
    'whisper_failed': [],     # failed transcriptions (retryable)
}

# Track active Whisper transcription to prevent re-entry
_whisper_active = set()
_whisper_failed_paths = set()  # paths that failed — won't auto-retry until user clicks Retry
_whisper_cancelled = set()     # paths where user cancelled Whisper
_ai_removed = set()            # paths removed from AI processing by user (also persisted to disk)
_ai_priority = set()           # paths that should go to top of AI queue
_whisper_lock = threading.Lock()
_whisper_semaphore = threading.Semaphore(1)  # only one Whisper job at a time

# Cached Whisper model — loaded once, reused across transcriptions
_whisper_model = None
_whisper_model_lock = threading.Lock()

# Prevent overlapping scan cycles
_scan_lock = threading.Lock()


def _load_path_set(filepath):
    """Load a set of paths from a text file."""
    result = set()
    if filepath.exists():
        try:
            lines = filepath.read_text().strip().splitlines()
            result.update(l.strip() for l in lines if l.strip())
        except Exception:
            pass
    return result


def _save_path_set(filepath, path_set):
    """Persist a set of paths to a text file."""
    try:
        filepath.write_text('\n'.join(sorted(path_set)) + '\n' if path_set else '')
    except Exception:
        pass


def _load_path_list(filepath):
    """Load an ordered list of paths from a text file."""
    if filepath.exists():
        try:
            lines = filepath.read_text().strip().splitlines()
            return [l.strip() for l in lines if l.strip()]
        except Exception:
            pass
    return []


def _save_path_list(filepath, path_list):
    """Persist an ordered list of paths to a text file."""
    try:
        filepath.write_text('\n'.join(path_list) + '\n' if path_list else '')
    except Exception:
        pass


# Persistent whisper queue ordering — paths listed here come first (in order)
_whisper_priority_order = []

# Load persisted state on module init
_ai_removed.update(_load_path_set(AI_REMOVED_FILE))
_ai_priority.update(_load_path_set(AI_PRIORITY_FILE))
_whisper_priority_order = _load_path_list(WHISPER_PRIORITY_FILE)


def ai_log(msg):
    """Add a message to the in-memory activity log and also log normally."""
    ts = datetime.now().strftime('%H:%M:%S')
    entry = f"[{ts}] {msg}"
    with _log_lock:
        _activity_log.append(entry)
    logger.info(f"[AI Scanner] {msg}")


def get_ai_log():
    """Get recent activity log entries."""
    with _log_lock:
        return list(_activity_log)


def get_scanner_state():
    """Get current scanner state for the API."""
    state = dict(_scanner_state)
    if state['last_scan']:
        state['last_scan_ago'] = _time_ago(state['last_scan'])
    if state['next_scan']:
        remaining = (state['next_scan'] - datetime.now()).total_seconds()
        state['next_scan_seconds'] = max(0, int(remaining))
    state['queue_count'] = _count_queue_entries()
    state['pending_count'] = _count_pending_instructions()
    return state


def _time_ago(dt):
    diff = (datetime.now() - dt).total_seconds()
    if diff < 60: return 'just now'
    if diff < 3600: return f'{int(diff/60)}m ago'
    return f'{int(diff/3600)}h ago'


# --- FFmpeg helpers ---

def _get_video_duration(video_path):
    try:
        result = subprocess.run(
            ['ffprobe', '-v', 'quiet', '-print_format', 'json',
             '-show_format', str(video_path)],
            capture_output=True, text=True, timeout=30
        )
        data = json.loads(result.stdout)
        return float(data['format']['duration'])
    except Exception as e:
        ai_log(f"Failed to get duration: {e}")
        return 0.0


def generate_audio_analysis(video_path, output_path):
    """Generate audio analysis using FFmpeg ebur128 + silencedetect."""
    ai_log(f"Generating audio analysis: {os.path.basename(video_path)}")
    duration = _get_video_duration(video_path)
    if duration <= 0:
        ai_log(f"Could not determine duration, skipping")
        return False

    ffmpeg_threads = _get_setting('ffmpeg_threads', '1')
    peak_threshold = float(_get_setting('peak_threshold_db', '-10.0'))

    cmd = [
        'nice', '-n', '15',
        'ffmpeg',
        '-threads', str(ffmpeg_threads),
        '-vn',
        '-i', str(video_path),
        '-filter_complex',
        '[0:a]asplit=2[a1][a2];'
        '[a1]silencedetect=noise=-30dB:d=1.5[out1];'
        '[a2]ebur128=peak=true[out2]',
        '-map', '[out1]', '-f', 'null', '-',
        '-map', '[out2]', '-f', 'null', '-'
    ]

    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True,
            timeout=int(duration) + 120
        )
        stderr_output = result.stderr
    except subprocess.TimeoutExpired:
        ai_log(f"FFmpeg timed out")
        return False
    except Exception as e:
        ai_log(f"FFmpeg error: {e}")
        return False

    # Parse ebur128 momentary loudness
    volume_data = []
    sample_interval = 1.0
    for line in stderr_output.split('\n'):
        match = re.search(r't:\s*(\d+\.?\d*)\s+.*?M:\s*(-?\d+\.?\d*)', line)
        if match:
            t = float(match.group(1))
            m_lufs = float(match.group(2))
            if m_lufs > -120:
                volume_data.append((t, m_lufs))

    # Downsample to ~1 per second
    if volume_data and len(volume_data) > duration:
        sampled = []
        last_t = -sample_interval
        for t, db in volume_data:
            if t - last_t >= sample_interval:
                sampled.append((t, db))
                last_t = t
        volume_data = sampled

    # Parse silence periods
    silence_periods = []
    starts = re.findall(r'silence_start:\s*(-?\d+\.?\d*)', stderr_output)
    ends = re.findall(r'silence_end:\s*(-?\d+\.?\d*)', stderr_output)
    for s, e in zip(starts, ends):
        silence_periods.append((float(s), float(e)))

    # Stats
    if volume_data:
        volumes = [v[1] for v in volume_data]
        avg_volume = sum(volumes) / len(volumes)
        peak_volume = max(volumes)
    else:
        avg_volume = -20.0
        peak_volume = -5.0

    # Top 30 peaks, 50 silence periods >2s
    peaks = sorted([(t, db) for t, db in volume_data if db > peak_threshold],
                   key=lambda x: x[1], reverse=True)[:30]
    peaks.sort(key=lambda x: x[0])
    significant_silence = [(s, e) for s, e in silence_periods if (e - s) >= 2.0][:50]

    video_name = os.path.basename(video_path)
    with open(output_path, 'w') as f:
        f.write(f"=== Audio Analysis: {video_name} ===\n")
        f.write(f"Duration: {duration:.1f}s\n")
        f.write(f"Average Volume: {avg_volume:.1f} LUFS\n")
        f.write(f"Peak Volume: {peak_volume:.1f} LUFS\n")
        f.write(f"Generated: {datetime.now().isoformat()}\n")
        f.write(f"\n=== Top Peak Moments (above {peak_threshold} LUFS, max 30) ===\n")
        if peaks:
            for t, db in peaks:
                f.write(f"{t:.1f}s: {db:.1f} LUFS\n")
        else:
            f.write("No significant peaks detected.\n")
        f.write(f"\n=== Silence Periods >2s (good cut points, max 50) ===\n")
        if significant_silence:
            for start, end in significant_silence:
                f.write(f"{start:.1f}s - {end:.1f}s ({end - start:.1f}s)\n")
        else:
            f.write("No significant silence periods detected.\n")

    ai_log(f"Analysis saved: {len(volume_data)} data points")
    return True


# --- Transcript conversion ---

def convert_vtt_to_text(vtt_path, output_path):
    """Convert VTT to compact 30-second block transcript, split if >7000 tokens."""
    ai_log(f"Converting transcript: {os.path.basename(vtt_path)}")
    try:
        with open(vtt_path, 'r', encoding='utf-8') as f:
            content = f.read()
    except Exception as e:
        ai_log(f"Failed to read VTT: {e}")
        return False

    lines = content.split('\n')
    entries = []
    current_time = None

    for line in lines:
        line = line.strip()
        if not line or line.startswith('WEBVTT') or line.startswith('Kind:') or \
           line.startswith('Language:') or line.startswith('NOTE'):
            continue
        ts_match = re.match(r'(\d{2}:\d{2}:\d{2})\.\d+\s*-->', line)
        if ts_match:
            current_time = ts_match.group(1)
            continue
        if line.startswith('align:') or line.startswith('position:'):
            continue
        clean = re.sub(r'<[^>]+>', '', line).strip()
        if not clean:
            continue
        if current_time:
            entries.append((current_time, clean))
            current_time = None

    # Deduplicate and convert to seconds
    seen_text = set()
    timed_lines = []
    for timestamp, text in entries:
        norm = text.lower().strip()
        if norm and norm not in seen_text:
            seen_text.add(norm)
            parts = timestamp.split(':')
            total_secs = int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
            timed_lines.append((total_secs, text))

    if not timed_lines:
        ai_log(f"No dialogue extracted")
        return False

    # Group into 30-second blocks
    BLOCK_SIZE = 30
    blocks = []
    current_block_start = 0
    current_block_texts = []

    for secs, text in timed_lines:
        block_start = (secs // BLOCK_SIZE) * BLOCK_SIZE
        if block_start != current_block_start and current_block_texts:
            m, s = divmod(current_block_start, 60)
            h, m = divmod(m, 60)
            ts = f"{h}:{m:02d}:{s:02d}" if h > 0 else f"{m}:{s:02d}"
            blocks.append(f"[{ts}] {' '.join(current_block_texts)}")
            current_block_texts = []
            current_block_start = block_start
        current_block_texts.append(text)

    if current_block_texts:
        m, s = divmod(current_block_start, 60)
        h, m = divmod(m, 60)
        ts = f"{h}:{m:02d}:{s:02d}" if h > 0 else f"{m}:{s:02d}"
        blocks.append(f"[{ts}] {' '.join(current_block_texts)}")

    # Token estimation and splitting
    MAX_TOKENS = 7000
    CHARS_PER_TOKEN = 4
    full_text = '\n'.join(blocks)
    estimated_tokens = len(full_text) // CHARS_PER_TOKEN

    if estimated_tokens <= MAX_TOKENS:
        with open(output_path, 'w', encoding='utf-8') as f:
            f.write(f"=== Transcript: {os.path.basename(vtt_path)} ===\n")
            f.write(f"Blocks: {len(blocks)} (each ~{BLOCK_SIZE}s)\n")
            f.write(f"Estimated tokens: {estimated_tokens}\nParts: 1 of 1\n\n")
            f.write(full_text + '\n')
    else:
        max_chars = MAX_TOKENS * CHARS_PER_TOKEN
        parts = []
        current_part, current_chars = [], 0
        for block in blocks:
            block_chars = len(block) + 1
            if current_chars + block_chars > max_chars and current_part:
                parts.append(current_part)
                current_part, current_chars = [], 0
            current_part.append(block)
            current_chars += block_chars
        if current_part:
            parts.append(current_part)

        base, ext = os.path.splitext(output_path)
        for i, part_blocks in enumerate(parts):
            part_path = f"{base}_part{i+1}{ext}"
            part_text = '\n'.join(part_blocks)
            with open(part_path, 'w', encoding='utf-8') as f:
                f.write(f"=== Transcript: {os.path.basename(vtt_path)} ===\n")
                f.write(f"Blocks: {len(part_blocks)} (each ~{BLOCK_SIZE}s)\n")
                f.write(f"Estimated tokens: {len(part_text)//CHARS_PER_TOKEN}\n")
                f.write(f"Parts: {i+1} of {len(parts)}\n\n")
                f.write(part_text + '\n')

        with open(output_path, 'w', encoding='utf-8') as f:
            f.write(f"=== Transcript: {os.path.basename(vtt_path)} ===\n")
            f.write(f"Total blocks: {len(blocks)}\nEstimated total tokens: {estimated_tokens}\n")
            f.write(f"Split into {len(parts)} parts:\n\n")
            for i in range(len(parts)):
                f.write(f"Part {i+1}: {base}_part{i+1}{ext}\n")

    ai_log(f"Transcript: {len(blocks)} blocks, ~{estimated_tokens} tokens")
    return True


# --- File helpers ---

def _get_analysis_path(video_path):
    return os.path.splitext(video_path)[0] + '.analysis.txt'


def _get_transcript_path(video_path):
    """Find VTT transcript, handling tags in filenames."""
    base = os.path.splitext(video_path)[0]
    for suffix in ['.en.vtt', '.en-orig.vtt', '.whisper.vtt', '.vtt']:
        if os.path.exists(base + suffix):
            return base + suffix

    clean_base = re.sub(r'\s*\[[A-Z0-9_-]+\]', '', base)
    for suffix in ['.en.vtt', '.en-orig.vtt', '.whisper.vtt', '.vtt']:
        if os.path.exists(clean_base + suffix):
            return clean_base + suffix

    directory = os.path.dirname(video_path)
    clean_stem = os.path.basename(clean_base)
    title_part = clean_stem.split('_', 1)[1] if '_' in clean_stem else clean_stem

    if os.path.isdir(directory):
        for f in os.listdir(directory):
            if not f.endswith('.vtt'):
                continue
            clean_f = re.sub(r'\s*\[[A-Z0-9_-]+\]', '', f)
            if title_part in clean_f:
                return os.path.join(directory, f)
    return ''


def _get_clean_transcript_path(video_path):
    return os.path.splitext(video_path)[0] + '.transcript.txt'


def _get_whisper_model():
    """Get or load the cached Whisper model."""
    global _whisper_model
    with _whisper_model_lock:
        if _whisper_model is None:
            from faster_whisper import WhisperModel
            ffmpeg_threads = int(_get_setting('ffmpeg_threads', '1'))
            ai_log("Loading Whisper model (base)...")
            _whisper_model = WhisperModel("base", device="cpu",
                                          cpu_threads=ffmpeg_threads,
                                          compute_type="int8")
            ai_log("Whisper model loaded")
        return _whisper_model


def _track_whisper_failure(video_path, error_msg, category='whisper'):
    """Record a Whisper failure so the UI can show it and offer retry.

    Categories:
    - 'audio_extract': FFmpeg failed to extract audio
    - 'whisper': Whisper transcription failed
    - 'model': Whisper model couldn't load
    - 'no_transcript': No YouTube or Whisper transcript available
    """
    ai_log(f"Transcript failed [{category}]: {error_msg}")
    _whisper_failed_paths.add(video_path)
    failed = _scanner_state['whisper_failed']
    # Update existing or add new
    existing = next((f for f in failed if f['path'] == video_path), None)
    if existing:
        existing['error'] = error_msg[:100]
        existing['category'] = category
        existing['time'] = datetime.now().strftime('%H:%M:%S')
    else:
        failed.append({
            'file': os.path.basename(video_path),
            'path': video_path,
            'error': error_msg[:100],
            'category': category,
            'time': datetime.now().strftime('%H:%M:%S'),
        })
    _scanner_state['whisper_failed'] = failed[-20:]


def retry_whisper(video_path):
    """Remove a file from the failed list and force a Whisper re-run."""
    _whisper_failed_paths.discard(video_path)
    _scanner_state['whisper_failed'] = [
        f for f in _scanner_state['whisper_failed'] if f['path'] != video_path
    ]
    # Delete existing broken VTT and compact transcript so Whisper re-runs
    whisper_vtt = os.path.splitext(video_path)[0] + '.whisper.vtt'
    clean_transcript = os.path.splitext(video_path)[0] + '.transcript.txt'
    for f in [whisper_vtt, clean_transcript]:
        if os.path.exists(f):
            try:
                os.remove(f)
                ai_log(f"Removed for retry: {os.path.basename(f)}")
            except OSError:
                pass
    # Also remove from queue so it gets re-added with transcript
    _remove_from_queue(video_path)
    ai_log(f"Retrying Whisper for: {os.path.basename(video_path)}")
    trigger_scan()


def cancel_whisper(video_path):
    """Cancel active Whisper transcription for a video."""
    _whisper_cancelled.add(video_path)
    ai_log(f"Cancelling Whisper for: {os.path.basename(video_path)}")


def remove_from_ai(video_path):
    """Remove a video from AI processing. Won't be re-added by scanner."""
    _ai_removed.add(video_path)
    _remove_from_queue(video_path)
    # Cancel Whisper if it's running
    if video_path in _whisper_active:
        _whisper_cancelled.add(video_path)
    # Remove from pending list immediately
    basename = os.path.basename(video_path)
    _scanner_state['whisper_pending'] = [
        p for p in _scanner_state['whisper_pending'] if p.get('path') != video_path and p.get('file') != basename
    ]
    # Remove from failed list
    _whisper_failed_paths.discard(video_path)
    _scanner_state['whisper_failed'] = [
        f for f in _scanner_state['whisper_failed'] if f['path'] != video_path
    ]
    _save_path_set(AI_REMOVED_FILE, _ai_removed)
    ai_log(f"Removed from AI: {basename}")


def readd_to_ai(video_path):
    """Re-add a video that was removed from AI processing."""
    _ai_removed.discard(video_path)
    _save_path_set(AI_REMOVED_FILE, _ai_removed)
    _whisper_failed_paths.discard(video_path)
    _scanner_state['whisper_failed'] = [
        f for f in _scanner_state['whisper_failed'] if f['path'] != video_path
    ]
    ai_log(f"Re-added to AI: {os.path.basename(video_path)}")
    trigger_scan()


def reclip_video(download_id):
    """Re-add a completed video to the AI clipping pipeline.
    Deletes old transcript/analysis so they regenerate fresh.
    Re-adds the CLIP tag and prioritizes in both whisper and AI queues."""
    from models import get_download, update_download
    dl = get_download(download_id)
    if not dl:
        return False, "Download not found"
    file_path = dl['file_path']
    if not file_path or not os.path.exists(file_path):
        return False, "Video file not found on disk"

    # Determine clip tag — use defaults
    default_count = int(_get_setting('default_clip_count', '3'))
    default_min = int(_get_setting('default_clip_min', '15'))
    default_max = int(_get_setting('default_clip_max', '60'))
    clip_tag = f"CLIP-{default_count}-{default_min}-{default_max}"

    # Delete old transcript, analysis, and compact transcript so they regenerate
    clean_base = re.sub(r'\s*\[[A-Z0-9_-]+\]', '', os.path.splitext(file_path)[0])
    for pattern in ['.whisper.vtt', '.en.vtt', '.en-orig.vtt', '.vtt',
                    '.transcript.txt', '.analysis.txt']:
        p = clean_base + pattern
        if os.path.exists(p):
            try:
                os.remove(p)
                ai_log(f"Deleted for reclip: {os.path.basename(p)}")
            except OSError:
                pass
    # Also check with the tagged base
    tagged_base = os.path.splitext(file_path)[0]
    for pattern in ['.whisper.vtt', '.transcript.txt', '.analysis.txt']:
        p = tagged_base + pattern
        if os.path.exists(p):
            try:
                os.remove(p)
            except OSError:
                pass

    # Clear transcript path in DB so scanner knows to regenerate
    update_download(download_id, transcript_path='', has_transcript=0, transcript_source='')

    # Remove from clip queue if already there
    _remove_from_queue(file_path)
    _remove_from_queue(clean_base + os.path.splitext(file_path)[1])

    # Re-add tag to DB
    existing_tags = dl.get('tags', '')
    if 'CLIP' not in existing_tags.upper():
        new_tags = f"{clip_tag},{existing_tags}" if existing_tags else clip_tag
        update_download(download_id, tags=new_tags)

    # Re-add tag to filename
    if f'[{clip_tag}]' not in file_path:
        base, ext = os.path.splitext(file_path)
        new_path = f"{base} [{clip_tag}]{ext}"
        try:
            os.rename(file_path, new_path)
            update_download(download_id, file_path=new_path)
            file_path = new_path
        except OSError as e:
            return False, f"Failed to rename file: {e}"

    # Clear from removed/failed sets
    _ai_removed.discard(file_path)
    _save_path_set(AI_REMOVED_FILE, _ai_removed)
    _whisper_failed_paths.discard(file_path)

    # Flag for priority in both queues
    global _whisper_priority_order
    if file_path not in _whisper_priority_order:
        _whisper_priority_order.insert(0, file_path)
        _save_path_list(WHISPER_PRIORITY_FILE, _whisper_priority_order)
    _ai_priority.add(file_path)
    _save_path_set(AI_PRIORITY_FILE, _ai_priority)

    ai_log(f"Re-clipping (fresh transcript + priority): {os.path.basename(file_path)}")
    trigger_scan()
    return True, "Video queued for re-clipping with fresh transcript"


def move_to_top_ai(video_path):
    """Move a video to the top of the AI clip queue."""
    if not QUEUE_FILE.exists():
        return
    content = QUEUE_FILE.read_text()
    lines = content.split('\n')
    # Find the block for this video
    target_block = None
    other_lines = []
    in_block = False
    current_block = []

    for line in lines:
        if line.strip() == '---':
            if in_block:
                block_text = '\n'.join(current_block)
                if video_path in block_text:
                    target_block = '---\n' + block_text + '\n---'
                else:
                    other_lines.append('---')
                    other_lines.extend(current_block)
                    other_lines.append('---')
                current_block = []
                in_block = False
            else:
                in_block = True
                current_block = []
        elif in_block:
            current_block.append(line)
        else:
            other_lines.append(line)

    if target_block:
        # Rebuild: header lines, then target block, then rest
        header = [l for l in other_lines if l.startswith('#')]
        rest = [l for l in other_lines if not l.startswith('#')]
        result = '\n'.join(header) + '\n' + target_block + '\n' + '\n'.join(rest) + '\n'
        QUEUE_FILE.write_text(result)
        ai_log(f"Moved to top of AI queue: {os.path.basename(video_path)}")


def get_ai_removed():
    """Get list of removed video paths for the API."""
    return list(_ai_removed)


def flag_ai_priority(video_path):
    """Flag a video to go to the top of the AI queue when the scanner picks it up."""
    _ai_priority.add(video_path)
    _save_path_set(AI_PRIORITY_FILE, _ai_priority)
    ai_log(f"Flagged for AI priority: {os.path.basename(video_path)}")


def move_whisper_to_top(video_path):
    """Move a video to the top of the Whisper transcription queue."""
    global _whisper_priority_order
    # Update in-memory pending list
    pending = _scanner_state['whisper_pending']
    target = None
    rest = []
    for p in pending:
        if p.get('path') == video_path:
            target = p
        else:
            rest.append(p)
    if target:
        _scanner_state['whisper_pending'] = [target] + rest
    # Persist priority order so it survives restarts
    _whisper_priority_order = [p for p in _whisper_priority_order if p != video_path]
    _whisper_priority_order.insert(0, video_path)
    _save_path_list(WHISPER_PRIORITY_FILE, _whisper_priority_order)
    ai_log(f"Moved to top of transcription queue: {os.path.basename(video_path)}")


def _start_whisper_background(video_path, output_vtt_path):
    """Run Whisper in a background thread so the scanner isn't blocked."""
    def _run():
        result = generate_whisper_transcript(video_path, output_vtt_path)
        if result is True:
            # Convert VTT to compact transcript immediately
            clean = _get_clean_transcript_path(video_path)
            if not os.path.exists(clean):
                convert_vtt_to_text(output_vtt_path, clean)
            # Remove from pending
            basename = os.path.basename(video_path)
            _scanner_state['whisper_pending'] = [
                p for p in _scanner_state['whisper_pending'] if p['file'] != basename
            ]

    t = threading.Thread(target=_run, daemon=True, name=f'whisper-{os.path.basename(video_path)[:30]}')
    t.start()


def generate_whisper_transcript(video_path, output_vtt_path):
    """Generate a VTT transcript using faster-whisper when YouTube captions aren't available.

    Long videos (above whisper_chunk_threshold_min, default 60 min) are transcribed in
    segments to cap peak RAM usage. Each segment is a short WAV extract (~30 min default),
    so memory never exceeds ~55 MB per segment instead of ~490 MB for a 2-hour full extract.
    """
    import tempfile
    import math

    # Prevent re-entry — skip if Whisper is already running on this file
    with _whisper_lock:
        if video_path in _whisper_active:
            ai_log(f"Whisper still in progress for: {os.path.basename(video_path)}, will retry next cycle")
            return None  # None = in progress (not a failure)
        _whisper_active.add(video_path)

    # Only one Whisper job runs at a time — wait for any previous to finish
    ai_log(f"Waiting for Whisper slot: {os.path.basename(video_path)}")
    _whisper_semaphore.acquire()

    # Write a lock file before starting. If the process is OOM-killed or crashes,
    # the lock file survives and will be detected on next startup to mark this as failed.
    lock_path = video_path + '.whisper_lock'
    try:
        with open(lock_path, 'w') as _lf:
            _lf.write(datetime.now().isoformat())
    except Exception:
        lock_path = None  # Can't write lock — proceed anyway, just won't recover cleanly

    try:
        duration = _get_video_duration(video_path)
        ai_log(f"Running Whisper transcription: {os.path.basename(video_path)}")
        ai_log(f"Duration: {duration/60:.0f} min — this may take a while...")

        _scanner_state['whisper_active'] = True
        _scanner_state['whisper_file'] = os.path.basename(video_path)
        _scanner_state['whisper_file_path'] = video_path
        _scanner_state['whisper_progress'] = 0
        _scanner_state['whisper_duration'] = duration

        ffmpeg_threads = _get_setting('ffmpeg_threads', '1')
        chunk_threshold_min = int(_get_setting('whisper_chunk_threshold_min', '60'))
        chunk_size_min = int(_get_setting('whisper_chunk_minutes', '30'))
        use_chunking = duration > chunk_threshold_min * 60

        try:
            model = _get_whisper_model()
        except ImportError:
            _track_whisper_failure(video_path, "faster-whisper not installed", "model")
            return False
        except Exception as e:
            _track_whisper_failure(video_path, str(e), "model")
            return False

        start_time = time.time()
        # Overall timeout: generous for chunked (more wall-clock), capped for single
        overall_timeout = min(int(duration) * 3, 7200) if use_chunking else min(int(duration) * 2, 1800)

        # --- Segment collection ---
        # Each entry: {'start': float, 'end': float, 'text': str}
        # Timestamps are absolute (offset applied for chunks).
        collected = []
        timed_out = False
        cancelled = False

        if use_chunking:
            chunk_secs = chunk_size_min * 60
            num_chunks = math.ceil(duration / chunk_secs)
            ai_log(f"Chunked mode: {num_chunks} × {chunk_size_min}-min segments (avoids OOM on long videos)")

            for chunk_idx in range(num_chunks):
                if cancelled or timed_out:
                    break

                chunk_start = chunk_idx * chunk_secs
                chunk_len = min(chunk_secs, duration - chunk_start)
                chunk_end_abs = chunk_start + chunk_len

                _scanner_state['whisper_progress'] = min(99, int(chunk_start / duration * 100))
                ai_log(f"Chunk {chunk_idx + 1}/{num_chunks}: "
                       f"{chunk_start/60:.0f}–{chunk_end_abs/60:.0f} min")

                # Check cancellation
                if video_path in _whisper_cancelled:
                    _whisper_cancelled.discard(video_path)
                    ai_log(f"Whisper cancelled by user")
                    cancelled = True
                    break

                # Extract this chunk to a temp WAV
                with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as tmp:
                    chunk_wav = tmp.name

                try:
                    cmd = [
                        'nice', '-n', '15',
                        'ffmpeg', '-y',
                        '-threads', str(ffmpeg_threads),
                        '-ss', str(chunk_start),
                        '-t', str(chunk_len),
                        '-i', str(video_path),
                        '-vn', '-ac', '1', '-ar', '16000',
                        '-f', 'wav', chunk_wav,
                    ]
                    extract_timeout = max(180, int(chunk_len) + 60)
                    result = subprocess.run(cmd, capture_output=True, text=True, timeout=extract_timeout)
                    if result.returncode != 0:
                        ai_log(f"FFmpeg error on chunk {chunk_idx + 1} — skipping: {result.stderr[-80:]}")
                        continue

                    # Transcribe this chunk — timestamps are relative to chunk start
                    segments, _ = model.transcribe(
                        chunk_wav, language="en",
                        repetition_penalty=1.5,
                        no_repeat_ngram_size=3,
                        hallucination_silence_threshold=1.0,
                        condition_on_previous_text=False,
                    )
                    for seg in segments:
                        if video_path in _whisper_cancelled:
                            _whisper_cancelled.discard(video_path)
                            ai_log(f"Whisper cancelled by user")
                            cancelled = True
                            break
                        collected.append({
                            'start': seg.start + chunk_start,
                            'end':   seg.end   + chunk_start,
                            'text':  seg.text,
                        })
                        if time.time() - start_time > overall_timeout:
                            ai_log(f"Overall timeout reached at chunk {chunk_idx + 1}, saving partial transcript")
                            timed_out = True
                            break

                except subprocess.TimeoutExpired:
                    ai_log(f"Chunk {chunk_idx + 1} extraction timed out — skipping")
                    continue
                except Exception as e:
                    ai_log(f"Chunk {chunk_idx + 1} error: {e} — skipping")
                    continue
                finally:
                    try:
                        os.remove(chunk_wav)
                    except OSError:
                        pass

        else:
            # Short video — single WAV extraction (existing behaviour)
            wav_path = None
            try:
                with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as tmp:
                    wav_path = tmp.name

                cmd = [
                    'nice', '-n', '15',
                    'ffmpeg', '-y',
                    '-threads', str(ffmpeg_threads),
                    '-i', str(video_path),
                    '-vn', '-ac', '1', '-ar', '16000',
                    '-f', 'wav', wav_path,
                ]
                extract_timeout = max(600, int(duration) // 2 + 60)
                ai_log(f"Extracting audio ({extract_timeout//60}m timeout)...")
                result = subprocess.run(cmd, capture_output=True, text=True, timeout=extract_timeout)
                if result.returncode != 0:
                    _track_whisper_failure(video_path, "FFmpeg failed to extract audio", "audio_extract")
                    return False
            except subprocess.TimeoutExpired:
                _track_whisper_failure(video_path, "Audio extraction timed out", "audio_extract")
                return False
            except Exception as e:
                _track_whisper_failure(video_path, f"Audio extraction error: {e}", "audio_extract")
                return False

            try:
                ai_log("Transcribing audio...")
                segments, _ = model.transcribe(
                    wav_path, language="en",
                    repetition_penalty=1.5,
                    no_repeat_ngram_size=3,
                    hallucination_silence_threshold=1.0,
                    condition_on_previous_text=False,
                )
                for seg in segments:
                    if video_path in _whisper_cancelled:
                        _whisper_cancelled.discard(video_path)
                        ai_log(f"Whisper cancelled by user: {os.path.basename(video_path)}")
                        cancelled = True
                        break
                    collected.append({'start': seg.start, 'end': seg.end, 'text': seg.text})
                    if duration > 0:
                        _scanner_state['whisper_progress'] = min(99, int(seg.end / duration * 100))
                    if time.time() - start_time > overall_timeout:
                        ai_log(f"Whisper timeout after {overall_timeout/60:.0f} min, saving partial transcript")
                        timed_out = True
                        break
            except Exception as e:
                _track_whisper_failure(video_path, str(e), "whisper")
                return False
            finally:
                if wav_path:
                    try:
                        os.remove(wav_path)
                    except OSError:
                        pass

        if cancelled:
            return False

        if not collected:
            _track_whisper_failure(video_path, "No speech segments found", "whisper")
            return False

        # --- Filter out hallucinated repetitions ---
        # Whisper sometimes loops the same phrase dozens of times during silence
        filtered = []
        repeat_count = 0
        for seg in collected:
            text = seg['text'].strip()
            if filtered and text == filtered[-1]['text'].strip():
                repeat_count += 1
                if repeat_count >= 3:
                    continue  # Skip after 3+ consecutive repeats
            else:
                repeat_count = 0
            filtered.append(seg)
        if len(filtered) < len(collected):
            ai_log(f"Filtered {len(collected) - len(filtered)} hallucinated repeated segments")
        collected = filtered

        # --- Write VTT ---
        try:
            with open(output_vtt_path, 'w', encoding='utf-8') as f:
                f.write("WEBVTT\n")
                f.write("Kind: captions\n")
                f.write("Language: en (Whisper)\n\n")
                for seg in collected:
                    for ts, val in [('start', seg['start']), ('end', seg['end'])]:
                        h = int(val // 3600)
                        m = int((val % 3600) // 60)
                        s = val % 60
                        seg[f'_{ts}'] = f"{h:02d}:{m:02d}:{s:06.3f}"
                    f.write(f"{seg['_start']} --> {seg['_end']}\n")
                    f.write(f"{seg['text'].strip()}\n\n")
        except Exception as e:
            _track_whisper_failure(video_path, f"Failed to write VTT: {e}", "whisper")
            return False

        elapsed = time.time() - start_time
        _scanner_state['whisper_progress'] = 100
        ai_log(f"Whisper transcript saved ({elapsed/60:.1f} min): {os.path.basename(output_vtt_path)}")

        # Clean up from whisper priority list
        global _whisper_priority_order
        if video_path in _whisper_priority_order:
            _whisper_priority_order = [p for p in _whisper_priority_order if p != video_path]
            _save_path_list(WHISPER_PRIORITY_FILE, _whisper_priority_order)

        # Track completion
        completed = _scanner_state['whisper_completed']
        completed.append({
            'file': os.path.basename(video_path),
            'duration': duration,
            'elapsed': round(elapsed, 1),
            'time': datetime.now().strftime('%H:%M:%S'),
        })
        _scanner_state['whisper_completed'] = completed[-20:]

        # Update DB
        conn = get_db()
        conn.execute(
            "UPDATE downloads SET transcript_source='whisper', has_transcript=1, "
            "transcript_path=? WHERE file_path = ?",
            (output_vtt_path, video_path)
        )
        conn.commit()
        conn.close()

        return True

    finally:
        # Delete the lock file — if we reach this finally, the process didn't crash
        if lock_path:
            try:
                os.remove(lock_path)
            except OSError:
                pass
        _whisper_semaphore.release()
        _scanner_state['whisper_active'] = False
        _scanner_state['whisper_file'] = ''
        _scanner_state['whisper_file_path'] = ''
        _scanner_state['whisper_progress'] = 0
        _scanner_state['whisper_duration'] = 0
        with _whisper_lock:
            _whisper_active.discard(video_path)


# --- Tag scanning ---

def _find_tagged_videos(directory, watch_tags):
    """Find videos with [CLIP] or [CLIP-X-Y-Z] tags."""
    tagged = []
    video_extensions = {'.mp4', '.mkv', '.webm', '.mp3', '.m4a'}

    for root, dirs, files in os.walk(directory):
        dirs[:] = [d for d in dirs if d != 'clips']
        for filename in files:
            ext = os.path.splitext(filename)[1].lower()
            if ext not in video_extensions:
                continue
            for tag in watch_tags:
                param_match = re.search(
                    r'\[' + re.escape(tag) + r'-(\d+)-(\d+)-(\d+)\]',
                    filename, re.IGNORECASE
                )
                plain_match = re.search(
                    r'\[' + re.escape(tag) + r'\]',
                    filename, re.IGNORECASE
                ) if not param_match else None

                if param_match or plain_match:
                    filepath = os.path.join(root, filename)
                    entry = {'file': filepath, 'tag': tag, 'filename': filename}
                    if param_match:
                        entry['clip_count'] = int(param_match.group(1))
                        entry['clip_min'] = int(param_match.group(2))
                        entry['clip_max'] = int(param_match.group(3))
                        entry['full_tag'] = param_match.group(0).strip('[]')
                    else:
                        entry['clip_count'] = int(_get_setting('default_clip_count', '3'))
                        entry['clip_min'] = int(_get_setting('default_clip_min', '15'))
                        entry['clip_max'] = int(_get_setting('default_clip_max', '60'))
                        entry['full_tag'] = tag
                    tagged.append(entry)
                    break
    return tagged


# --- Queue management ---

def _count_queue_entries():
    if not QUEUE_FILE.exists():
        return 0
    return QUEUE_FILE.read_text().count('file: ')


def _count_pending_instructions():
    if not INSTRUCTIONS_FILE.exists():
        return 0
    try:
        instructions = json.loads(INSTRUCTIONS_FILE.read_text())
        return sum(1 for i in instructions if i.get('status') == 'ready')
    except Exception:
        return 0


def _is_in_queue(video_path):
    if not QUEUE_FILE.exists():
        return False
    return video_path in QUEUE_FILE.read_text()


def _add_to_queue(video_info):
    custom_instructions = video_info.get('clip_instructions', '')
    instructions_line = f"\ncustom_instructions: {custom_instructions}" if custom_instructions else ''
    hey_claude = video_info.get('hey_claude', False)
    hey_claude_line = "\nhey_claude: true" if hey_claude else ''
    hey_claude_instructions = ''
    if hey_claude:
        hey_claude_instructions = (
            "\nhey_claude_instructions: IMPORTANT — This video has Hey Claude mode enabled. "
            "Scan the transcript for any moment where the speaker says 'Hey Claude' (or similar: "
            "'hey Claude', 'Hey Cloud', 'hey cloud', 'a Claude', etc — be lenient with transcription errors). "
            "When you find a 'Hey Claude' command, the speaker is directly asking YOU to clip that moment. "
            "Follow their instructions exactly. If they specify a duration (e.g. 'grab the last 2 minutes'), use it. "
            "If they just say 'Hey Claude, clip that' or similar without specifying a time, grab roughly 60 seconds "
            "BEFORE the 'Hey Claude' moment (including the Hey Claude phrase itself at the end). "
            "RULES FOR HEY CLAUDE CLIPS: "
            "1) They BYPASS clip_duration_max — they can be longer if the speaker asks or the moment calls for it. "
            "But don't be excessive — don't clip more than 5 minutes unless the speaker explicitly asks for more. "
            "2) They DO NOT count toward clips_requested — they are EXTRA clips on top of the normal count. "
            "Still generate the normal clips_requested number of regular clips using normal duration limits. "
            "3) ONLY mark a clip with '\"hey_claude\": true' if it was triggered by someone actually SAYING "
            "'Hey Claude' in the video. Do NOT mark regular clips as hey_claude just because the video has "
            "hey_claude mode enabled. The hey_claude flag means 'this clip exists because of a verbal command'. "
            "4) Process ALL 'Hey Claude' commands found in the transcript — there may be multiple."
        )
    entry = f"""---
file: {video_info['file']}
transcript: {video_info['transcript']}
analysis: {video_info['analysis']}
tag: {video_info.get('full_tag', video_info['tag'])}
clip_duration_min: {video_info.get('clip_min', 15)}
clip_duration_max: {video_info.get('clip_max', 60)}
clips_requested: {video_info.get('clip_count', 3)}{instructions_line}{hey_claude_line}{hey_claude_instructions}
added: {datetime.now().isoformat()}
---
"""
    header = ''
    if not QUEUE_FILE.exists():
        header = "# UClip AI Clip Queue — Claude reads this file\n\n"
    with open(QUEUE_FILE, 'a') as f:
        if header:
            f.write(header)
        f.write(entry)
    ai_log(f"Added to queue: {os.path.basename(video_info['file'])}")


def _remove_from_queue(video_path):
    if not QUEUE_FILE.exists():
        return
    content = QUEUE_FILE.read_text()
    clean_path = re.sub(r'\s*\[[A-Z0-9_-]+\]', '', video_path)
    lines = content.split('\n')
    result, in_block, current_block, skip_block = [], False, [], False

    for line in lines:
        if line.strip() == '---':
            if in_block:
                if not skip_block and any(l.strip() for l in current_block if not l.startswith('#')):
                    result.append('---')
                    result.extend(current_block)
                    result.append('---')
                current_block, skip_block, in_block = [], False, False
            else:
                in_block = True
                current_block, skip_block = [], False
        elif in_block:
            current_block.append(line)
            if line.startswith('file:'):
                file_in_queue = line.split(':', 1)[1].strip()
                clean_queue = re.sub(r'\s*\[[A-Z0-9_-]+\]', '', file_in_queue)
                if video_path in file_in_queue or clean_path == clean_queue:
                    skip_block = True
        else:
            if line.strip():
                result.append(line)

    QUEUE_FILE.write_text('\n'.join(result) + '\n' if result else '')


def _strip_tag_from_file(filepath, tag):
    """Remove [TAG] or [TAG-X-Y-Z] from filename. Returns new path."""
    if not os.path.exists(filepath):
        return filepath
    directory = os.path.dirname(filepath)
    filename = os.path.basename(filepath)
    new_filename = re.sub(r'\s*\[' + re.escape(tag) + r'(?:-\d+)*\]', '', filename, flags=re.IGNORECASE)
    if new_filename == filename:
        return filepath
    new_path = os.path.join(directory, new_filename)
    try:
        os.rename(filepath, new_path)
        ai_log(f"Renamed: {filename} → {new_filename}")
        return new_path
    except OSError as e:
        ai_log(f"Rename failed: {e}")
        return filepath


def _update_db_path(old_path, new_path):
    """Update the downloads table when a file is renamed."""
    conn = get_db()
    conn.execute(
        "UPDATE downloads SET file_path=?, tags='' WHERE file_path=?",
        (new_path, old_path)
    )
    conn.commit()
    conn.close()


# --- Clip cutting ---

def _cut_clip(source_file, start, end, output_path):
    ffmpeg_threads = _get_setting('ffmpeg_threads', '1')
    # Add a small buffer so clips don't cut before the punchline
    buffer_secs = float(_get_setting('clip_end_buffer', '2'))
    end_buffered = end + buffer_secs
    try:
        # Use -ss before -i for fast seek, then re-encode for frame-accurate cuts.
        # Stream copy (-c copy) snaps to keyframes which often cuts several seconds early.
        duration = end_buffered - start
        cmd = [
            'nice', '-n', '15', 'ffmpeg', '-y',
            '-threads', str(ffmpeg_threads),
            '-ss', str(start),
            '-i', str(source_file),
            '-t', str(duration),
            '-c:v', 'libx264', '-preset', 'fast', '-crf', '18',
            '-c:a', 'aac', '-b:a', '192k',
            '-movflags', '+faststart',
            '-avoid_negative_ts', 'make_zero',
            str(output_path),
        ]
        clip_timeout = max(120, int(duration) * 3)
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=clip_timeout)
        if result.returncode != 0:
            ai_log(f"FFmpeg clip error: {result.stderr[-200:]}")
            return False
        return True
    except Exception as e:
        ai_log(f"Clip cut failed: {e}")
        return False


def recut_clip(clip_path, new_start, new_end):
    """Re-cut an existing clip with new start/end times from the source video."""
    if not os.path.exists(clip_path):
        return None
    # Find source video (parent of clips/ directory)
    clips_dir = os.path.dirname(clip_path)
    source_dir = os.path.dirname(clips_dir)
    filename = os.path.basename(clip_path)
    clean_name = re.sub(r'^\[HC\]\s*', '', filename)
    match = re.match(r'(.+?)_clip\d+_', clean_name)
    if not match:
        ai_log(f"Recut failed: can't parse clip filename {filename}")
        return None
    base_name = match.group(1)
    source_file = None
    for f in os.listdir(source_dir):
        if f.endswith('.mp4') and not os.path.isdir(os.path.join(source_dir, f)):
            clean_f = os.path.splitext(f)[0]
            clean_f = re.sub(r'\s*\[[A-Z0-9_-]+\]', '', clean_f).strip()
            if clean_f == base_name or base_name in clean_f:
                source_file = os.path.join(source_dir, f)
                break
    if not source_file:
        ai_log(f"Recut failed: source video not found for {filename}")
        return None

    # Re-cut with no end buffer (user is setting exact times)
    ffmpeg_threads = _get_setting('ffmpeg_threads', '1')
    duration = new_end - new_start
    temp_path = clip_path + '.tmp.mp4'
    try:
        cmd = [
            'nice', '-n', '15', 'ffmpeg', '-y',
            '-threads', str(ffmpeg_threads),
            '-ss', str(new_start),
            '-i', str(source_file),
            '-t', str(duration),
            '-c:v', 'libx264', '-preset', 'fast', '-crf', '18',
            '-c:a', 'aac', '-b:a', '192k',
            '-movflags', '+faststart',
            '-avoid_negative_ts', 'make_zero',
            str(temp_path),
        ]
        clip_timeout = max(120, int(duration) * 3)
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=clip_timeout)
        if result.returncode != 0:
            ai_log(f"Recut FFmpeg error: {result.stderr[-200:]}")
            if os.path.exists(temp_path):
                os.remove(temp_path)
            return None
        # Replace original clip with re-cut version
        os.replace(temp_path, clip_path)
        # Remove old thumbnail so it regenerates
        thumb = os.path.splitext(clip_path)[0] + '.thumb.jpg'
        if os.path.exists(thumb):
            os.remove(thumb)
        ai_log(f"Re-cut clip: {filename} ({new_start:.1f}s-{new_end:.1f}s)")
        return clip_path
    except Exception as e:
        ai_log(f"Recut failed: {e}")
        if os.path.exists(temp_path):
            os.remove(temp_path)
        return None


def _process_clip_instructions():
    """Process clip_instructions.json written by Claude."""
    if not INSTRUCTIONS_FILE.exists():
        return
    try:
        content = INSTRUCTIONS_FILE.read_text().strip()
        if not content or content == '[]':
            return
        instructions = json.loads(content)
    except Exception as e:
        ai_log(f"Invalid clip_instructions.json: {e}")
        return

    if not instructions:
        return

    ai_log(f"Processing {len(instructions)} clip instruction(s) from Claude")
    any_processed = False

    for instruction in instructions:
        if instruction.get('status') != 'ready':
            continue

        source_file = instruction.get('source_file', '')
        clips = instruction.get('clips', [])

        if not source_file or not os.path.exists(source_file):
            ai_log(f"Source file not found: {os.path.basename(source_file)}")
            instruction['status'] = 'error'
            continue

        if not clips:
            instruction['status'] = 'clipped'
            continue

        clips_dir = os.path.join(os.path.dirname(source_file), 'clips')
        os.makedirs(clips_dir, exist_ok=True)

        base_name = os.path.splitext(os.path.basename(source_file))[0]
        base_name = re.sub(r'\s*\[[A-Z0-9_-]+\]', '', base_name).strip()

        all_ok = True
        for i, clip in enumerate(clips, 1):
            start, end = clip.get('start', 0), clip.get('end', 0)
            title = clip.get('title', f'clip_{i}')
            is_hey_claude = clip.get('hey_claude', False)
            if end <= start:
                continue
            safe_title = re.sub(r'[<>:"/\\|?*]', '', title)
            safe_title = re.sub(r'\s+', '_', safe_title).strip('_')[:80]
            hc_prefix = "[HC] " if is_hey_claude else ""
            clip_filename = f"{hc_prefix}{base_name}_clip{i}_{safe_title}.mp4"
            output_path = os.path.join(clips_dir, clip_filename)

            ai_log(f"Cutting clip {i}/{len(clips)}: \"{title}\" ({start:.0f}s-{end:.0f}s)")
            if not _cut_clip(source_file, start, end, output_path):
                all_ok = False
            else:
                # Save clip metadata for the adjuster
                meta_path = os.path.splitext(output_path)[0] + '.meta.json'
                try:
                    with open(meta_path, 'w') as mf:
                        json.dump({'start': start, 'end': end, 'title': title,
                                   'hey_claude': is_hey_claude, 'source': source_file}, mf)
                except Exception:
                    pass

        if all_ok:
            instruction['status'] = 'clipped'
            tag_match = re.search(r'\[([A-Z0-9_-]+)\]', os.path.basename(source_file))
            tag = tag_match.group(1).split('-')[0] if tag_match else 'CLIP'

            # Strip tag from video
            new_video = _strip_tag_from_file(source_file, tag)
            _update_db_path(source_file, new_video)

            # Strip tag from transcript/analysis files and update DB transcript_path
            for get_path_fn in [_get_transcript_path, _get_analysis_path, _get_clean_transcript_path]:
                p = get_path_fn(source_file)
                if p and os.path.exists(p):
                    new_p = _strip_tag_from_file(p, tag)
                    if new_p != p:
                        # Update transcript_path in DB if this was the transcript
                        conn = get_db()
                        conn.execute(
                            "UPDATE downloads SET transcript_path=? WHERE transcript_path=?",
                            (new_p, p)
                        )
                        conn.commit()
                        conn.close()

            _remove_from_queue(source_file)
            _scanner_state['completed_today'] += 1
            ai_log(f"Clips complete for: {os.path.basename(source_file)}")
            any_processed = True
        else:
            instruction['status'] = 'partial'

    # Write back (always keep the file, write [] if empty)
    remaining = [i for i in instructions if i.get('status') not in ('clipped',)]
    INSTRUCTIONS_FILE.write_text(json.dumps(remaining, indent=2) if remaining else '[]')

    if any_processed:
        ai_log("All pending instructions processed")


# --- Main scan cycle ---

def scan_cycle():
    """Run one full scan cycle."""
    if not _scan_lock.acquire(blocking=False):
        ai_log("Scan already in progress, skipping")
        return
    try:
        _scan_cycle_inner()
    finally:
        _scan_lock.release()


def _scan_cycle_inner():
    ai_clipping = _get_setting('ai_clipping_enabled', '0')
    if ai_clipping != '1':
        return

    ai_log("Scanning for tagged videos...")

    # Clean orphaned and transcript-less queue entries
    if QUEUE_FILE.exists():
        content = QUEUE_FILE.read_text()
        # Parse blocks to find entries missing transcripts
        blocks = re.findall(r'---\n(.*?)\n---', content, re.DOTALL)
        for block in blocks:
            file_match = re.search(r'file:\s*(.+)', block)
            transcript_match = re.search(r'transcript:\s*(.*)', block)
            if not file_match:
                continue
            queued_file = file_match.group(1).strip()
            transcript = transcript_match.group(1).strip() if transcript_match else ''

            if not os.path.exists(queued_file):
                ai_log(f"Removing orphan: {os.path.basename(queued_file)}")
                _remove_from_queue(queued_file)
            elif not transcript:
                ai_log(f"Removing queue entry (no transcript): {os.path.basename(queued_file)}")
                _remove_from_queue(queued_file)

    # Find tagged videos (skip AI-removed ones)
    tagged = [v for v in _find_tagged_videos(DOWNLOAD_DIR, ['CLIP'])
              if v['file'] not in _ai_removed]
    _scanner_state['tagged_count'] = len(tagged)
    ai_log(f"Found {len(tagged)} tagged video(s)")

    # Sort videos by duration so shorter ones get Whisper first.
    # Videos longer than the threshold are pushed to the end.
    whisper_threshold_min = int(_get_setting('whisper_priority_threshold', '120'))
    whisper_threshold_sec = whisper_threshold_min * 60

    # Get durations for sorting (only matters for videos needing Whisper)
    for video in tagged:
        vtt = _get_transcript_path(video['file'])
        whisper_vtt = os.path.splitext(video['file'])[0] + '.whisper.vtt'
        if not vtt and not os.path.exists(whisper_vtt):
            video['_duration'] = _get_video_duration(video['file'])
            video['_needs_whisper'] = True
        else:
            video['_duration'] = 0
            video['_needs_whisper'] = False

    # Sort: videos that don't need Whisper first, then short→long
    # Respect persisted whisper priority order for prioritized items
    _wp_set = set(_whisper_priority_order)
    tagged.sort(key=lambda v: (
        v['_needs_whisper'],
        # Prioritized whisper items come before non-prioritized
        0 if v['file'] in _wp_set else 1 if v['_needs_whisper'] else 0,
        _whisper_priority_order.index(v['file']) if v['file'] in _wp_set else 9999,
        v['_duration'] > whisper_threshold_sec if v['_needs_whisper'] else False,
        v['_duration']
    ))

    # Update pending whisper list for the UI (exclude failed ones)
    # Respect persisted priority order from move_whisper_to_top
    whisper_pending_raw = [
        {'file': os.path.basename(v['file']), 'path': v['file'], 'duration': v['_duration']}
        for v in tagged if v['_needs_whisper'] and v['file'] not in _whisper_failed_paths
    ]
    if _whisper_priority_order:
        priority_set = set(_whisper_priority_order)
        prioritized = []
        rest = []
        for p in whisper_pending_raw:
            if p['path'] in priority_set:
                prioritized.append(p)
            else:
                rest.append(p)
        # Sort prioritized items by their position in the priority list
        prioritized.sort(key=lambda p: _whisper_priority_order.index(p['path']))
        whisper_pending_raw = prioritized + rest
    _scanner_state['whisper_pending'] = whisper_pending_raw

    for video in tagged:
        analysis_path = _get_analysis_path(video['file'])
        vtt_path = _get_transcript_path(video['file'])
        clean_transcript = _get_clean_transcript_path(video['file'])

        # Generate analysis
        if not os.path.exists(analysis_path):
            if not generate_audio_analysis(video['file'], analysis_path):
                ai_log(f"Skipping {video['filename']}: analysis failed")
                continue

        # If no YouTube transcript, try Whisper
        if not vtt_path:
            whisper_vtt = os.path.splitext(video['file'])[0] + '.whisper.vtt'
            if not os.path.exists(whisper_vtt):
                # Skip if previously failed (user must click Retry)
                if video['file'] in _whisper_failed_paths:
                    ai_log(f"Skipping failed file (click Retry): {video['filename']}")
                    continue
                # Already being transcribed in background
                with _whisper_lock:
                    if video['file'] in _whisper_active:
                        ai_log(f"Whisper in progress: {video['filename']}, skipping")
                        continue
                # Launch Whisper in background thread so scanner isn't blocked
                if video.get('_duration', 0) > whisper_threshold_sec:
                    ai_log(f"Long video ({video['_duration']/60:.0f} min > {whisper_threshold_min} min threshold), queuing Whisper last")
                else:
                    ai_log(f"No YouTube transcript found, launching Whisper...")
                _start_whisper_background(video['file'], whisper_vtt)
                # Continue without transcript — next scan cycle will pick up the .vtt
                ai_log(f"Queuing without transcript (Whisper running in background)")
            else:
                vtt_path = whisper_vtt

        # Convert transcript to compact format
        if vtt_path and not os.path.exists(clean_transcript):
            convert_vtt_to_text(vtt_path, clean_transcript)

        transcript_for_queue = clean_transcript if os.path.exists(clean_transcript) else vtt_path

        # Don't add to Claude's queue until we have a transcript
        if not transcript_for_queue:
            ai_log(f"Skipping queue (no transcript yet): {video['filename']}")
            continue

        # Look up custom instructions and hey_claude from the DB
        custom_instructions = ''
        hey_claude = False
        conn = get_db()
        row = conn.execute(
            "SELECT clip_instructions, hey_claude FROM downloads WHERE file_path = ?",
            (video['file'],)
        ).fetchone()
        conn.close()
        if row:
            if row['clip_instructions']:
                custom_instructions = row['clip_instructions']
            hey_claude = bool(row['hey_claude'])

        # Add to queue
        if not _is_in_queue(video['file']):
            _add_to_queue({
                'file': video['file'],
                'transcript': transcript_for_queue,
                'analysis': analysis_path,
                'tag': video['tag'],
                'full_tag': video.get('full_tag', video['tag']),
                'clip_count': video.get('clip_count', 3),
                'clip_min': video.get('clip_min', 15),
                'clip_max': video.get('clip_max', 60),
                'clip_instructions': custom_instructions,
                'hey_claude': hey_claude,
            })
            # If flagged as priority (from download queue), move to top
            if video['file'] in _ai_priority:
                _ai_priority.discard(video['file'])
                _save_path_set(AI_PRIORITY_FILE, _ai_priority)
                move_to_top_ai(video['file'])

    # Process instructions from Claude
    _process_clip_instructions()

    _scanner_state['last_scan'] = datetime.now()
    ai_log("Scan cycle complete")


def trigger_scan():
    """Manually trigger a scan (called from API)."""
    threading.Thread(target=scan_cycle, daemon=True).start()


# --- Background thread ---

def _recover_crashed_whisper_jobs():
    """On startup, detect videos that were mid-transcription when the process last crashed.

    If generate_whisper_transcript() is OOM-killed or SIGKILL'd, the Python finally
    block never runs, so the temp WAV is never deleted and _whisper_failed_paths is
    never updated. The lock file written at the start of transcription survives the
    crash. On the next startup we find those lock files and mark the paths as failed
    so the scanner won't retry endlessly.
    """
    try:
        lock_files = list(Path(DOWNLOAD_DIR).rglob('*.whisper_lock'))
        for lock in lock_files:
            video_path = str(lock)[:-len('.whisper_lock')]
            if os.path.exists(video_path):
                _track_whisper_failure(
                    video_path,
                    "Process crashed or was OOM-killed during transcription — click Retry to try again",
                    "crash"
                )
                ai_log(f"Crash-recovery: marked failed: {os.path.basename(video_path)}")
            try:
                lock.unlink()
            except OSError:
                pass
    except Exception as e:
        ai_log(f"Lock file recovery error: {e}")


def _cleanup_orphaned_wav_files():
    """Delete temp WAV files left behind by crashed Whisper jobs.

    Each transcription attempt extracts audio to a temp WAV in /tmp. If the process
    crashes, the finally block that deletes the file never runs. Over time these
    accumulate and waste significant memory inside the container.
    """
    import glob
    try:
        removed = 0
        for f in glob.glob('/tmp/tmp*.wav'):
            try:
                os.remove(f)
                removed += 1
            except OSError:
                pass
        if removed:
            ai_log(f"Cleaned up {removed} orphaned temp WAV file(s) from /tmp")
    except Exception as e:
        ai_log(f"WAV cleanup error: {e}")


def scanner_thread():
    """Background thread that runs scan cycles on an interval."""
    _scanner_state['running'] = True

    # Ensure clip_instructions.json exists
    if not INSTRUCTIONS_FILE.exists():
        INSTRUCTIONS_FILE.write_text('[]')

    # Recover from any previous crash: detect lock files and clean up orphaned WAVs
    _recover_crashed_whisper_jobs()
    _cleanup_orphaned_wav_files()

    ai_log("AI Scanner started")

    # Preload Whisper model if AI clipping is enabled
    if _get_setting('ai_clipping_enabled', '0') == '1':
        try:
            _get_whisper_model()
        except Exception as e:
            ai_log(f"Whisper model preload failed (will retry on first use): {e}")

    while True:
        try:
            interval_min = int(_get_setting('scanner_interval_min', '5'))
            _scanner_state['scan_interval_min'] = interval_min

            scan_cycle()

            _scanner_state['next_scan'] = datetime.now() + timedelta(minutes=interval_min)
            time.sleep(interval_min * 60)
        except Exception as e:
            ai_log(f"Scanner error: {e}")
            logger.error(f"Scanner error: {e}", exc_info=True)
            time.sleep(60)


def start_scanner():
    """Start the scanner background thread."""
    t = threading.Thread(target=scanner_thread, daemon=True, name='ai-scanner')
    t.start()
    logger.info("AI Scanner thread started")
    return t
