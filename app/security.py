"""Разграничение доступа по ролям и шифрование хранимых полей."""
import os
from functools import wraps
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from flask import abort, current_app
from flask_login import current_user

ROLE_ADMIN = "admin"
ROLE_STEWARD = "steward"
ROLE_OWNER = "owner"
ROLE_AUDITOR = "auditor"

ROLE_TITLES = {
    ROLE_ADMIN: "Администратор хранилища",
    ROLE_STEWARD: "Дата-стюард",
    ROLE_OWNER: "Владелец данных",
    ROLE_AUDITOR: "Аудитор",
}


def roles_required(*roles):
    """Декоратор: пропускает только пользователей с одной из ролей."""
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not current_user.is_authenticated:
                return current_app.login_manager.unauthorized()
            if current_user.role not in roles:
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return decorator


def can_modify():
    """Аудитор работает только на чтение."""
    return current_user.is_authenticated and current_user.role != ROLE_AUDITOR


class FieldCipher:
    """Симметричное шифрование (Fernet: AES-128-CBC + HMAC-SHA256)."""

    _fernet = None

    @classmethod
    def _get(cls):
        if cls._fernet is None:
            key = os.environ.get("TCO_FERNET_KEY")
            if not key:
                path = Path(current_app.config["FERNET_KEY_FILE"])
                if path.exists():
                    key = path.read_text().strip()
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    key = Fernet.generate_key().decode()
                    path.write_text(key)
            cls._fernet = Fernet(key.encode() if isinstance(key, str) else key)
        return cls._fernet

    @classmethod
    def encrypt(cls, value: str) -> str:
        if not value:
            return ""
        return cls._get().encrypt(value.encode()).decode()

    @classmethod
    def decrypt(cls, token: str) -> str:
        if not token:
            return ""
        try:
            return cls._get().decrypt(token.encode()).decode()
        except InvalidToken:
            return "<не удалось расшифровать>"
