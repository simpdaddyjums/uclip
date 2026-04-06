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

    update_download(download_id, status='downloading', progress=0, progress_text='Starting...')

    def progress_cb(pct, text):
        current_progress[download_id] = {'progress': pct, 'text': text}
        # Update DB periodically (every ~5%)
        update_download(download_id, progress=pct, progress_text=text)

    # Gather throttle settings
    throttle_settings = {
        'throttled_rate': get_setting('throttled_rate', '0'),
        'max_download_speed': get_setting('max_download_speed', '0'),
    }

    try:
        result = download_video(
            url=dl['url'],
            quality=dl['quality'],
            channel_name=dl['channel_name'],
            upload_date=dl['upload_date'],
            progress_callback=progress_cb,
            throttle_settings=throttle_settings,
        )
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
            title=result['title'],
            channel_name=result['channel_name'],
            completed_at=datetime.now().isoformat(),
        )
    except Exception as e:
        logger.error(f"Download {download_id} failed: {e}")
        update_download(
            download_id,
            status='failed',
            error=str(e),
            progress_text=f'Failed: {e}',
        )
    finally:
        current_progress.pop(download_id, None)


def download_worker():
    """Background thread that processes downloads from the queue."""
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
                        # Random sleep between 50% and 150% of the configured value
                        actual = sleep_secs * (0.5 + random.random())
                    else:
                        actual = sleep_secs
                    time.sleep(actual)
            except (ValueError, TypeError):
                pass
        except queue.Empty:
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

        try:
            logger.info(f"Checking channel: {channel['name']} ({channel['url']})")
            include_streams = bool(channel.get('include_streams', 0))
            videos = get_channel_videos(channel['url'],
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

            for video in videos:
                dl_id = add_download(
                    video_id=video['video_id'],
                    title=video['title'],
                    url=video['url'],
                    channel_name=channel['name'],
                    channel_id=channel['id'],
                    quality=quality,
                    upload_date=video.get('upload_date', ''),
                    tags=auto_tags,
                )
                # Check if it's newly queued (not already completed)
                dl = get_download(dl_id)
                if dl and dl['status'] == 'queued':
                    queue_download(dl_id)

        except Exception as e:
            logger.error(f"Error checking channel {channel['name']}: {e}")


def cleanup_expired_downloads():
    """Delete video files that have exceeded a channel's auto_delete_days setting."""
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
