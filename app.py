import logging
import os
import re
from datetime import datetime
from flask import Flask, render_template, request, jsonify, send_file
from models import (
    init_db, get_channels, get_channel, add_channel, update_channel,
    delete_channel, get_downloads, get_download, update_download,
    add_download, get_all_settings, set_setting, get_setting
)
from downloader import get_channel_info, get_channel_videos, get_video_info
from worker import start_workers, queue_download, check_channels, current_progress, download_delay
from scanner_worker import start_scanner, get_scanner_state, get_ai_log, trigger_scan, QUEUE_FILE, INSTRUCTIONS_FILE, recut_clip, reclip_video
from config import DOWNLOAD_DIR, QUALITY_PRESETS

import threading

logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(name)s] %(levelname)s: %(message)s')
logger = logging.getLogger(__name__)

app = Flask(__name__)

# Track channel scan progress for the UI
_scan_progress = {}  # channel_id -> {status, processed, total, matched, message}
app.config['SECRET_KEY'] = 'uclip-secret'


@app.route('/')
def index():
    return render_template('index.html')


# --- Channel API ---

@app.route('/api/channels', methods=['GET'])
def api_get_channels():
    return jsonify(get_channels())


@app.route('/api/channels', methods=['POST'])
def api_add_channel():
    data = request.get_json()
    url = data.get('url', '').strip()
    if not url:
        return jsonify({'error': 'URL is required'}), 400

    # Normalize URL
    if not url.startswith('http'):
        # Could be a handle like @channelname
        if url.startswith('@'):
            url = f'https://www.youtube.com/{url}'
        else:
            url = f'https://www.youtube.com/@{url}'

    # Ensure we're pointing to the videos tab
    if '/videos' not in url:
        url = url.rstrip('/') + '/videos'

    try:
        info = get_channel_info(url)
        if not info:
            return jsonify({'error': 'Could not find channel'}), 404

        channel_id = add_channel(
            url=url,
            name=info['name'],
            channel_id=info['channel_id'],
            thumbnail=info['thumbnail'],
        )
        return jsonify({'id': channel_id, 'name': info['name']}), 201
    except Exception as e:
        logger.error(f"Error adding channel: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/channels/<int:channel_id>', methods=['PUT'])
def api_update_channel(channel_id):
    data = request.get_json()
    channel = get_channel(channel_id)
    if not channel:
        return jsonify({'error': 'Channel not found'}), 404

    update_fields = {}
    if 'auto_download_new' in data:
        update_fields['auto_download_new'] = 1 if data['auto_download_new'] else 0
    if 'download_backlog' in data:
        update_fields['download_backlog'] = 1 if data['download_backlog'] else 0
    if 'include_streams' in data:
        update_fields['include_streams'] = 1 if data['include_streams'] else 0
    if 'auto_delete_days' in data:
        try:
            days = int(data['auto_delete_days'])
            update_fields['auto_delete_days'] = max(0, days)
        except (ValueError, TypeError):
            pass
    if 'auto_tags' in data:
        tags = data['auto_tags']
        if isinstance(tags, list):
            tags = ','.join(t.strip().upper() for t in tags if t.strip())
        update_fields['auto_tags'] = tags
    if 'auto_clip' in data:
        update_fields['auto_clip'] = 1 if data['auto_clip'] else 0
    if 'clip_count' in data:
        try:
            update_fields['clip_count'] = max(1, min(10, int(data['clip_count'])))
        except (ValueError, TypeError):
            pass
    if 'clip_min_sec' in data:
        try:
            update_fields['clip_min_sec'] = max(1, min(300, int(data['clip_min_sec'])))
        except (ValueError, TypeError):
            pass
    if 'clip_max_sec' in data:
        try:
            update_fields['clip_max_sec'] = max(1, min(300, int(data['clip_max_sec'])))
        except (ValueError, TypeError):
            pass
    if 'clip_instructions' in data:
        update_fields['clip_instructions'] = str(data['clip_instructions']).strip()
    if 'hey_claude' in data:
        update_fields['hey_claude'] = 1 if data['hey_claude'] else 0
    if 'check_interval_hours' in data:
        try:
            update_fields['check_interval_hours'] = max(0, float(data['check_interval_hours']))
        except (ValueError, TypeError):
            pass
    if 'latest_count' in data:
        try:
            update_fields['latest_count'] = max(0, int(data['latest_count']))
        except (ValueError, TypeError):
            pass
    if 'date_filter' in data:
        allowed = ('', 'after', 'before', 'between')
        val = str(data['date_filter']).strip()
        update_fields['date_filter'] = val if val in allowed else ''
    if 'date_from' in data:
        update_fields['date_from'] = str(data['date_from']).strip()[:10]
    if 'date_to' in data:
        update_fields['date_to'] = str(data['date_to']).strip()[:10]
    if 'quality' in data:
        update_fields['quality'] = data['quality']

    if update_fields:
        update_channel(channel_id, **update_fields)

    return jsonify({'ok': True})


@app.route('/api/channels/<int:channel_id>', methods=['DELETE'])
def api_delete_channel(channel_id):
    channel = get_channel(channel_id)
    if not channel:
        return jsonify({'error': 'Channel not found'}), 404
    delete_channel(channel_id)
    return jsonify({'ok': True})


@app.route('/api/channels/<int:channel_id>/check', methods=['POST'])
def api_check_channel(channel_id):
    """Manually trigger a channel check and queue downloads."""
    channel = get_channel(channel_id)
    if not channel:
        return jsonify({'error': 'Channel not found'}), 404

    try:
        include_streams = bool(channel.get('include_streams', 0))

        # Determine fetch limit
        if channel['download_backlog']:
            fetch_limit = None  # All videos
        else:
            fetch_limit = 15  # Recent window — dedup handles the rest

        videos = get_channel_videos(channel['url'], limit=fetch_limit,
                                    include_streams=include_streams)
        from datetime import datetime
        update_channel(channel_id, video_count=len(videos),
                       last_checked=datetime.now().isoformat())

        quality = channel['quality'] or get_setting('default_quality', 'best')
        auto_tags = channel.get('auto_tags', '')

        if channel.get('auto_clip'):
            clip_count = channel.get('clip_count') or int(get_setting('default_clip_count', '3'))
            clip_min = channel.get('clip_min_sec') or int(get_setting('default_clip_min', '15'))
            clip_max = channel.get('clip_max_sec') or int(get_setting('default_clip_max', '60'))
            clip_tag = f"CLIP-{clip_count}-{clip_min}-{clip_max}"
            auto_tags = f"{clip_tag},{auto_tags}" if auto_tags else clip_tag

        channel_clip_instructions = channel.get('clip_instructions', '') if channel.get('auto_clip') else ''
        channel_hey_claude = 1 if channel.get('hey_claude') else 0

        # "Only new uploads" mode: seed existing videos, only download genuinely new ones
        only_new = channel['auto_download_new'] and not channel['download_backlog']
        from models import skip_download, get_db as _get_db

        # Check if first scan for this channel
        first_scan = False
        if only_new:
            conn = _get_db()
            ch_count = conn.execute(
                "SELECT COUNT(*) as cnt FROM downloads WHERE channel_id = ?",
                (channel['id'],)
            ).fetchone()['cnt']
            conn.close()
            first_scan = (ch_count == 0)

        queued = 0
        for i, video in enumerate(videos):
            if only_new:
                # Check if already known
                conn = _get_db()
                existing = conn.execute(
                    "SELECT id FROM downloads WHERE video_id = ?",
                    (video['video_id'],)
                ).fetchone()
                conn.close()
                if existing:
                    continue

                if first_scan:
                    if i == 0:
                        pass  # First video = newest = download it
                    else:
                        # Seed the rest as skipped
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
            dl = get_download(dl_id)
            if dl and dl['status'] == 'queued':
                queue_download(dl_id)
                queued += 1

        return jsonify({'ok': True, 'videos_found': len(videos), 'queued': queued})
    except Exception as e:
        logger.error(f"Error checking channel: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/channels/<int:channel_id>/scan-progress', methods=['GET'])
def api_scan_progress(channel_id):
    """Poll scan progress for a channel."""
    progress = _scan_progress.get(channel_id, {'status': 'idle'})
    return jsonify(progress)


# --- Download API ---

@app.route('/api/download', methods=['POST'])
def api_download():
    """Queue one or more manual URL downloads. URLs can be comma-separated."""
    data = request.get_json()
    raw_url = data.get('url', '').strip()
    quality = data.get('quality', get_setting('default_quality', 'best'))
    priority = 1 if data.get('priority') else 0
    tags_list = data.get('tags', [])
    if isinstance(tags_list, list):
        tags = ','.join(t.strip().upper() for t in tags_list if t.strip())
    else:
        tags = str(tags_list).strip().upper()
    clip_instructions = data.get('clip_instructions', '').strip()
    hey_claude = 1 if data.get('hey_claude') else 0

    if not raw_url:
        return jsonify({'error': 'URL is required'}), 400

    # Split by comma for multi-URL support
    urls = [u.strip() for u in raw_url.split(',') if u.strip()]
    results = []
    errors = []

    for url in urls:
        try:
            info = get_video_info(url)
            if not info:
                errors.append(f"Could not get info for: {url}")
                continue

            dl_id = add_download(
                video_id=info['video_id'],
                title=info['title'],
                url=url,
                channel_name=info['channel'],
                quality=quality,
                upload_date=info.get('upload_date', ''),
                priority=priority,
                tags=tags,
                hey_claude=hey_claude,
            )

            # Store clip instructions if provided
            if clip_instructions:
                update_download(dl_id, clip_instructions=clip_instructions)

            dl = get_download(dl_id)
            if dl and dl['status'] == 'queued':
                queue_download(dl_id, priority=priority)

            results.append({
                'id': dl_id,
                'title': info['title'],
                'channel': info['channel'],
            })
        except Exception as e:
            logger.error(f"Error queuing {url}: {e}")
            errors.append(f"{url}: {str(e)}")

    if not results and errors:
        return jsonify({'error': '; '.join(errors)}), 500

    return jsonify({
        'queued': results,
        'count': len(results),
        'errors': errors,
        'title': results[0]['title'] if len(results) == 1 else f"{len(results)} videos",
    }), 201


@app.route('/api/download/direct', methods=['POST'])
def api_download_direct():
    """Download a video and stream it directly to the browser (no server storage)."""
    import subprocess
    import tempfile
    from downloader import get_quality_format

    data = request.get_json()
    url = data.get('url', '').strip()
    quality = data.get('quality', get_setting('default_quality', 'best'))

    if not url:
        return jsonify({'error': 'URL is required'}), 400

    try:
        info = get_video_info(url)
        if not info:
            return jsonify({'error': 'Could not get video info'}), 404

        # Download to a temp file, then stream it
        fmt = get_quality_format(quality)
        is_audio = quality == 'audio'
        ext = 'mp3' if is_audio else 'mp4'
        safe_title = info['title'].replace('/', '-').replace('\\', '-')[:100]

        import glob
        tmp_dir = tempfile.mkdtemp()
        out_template = os.path.join(tmp_dir, f'download.%(ext)s')

        cmd = [
            'yt-dlp', '-f', fmt,
            '-o', out_template,
            '--merge-output-format', 'mp4' if not is_audio else 'webm',
        ]
        if is_audio:
            cmd += ['--extract-audio', '--audio-format', 'mp3']
        cmd.append(url)

        result = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if result.returncode != 0:
            return jsonify({'error': f'Download failed: {result.stderr[-300:]}'}), 500

        # Find the output file (yt-dlp may name it differently)
        output_files = glob.glob(os.path.join(tmp_dir, 'download.*'))
        # Filter out partial files
        output_files = [f for f in output_files if not f.endswith('.part')
                        and not '.f' in os.path.basename(f).split('download.')[-1].split('.')[0]]
        if not output_files:
            # Try any file in the temp dir
            output_files = [f for f in glob.glob(os.path.join(tmp_dir, '*'))
                           if not f.endswith('.part')]

        if not output_files:
            return jsonify({'error': 'Download completed but output file not found'}), 500

        # Pick the largest file (the merged output)
        actual_file = max(output_files, key=os.path.getsize)
        actual_ext = os.path.splitext(actual_file)[1].lstrip('.')

        response = send_file(
            actual_file,
            as_attachment=True,
            download_name=f"{safe_title}.{actual_ext}",
        )

        @response.call_on_close
        def cleanup():
            import shutil
            try:
                shutil.rmtree(tmp_dir, ignore_errors=True)
            except OSError:
                pass

        return response
    except Exception as e:
        logger.error(f"Direct download error: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/downloads', methods=['GET'])
def api_get_downloads():
    status = request.args.get('status')
    channel_id = request.args.get('channel_id', type=int)
    limit = request.args.get('limit', 100, type=int)
    offset = request.args.get('offset', 0, type=int)
    sort = request.args.get('sort', 'created_at')
    order = request.args.get('order', 'DESC')
    tag = request.args.get('tag')
    search = request.args.get('search')
    downloads = get_downloads(status=status, channel_id=channel_id,
                              limit=limit, offset=offset,
                              sort=sort, order=order, tag=tag,
                              search=search)

    # Inject live progress and thumbnail URLs
    for dl in downloads:
        if dl['id'] in current_progress:
            dl['progress'] = current_progress[dl['id']]['progress']
            dl['progress_text'] = current_progress[dl['id']]['text']
        # YouTube thumbnail from video_id
        if dl.get('video_id'):
            dl['thumbnail'] = f"https://img.youtube.com/vi/{dl['video_id']}/mqdefault.jpg"

    return jsonify(downloads)


@app.route('/api/downloads/<int:download_id>', methods=['GET'])
def api_get_download(download_id):
    dl = get_download(download_id)
    if not dl:
        return jsonify({'error': 'Not found'}), 404

    if dl['id'] in current_progress:
        dl['progress'] = current_progress[dl['id']]['progress']
        dl['progress_text'] = current_progress[dl['id']]['text']

    return jsonify(dl)


@app.route('/api/downloads/<int:download_id>/retry', methods=['POST'])
def api_retry_download(download_id):
    dl = get_download(download_id)
    if not dl:
        return jsonify({'error': 'Not found'}), 404
    if dl['status'] not in ('failed',):
        return jsonify({'error': 'Can only retry failed downloads'}), 400

    update_download(download_id, status='queued', progress=0, error='',
                    progress_text='Retrying...')
    queue_download(download_id)
    return jsonify({'ok': True})


@app.route('/api/downloads/delay', methods=['GET'])
def api_download_delay():
    """Get current rate-limit delay state."""
    return jsonify(download_delay)


@app.route('/api/downloads/clear', methods=['POST'])
def api_clear_downloads():
    """Bulk delete downloads. Faster than individual deletes."""
    from models import get_db
    data = request.get_json() or {}
    status_filter = data.get('status')  # Optional: only clear this status

    conn = get_db()
    if status_filter:
        rows = conn.execute(
            "SELECT id, file_path, transcript_path FROM downloads WHERE status = ?",
            (status_filter,)
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT id, file_path, transcript_path FROM downloads"
        ).fetchall()

    deleted = 0
    for row in rows:
        # Delete files
        for path_key in ['file_path', 'transcript_path']:
            path = row[path_key]
            if path and os.path.exists(path):
                try:
                    os.remove(path)
                except OSError:
                    pass
            # Also remove analysis and transcript txt
            if path:
                base = os.path.splitext(path)[0]
                for suffix in ['.analysis.txt', '.transcript.txt']:
                    p = base + suffix
                    if os.path.exists(p):
                        try:
                            os.remove(p)
                        except OSError:
                            pass

    # Bulk delete from DB
    if status_filter:
        conn.execute("DELETE FROM downloads WHERE status = ?", (status_filter,))
    else:
        conn.execute("DELETE FROM downloads")
    conn.commit()
    deleted = len(rows)
    conn.close()

    return jsonify({'ok': True, 'deleted': deleted})


@app.route('/api/downloads/<int:download_id>/prioritize', methods=['POST'])
def api_prioritize_download(download_id):
    """Move a queued download to the top of the queue."""
    dl = get_download(download_id)
    if not dl:
        return jsonify({'error': 'Not found'}), 404
    if dl['status'] != 'queued':
        return jsonify({'error': 'Can only prioritize queued downloads'}), 400

    update_download(download_id, priority=1)
    queue_download(download_id, priority=1)
    return jsonify({'ok': True})


@app.route('/api/downloads/<int:download_id>', methods=['DELETE'])
def api_delete_download(download_id):
    """Delete a download and optionally its files."""
    from models import delete_download
    dl = get_download(download_id)
    if not dl:
        return jsonify({'error': 'Not found'}), 404

    # Delete files from disk
    if dl['file_path'] and os.path.exists(dl['file_path']):
        try:
            os.remove(dl['file_path'])
        except OSError:
            pass
    if dl['transcript_path'] and os.path.exists(dl['transcript_path']):
        try:
            os.remove(dl['transcript_path'])
        except OSError:
            pass
    # Also remove analysis and clean transcript files
    base = os.path.splitext(dl['file_path'])[0] if dl['file_path'] else ''
    for suffix in ['.analysis.txt', '.transcript.txt']:
        path = base + suffix
        if path and os.path.exists(path):
            try:
                os.remove(path)
            except OSError:
                pass

    delete_download(download_id)
    return jsonify({'ok': True})


def _parse_clip_filename(filename):
    """Parse a clip filename into readable parts.
    Input: '2026-04-05_valoRANT_clip3_Back-to-Back_Highlight_Plays.mp4'
    Returns: {'date': '2026-04-05', 'video_title': 'valoRANT', 'clip_num': 3, 'clip_title': 'Back to Back Highlight Plays'}
    """
    import re
    name = os.path.splitext(filename)[0]
    # Extract date prefix
    date_match = re.match(r'(\d{4}-\d{2}-\d{2})_(.*)', name)
    date = ''
    rest = name
    if date_match:
        date = date_match.group(1)
        rest = date_match.group(2)
    # Extract clip number and title
    clip_match = re.search(r'_clip(\d+)_(.*)', rest)
    if clip_match:
        video_title = rest[:clip_match.start()]
        clip_num = int(clip_match.group(1))
        clip_title = clip_match.group(2).replace('_', ' ')
    else:
        video_title = rest
        clip_num = 0
        clip_title = ''
    video_title = video_title.replace('_', ' ')
    return {
        'date': date,
        'video_title': video_title,
        'clip_num': clip_num,
        'clip_title': clip_title or video_title,
    }


@app.route('/api/clips', methods=['GET'])
def api_get_clips():
    """List clip files from the downloads directory."""
    import glob
    sort = request.args.get('sort', 'created')
    order = request.args.get('order', 'DESC')
    search = request.args.get('search', '').lower()
    clips = []
    clips_files = glob.glob(os.path.join(DOWNLOAD_DIR, '*/clips/*.mp4'))
    for clip_path in clips_files:
        rel_path = os.path.relpath(clip_path, DOWNLOAD_DIR)
        parts = rel_path.split(os.sep)
        channel = parts[0] if len(parts) > 2 else ''
        filename = os.path.basename(clip_path)
        parsed = _parse_clip_filename(filename)
        size = os.path.getsize(clip_path)
        created = datetime.fromtimestamp(os.path.getmtime(clip_path)).isoformat()

        # Check if source video still exists
        source_dir = os.path.dirname(os.path.dirname(clip_path))
        clean_name = re.sub(r'^\[HC\]\s*', '', filename)
        base_match = re.match(r'(.+?)_clip\d+_', clean_name)
        has_source = False
        if base_match:
            base_name = base_match.group(1)
            for f in os.listdir(source_dir):
                if f.endswith('.mp4') and not os.path.isdir(os.path.join(source_dir, f)):
                    clean_f = os.path.splitext(f)[0]
                    clean_f = re.sub(r'\s*\[[A-Z0-9_-]+\]', '', clean_f).strip()
                    if clean_f == base_name or base_name in clean_f:
                        has_source = True
                        break

        clips.append({
            'path': clip_path,
            'filename': filename,
            'channel': channel,
            'title': parsed['clip_title'],
            'video_title': parsed['video_title'],
            'clip_num': parsed['clip_num'],
            'date': parsed['date'],
            'size': size,
            'created': created,
            'has_source': has_source,
        })

    # Filter by search
    if search:
        clips = [c for c in clips if search in c['title'].lower()
                 or search in c['channel'].lower()
                 or search in c['video_title'].lower()
                 or search in c['filename'].lower()]

    # Sort
    reverse = order == 'DESC'
    if sort == 'channel':
        clips.sort(key=lambda c: c['channel'].lower(), reverse=reverse)
    elif sort == 'title':
        clips.sort(key=lambda c: c['title'].lower(), reverse=reverse)
    elif sort == 'date':
        clips.sort(key=lambda c: c['date'], reverse=reverse)
    elif sort == 'size':
        clips.sort(key=lambda c: c['size'], reverse=reverse)
    else:  # created
        clips.sort(key=lambda c: c['created'], reverse=reverse)

    return jsonify(clips)


@app.route('/api/clips/play', methods=['GET'])
def api_play_clip():
    """Stream a clip file for playback in the browser."""
    clip_path = request.args.get('path', '')
    if not clip_path or not os.path.exists(clip_path):
        return jsonify({'error': 'Clip not found'}), 404
    real_path = os.path.realpath(clip_path)
    real_dl = os.path.realpath(DOWNLOAD_DIR)
    if not real_path.startswith(real_dl):
        return jsonify({'error': 'Access denied'}), 403
    return send_file(real_path, mimetype='video/mp4', conditional=True)


@app.route('/api/clips/thumbnail', methods=['GET'])
def api_clip_thumbnail():
    """Generate and serve a thumbnail for a clip (extracted from first frame)."""
    import subprocess
    import tempfile
    clip_path = request.args.get('path', '')
    if not clip_path or not os.path.exists(clip_path):
        return jsonify({'error': 'Clip not found'}), 404
    real_path = os.path.realpath(clip_path)
    real_dl = os.path.realpath(DOWNLOAD_DIR)
    if not real_path.startswith(real_dl):
        return jsonify({'error': 'Access denied'}), 403

    # Check for cached thumbnail
    thumb_path = os.path.splitext(clip_path)[0] + '.thumb.jpg'
    if not os.path.exists(thumb_path):
        try:
            subprocess.run(
                ['ffmpeg', '-y', '-ss', '1', '-i', clip_path,
                 '-vframes', '1', '-q:v', '5',
                 '-vf', 'scale=320:-1', thumb_path],
                capture_output=True, timeout=10
            )
        except Exception:
            # Return a 1x1 transparent pixel if thumbnail generation fails
            return send_file(
                __import__('io').BytesIO(b'\xff\xd8\xff\xe0\x00\x10JFIF'),
                mimetype='image/jpeg'
            )
    if os.path.exists(thumb_path):
        return send_file(thumb_path, mimetype='image/jpeg')
    return jsonify({'error': 'Thumbnail generation failed'}), 500


@app.route('/api/clips/delete', methods=['POST'])
def api_delete_clip():
    """Delete a clip file."""
    data = request.get_json()
    clip_path = data.get('path', '')
    if not clip_path or not os.path.exists(clip_path):
        return jsonify({'error': 'Clip not found'}), 404
    real_path = os.path.realpath(clip_path)
    real_dl = os.path.realpath(DOWNLOAD_DIR)
    if not real_path.startswith(real_dl):
        return jsonify({'error': 'Access denied'}), 403
    try:
        os.remove(clip_path)
        # Also remove thumbnail if it exists
        thumb = os.path.splitext(clip_path)[0] + '.thumb.jpg'
        if os.path.exists(thumb):
            os.remove(thumb)
        return jsonify({'ok': True})
    except OSError as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/clips/source', methods=['GET'])
def api_clip_source():
    """Stream the source video for a clip (for the adjuster player)."""
    clip_path = request.args.get('path', '')
    if not clip_path or not os.path.exists(clip_path):
        return jsonify({'error': 'Clip not found'}), 404
    real_path = os.path.realpath(clip_path)
    real_dl = os.path.realpath(DOWNLOAD_DIR)
    if not real_path.startswith(real_dl):
        return jsonify({'error': 'Access denied'}), 403
    # Source video is in parent of clips/ directory
    clips_dir = os.path.dirname(clip_path)
    source_dir = os.path.dirname(clips_dir)
    # Find the source video — match by the video title portion of the clip filename
    filename = os.path.basename(clip_path)
    # Strip [HC] prefix if present
    clean_name = re.sub(r'^\[HC\]\s*', '', filename)
    # Extract base video name (everything before _clipN_)
    match = re.match(r'(.+?)_clip\d+_', clean_name)
    if not match:
        return jsonify({'error': 'Cannot determine source video'}), 400
    base_name = match.group(1)
    # Find matching source video
    source_file = None
    for f in os.listdir(source_dir):
        if f.endswith('.mp4') and not os.path.isdir(os.path.join(source_dir, f)):
            clean_f = os.path.splitext(f)[0]
            clean_f = re.sub(r'\s*\[[A-Z0-9_-]+\]', '', clean_f).strip()
            if clean_f == base_name or base_name in clean_f:
                source_file = os.path.join(source_dir, f)
                break
    if not source_file or not os.path.exists(source_file):
        return jsonify({'error': 'Source video not found'}), 404
    return send_file(source_file, mimetype='video/mp4', conditional=True)


@app.route('/api/clips/source-info', methods=['GET'])
def api_clip_source_info():
    """Get source video info (path, duration) for a clip."""
    clip_path = request.args.get('path', '')
    if not clip_path or not os.path.exists(clip_path):
        return jsonify({'error': 'Clip not found'}), 404
    real_path = os.path.realpath(clip_path)
    real_dl = os.path.realpath(DOWNLOAD_DIR)
    if not real_path.startswith(real_dl):
        return jsonify({'error': 'Access denied'}), 403
    clips_dir = os.path.dirname(clip_path)
    source_dir = os.path.dirname(clips_dir)
    filename = os.path.basename(clip_path)
    clean_name = re.sub(r'^\[HC\]\s*', '', filename)
    match = re.match(r'(.+?)_clip\d+_', clean_name)
    if not match:
        return jsonify({'error': 'Cannot determine source video'}), 400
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
        return jsonify({'error': 'Source video not found'}), 404
    # Get duration via ffprobe
    try:
        import subprocess
        result = subprocess.run(
            ['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
             '-of', 'default=noprint_wrappers=1:nokey=1', source_file],
            capture_output=True, text=True, timeout=10
        )
        duration = float(result.stdout.strip())
    except Exception:
        duration = 0
    # Read clip metadata (original start/end timestamps)
    clip_start = None
    clip_end = None
    meta_path = os.path.splitext(clip_path)[0] + '.meta.json'
    if os.path.exists(meta_path):
        try:
            import json as _json
            with open(meta_path) as mf:
                meta = _json.load(mf)
            clip_start = meta.get('start')
            clip_end = meta.get('end')
        except Exception:
            pass
    return jsonify({
        'source_path': source_file,
        'duration': duration,
        'clip_start': clip_start,
        'clip_end': clip_end,
    })


@app.route('/api/clips/recut', methods=['POST'])
def api_recut_clip():
    """Re-cut a clip with adjusted start/end times."""
    data = request.get_json()
    clip_path = data.get('clip_path', '')
    new_start = data.get('start')
    new_end = data.get('end')
    if not clip_path or new_start is None or new_end is None:
        return jsonify({'error': 'Missing clip_path, start, or end'}), 400
    if not os.path.exists(clip_path):
        return jsonify({'error': 'Clip not found'}), 404
    real_path = os.path.realpath(clip_path)
    real_dl = os.path.realpath(DOWNLOAD_DIR)
    if not real_path.startswith(real_dl):
        return jsonify({'error': 'Access denied'}), 403
    if float(new_end) <= float(new_start):
        return jsonify({'error': 'End must be after start'}), 400
    try:
        result = recut_clip(clip_path, float(new_start), float(new_end))
        if result:
            return jsonify({'ok': True, 'path': result})
        return jsonify({'error': 'Re-cut failed'}), 500
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/downloads/<int:download_id>/reclip', methods=['POST'])
def api_reclip(download_id):
    """Re-add a completed video to the AI clipping pipeline."""
    ok, msg = reclip_video(download_id)
    if ok:
        return jsonify({'ok': True, 'message': msg})
    return jsonify({'error': msg}), 400


@app.route('/api/clips/share', methods=['POST'])
def api_create_share():
    """Create a public share link for a clip."""
    import secrets
    from models import get_db
    data = request.get_json()
    clip_path = data.get('path', '')
    if not clip_path or not os.path.exists(clip_path):
        return jsonify({'error': 'Clip not found'}), 404
    real_path = os.path.realpath(clip_path)
    real_dl = os.path.realpath(DOWNLOAD_DIR)
    if not real_path.startswith(real_dl):
        return jsonify({'error': 'Access denied'}), 403

    title = data.get('title', os.path.splitext(os.path.basename(clip_path))[0])
    expires_days = data.get('expires_days', 0)  # 0 = never

    token = secrets.token_urlsafe(12)
    expires_at = ''
    if expires_days and int(expires_days) > 0:
        from datetime import datetime, timedelta
        expires_at = (datetime.now() + timedelta(days=int(expires_days))).isoformat()

    conn = get_db()
    conn.execute(
        "INSERT INTO shares (token, clip_path, title, expires_at) VALUES (?, ?, ?, ?)",
        (token, clip_path, title, expires_at)
    )
    conn.commit()
    conn.close()

    share_url = f"/share/{token}"
    return jsonify({'ok': True, 'token': token, 'url': share_url})


@app.route('/api/clips/shares', methods=['GET'])
def api_list_shares():
    """List all share links. Auto-cleans expired ones."""
    from models import get_db
    from datetime import datetime
    conn = get_db()
    # Delete expired shares
    conn.execute(
        "DELETE FROM shares WHERE expires_at != '' AND expires_at < ?",
        (datetime.now().isoformat(),)
    )
    conn.commit()
    rows = conn.execute("SELECT * FROM shares ORDER BY created_at DESC").fetchall()
    conn.close()
    shares = []
    for r in rows:
        shares.append({
            'id': r['id'], 'token': r['token'], 'clip_path': r['clip_path'],
            'title': r['title'], 'created_at': r['created_at'],
            'expires_at': r['expires_at'], 'views': r['views'],
            'url': f"/share/{r['token']}",
        })
    return jsonify(shares)


@app.route('/api/clips/shares/<int:share_id>', methods=['DELETE'])
def api_delete_share(share_id):
    """Delete a share link."""
    from models import get_db
    conn = get_db()
    conn.execute("DELETE FROM shares WHERE id = ?", (share_id,))
    conn.commit()
    conn.close()
    return jsonify({'ok': True})


@app.route('/share/<token>')
def public_share(token):
    """Public share page — plays a clip without authentication."""
    from models import get_db
    from datetime import datetime
    conn = get_db()
    row = conn.execute("SELECT * FROM shares WHERE token = ?", (token,)).fetchone()
    if not row:
        conn.close()
        return "<h1>Link not found</h1><p>This share link doesn't exist or has been removed.</p>", 404
    # Check expiration
    if row['expires_at']:
        try:
            if datetime.now() > datetime.fromisoformat(row['expires_at']):
                # Delete expired share
                conn.execute("DELETE FROM shares WHERE id = ?", (row['id'],))
                conn.commit()
                conn.close()
                return "<h1>Link expired</h1><p>This share link has expired.</p>", 410
        except (ValueError, TypeError):
            pass
    # Check file exists
    if not os.path.exists(row['clip_path']):
        conn.close()
        return "<h1>Clip not found</h1><p>The clip file has been removed.</p>", 404
    # Increment view count
    conn.execute("UPDATE shares SET views = views + 1 WHERE id = ?", (row['id'],))
    conn.commit()
    conn.close()
    base_url = request.url_root.rstrip('/')
    # Use X-Forwarded headers if behind reverse proxy / Cloudflare
    if request.headers.get('X-Forwarded-Proto'):
        base_url = f"{request.headers['X-Forwarded-Proto']}://{request.headers.get('X-Forwarded-Host', request.host)}"
    return render_template('share.html', token=token, title=row['title'], base_url=base_url)


@app.route('/share/<token>/video')
def public_share_video(token):
    """Stream the video for a public share link."""
    from models import get_db
    from datetime import datetime
    conn = get_db()
    row = conn.execute("SELECT * FROM shares WHERE token = ?", (token,)).fetchone()
    conn.close()
    if not row:
        return jsonify({'error': 'Not found'}), 404
    if row['expires_at']:
        try:
            if datetime.now() > datetime.fromisoformat(row['expires_at']):
                return jsonify({'error': 'Expired'}), 410
        except (ValueError, TypeError):
            pass
    if not os.path.exists(row['clip_path']):
        return jsonify({'error': 'File not found'}), 404
    return send_file(row['clip_path'], mimetype='video/mp4', conditional=True)


@app.route('/api/clips/repair', methods=['POST'])
def api_repair_clips():
    """Fix all clips missing faststart (moov atom at end). One-time repair."""
    import glob, subprocess
    clips_files = glob.glob(os.path.join(DOWNLOAD_DIR, '*/clips/*.mp4'))
    fixed = 0
    errors = 0
    for clip_path in clips_files:
        try:
            # Check if moov is already at the start
            with open(clip_path, 'rb') as f:
                header = f.read(64)
            if b'moov' in header[:48]:
                continue  # Already good
            # Fix with ffmpeg -movflags faststart (just remux, no re-encode)
            tmp = clip_path + '.fix.mp4'
            result = subprocess.run(
                ['ffmpeg', '-y', '-i', clip_path, '-c', 'copy',
                 '-movflags', '+faststart', tmp],
                capture_output=True, text=True, timeout=60
            )
            if result.returncode == 0 and os.path.exists(tmp):
                os.replace(tmp, clip_path)
                fixed += 1
            else:
                if os.path.exists(tmp):
                    os.remove(tmp)
                errors += 1
        except Exception:
            errors += 1
    return jsonify({'fixed': fixed, 'errors': errors, 'total': len(clips_files)})


# --- AI Scanner API ---

@app.route('/api/ai/status', methods=['GET'])
def api_ai_status():
    return jsonify(get_scanner_state())


@app.route('/api/ai/log', methods=['GET'])
def api_ai_log():
    return jsonify(get_ai_log())


@app.route('/api/ai/scan', methods=['POST'])
def api_ai_scan():
    trigger_scan()
    return jsonify({'ok': True})


@app.route('/api/ai/queue', methods=['GET'])
def api_ai_queue():
    if not QUEUE_FILE.exists():
        return jsonify([])
    content = QUEUE_FILE.read_text()
    entries = []
    for block in re.split(r'---\s*\n', content):
        entry = {}
        for line in block.strip().split('\n'):
            if ':' in line and not line.startswith('#'):
                key, val = line.split(':', 1)
                entry[key.strip()] = val.strip()
        if entry.get('file'):
            entry['filename'] = os.path.basename(entry['file'])
            entries.append(entry)
    return jsonify(entries)


@app.route('/api/ai/completed', methods=['GET'])
def api_ai_completed():
    """List completed downloads that have clips (already been through AI clipping)."""
    from models import get_db
    import glob
    conn = get_db()
    rows = conn.execute(
        "SELECT id, title, file_path, channel_name, tags FROM downloads WHERE status = 'completed'"
    ).fetchall()
    conn.close()
    completed = []
    for row in rows:
        fp = row['file_path'] or ''
        # Check if this video has clips
        if fp:
            clips_dir = os.path.join(os.path.dirname(fp), 'clips')
            base_name = os.path.splitext(os.path.basename(fp))[0]
            base_name = re.sub(r'\s*\[[A-Z0-9_-]+\]', '', base_name).strip()
            has_clips = False
            if os.path.isdir(clips_dir):
                for cf in os.listdir(clips_dir):
                    if base_name in cf and cf.endswith('.mp4'):
                        has_clips = True
                        break
            if has_clips:
                # Don't show if it's currently in the clip queue (being reclipped)
                already_tagged = 'CLIP' in (row['tags'] or '').upper()
                if not already_tagged:
                    completed.append({
                        'id': row['id'],
                        'title': row['title'],
                        'channel': row['channel_name'],
                        'file_path': fp,
                    })
    return jsonify(completed)


@app.route('/api/ai/clear-queue', methods=['POST'])
def api_ai_clear_queue():
    if QUEUE_FILE.exists():
        QUEUE_FILE.write_text('')
    return jsonify({'ok': True})


@app.route('/api/ai/clear-log', methods=['POST'])
def api_ai_clear_log():
    from scanner_worker import _activity_log, _log_lock
    with _log_lock:
        _activity_log.clear()
    return jsonify({'ok': True})


@app.route('/api/ai/whisper-retry', methods=['POST'])
def api_ai_whisper_retry():
    from scanner_worker import retry_whisper
    data = request.get_json() or {}
    path = data.get('path', '')
    if not path:
        return jsonify({'error': 'No path'}), 400
    retry_whisper(path)
    return jsonify({'ok': True})


@app.route('/api/ai/whisper-cancel', methods=['POST'])
def api_ai_whisper_cancel():
    from scanner_worker import cancel_whisper
    data = request.get_json() or {}
    path = data.get('path', '')
    if not path:
        return jsonify({'error': 'No path'}), 400
    cancel_whisper(path)
    return jsonify({'ok': True})


@app.route('/api/ai/queue/remove', methods=['POST'])
def api_ai_queue_remove():
    from scanner_worker import remove_from_ai
    data = request.get_json() or {}
    path = data.get('path', '')
    if not path:
        return jsonify({'error': 'No path'}), 400
    remove_from_ai(path)
    return jsonify({'ok': True})


@app.route('/api/ai/queue/readd', methods=['POST'])
def api_ai_queue_readd():
    from scanner_worker import readd_to_ai
    data = request.get_json() or {}
    path = data.get('path', '')
    if not path:
        return jsonify({'error': 'No path'}), 400
    readd_to_ai(path)
    return jsonify({'ok': True})


@app.route('/api/ai/queue/move-top', methods=['POST'])
def api_ai_queue_move_top():
    from scanner_worker import move_to_top_ai
    data = request.get_json() or {}
    path = data.get('path', '')
    if not path:
        return jsonify({'error': 'No path'}), 400
    move_to_top_ai(path)
    return jsonify({'ok': True})


@app.route('/api/ai/whisper/move-top', methods=['POST'])
def api_ai_whisper_move_top():
    from scanner_worker import move_whisper_to_top
    data = request.get_json() or {}
    path = data.get('path', '')
    if not path:
        return jsonify({'error': 'No path'}), 400
    move_whisper_to_top(path)
    return jsonify({'ok': True})


@app.route('/api/ai/removed', methods=['GET'])
def api_ai_removed():
    from scanner_worker import get_ai_removed
    return jsonify(get_ai_removed())


@app.route('/api/downloads/<int:download_id>/file', methods=['GET'])
def api_download_file(download_id):
    """Serve a completed download to the browser."""
    dl = get_download(download_id)
    if not dl:
        return jsonify({'error': 'Not found'}), 404
    if dl['status'] != 'completed' or not dl['file_path']:
        return jsonify({'error': 'File not available'}), 404
    if not os.path.exists(dl['file_path']):
        return jsonify({'error': 'File not found on disk'}), 404
    return send_file(dl['file_path'], as_attachment=True)


@app.route('/api/downloads/<int:download_id>/transcript', methods=['GET'])
def api_download_transcript(download_id):
    """Serve a transcript file to the browser."""
    dl = get_download(download_id)
    if not dl:
        return jsonify({'error': 'Not found'}), 404
    transcript_path = dl['transcript_path'] or ''
    # If the stored path doesn't exist, try without tags (tags get stripped after clipping)
    if transcript_path and not os.path.exists(transcript_path):
        clean_path = re.sub(r'\s*\[[A-Z0-9_-]+\]', '', transcript_path)
        if os.path.exists(clean_path):
            transcript_path = clean_path
            # Fix the DB so this doesn't happen again
            update_download(download_id, transcript_path=clean_path)
    if not transcript_path or not os.path.exists(transcript_path):
        return jsonify({'error': 'Transcript not available'}), 404
    return send_file(transcript_path, as_attachment=True)


# --- Tags API ---

def _strip_tags_from_filename(filename):
    """Remove all [TAG] patterns from a filename."""
    import re
    return re.sub(r'\s*\[[A-Z0-9_]+\]', '', filename)


def _add_tags_to_filename(filename, tags):
    """Add [TAG] suffixes to a filename before the extension."""
    if not tags:
        return filename
    base, ext = os.path.splitext(filename)
    # Strip any existing tags first
    import re
    base = re.sub(r'\s*\[[A-Z0-9_]+\]', '', base)
    tag_str = ' '.join(f'[{t.upper()}]' for t in tags)
    return f"{base} {tag_str}{ext}"


@app.route('/api/downloads/<int:download_id>/tags', methods=['PUT'])
def api_update_tags(download_id):
    dl = get_download(download_id)
    if not dl:
        return jsonify({'error': 'Not found'}), 404
    data = request.get_json()
    new_tags = data.get('tags', [])
    # Normalize: uppercase, strip whitespace, filter empty
    new_tags = [t.strip().upper() for t in new_tags if t.strip()]

    old_file = dl['file_path']
    old_transcript = dl['transcript_path']

    update_fields = {'tags': ','.join(new_tags)}

    # Rename video file if it exists
    if old_file and os.path.exists(old_file):
        directory = os.path.dirname(old_file)
        old_basename = os.path.basename(old_file)
        clean_name = _strip_tags_from_filename(old_basename)
        new_basename = _add_tags_to_filename(clean_name, new_tags)
        new_file = os.path.join(directory, new_basename)
        if new_file != old_file:
            try:
                os.rename(old_file, new_file)
                update_fields['file_path'] = new_file
                logger.info(f"Renamed: {old_basename} -> {new_basename}")
            except OSError as e:
                logger.error(f"Failed to rename {old_file}: {e}")
                return jsonify({'error': f'Failed to rename file: {e}'}), 500

    # Rename transcript file if it exists
    if old_transcript and os.path.exists(old_transcript):
        directory = os.path.dirname(old_transcript)
        old_tbasename = os.path.basename(old_transcript)
        clean_tname = _strip_tags_from_filename(old_tbasename)
        new_tbasename = _add_tags_to_filename(clean_tname, new_tags)
        new_transcript = os.path.join(directory, new_tbasename)
        if new_transcript != old_transcript:
            try:
                os.rename(old_transcript, new_transcript)
                update_fields['transcript_path'] = new_transcript
            except OSError as e:
                logger.error(f"Failed to rename transcript {old_transcript}: {e}")

    update_download(download_id, **update_fields)
    return jsonify({'ok': True, 'tags': new_tags})


# --- Settings API ---

@app.route('/api/settings', methods=['GET'])
def api_get_settings():
    settings = get_all_settings()
    settings['download_dir'] = DOWNLOAD_DIR
    settings['quality_options'] = list(QUALITY_PRESETS.keys())
    cookie_path = os.path.join(os.path.dirname(os.environ.get('DATABASE_PATH', '/app/data/uclip.db')), 'cookies.txt')
    settings['cookies_configured'] = os.path.exists(cookie_path)
    return jsonify(settings)


@app.route('/api/settings/cookies', methods=['POST'])
def api_upload_cookies():
    if 'file' not in request.files:
        data = request.get_json() or {}
        cookie_text = data.get('cookies', '')
        if not cookie_text:
            return jsonify({'error': 'No cookie data provided'}), 400
    else:
        cookie_text = request.files['file'].read().decode('utf-8', errors='ignore')
    cookie_path = os.path.join(os.path.dirname(os.environ.get('DATABASE_PATH', '/app/data/uclip.db')), 'cookies.txt')
    with open(cookie_path, 'w') as f:
        f.write(cookie_text)
    return jsonify({'ok': True})


@app.route('/api/settings/cookies', methods=['DELETE'])
def api_delete_cookies():
    cookie_path = os.path.join(os.path.dirname(os.environ.get('DATABASE_PATH', '/app/data/uclip.db')), 'cookies.txt')
    if os.path.exists(cookie_path):
        os.remove(cookie_path)
    return jsonify({'ok': True})


@app.route('/api/settings', methods=['PUT'])
def api_update_settings():
    data = request.get_json()
    if 'default_quality' in data:
        if data['default_quality'] in QUALITY_PRESETS:
            set_setting('default_quality', data['default_quality'])
    if 'check_schedule' in data:
        if data['check_schedule'] in ('interval', 'schedule'):
            set_setting('check_schedule', data['check_schedule'])
    if 'check_interval_hours' in data:
        try:
            hours = float(data['check_interval_hours'])
            if 0.5 <= hours <= 168:
                set_setting('check_interval_hours', str(hours))
        except (ValueError, TypeError):
            pass
    if 'check_time' in data:
        import re
        if re.match(r'^\d{2}:\d{2}$', str(data['check_time'])):
            set_setting('check_time', data['check_time'])
    if 'check_frequency' in data:
        allowed_freq = ('every_6h', 'every_12h', 'daily', 'every_other_day', 'weekly', 'monthly')
        if data['check_frequency'] in allowed_freq:
            set_setting('check_frequency', data['check_frequency'])
    if 'throttled_rate' in data:
        try:
            rate = int(data['throttled_rate'])
            set_setting('throttled_rate', str(max(0, rate)))
        except (ValueError, TypeError):
            pass
    if 'max_download_speed' in data:
        try:
            speed = float(data['max_download_speed'])
            set_setting('max_download_speed', str(max(0, speed)))
        except (ValueError, TypeError):
            pass
    if 'sleep_between_downloads' in data:
        try:
            secs = float(data['sleep_between_downloads'])
            set_setting('sleep_between_downloads', str(max(0, secs)))
        except (ValueError, TypeError):
            pass
    if 'sleep_randomize' in data:
        set_setting('sleep_randomize', '1' if data['sleep_randomize'] else '0')
    if 'show_clips' in data:
        set_setting('show_clips', '1' if data['show_clips'] else '0')
    if 'whisper_only' in data:
        set_setting('whisper_only', '1' if data['whisper_only'] else '0')
    if 'ai_clipping_enabled' in data:
        set_setting('ai_clipping_enabled', '1' if data['ai_clipping_enabled'] else '0')
    if 'scanner_interval_min' in data:
        try:
            mins = int(data['scanner_interval_min'])
            set_setting('scanner_interval_min', str(max(1, mins)))
        except (ValueError, TypeError):
            pass
    if 'ffmpeg_threads' in data:
        try:
            set_setting('ffmpeg_threads', str(max(0, int(data['ffmpeg_threads']))))
        except (ValueError, TypeError):
            pass
    if 'default_clip_count' in data:
        try:
            set_setting('default_clip_count', str(max(1, min(10, int(data['default_clip_count'])))))
        except (ValueError, TypeError):
            pass
    if 'default_clip_min' in data:
        try:
            set_setting('default_clip_min', str(max(1, min(300, int(data['default_clip_min'])))))
        except (ValueError, TypeError):
            pass
    if 'default_clip_max' in data:
        try:
            set_setting('default_clip_max', str(max(1, min(300, int(data['default_clip_max'])))))
        except (ValueError, TypeError):
            pass
    return jsonify(get_all_settings())


def reset_stuck_downloads():
    """Reset any downloads stuck in 'downloading' state from a previous crash."""
    from models import get_db
    conn = get_db()
    count = conn.execute(
        "UPDATE downloads SET status='queued', progress=0, progress_text='Requeued after restart' "
        "WHERE status='downloading'"
    ).rowcount
    conn.commit()
    conn.close()
    if count:
        logger.info(f"Reset {count} stuck download(s) to queued")


def requeue_pending_downloads():
    """Push all 'queued' downloads into the worker queue on startup."""
    from models import get_db
    conn = get_db()
    rows = conn.execute(
        "SELECT id, priority FROM downloads WHERE status = 'queued' ORDER BY priority DESC, created_at ASC"
    ).fetchall()
    conn.close()
    for row in rows:
        queue_download(row['id'], priority=row['priority'])
    if rows:
        logger.info(f"Re-queued {len(rows)} pending download(s) into worker")


if __name__ == '__main__':
    init_db()
    reset_stuck_downloads()
    start_workers()
    requeue_pending_downloads()
    start_scanner()
    app.run(host='0.0.0.0', port=5000, debug=False)
