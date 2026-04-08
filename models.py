import sqlite3
import os
import json
from datetime import datetime
from config import DATABASE_PATH, DEFAULT_QUALITY, DEFAULT_CHECK_INTERVAL


def get_db():
    os.makedirs(os.path.dirname(DATABASE_PATH), exist_ok=True)
    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db():
    conn = get_db()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS channels (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            url TEXT NOT NULL,
            name TEXT DEFAULT '',
            thumbnail TEXT DEFAULT '',
            channel_id TEXT DEFAULT '',
            video_count INTEGER DEFAULT 0,
            quality TEXT DEFAULT '',
            auto_download_new INTEGER DEFAULT 0,
            download_backlog INTEGER DEFAULT 0,
            include_streams INTEGER DEFAULT 0,
            auto_delete_days INTEGER DEFAULT 0,
            last_checked TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS downloads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            video_id TEXT NOT NULL,
            title TEXT DEFAULT '',
            channel_name TEXT DEFAULT '',
            channel_id INTEGER REFERENCES channels(id) ON DELETE SET NULL,
            url TEXT NOT NULL,
            status TEXT DEFAULT 'queued',
            progress REAL DEFAULT 0,
            progress_text TEXT DEFAULT '',
            quality TEXT DEFAULT 'best',
            file_path TEXT DEFAULT '',
            transcript_path TEXT DEFAULT '',
            has_transcript INTEGER DEFAULT 0,
            error TEXT DEFAULT '',
            upload_date TEXT DEFAULT '',
            priority INTEGER DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now')),
            completed_at TEXT DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE UNIQUE INDEX IF NOT EXISTS idx_downloads_video_id
            ON downloads(video_id);

        CREATE TABLE IF NOT EXISTS shares (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            token TEXT NOT NULL UNIQUE,
            clip_path TEXT NOT NULL,
            title TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now')),
            expires_at TEXT DEFAULT '',
            views INTEGER DEFAULT 0
        );
    """)

    # Migrate: add columns if they don't exist (safe for existing DBs)
    migrations = [
        ("channels", "include_streams", "INTEGER DEFAULT 0"),
        ("channels", "auto_delete_days", "INTEGER DEFAULT 0"),
        ("downloads", "priority", "INTEGER DEFAULT 0"),
        ("downloads", "tags", "TEXT DEFAULT ''"),
        ("channels", "auto_tags", "TEXT DEFAULT ''"),
        ("channels", "auto_clip", "INTEGER DEFAULT 0"),
        ("channels", "clip_count", "INTEGER DEFAULT 0"),
        ("channels", "clip_min_sec", "INTEGER DEFAULT 0"),
        ("channels", "clip_max_sec", "INTEGER DEFAULT 0"),
        ("channels", "clip_instructions", "TEXT DEFAULT ''"),
        ("downloads", "clip_instructions", "TEXT DEFAULT ''"),
        ("downloads", "transcript_source", "TEXT DEFAULT ''"),
        ("channels", "hey_claude", "INTEGER DEFAULT 0"),
        ("channels", "check_interval_hours", "REAL DEFAULT 0"),
        ("channels", "latest_count", "INTEGER DEFAULT 0"),
        ("channels", "date_filter", "TEXT DEFAULT ''"),
        ("channels", "date_from", "TEXT DEFAULT ''"),
        ("channels", "date_to", "TEXT DEFAULT ''"),
        ("downloads", "hey_claude", "INTEGER DEFAULT 0"),
    ]
    for table, col, col_type in migrations:
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {col_type}")
        except sqlite3.OperationalError:
            pass  # Column already exists

    # Insert default settings if not present
    defaults = {
        'default_quality': DEFAULT_QUALITY,
        'check_interval_hours': str(DEFAULT_CHECK_INTERVAL),
        'check_schedule': 'interval',
        'check_time': '03:00',
        'check_frequency': 'daily',
        'throttled_rate': '100',
        'max_download_speed': '0',
        'sleep_between_downloads': '0',
        'sleep_randomize': '0',
        'show_clips': '0',
        'ai_clipping_enabled': '0',
        'scanner_interval_min': '5',
        'ffmpeg_threads': '1',
        'peak_threshold_db': '-10.0',
        'download_timeout_min': '120',
        'whisper_only': '0',
        'default_clip_count': '3',
        'default_clip_min': '15',
        'default_clip_max': '60',
        'whisper_priority_threshold': '120',
        'clip_end_buffer': '2',
    }
    for key, value in defaults.items():
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
            (key, value)
        )
    conn.commit()
    conn.close()


def get_setting(key, default=None):
    conn = get_db()
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    conn.close()
    return row['value'] if row else default


def set_setting(key, value):
    conn = get_db()
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
        (key, str(value))
    )
    conn.commit()
    conn.close()


def get_all_settings():
    conn = get_db()
    rows = conn.execute("SELECT key, value FROM settings").fetchall()
    conn.close()
    return {row['key']: row['value'] for row in rows}


def add_channel(url, name='', channel_id='', thumbnail=''):
    conn = get_db()
    cursor = conn.execute(
        "INSERT INTO channels (url, name, channel_id, thumbnail) VALUES (?, ?, ?, ?)",
        (url, name, channel_id, thumbnail)
    )
    channel_id_row = cursor.lastrowid
    conn.commit()
    conn.close()
    return channel_id_row


def get_channels():
    conn = get_db()
    rows = conn.execute("SELECT * FROM channels ORDER BY created_at DESC").fetchall()
    conn.close()
    return [dict(row) for row in rows]


def get_channel(channel_db_id):
    conn = get_db()
    row = conn.execute("SELECT * FROM channels WHERE id = ?", (channel_db_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def update_channel(channel_db_id, **kwargs):
    allowed = {'name', 'thumbnail', 'channel_id', 'video_count', 'quality',
               'auto_download_new', 'download_backlog', 'include_streams',
               'auto_delete_days', 'auto_tags', 'auto_clip', 'clip_count',
               'clip_min_sec', 'clip_max_sec', 'clip_instructions', 'last_checked', 'url',
               'hey_claude', 'date_filter', 'date_from', 'date_to',
               'check_interval_hours', 'latest_count'}
    fields = {k: v for k, v in kwargs.items() if k in allowed}
    if not fields:
        return
    set_clause = ', '.join(f"{k} = ?" for k in fields)
    values = list(fields.values()) + [channel_db_id]
    conn = get_db()
    conn.execute(f"UPDATE channels SET {set_clause} WHERE id = ?", values)
    conn.commit()
    conn.close()


def delete_channel(channel_db_id):
    conn = get_db()
    conn.execute("DELETE FROM channels WHERE id = ?", (channel_db_id,))
    conn.commit()
    conn.close()


def add_download(video_id, title, url, channel_name='', channel_id=None,
                 quality='best', upload_date='', priority=0, tags='',
                 hey_claude=0):
    conn = get_db()
    # Check if already exists
    existing = conn.execute(
        "SELECT id, status FROM downloads WHERE video_id = ?", (video_id,)
    ).fetchone()
    if existing:
        if existing['status'] in ('completed', 'skipped'):
            conn.close()
            return existing['id']
        # Re-queue if failed or cancelled
        conn.execute(
            "UPDATE downloads SET status='queued', progress=0, error='', priority=?, hey_claude=? WHERE id=?",
            (priority, hey_claude, existing['id'])
        )
        conn.commit()
        conn.close()
        return existing['id']

    cursor = conn.execute(
        """INSERT INTO downloads
           (video_id, title, url, channel_name, channel_id, quality, upload_date, priority, tags, hey_claude)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (video_id, title, url, channel_name, channel_id, quality, upload_date, priority, tags, hey_claude)
    )
    download_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return download_id


def skip_download(video_id, title, url, channel_name='', channel_id=None):
    """Record a video as 'skipped' — known to the DB but not downloaded.
    Used for 'Only new uploads' to seed existing videos on first scan."""
    conn = get_db()
    existing = conn.execute(
        "SELECT id FROM downloads WHERE video_id = ?", (video_id,)
    ).fetchone()
    if existing:
        conn.close()
        return existing['id']
    cursor = conn.execute(
        """INSERT INTO downloads
           (video_id, title, url, channel_name, channel_id, status)
           VALUES (?, ?, ?, ?, ?, 'skipped')""",
        (video_id, title, url, channel_name, channel_id)
    )
    dl_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return dl_id


def get_downloads(status=None, channel_id=None, limit=100, offset=0,
                   sort='created_at', order='DESC', tag=None, search=None):
    conn = get_db()
    query = "SELECT * FROM downloads"
    params = []
    conditions = []
    if status:
        conditions.append("status = ?")
        params.append(status)
    else:
        # Exclude skipped from default view
        conditions.append("status != 'skipped'")
    if channel_id is not None:
        conditions.append("channel_id = ?")
        params.append(channel_id)
    if tag:
        conditions.append("tags LIKE ?")
        params.append(f"%{tag}%")
    if search:
        conditions.append("(title LIKE ? OR channel_name LIKE ?)")
        params.append(f"%{search}%")
        params.append(f"%{search}%")
    if conditions:
        query += " WHERE " + " AND ".join(conditions)
    # Validate sort column to prevent injection
    allowed_sorts = {'id', 'created_at', 'completed_at', 'upload_date', 'title', 'channel_name', 'tags'}
    if order not in ('ASC', 'DESC'):
        order = 'DESC'
    if sort == 'queue_position':
        query += " ORDER BY priority DESC, created_at ASC LIMIT ? OFFSET ?"
    else:
        if sort not in allowed_sorts:
            sort = 'created_at'
        query += f" ORDER BY {sort} {order} LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    rows = conn.execute(query, params).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def get_download(download_id):
    conn = get_db()
    row = conn.execute("SELECT * FROM downloads WHERE id = ?", (download_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def update_download(download_id, **kwargs):
    allowed = {'status', 'progress', 'progress_text', 'file_path', 'transcript_path',
               'has_transcript', 'error', 'completed_at', 'title', 'channel_name',
               'quality', 'priority', 'tags', 'clip_instructions', 'transcript_source'}
    fields = {k: v for k, v in kwargs.items() if k in allowed}
    if not fields:
        return
    set_clause = ', '.join(f"{k} = ?" for k in fields)
    values = list(fields.values()) + [download_id]
    conn = get_db()
    conn.execute(f"UPDATE downloads SET {set_clause} WHERE id = ?", values)
    conn.commit()
    conn.close()


def get_download_by_video_id(video_id):
    conn = get_db()
    row = conn.execute(
        "SELECT * FROM downloads WHERE video_id = ?", (video_id,)
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def get_completed_downloads_for_channel(channel_db_id):
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM downloads WHERE channel_id = ? AND status = 'completed'",
        (channel_db_id,)
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def get_expired_downloads(channel_db_id, days):
    """Get completed downloads older than `days` days for a channel."""
    conn = get_db()
    rows = conn.execute(
        """SELECT * FROM downloads
           WHERE channel_id = ? AND status = 'completed'
           AND completed_at != ''
           AND julianday('now') - julianday(completed_at) > ?""",
        (channel_db_id, days)
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def delete_download(download_id):
    conn = get_db()
    conn.execute("DELETE FROM downloads WHERE id = ?", (download_id,))
    conn.commit()
    conn.close()
