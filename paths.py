# paths.py
"""Единая точка правды для путей. Не зависит от текущей рабочей директории."""
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / 'data'
UPLOAD_DIR = BASE_DIR / 'uploads'
TMP_DIR = UPLOAD_DIR / 'tmp'
ARCHIVE_DIR = UPLOAD_DIR / 'archive'
DB_PATH = DATA_DIR / 'parser.db'


def ensure_dirs():
    for d in (DATA_DIR, UPLOAD_DIR, TMP_DIR, ARCHIVE_DIR):
        d.mkdir(parents=True, exist_ok=True)
