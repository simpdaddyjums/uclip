#!/usr/bin/env python3
"""
UClip-Claude Integration Clipper

Processes clip instructions from Claude and cuts video clips using FFmpeg.
"""

import os
import re
import subprocess
import logging
from pathlib import Path

from config import FFMPEG_PATH, FFMPEG_THREADS

logger = logging.getLogger("uclip_scanner")

FFMPEG = FFMPEG_PATH or "ffmpeg"


def sanitize_clip_filename(name):
    """Make a string safe for use in filenames."""
    name = re.sub(r'[<>:"/\\|?*]', '', name)
    name = re.sub(r'\s+', '_', name).strip('_')
    return name[:80]


def cut_clip(source_file, start, end, output_path):
    """Cut a clip from source_file using FFmpeg."""
    try:
        cmd = [
            "nice", "-n", "15",          # Low CPU priority
            FFMPEG, "-y",
            "-threads", str(FFMPEG_THREADS),
            "-ss", str(start),
            "-to", str(end),
            "-i", str(source_file),
            "-c", "copy",                # No re-encoding, just stream copy
            "-avoid_negative_ts", "make_zero",
            str(output_path),
        ]
        logger.info(f"Cutting clip: {start:.1f}s - {end:.1f}s -> {os.path.basename(output_path)}")
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if result.returncode != 0:
            logger.error(f"FFmpeg error: {result.stderr[-500:]}")
            return False
        logger.info(f"Clip saved: {output_path}")
        return True
    except subprocess.TimeoutExpired:
        logger.error(f"FFmpeg timed out cutting clip from {source_file}")
        return False
    except Exception as e:
        logger.error(f"Error cutting clip: {e}")
        return False


def process_clip_instructions(instructions, default_output_dir=""):
    """
    Process a list of clip instructions from Claude.

    Each instruction is a dict:
    {
        "source_file": "/path/to/video [CLIP].mp4",
        "clips": [
            {"start": 128.0, "end": 195.0, "title": "clip title", "reason": "..."},
        ],
        "status": "ready"
    }

    Returns list of (source_file, tag) tuples for completed videos.
    """
    completed = []

    for instruction in instructions:
        if instruction.get("status") != "ready":
            continue

        source_file = instruction.get("source_file", "")
        clips = instruction.get("clips", [])

        if not source_file or not os.path.exists(source_file):
            logger.error(f"Source file not found: {source_file}")
            instruction["status"] = "error"
            instruction["error"] = "Source file not found"
            continue

        if not clips:
            logger.warning(f"No clips defined for {source_file}")
            instruction["status"] = "clipped"
            continue

        # Determine output directory
        if default_output_dir:
            clips_dir = default_output_dir
        else:
            clips_dir = os.path.join(os.path.dirname(source_file), "clips")

        os.makedirs(clips_dir, exist_ok=True)

        # Get base name without tags for clip naming
        base_name = os.path.splitext(os.path.basename(source_file))[0]
        base_name = re.sub(r'\s*\[[A-Z0-9_]+\]', '', base_name).strip()

        all_ok = True
        for i, clip in enumerate(clips, 1):
            start = clip.get("start", 0)
            end = clip.get("end", 0)
            title = clip.get("title", f"clip_{i}")

            if end <= start:
                logger.warning(f"Invalid clip range: {start} - {end}")
                continue

            safe_title = sanitize_clip_filename(title)
            clip_filename = f"{base_name}_clip{i}_{safe_title}.mp4"
            output_path = os.path.join(clips_dir, clip_filename)

            success = cut_clip(source_file, start, end, output_path)
            if not success:
                all_ok = False
                clip["status"] = "error"
            else:
                clip["status"] = "done"

        if all_ok:
            instruction["status"] = "clipped"
            # Extract the tag from the filename
            tag_match = re.search(r'\[([A-Z0-9_]+)\]', os.path.basename(source_file))
            tag = tag_match.group(1) if tag_match else "CLIP"
            completed.append((source_file, tag))
            logger.info(f"All clips completed for: {os.path.basename(source_file)}")
        else:
            instruction["status"] = "partial"
            logger.warning(f"Some clips failed for: {os.path.basename(source_file)}")

    return completed
