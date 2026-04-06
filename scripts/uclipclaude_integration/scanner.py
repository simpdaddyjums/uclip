#!/usr/bin/env python3
"""
UClip-Claude Integration Scanner

Main loop that:
1. Scans for tagged videos in the download directory
2. Generates audio analysis files (.analysis.txt) via FFmpeg
3. Maintains clip_queue.txt for Claude to read
4. Processes clip_instructions.json written by Claude
5. Cleans up tags and queues after clipping
"""

import os
import re
import sys
import json
import time
import subprocess
import logging
from logging.handlers import RotatingFileHandler
from datetime import datetime, timedelta
from pathlib import Path

from config import (
    SCAN_DIRECTORY, SCAN_INTERVAL_MINUTES, WATCH_TAGS,
    CLIP_DURATION_MIN, CLIP_DURATION_MAX, CLIPS_PER_VIDEO,
    CLIPS_OUTPUT_DIR, LOG_LEVEL, FFMPEG_PATH,
    AUDIO_SAMPLE_INTERVAL, PEAK_THRESHOLD_DB, FFMPEG_THREADS,
)
from clipper import process_clip_instructions

# --- Paths ---
SCRIPT_DIR = Path(__file__).parent
QUEUE_FILE = SCRIPT_DIR / "clip_queue.txt"
INSTRUCTIONS_FILE = SCRIPT_DIR / "clip_instructions.json"
LOG_DIR = SCRIPT_DIR / "logs"
PID_FILE = SCRIPT_DIR / "scanner.pid"

# --- Logging ---
LOG_DIR.mkdir(exist_ok=True)

logger = logging.getLogger("uclip_scanner")
logger.setLevel(getattr(logging, LOG_LEVEL, logging.INFO))

file_handler = RotatingFileHandler(
    LOG_DIR / "scanner.log", maxBytes=5 * 1024 * 1024, backupCount=3
)
file_handler.setFormatter(logging.Formatter(
    "%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
))
logger.addHandler(file_handler)

console_handler = logging.StreamHandler()
console_handler.setFormatter(logging.Formatter(
    "%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S"
))
logger.addHandler(console_handler)

# --- FFmpeg helper ---
FFMPEG = FFMPEG_PATH or "ffmpeg"
FFPROBE = FFMPEG_PATH.replace("ffmpeg", "ffprobe") if FFMPEG_PATH else "ffprobe"


def get_video_duration(video_path):
    """Get video duration in seconds using ffprobe."""
    try:
        result = subprocess.run(
            [FFPROBE, "-v", "quiet", "-print_format", "json",
             "-show_format", str(video_path)],
            capture_output=True, text=True, timeout=30
        )
        data = json.loads(result.stdout)
        return float(data["format"]["duration"])
    except Exception as e:
        logger.error(f"Failed to get duration for {video_path}: {e}")
        return 0.0


def generate_audio_analysis(video_path, output_path):
    """
    Generate audio analysis using a single efficient FFmpeg pass.
    Uses ebur128 for per-second loudness (prints to stderr reliably)
    and silencedetect for silence gaps — both in one filter chain.
    - Audio only (-vn), limited threads, low priority via nice.
    """
    logger.info(f"Generating audio analysis for: {video_path}")
    duration = get_video_duration(video_path)
    if duration <= 0:
        logger.error(f"Could not determine duration for {video_path}")
        return False

    video_name = os.path.basename(video_path)

    # Single pass with two filters chained via asplit:
    # - ebur128 outputs momentary loudness every 100ms to stderr
    # - silencedetect finds quiet gaps
    cmd = [
        "nice", "-n", "15",
        FFMPEG,
        "-threads", str(FFMPEG_THREADS),
        "-vn",
        "-i", str(video_path),
        "-filter_complex",
        "[0:a]asplit=2[a1][a2];"
        "[a1]silencedetect=noise=-30dB:d=1.5[out1];"
        "[a2]ebur128=peak=true[out2]",
        "-map", "[out1]", "-f", "null", "-",
        "-map", "[out2]", "-f", "null", "-"
    ]

    logger.debug(f"Running audio analysis...")
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True,
            timeout=int(duration) + 120
        )
        stderr_output = result.stderr
    except subprocess.TimeoutExpired:
        logger.error(f"FFmpeg timed out analyzing {video_path}")
        return False
    except Exception as e:
        logger.error(f"FFmpeg error for {video_path}: {e}")
        return False

    # Parse ebur128 momentary loudness (printed as "t: X.X  M: -XX.X ...")
    # ebur128 outputs a line like: "t: 1.0     TARGET:-23 LUFS  M: -18.2  S: -19.1 ..."
    volume_data = []
    for line in stderr_output.split("\n"):
        # Match the ebur128 summary lines with timestamp and momentary loudness
        match = re.search(r't:\s*(\d+\.?\d*)\s+.*?M:\s*(-?\d+\.?\d*)', line)
        if match:
            t = float(match.group(1))
            m_lufs = float(match.group(2))
            if m_lufs > -120:  # Filter out -inf silence
                volume_data.append((t, m_lufs))

    # Downsample to ~1 per second to keep file size reasonable
    sample_interval = max(AUDIO_SAMPLE_INTERVAL, 1.0)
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
    starts = re.findall(r"silence_start:\s*(-?\d+\.?\d*)", stderr_output)
    ends = re.findall(r"silence_end:\s*(-?\d+\.?\d*)", stderr_output)
    for s, e in zip(starts, ends):
        silence_periods.append((float(s), float(e)))

    # Calculate statistics
    if volume_data:
        volumes = [v[1] for v in volume_data]
        avg_volume = sum(volumes) / len(volumes)
        peak_volume = max(volumes)
    else:
        avg_volume = -20.0
        peak_volume = -5.0
        logger.warning(f"No volume data extracted for {video_name}")

    # Identify peak moments — keep top 30 loudest
    peaks = [(t, db) for t, db in volume_data if db > PEAK_THRESHOLD_DB]
    peaks.sort(key=lambda x: x[1], reverse=True)
    peaks = peaks[:30]
    peaks.sort(key=lambda x: x[0])  # Re-sort by time

    # Limit silence periods — only keep gaps > 2s, max 50
    significant_silence = [(s, e) for s, e in silence_periods if (e - s) >= 2.0]
    significant_silence = significant_silence[:50]

    # Write compact analysis file
    with open(output_path, "w") as f:
        f.write(f"=== Audio Analysis: {video_name} ===\n")
        f.write(f"Duration: {duration:.1f}s\n")
        f.write(f"Average Volume: {avg_volume:.1f} LUFS\n")
        f.write(f"Peak Volume: {peak_volume:.1f} LUFS\n")
        f.write(f"Generated: {datetime.now().isoformat()}\n")
        f.write(f"\n=== Top Peak Moments (above {PEAK_THRESHOLD_DB} LUFS, max 30) ===\n")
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

    logger.info(f"Audio analysis saved: {output_path} ({len(volume_data)} data points)")
    return True


def convert_vtt_to_text(vtt_path, output_path):
    """
    Convert a .vtt transcript to a compact plain text file.
    Merges duplicate lines, collapses timestamps to one per line of dialogue.
    Output format: [MM:SS] Dialogue text
    """
    logger.info(f"Converting transcript: {os.path.basename(vtt_path)}")
    try:
        with open(vtt_path, 'r', encoding='utf-8') as f:
            content = f.read()
    except Exception as e:
        logger.error(f"Failed to read VTT file {vtt_path}: {e}")
        return False

    lines = content.split('\n')
    entries = []
    current_time = None
    current_text = ""

    for line in lines:
        line = line.strip()
        # Skip headers, blank lines, cue numbers
        if not line or line.startswith('WEBVTT') or line.startswith('Kind:') or \
           line.startswith('Language:') or line.startswith('NOTE'):
            continue

        # Timestamp line: "00:01:23.456 --> 00:01:25.789"
        ts_match = re.match(r'(\d{2}:\d{2}:\d{2})\.\d+\s*-->', line)
        if ts_match:
            current_time = ts_match.group(1)
            continue

        # Skip positioning tags
        if line.startswith('align:') or line.startswith('position:'):
            continue

        # Strip VTT formatting tags like <c>, </c>, <00:01:23.456>, etc.
        clean = re.sub(r'<[^>]+>', '', line).strip()
        if not clean:
            continue

        if current_time:
            entries.append((current_time, clean))
            current_time = None

    # Deduplicate and convert timestamps to total seconds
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
        logger.warning(f"No dialogue extracted from {vtt_path}")
        return False

    # Group into 30-second blocks to keep file compact
    BLOCK_SIZE = 30
    blocks = []
    current_block_start = 0
    current_block_texts = []

    for secs, text in timed_lines:
        block_num = secs // BLOCK_SIZE
        block_start = block_num * BLOCK_SIZE
        if block_start != current_block_start and current_block_texts:
            # Format timestamp
            m, s = divmod(current_block_start, 60)
            h, m = divmod(m, 60)
            ts = f"{h}:{m:02d}:{s:02d}" if h > 0 else f"{m}:{s:02d}"
            blocks.append(f"[{ts}] {' '.join(current_block_texts)}")
            current_block_texts = []
            current_block_start = block_start
        current_block_texts.append(text)

    # Flush last block
    if current_block_texts:
        m, s = divmod(current_block_start, 60)
        h, m = divmod(m, 60)
        ts = f"{h}:{m:02d}:{s:02d}" if h > 0 else f"{m}:{s:02d}"
        blocks.append(f"[{ts}] {' '.join(current_block_texts)}")

    # Estimate tokens (~4 chars per token is a safe approximation)
    MAX_TOKENS_PER_FILE = 7000
    CHARS_PER_TOKEN = 4

    full_text = '\n'.join(blocks)
    estimated_tokens = len(full_text) // CHARS_PER_TOKEN

    if estimated_tokens <= MAX_TOKENS_PER_FILE:
        # Fits in one file
        with open(output_path, 'w', encoding='utf-8') as f:
            f.write(f"=== Transcript: {os.path.basename(vtt_path)} ===\n")
            f.write(f"Blocks: {len(blocks)} (each ~{BLOCK_SIZE}s of dialogue)\n")
            f.write(f"Estimated tokens: {estimated_tokens}\n")
            f.write(f"Parts: 1 of 1\n\n")
            f.write(full_text)
            f.write('\n')
        logger.info(f"Transcript converted: {len(blocks)} blocks, ~{estimated_tokens} tokens, 1 file")
    else:
        # Split into multiple files
        max_chars = MAX_TOKENS_PER_FILE * CHARS_PER_TOKEN
        parts = []
        current_part = []
        current_chars = 0

        for block in blocks:
            block_chars = len(block) + 1  # +1 for newline
            if current_chars + block_chars > max_chars and current_part:
                parts.append(current_part)
                current_part = []
                current_chars = 0
            current_part.append(block)
            current_chars += block_chars

        if current_part:
            parts.append(current_part)

        # Write each part
        base, ext = os.path.splitext(output_path)
        for i, part_blocks in enumerate(parts):
            part_path = f"{base}_part{i+1}{ext}" if len(parts) > 1 else output_path
            part_text = '\n'.join(part_blocks)
            part_tokens = len(part_text) // CHARS_PER_TOKEN
            with open(part_path, 'w', encoding='utf-8') as f:
                f.write(f"=== Transcript: {os.path.basename(vtt_path)} ===\n")
                f.write(f"Blocks: {len(part_blocks)} (each ~{BLOCK_SIZE}s of dialogue)\n")
                f.write(f"Estimated tokens: {part_tokens}\n")
                f.write(f"Parts: {i+1} of {len(parts)}\n\n")
                f.write(part_text)
                f.write('\n')

        # Write the main file as an index pointing to parts
        with open(output_path, 'w', encoding='utf-8') as f:
            f.write(f"=== Transcript: {os.path.basename(vtt_path)} ===\n")
            f.write(f"Total blocks: {len(blocks)}\n")
            f.write(f"Estimated total tokens: {estimated_tokens}\n")
            f.write(f"Split into {len(parts)} parts (each under {MAX_TOKENS_PER_FILE} tokens):\n\n")
            for i in range(len(parts)):
                part_path = f"{base}_part{i+1}{ext}"
                f.write(f"Part {i+1}: {part_path}\n")

        logger.info(f"Transcript converted: {len(blocks)} blocks, ~{estimated_tokens} tokens, split into {len(parts)} files")

    original_size = os.path.getsize(vtt_path)
    new_size = os.path.getsize(output_path)
    ratio = (1 - new_size / original_size) * 100 if original_size > 0 else 0
    logger.info(f"Transcript {ratio:.0f}% smaller than raw VTT")
    return True


def get_clean_transcript_path(video_path):
    """Get the expected .transcript.txt path for a video."""
    base = os.path.splitext(video_path)[0]
    return base + ".transcript.txt"


# --- Tag and file scanning ---

def find_tagged_videos(directory, tags):
    """Recursively find video files with [TAG] or [TAG-X-Y-Z] in their filename.
    Parses clip params from the tag if present (e.g. [CLIP-3-30-90])."""
    tagged = []
    video_extensions = {".mp4", ".mkv", ".webm", ".mp3", ".m4a"}

    for root, dirs, files in os.walk(directory):
        # Skip clips subdirectories
        dirs[:] = [d for d in dirs if d != 'clips']
        for filename in files:
            ext = os.path.splitext(filename)[1].lower()
            if ext not in video_extensions:
                continue
            for tag in tags:
                # Match [CLIP-3-30-90] or plain [CLIP]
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
                    entry = {
                        "file": filepath,
                        "tag": tag,
                        "filename": filename,
                    }
                    if param_match:
                        entry["clip_count"] = int(param_match.group(1))
                        entry["clip_min"] = int(param_match.group(2))
                        entry["clip_max"] = int(param_match.group(3))
                        entry["full_tag"] = param_match.group(0).strip('[]')
                    else:
                        entry["clip_count"] = CLIPS_PER_VIDEO
                        entry["clip_min"] = CLIP_DURATION_MIN
                        entry["clip_max"] = CLIP_DURATION_MAX
                        entry["full_tag"] = tag
                    tagged.append(entry)
                    break

    return tagged


def get_analysis_path(video_path):
    """Get the expected .analysis.txt path for a video."""
    base = os.path.splitext(video_path)[0]
    return base + ".analysis.txt"


def get_transcript_path(video_path):
    """Find the transcript file (.vtt) for a video, handling [TAG] in filenames."""
    base = os.path.splitext(video_path)[0]
    # Try exact match first
    for suffix in [".en.vtt", ".en-orig.vtt", ".vtt"]:
        path = base + suffix
        if os.path.exists(path):
            return path
    # Try without tags in case the transcript was renamed differently
    clean_base = re.sub(r'\s*\[[A-Z0-9_]+\]', '', base)
    for suffix in [".en.vtt", ".en-orig.vtt", ".vtt"]:
        path = clean_base + suffix
        if os.path.exists(path):
            return path
    # Search the directory for any .vtt file with a similar name
    directory = os.path.dirname(video_path)
    video_stem = os.path.basename(clean_base)
    if os.path.isdir(directory):
        for f in os.listdir(directory):
            if f.endswith('.vtt') and video_stem[:30] in f.replace('[', '').replace(']', ''):
                return os.path.join(directory, f)
    return ""


def is_in_queue(video_path):
    """Check if a video is already in the clip queue."""
    if not QUEUE_FILE.exists():
        return False
    content = QUEUE_FILE.read_text()
    return video_path in content


def add_to_queue(video_info):
    """Add a video to the clip queue file."""
    clip_count = video_info.get('clip_count', CLIPS_PER_VIDEO)
    clip_min = video_info.get('clip_min', CLIP_DURATION_MIN)
    clip_max = video_info.get('clip_max', CLIP_DURATION_MAX)
    entry = f"""---
file: {video_info['file']}
transcript: {video_info['transcript']}
analysis: {video_info['analysis']}
tag: {video_info.get('full_tag', video_info['tag'])}
clip_duration_min: {clip_min}
clip_duration_max: {clip_max}
clips_requested: {clip_count}
added: {datetime.now().isoformat()}
---
"""
    header = ""
    if not QUEUE_FILE.exists():
        header = """# UClip Claude Integration - Clip Queue
# Each entry is a video waiting for Claude to analyze.
# Claude reads this file and writes results to clip_instructions.json.
# DO NOT edit while scanner is running.

"""
    with open(QUEUE_FILE, "a") as f:
        if header:
            f.write(header)
        f.write(entry)

    logger.info(f"Added to clip queue: {video_info['file']}")


def remove_from_queue(video_path):
    """Remove a video entry from the clip queue."""
    if not QUEUE_FILE.exists():
        return
    content = QUEUE_FILE.read_text()

    # Parse into entries (blocks between --- markers)
    # Also match if tag was stripped from the path (e.g. [CLIP-3-15-60] removed)
    clean_path = re.sub(r'\s*\[[A-Z0-9_-]+\]', '', video_path)
    lines = content.split('\n')
    result = []
    in_block = False
    current_block = []
    skip_block = False

    for line in lines:
        if line.strip() == '---':
            if in_block:
                # End of block
                if not skip_block and any(l.strip() for l in current_block if not l.startswith('#')):
                    result.append('---')
                    result.extend(current_block)
                    result.append('---')
                current_block = []
                skip_block = False
                in_block = False
            else:
                # Start of block
                in_block = True
                current_block = []
                skip_block = False
        elif in_block:
            current_block.append(line)
            # Check if this block matches the video to remove
            if line.startswith('file:'):
                file_in_queue = line.split(':', 1)[1].strip()
                clean_queue = re.sub(r'\s*\[[A-Z0-9_-]+\]', '', file_in_queue)
                if video_path in file_in_queue or clean_path == clean_queue:
                    skip_block = True
        else:
            # Header lines (comments)
            if line.strip():
                result.append(line)

    new_content = '\n'.join(result) + '\n' if result else ''
    QUEUE_FILE.write_text(new_content)
    logger.debug(f"Removed from clip queue: {video_path}")


def strip_tag_from_filename(filepath, tag):
    """Remove [TAG] or [TAG-X-Y-Z] from a filename and rename the file. Returns new path."""
    directory = os.path.dirname(filepath)
    filename = os.path.basename(filepath)
    # Remove parameterized tag like [CLIP-3-30-90] first, then plain [CLIP]
    new_filename = re.sub(r'\s*\[' + re.escape(tag) + r'(?:-\d+)*\]', '', filename, flags=re.IGNORECASE)
    if new_filename == filename:
        return filepath
    new_path = os.path.join(directory, new_filename)
    try:
        os.rename(filepath, new_path)
        logger.info(f"Renamed: {filename} -> {new_filename}")
        return new_path
    except OSError as e:
        logger.error(f"Failed to rename {filepath}: {e}")
        return filepath


def cleanup_after_clipping(source_file, tag):
    """Remove tag from video, transcript, and analysis filenames. Clean up queues."""
    # Remove tag from video file
    new_video = strip_tag_from_filename(source_file, tag)

    # Remove tag from transcript
    transcript = get_transcript_path(source_file)
    if transcript:
        strip_tag_from_filename(transcript, tag)

    # Remove tag from analysis file
    analysis = get_analysis_path(source_file)
    if os.path.exists(analysis):
        strip_tag_from_filename(analysis, tag)

    # Remove tag from clean transcript file
    clean_transcript = get_clean_transcript_path(source_file)
    if os.path.exists(clean_transcript):
        strip_tag_from_filename(clean_transcript, tag)

    # Remove from queue
    remove_from_queue(source_file)

    logger.info(f"Cleanup complete for: {os.path.basename(source_file)}")


# --- Main loop ---

def scan_cycle():
    """Run one scan cycle."""
    if not SCAN_DIRECTORY:
        logger.error("SCAN_DIRECTORY is not set in config.py. Please configure it.")
        return

    if not os.path.isdir(SCAN_DIRECTORY):
        logger.error(f"SCAN_DIRECTORY does not exist: {SCAN_DIRECTORY}")
        return

    logger.info(f"Scanning: {SCAN_DIRECTORY}")

    # Step 0: Clean up queue entries for videos that no longer exist
    if QUEUE_FILE.exists():
        content = QUEUE_FILE.read_text()
        for match in re.finditer(r'file:\s*(.+)', content):
            queued_file = match.group(1).strip()
            if not os.path.exists(queued_file):
                logger.info(f"Removing orphaned queue entry: {os.path.basename(queued_file)}")
                remove_from_queue(queued_file)

    # Step 1: Find tagged videos and generate analysis
    tagged_videos = find_tagged_videos(SCAN_DIRECTORY, WATCH_TAGS)
    logger.info(f"Found {len(tagged_videos)} tagged video(s)")

    for video in tagged_videos:
        analysis_path = get_analysis_path(video["file"])
        vtt_path = get_transcript_path(video["file"])
        clean_transcript_path = get_clean_transcript_path(video["file"])

        # Generate audio analysis if not already done
        if not os.path.exists(analysis_path):
            success = generate_audio_analysis(video["file"], analysis_path)
            if not success:
                logger.warning(f"Skipping {video['filename']}: analysis failed")
                continue

        # Convert VTT transcript to compact plain text if not already done
        if vtt_path and not os.path.exists(clean_transcript_path):
            convert_vtt_to_text(vtt_path, clean_transcript_path)

        # Use the clean transcript if available, fall back to raw VTT
        transcript_for_queue = clean_transcript_path if os.path.exists(clean_transcript_path) else vtt_path

        # Add to queue if not already there
        if not is_in_queue(video["file"]):
            add_to_queue({
                "file": video["file"],
                "transcript": transcript_for_queue,
                "analysis": analysis_path,
                "tag": video["tag"],
                "full_tag": video.get("full_tag", video["tag"]),
                "clip_count": video.get("clip_count", CLIPS_PER_VIDEO),
                "clip_min": video.get("clip_min", CLIP_DURATION_MIN),
                "clip_max": video.get("clip_max", CLIP_DURATION_MAX),
            })

    # Step 2: Process any clip instructions from Claude
    if INSTRUCTIONS_FILE.exists():
        try:
            instructions = json.loads(INSTRUCTIONS_FILE.read_text())
            if instructions:
                logger.info(f"Found {len(instructions)} clip instruction(s) from Claude")
                completed = process_clip_instructions(instructions, CLIPS_OUTPUT_DIR)

                for source_file, tag in completed:
                    cleanup_after_clipping(source_file, tag)

                # Remove completed entries from instructions
                remaining = [inst for inst in instructions if inst.get("status") != "clipped"]
                if remaining:
                    INSTRUCTIONS_FILE.write_text(json.dumps(remaining, indent=2))
                else:
                    INSTRUCTIONS_FILE.write_text("[]")
                    logger.info("All clip instructions processed, file cleared")
        except json.JSONDecodeError as e:
            logger.error(f"Invalid clip_instructions.json: {e}")
        except Exception as e:
            logger.error(f"Error processing clip instructions: {e}")

    logger.info("Scan cycle complete")


def count_queue_entries():
    """Count videos currently in the clip queue."""
    if not QUEUE_FILE.exists():
        return 0
    content = QUEUE_FILE.read_text()
    return content.count("file: ")


def count_pending_instructions():
    """Count pending clip instructions waiting to be processed."""
    if not INSTRUCTIONS_FILE.exists():
        return 0
    try:
        instructions = json.loads(INSTRUCTIONS_FILE.read_text())
        return sum(1 for i in instructions if i.get("status") == "ready")
    except (json.JSONDecodeError, Exception):
        return 0


def print_status(last_scan_time, tagged_count, queue_count, instructions_count):
    """Print a live status block to the terminal."""
    now = datetime.now()
    next_scan = last_scan_time + timedelta(minutes=SCAN_INTERVAL_MINUTES)
    remaining = (next_scan - now).total_seconds()
    if remaining < 0:
        remaining = 0

    mins = int(remaining // 60)
    secs = int(remaining % 60)

    # Clear screen and print status
    print("\033[2J\033[H", end="")  # Clear screen, cursor to top
    print("=" * 55)
    print("  UClip-Claude Integration Scanner")
    print("=" * 55)
    print(f"  Status:           RUNNING")
    print(f"  Scan directory:   {SCAN_DIRECTORY}")
    print(f"  Watch tags:       {', '.join(WATCH_TAGS)}")
    print(f"  Scan interval:    {SCAN_INTERVAL_MINUTES} min")
    print("-" * 55)
    print(f"  Tagged videos found:     {tagged_count}")
    print(f"  In clip queue:           {queue_count}")
    print(f"  Pending instructions:    {instructions_count}")
    print("-" * 55)
    if last_scan_time:
        print(f"  Last scan:        {last_scan_time.strftime('%H:%M:%S')}")
    print(f"  Next scan in:     {mins}m {secs:02d}s")
    print("-" * 55)
    print(f"  Clip settings:    Uses UClip portal settings")
    print(f"                    per video when available.")
    print(f"  Fallback:         {CLIPS_PER_VIDEO} clips, {CLIP_DURATION_MIN}-{CLIP_DURATION_MAX}s")
    print(f"                    (used for plain [CLIP] tags)")
    print("=" * 55)
    print("  Press Ctrl+C to stop")
    print("")


def main():
    """Main entry point."""
    logger.info("=" * 60)
    logger.info("UClip-Claude Integration Scanner starting")
    logger.info(f"Scan directory: {SCAN_DIRECTORY or '(NOT SET)'}")
    logger.info(f"Watch tags: {WATCH_TAGS}")
    logger.info(f"Scan interval: {SCAN_INTERVAL_MINUTES} min")
    logger.info(f"Clips per video: {CLIPS_PER_VIDEO}")
    logger.info(f"Clip duration: {CLIP_DURATION_MIN}-{CLIP_DURATION_MAX}s")
    logger.info("=" * 60)

    # Write PID file
    PID_FILE.write_text(str(os.getpid()))

    if not SCAN_DIRECTORY:
        logger.error("SCAN_DIRECTORY is empty. Edit config.py before running.")
        sys.exit(1)

    interactive = sys.stdout.isatty()
    last_scan_time = None
    tagged_count = 0

    while True:
        try:
            scan_cycle()
            last_scan_time = datetime.now()
            tagged_count = len(find_tagged_videos(SCAN_DIRECTORY, WATCH_TAGS))
        except KeyboardInterrupt:
            logger.info("Scanner stopped by user")
            break
        except Exception as e:
            logger.error(f"Unexpected error in scan cycle: {e}", exc_info=True)
            last_scan_time = datetime.now()

        # Countdown with live status display
        sleep_total = SCAN_INTERVAL_MINUTES * 60
        try:
            for _ in range(sleep_total):
                if interactive:
                    queue_count = count_queue_entries()
                    instructions_count = count_pending_instructions()
                    print_status(last_scan_time, tagged_count, queue_count, instructions_count)
                time.sleep(1)
        except KeyboardInterrupt:
            logger.info("Scanner stopped by user")
            break

    # Cleanup PID file
    if PID_FILE.exists():
        PID_FILE.unlink()
    logger.info("Scanner shut down")


if __name__ == "__main__":
    main()
