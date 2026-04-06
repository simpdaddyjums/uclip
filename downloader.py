import os
import re
import yt_dlp
from datetime import datetime
from config import DOWNLOAD_DIR, QUALITY_PRESETS, DEFAULT_QUALITY


def sanitize_filename(name):
    """Remove or replace characters that are unsafe for filenames."""
    name = re.sub(r'[<>:"/\\|?*]', '', name)
    name = re.sub(r'\s+', ' ', name).strip()
    name = name[:200]  # Truncate very long names
    return name


def get_quality_format(quality):
    """Convert a quality preset name to a yt-dlp format string."""
    return QUALITY_PRESETS.get(quality, QUALITY_PRESETS[DEFAULT_QUALITY])


def get_channel_info(channel_url):
    """Fetch channel metadata (name, ID, thumbnail) without downloading videos."""
    ydl_opts = {
        'quiet': True,
        'no_warnings': True,
        'extract_flat': True,
        'playlist_items': '1',
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(channel_url, download=False)
        if info is None:
            return None

        channel_name = (info.get('channel') or info.get('uploader')
                        or info.get('title') or 'Unknown')
        channel_id = info.get('channel_id') or info.get('id') or ''
        thumbnail = info.get('thumbnails', [{}])[-1].get('url', '') if info.get('thumbnails') else ''

        return {
            'name': channel_name,
            'channel_id': channel_id,
            'thumbnail': thumbnail,
        }


def get_channel_videos(channel_url, limit=None, include_streams=False):
    """Get list of videos from a channel. Returns list of dicts with video info.
    If include_streams is True, also fetches from the /streams tab."""
    ydl_opts = {
        'quiet': True,
        'no_warnings': True,
        'extract_flat': True,
        'ignoreerrors': True,
    }
    if limit:
        ydl_opts['playlist_items'] = f'1:{limit}'

    urls_to_check = [channel_url]
    if include_streams:
        # Add the streams tab URL alongside the videos tab
        base = channel_url.replace('/videos', '').rstrip('/')
        streams_url = base + '/streams'
        if streams_url != channel_url:
            urls_to_check.append(streams_url)

    seen_ids = set()
    videos = []

    for url in urls_to_check:
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=False)
                if info is None:
                    continue

                entries = info.get('entries', [])
                for entry in entries:
                    if entry is None:
                        continue
                    video_id = entry.get('id', '')
                    if not video_id or video_id in seen_ids:
                        continue
                    seen_ids.add(video_id)
                    videos.append({
                        'video_id': video_id,
                        'title': entry.get('title', 'Untitled'),
                        'url': entry.get('url') or f'https://www.youtube.com/watch?v={video_id}',
                        'upload_date': entry.get('upload_date', ''),
                        'duration': entry.get('duration'),
                    })
        except Exception:
            continue

    return videos


def get_video_info(url):
    """Get metadata for a single video URL."""
    ydl_opts = {
        'quiet': True,
        'no_warnings': True,
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=False)
        if info is None:
            return None
        return {
            'video_id': info.get('id', ''),
            'title': info.get('title', 'Untitled'),
            'channel': info.get('channel') or info.get('uploader') or 'Unknown',
            'upload_date': info.get('upload_date', ''),
            'duration': info.get('duration'),
            'thumbnail': info.get('thumbnail', ''),
            'url': url,
        }


def download_video(url, quality='best', channel_name='', upload_date='',
                    progress_callback=None, throttle_settings=None):
    """
    Download a video and its transcript.
    throttle_settings: dict with throttled_rate, cookies_from_browser keys.
    Returns dict with file_path, transcript_path, has_transcript, title, channel_name.
    """
    # First pass: get info to build the output path
    info_opts = {'quiet': True, 'no_warnings': True}
    with yt_dlp.YoutubeDL(info_opts) as ydl:
        info = ydl.extract_info(url, download=False)
        if info is None:
            raise ValueError(f"Could not extract info for {url}")

    title = sanitize_filename(info.get('title', 'Untitled'))
    if not channel_name:
        channel_name = sanitize_filename(
            info.get('channel') or info.get('uploader') or 'Unknown'
        )
    else:
        channel_name = sanitize_filename(channel_name)

    if not upload_date:
        upload_date = info.get('upload_date', '')

    # Format upload date
    date_prefix = ''
    if upload_date:
        try:
            dt = datetime.strptime(upload_date, '%Y%m%d')
            date_prefix = dt.strftime('%Y-%m-%d') + '_'
        except ValueError:
            date_prefix = ''

    # Build output path
    channel_dir = os.path.join(DOWNLOAD_DIR, channel_name)
    os.makedirs(channel_dir, exist_ok=True)

    base_filename = f"{date_prefix}{title}"
    output_template = os.path.join(channel_dir, f"{base_filename}.%(ext)s")

    is_audio = quality == 'audio'

    ydl_opts = {
        'format': get_quality_format(quality),
        'outtmpl': output_template,
        'writeautomaticsub': True,
        'subtitleslangs': ['en', 'en-orig'],
        'subtitlesformat': 'vtt',
        'ignoreerrors': False,
        'no_warnings': True,
        'merge_output_format': 'mp4' if not is_audio else None,
        'postprocessors': [],
    }

    # Apply throttle workaround settings
    if throttle_settings:
        # Abort and retry if speed drops below this (KB/s)
        rate = throttle_settings.get('throttled_rate', '0')
        try:
            rate_kb = int(rate)
            if rate_kb > 0:
                ydl_opts['throttledratelimit'] = rate_kb * 1024
        except (ValueError, TypeError):
            pass

        # Cap download speed (MB/s)
        max_speed = throttle_settings.get('max_download_speed', '0')
        try:
            max_mb = float(max_speed)
            if max_mb > 0:
                ydl_opts['ratelimit'] = int(max_mb * 1024 * 1024)
        except (ValueError, TypeError):
            pass


    if is_audio:
        ydl_opts['postprocessors'].append({
            'key': 'FFmpegExtractAudio',
            'preferredcodec': 'mp3',
            'preferredquality': '192',
        })

    # Progress hook
    def progress_hook(d):
        if progress_callback and d['status'] == 'downloading':
            total = d.get('total_bytes') or d.get('total_bytes_estimate') or 0
            downloaded = d.get('downloaded_bytes', 0)
            if total > 0:
                pct = (downloaded / total) * 100
            else:
                pct = 0
            speed = d.get('speed', 0) or 0
            speed_str = f"{speed / 1024 / 1024:.1f} MB/s" if speed else ''
            eta = d.get('eta', 0) or 0
            progress_callback(pct, f"{pct:.1f}% - {speed_str} - ETA {eta}s")
        elif progress_callback and d['status'] == 'finished':
            progress_callback(100, 'Processing...')

    ydl_opts['progress_hooks'] = [progress_hook]

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        ydl.download([url])

    # Determine actual file paths
    ext = 'mp3' if is_audio else 'mp4'
    video_path = os.path.join(channel_dir, f"{base_filename}.{ext}")

    # Check for transcript files
    transcript_path = ''
    has_transcript = False
    for lang in ['en', 'en-orig']:
        vtt_path = os.path.join(channel_dir, f"{base_filename}.{lang}.vtt")
        if os.path.exists(vtt_path):
            transcript_path = vtt_path
            has_transcript = True
            break

    return {
        'file_path': video_path,
        'transcript_path': transcript_path,
        'has_transcript': has_transcript,
        'title': info.get('title', 'Untitled'),
        'channel_name': channel_name,
        'video_id': info.get('id', ''),
    }
