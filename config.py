import os

DOWNLOAD_DIR = os.environ.get('DOWNLOAD_DIR', '/downloads')
DATABASE_PATH = os.environ.get('DATABASE_PATH', '/app/data/uclip.db')
SECRET_KEY = os.environ.get('SECRET_KEY', 'change-me-in-production')

# Default check interval in hours
DEFAULT_CHECK_INTERVAL = 6

# Quality presets mapping to yt-dlp format strings
QUALITY_PRESETS = {
    'best': 'bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best',
    '1080p': 'bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[height<=1080][ext=mp4]/best[height<=1080]',
    '720p': 'bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/best[height<=720][ext=mp4]/best[height<=720]',
    '480p': 'bestvideo[height<=480][ext=mp4]+bestaudio[ext=m4a]/best[height<=480][ext=mp4]/best[height<=480]',
    'audio': 'bestaudio[ext=m4a]/bestaudio',
}

DEFAULT_QUALITY = 'best'
