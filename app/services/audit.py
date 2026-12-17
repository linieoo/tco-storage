"""Журналирование действий пользователей."""
from flask import has_request_context, request
from flask_login import current_user

from ..extensions import db
from ..models import AuditLog


def log_action(action, entity="", entity_id=None, details="", commit=True):
    entry = AuditLog(action=action, entity=entity, entity_id=entity_id, details=details[:2000])
    if has_request_context():
        entry.ip = (request.headers.get("X-Forwarded-For") or request.remote_addr or "")[:45]
        if current_user and current_user.is_authenticated:
            entry.user_id = current_user.id
            entry.user_login = current_user.login
    db.session.add(entry)
    if commit:
        db.session.commit()
    return entry
