"""Управление жизненным циклом: правила хранения, архивирование,
безопасное удаление после подтверждения уполномоченным пользователем."""
import os
import secrets
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

from flask import current_app

from ..extensions import db
from ..models import DataObject, LifecycleRequest, RetentionRule, now
from .audit import log_action


class LifecycleError(Exception):
    pass


def object_path(obj: DataObject) -> Path:
    if not obj.source:
        raise LifecycleError("Объект не привязан к источнику: файл на диске отсутствует.")
    root = Path(obj.source.location).resolve()
    path = (root / obj.rel_path).resolve()
    if root not in path.parents:  # защита от выхода за пределы источника
        raise LifecycleError("Недопустимый путь объекта.")
    return path


def plan_retention(today=None):
    """Пробный прогон правил: какие объекты подлежат архивированию и удалению."""
    today = today or datetime.now()
    rules = {r.category: r for r in RetentionRule.query.all()}
    to_archive, to_delete = [], []
    for o in DataObject.query.filter(DataObject.status.in_(("active", "duplicate_confirmed"))):
        r = rules.get(o.category)
        if not r:
            continue
        ref = o.modified_at or o.created_at or today
        last_use = o.accessed_at or ref
        if ref + timedelta(days=r.retention_days) < today:
            to_delete.append((o, r))
        elif last_use + timedelta(days=r.archive_after_days) < today:
            to_archive.append((o, r))
    return to_archive, to_delete


def create_requests(pairs, kind, user_id, reason):
    created = 0
    for obj, _rule in pairs:
        exists = LifecycleRequest.query.filter_by(object_id=obj.id, status="pending").first()
        if exists:
            continue
        db.session.add(LifecycleRequest(object_id=obj.id, kind=kind, reason=reason[:256],
                                        requested_by=user_id))
        obj.status = "pending"
        created += 1
    db.session.commit()
    return created


def secure_delete(path: Path):
    """Перезапись содержимого случайными байтами перед удалением."""
    size = path.stat().st_size
    with open(path, "r+b") as fh:
        remaining = size
        while remaining > 0:
            block = min(remaining, 1024 * 1024)
            fh.write(secrets.token_bytes(block))
            remaining -= block
        fh.flush()
        os.fsync(fh.fileno())
    path.unlink()


def archive_object(obj: DataObject):
    src = object_path(obj)
    if not src.exists():
        raise LifecycleError(f"Файл «{obj.rel_path}» не найден в источнике.")
    archive_dir = Path(current_app.config["ARCHIVE_DIR"]) / f"source_{obj.source_id}"
    archive_dir.mkdir(parents=True, exist_ok=True)
    target = archive_dir / f"{obj.id}_{src.name}.zip"
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(src, arcname=obj.rel_path)
    with zipfile.ZipFile(target) as zf:  # проверяем архив до удаления оригинала
        if zf.testzip() is not None:
            raise LifecycleError("Архив повреждён, оригинал не удалён.")
    src.unlink()
    obj.status = "archived"
    obj.notes = (obj.notes + f"\nархив: {target.name}").strip()
    return target


def execute_request(req: LifecycleRequest, admin_id):
    obj = req.obj
    try:
        if req.kind == "archive":
            target = archive_object(obj)
            req.result = f"перенесён в архив {target.name}"
        else:
            path = object_path(obj)
            if path.exists():
                secure_delete(path)
            obj.status = "deleted"
            req.result = "файл безопасно удалён"
        req.status = "done"
    except (LifecycleError, OSError) as exc:
        req.status = "error"
        req.result = str(exc)[:256]
        obj.status = "active"
    req.decided_by, req.decided_at = admin_id, now()
    db.session.commit()
    log_action(f"lifecycle_{req.kind}", "object", obj.id,
               f"заявка #{req.id}: {req.result}; объект {obj.rel_path}")
    return req
