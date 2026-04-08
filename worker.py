import threading
import queue
import time
import os
import random
import logging
from datetime import datetime, timedelta
from models import (
    get_db, get_download, update_download, get_channels, update_channel,
    add_download, get_completed_downloads_for_channel, get_setting,
    get_expired_downloads, delete_download
)
from downloader import download_video, get_channel_videos

logger = logging.getLogger(__name__)

# Global download queue — PriorityQueue so priority=1 items come before priority=0
# Tuple format: (-priority, sequence_number, download_id)
# Negate priority so higher priority values are processed first
download_queue = queue.PriorityQueue()
_queue_seq = 0
_queue_lock = threading.Lock()

# Current progress state (thread-safe reads via GIL for simple dict access)
current_progress = {}

# Rate limit delay state — visible to the UI
download_delay = {'active': False, 'seconds': 0, 'remaining': 0}


def _apply_tags_to_file(filepath, tags):
    """Rename a file to include [TAG] suffixes. Returns the new path."""
    import re
    if not filepath or not os.path.exists(filepath):
        return filepath
    directory = os.path.dirname(filepath)
    basename = os.path.basename(filepath)
    base, ext = os.path.splitext(basename)
    # Strip existing tags
    base = re.sub(r'\s*\[[A-Z0-9_]+\]', '', base)
    tag_str = ' '.join(f'[{t.upper()}]' for t in tags)
    new_basename = f"{base} {tag_str}{ext}"
    new_path = os.path.join(directory, new_basename)
    if new_path != filepath:
        try:
            os.rename(filepath, new_path)
            logger.info(f"Applied tags to file: {basename} -> {new_basename}")
            return new_path
        except OSError as e:
            logger.error(f"Failed to apply tags to {filepath}: {e}")
    return filepath


def process_download(download_id):
    """Process a single download from the queue."""
    dl = get_download(download_id)
    if not dl or dl['status'] not in ('queued',):
        return

    logger.info(f"Starting download {download_id}: {dl.get('title', 'Unknown')}")
    update_download(download_id, status='downloading', progress=0,
                    progress_text='Preparing download...')
    current_progress[download_id] = {'progress': 0, 'text': 'Preparing download...'}

    def progress_cb(pct, text):
        current_progress[download_id] = {'progress': pct, 'text': text}
        # Update DB — always include status='downloading' to prevent race conditions
        update_download(download_id, status='downloading', progress=pct, progress_text=text)

    # Gather throttle settings
    throttle_settings = {
        'throttled_rate': get_setting('throttled_rate', '0'),
        'max_download_speed': get_setting('max_download_speed', '0'),
    }

    # Run download with timeout
    timeout_min = int(get_setting('download_timeout_min', '120'))
    download_result = [None]
    download_error = [None]

    # Fetch subtitles if tagged for AI clipping (unless whisper_only mode)
    tags = dl.get('tags', '')
    has_clip_tag = any(t.startswith('CLIP') for t in tags.split(',') if t.strip())
    whisper_only = get_setting('whisper_only', '0') == '1'

    def _do_download():
        try:
            download_result[0] = download_video(
                url=dl['url'],
                quality=dl['quality'],
                channel_name=dl['channel_name'],
                upload_date=dl['upload_date'],
                progress_callback=progress_cb,
                throttle_settings=throttle_settings,
                fetch_subtitles=has_clip_tag and not whisper_only,
            )
        except Exception as e:
            download_error[0] = e

    dl_thread = threading.Thread(target=_do_download, daemon=True)
    dl_thread.start()
    dl_thread.join(timeout=timeout_min * 60)

    if dl_thread.is_alive():
        # Download timed out
        logger.error(f"Download {download_id} timed out after {timeout_min} min")
        update_download(
            download_id,
            status='failed',
            error=f'Download timed out after {timeout_min} minutes',
            progress_text=f'Failed: timed out',
        )
        current_progress.pop(download_id, None)
        return

    try:
        if download_error[0]:
            raise download_error[0]

        result = download_result[0]
        if result is None:
            raise ValueError("Download returned no result")

        file_path = result['file_path']
        transcript_path = result['transcript_path']

        # Apply tags if any were set before download completed
        tags = dl.get('tags', '')
        if tags:
            tag_list = [t.strip() for t in tags.split(',') if t.strip()]
            if tag_list:
                file_path = _apply_tags_to_file(file_path, tag_list)
                if transcript_path:
                    transcript_path = _apply_tags_to_file(transcript_path, tag_list)

        update_download(
            download_id,
            status='completed',
            progress=100,
            progress_text='Done',
            file_path=file_path,
            transcript_path=transcript_path,
            has_transcript=result['has_transcript'],
            transcript_source=result.get('transcript_source', ''),
            title=result['title'],
            channel_name=result['channel_name'],
            completed_at=datetime.now().isoformat(),
        )

        # If prioritized and has CLIP tag, flag for AI queue priority
        if dl.get('priority', 0) == 1 and 'CLIP' in (dl.get('tags', '') or '').upper():
            try:
                from scanner_worker import flag_ai_priority
                flag_ai_priority(file_path)
                logger.info(f"Flagged download {download_id} for AI queue priority")
            except Exception:
                pass
    except Exception as e:
        logger.error(f"Download {download_id} failed: {e}")
        error_msg = str(e)
        # Replace yt-dlp's generic cookie error with a user-friendly message
        if 'Sign in to confirm' in error_msg or 'cookies' in error_msg.lower():
            error_msg = 'YouTube requires authentication. Go to Settings → YouTube Authentication and upload your cookies.txt file.'
        update_download(
            download_id,
            status='failed',
            error=error_msg,
            progress_text=f'Failed: {error_msg}',
        )
    finally:
        current_progress.pop(download_id, None)


def _reset_stale_downloads():
    """Reset downloads stuck in 'downloading' for more than 30 minutes."""
    try:
        from models import get_db
        conn = get_db()
        # Find downloads stuck in 'downloading' with no progress update
        rows = conn.execute(
            "SELECT id, title FROM downloads WHERE status = 'downloading'"
        ).fetchall()
        conn.close()
        for row in rows:
            dl_id = row['id']
            # If not in current_progress or progress hasn't changed, it's stuck
            if dl_id not in current_progress:
                logger.warning(f"Resetting stale download: {row['title']}")
                update_download(dl_id, status='failed',
                                error='Download timed out (stale)',
                                progress_text='Failed: timed out')
    except Exception:
        pass


def download_worker():
    """Background thread that processes downloads from the queue."""
    stale_check_counter = 0
    while True:
        try:
            _neg_priority, _seq, download_id = download_queue.get(timeout=5)
            process_download(download_id)
            download_queue.task_done()

            # Sleep between downloads to avoid rate limiting
            try:
                sleep_secs = float(get_setting('sleep_between_downloads', '0'))
                if sleep_secs > 0:
                    randomize = get_setting('sleep_randomize', '0') == '1'
                    if randomize:
                        actual = sleep_secs * (0.5 + random.random())
                    else:
                        actual = sleep_secs
                    logger.info(f"Sleeping {actual:.0f}s between downloads")
                    import math
                    download_delay['active'] = True
                    download_delay['seconds'] = int(actual)
                    # Sleep in 1-second ticks so remaining updates live
                    for remaining in range(int(actual), 0, -1):
                        download_delay['remaining'] = remaining
                        time.sleep(1)
                    download_delay['active'] = False
                    download_delay['remaining'] = 0
            except (ValueError, TypeError):
                pass
        except queue.Empty:
            stale_check_counter += 1

            # Every 6 empty cycles (~30 seconds), check for stale and orphaned downloads
            if stale_check_counter >= 6:
                stale_check_counter = 0
                _reset_stale_downloads()

                # Re-queue orphaned 'queued' downloads (skip any actively processing)
                try:
                    from models import get_db
                    conn = get_db()
                    rows = conn.execute(
                        "SELECT id, priority FROM downloads WHERE status = 'queued' "
                        "ORDER BY priority DESC, created_at ASC LIMIT 50"
                    ).fetchall()
                    conn.close()
                    queued_count = 0
                    for row in rows:
                        if row['id'] not in current_progress:
                            queue_download(row['id'], priority=row['priority'])
                            queued_count += 1
                    if queued_count:
                        logger.info(f"Re-queued {queued_count} orphaned download(s)")
                except Exception:
                    pass
            continue
        except Exception as e:
            logger.error(f"Worker error: {e}")


def queue_download(download_id, priority=0):
    """Add a download ID to the processing queue. Higher priority = processed first."""
    global _queue_seq
    with _queue_lock:
        _queue_seq += 1
        seq = _queue_seq
    download_queue.put((-priority, seq, download_id))


def check_channels():
    """Check all channels for new videos and queue downloads as needed."""
    channels = get_channels()
    for channel in channels:
        if not channel['auto_download_new'] and not channel['download_backlog']:
            continue

        # Per-channel scan interval — skip if checked too recently
        ch_interval = channel.get('check_interval_hours', 0) or 0
        if ch_interval > 0 and channel.get('last_checked'):
            try:
                last = datetime.fromisoformat(channel['last_checked'])
                if datetime.now() - last < timedelta(hours=ch_interval):
                    continue
            except (ValueError, TypeError):
                pass

        try:
            logger.info(f"Checking channel: {channel['name']} ({channel['url']})")
            include_streams = bool(channel.get('include_streams', 0))
            if channel['download_backlog']:
                fetch_limit = None
            else:
                fetch_limit = 15

            videos = get_channel_videos(channel['url'], limit=fetch_limit,
                                        include_streams=include_streams)
            update_channel(
                channel['id'],
                video_count=len(videos),
                last_checked=datetime.now().isoformat(),
            )

            quality = channel['quality'] or get_setting('default_quality', 'best')
            auto_tags = channel.get('auto_tags', '')

            # Build CLIP tag if auto_clip is enabled
            if channel.get('auto_clip'):
                clip_count = channel.get('clip_count') or int(get_setting('default_clip_count', '3'))
                clip_min = channel.get('clip_min_sec') or int(get_setting('default_clip_min', '15'))
                clip_max = channel.get('clip_max_sec') or int(get_setting('default_clip_max', '60'))
                clip_tag = f"CLIP-{clip_count}-{clip_min}-{clip_max}"
                if auto_tags:
                    auto_tags = f"{clip_tag},{auto_tags}"
                else:
                    auto_tags = clip_tag

            channel_clip_instructions = channel.get('clip_instructions', '') if channel.get('auto_clip') else ''
            channel_hey_claude = 1 if channel.get('hey_claude') else 0

            only_new = channel['auto_download_new'] and not channel['download_backlog']
            from models import skip_download

            # Check if first scan for this channel
            first_scan = False
            if only_new:
                conn = get_db()
                ch_count = conn.execute(
                    "SELECT COUNT(*) as cnt FROM downloads WHERE channel_id = ?",
                    (channel['id'],)
                ).fetchone()['cnt']
                conn.close()
                first_scan = (ch_count == 0)

            for i, video in enumerate(videos):
                if only_new:
                    conn = get_db()
                    existing = conn.execute(
                        "SELECT id FROM downloads WHERE video_id = ?",
                        (video['video_id'],)
                    ).fetchone()
                    conn.close()
                    if existing:
                        continue
                    if first_scan:
                        if i == 0:
                            pass  # Newest video — download it
                        else:
                            skip_download(video['video_id'], video['title'], video['url'],
                                          channel['name'], channel['id'])
                            continue

                dl_id = add_download(
                    video_id=video['video_id'],
                    title=video['title'],
                    url=video['url'],
                    channel_name=channel['name'],
                    channel_id=channel['id'],
                    quality=quality,
                    upload_date=video.get('upload_date', ''),
                    tags=auto_tags,
                    hey_claude=channel_hey_claude,
                )
                if channel_clip_instructions:
                    update_download(dl_id, clip_instructions=channel_clip_instructions)
                # Check if it's newly queued (not already completed)
                dl = get_download(dl_id)
                if dl and dl['status'] == 'queued':
                    queue_download(dl_id)

        except Exception as e:
            logger.error(f"Error checking channel {channel['name']}: {e}")


def cleanup_expired_downloads():
    """Delete video files that have exceeded a channel's auto_delete_days setting.
    Only deletes the source video and transcript — clips are never auto-deleted."""
    channels = get_channels()
    for channel in channels:
        days = channel.get('auto_delete_days', 0)
        if not days or days <= 0:
            continue

        expired = get_expired_downloads(channel['id'], days)
        for dl in expired:
            # Delete the video file
            if dl['file_path'] and os.path.exists(dl['file_path']):
                try:
                    os.remove(dl['file_path'])
                    logger.info(f"Auto-deleted expired video: {dl['file_path']}")
                except OSError as e:
                    logger.error(f"Failed to delete {dl['file_path']}: {e}")
                    continue
            # Delete the transcript file
            if dl['transcript_path'] and os.path.exists(dl['transcript_path']):
                try:
                    os.remove(dl['transcript_path'])
                except OSError:
                    pass
            # Remove the download record so it doesn't get re-downloaded
            # (unless download_backlog is on, in which case just mark deleted)
            if channel.get('download_backlog'):
                update_download(dl['id'], status='deleted')
            else:
                delete_download(dl['id'])


def check_file_integrity():
    """For channels with download_backlog enabled, verify files exist and re-queue missing ones."""
    channels = get_channels()
    for channel in channels:
        if not channel['download_backlog']:
            continue

        completed = get_completed_downloads_for_channel(channel['id'])
        for dl in completed:
            if dl['file_path'] and not os.path.exists(dl['file_path']):
                logger.info(f"Missing file detected, re-queuing: {dl['title']}")
                update_download(dl['id'], status='queued', progress=0,
                                error='', progress_text='Re-downloading (file missing)')
                queue_download(dl['id'])


def _get_next_check_time():
    """Calculate the next scheduled check time based on settings."""
    schedule = get_setting('check_schedule', 'interval')
    now = datetime.now()

    if schedule == 'interval':
        # Legacy hour-based interval
        hours = float(get_setting('check_interval_hours', '6'))
        return now + timedelta(hours=hours)

    # Schedule-based: check_time is "HH:MM", check_frequency is the period
    check_time = get_setting('check_time', '03:00')
    frequency = get_setting('check_frequency', 'daily')

    try:
        hour, minute = map(int, check_time.split(':'))
    except (ValueError, AttributeError):
        hour, minute = 3, 0

    # Build next target time today
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)

    # Determine the interval delta based on frequency
    freq_map = {
        'every_6h': timedelta(hours=6),
        'every_12h': timedelta(hours=12),
        'daily': timedelta(days=1),
        'every_other_day': timedelta(days=2),
        'weekly': timedelta(weeks=1),
        'monthly': timedelta(days=30),
    }
    delta = freq_map.get(frequency, timedelta(days=1))

    # If target is in the past, advance by the frequency interval
    if target <= now:
        if frequency in ('every_6h', 'every_12h'):
            # For sub-daily, find the next occurrence today or tomorrow
            while target <= now:
                target += delta
        else:
            target += delta

    return target


def channel_checker():
    """Background thread that checks channels on a schedule."""
    # Run once at startup
    try:
        check_channels()
        check_file_integrity()
        cleanup_expired_downloads()
    except Exception as e:
        logger.error(f"Initial channel check error: {e}")

    while True:
        try:
            schedule = get_setting('check_schedule', 'interval')

            if schedule == 'interval':
                # Simple interval mode
                hours = float(get_setting('check_interval_hours', '6'))
                time.sleep(hours * 3600)
            else:
                # Schedule mode: sleep until next check time
                next_check = _get_next_check_time()
                sleep_secs = (next_check - datetime.now()).total_seconds()
                if sleep_secs > 0:
                    logger.info(f"Next channel check at {next_check.strftime('%Y-%m-%d %H:%M')}")
                    time.sleep(max(sleep_secs, 60))  # Min 60s to avoid tight loops

            check_channels()
            check_file_integrity()
            cleanup_expired_downloads()
        except Exception as e:
            logger.error(f"Channel checker error: {e}")
            time.sleep(300)


def start_workers():
    """Start background worker threads."""
    # Download processor thread
    dl_thread = threading.Thread(target=download_worker, daemon=True, name='download-worker')
    dl_thread.start()

    # Channel checker thread
    ch_thread = threading.Thread(target=channel_checker, daemon=True, name='channel-checker')
    ch_thread.start()

    logger.info("Background workers started")
    return dl_thread, ch_thread
