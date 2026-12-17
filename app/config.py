"""Настройки приложения. Значения берутся из переменных окружения,
для локального запуска предусмотрены значения по умолчанию."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
INSTANCE_DIR = BASE_DIR / "instance"


class Config:
    SECRET_KEY = os.environ.get("TCO_SECRET_KEY", "dev-secret-change-me")
    # По умолчанию SQLite; для PostgreSQL:
    # TCO_DATABASE_URL=postgresql+psycopg2://tco:tco@localhost:5432/tco
    SQLALCHEMY_DATABASE_URI = os.environ.get(
        "TCO_DATABASE_URL", f"sqlite:///{INSTANCE_DIR / 'tco.db'}"
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    REDIS_URL = os.environ.get("TCO_REDIS_URL", "redis://localhost:6379/0")
    # Ключ Fernet для шифрования чувствительных полей
    FERNET_KEY_FILE = os.environ.get("TCO_FERNET_KEY_FILE", str(INSTANCE_DIR / "fernet.key"))
    BACKUP_DIR = os.environ.get("TCO_BACKUP_DIR", str(INSTANCE_DIR / "backups"))
    ARCHIVE_DIR = os.environ.get("TCO_ARCHIVE_DIR", str(INSTANCE_DIR / "archive"))
    RESTORE_DIR = os.environ.get("TCO_RESTORE_DIR", str(INSTANCE_DIR / "restore"))
    PER_PAGE = 25
    LOGIN_MAX_ATTEMPTS = 5
    LOGIN_LOCK_SECONDS = 300
    WTF_CSRF_TIME_LIMIT = None
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    MAX_CONTENT_LENGTH = 2 * 1024 * 1024


class TestConfig(Config):
    TESTING = True
    WTF_CSRF_ENABLED = False
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    REDIS_URL = "fake://"
