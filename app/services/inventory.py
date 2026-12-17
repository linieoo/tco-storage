"""Подключение к источнику (каталогу файловой системы) и инвентаризация.

Для каждого файла собираются: имя, тип, объём, владелец (подразделение),
даты создания, изменения и последнего обращения, контрольные суммы
MD5 и SHA-256, а также оценка сжимаемости по выборке содержимого.
"""
import hashlib
import os
import time
import zlib
from datetime import datetime
from pathlib import Path

from ..extensions import db
from ..models import DataObject, DataSource, now

CHUNK = 1024 * 1024
SAMPLE = 64 * 1024

TYPE_BY_EXT = {
    "Документы": {".doc", ".docx", ".pdf", ".odt", ".rtf", ".txt", ".md"},
    "Таблицы": {".xls", ".xlsx", ".ods", ".csv"},
    "Презентации": {".ppt", ".pptx", ".odp"},
    "Чертежи и модели": {".dwg", ".dxf", ".ifc", ".rvt", ".step", ".stp"},
    "Изображения": {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".gif", ".webp"},
    "Видео": {".mp4", ".mov", ".avi", ".mkv"},
    "Архивы": {".zip", ".rar", ".7z", ".tar", ".gz"},
    "Логи": {".log"},
    "Базы данных": {".db", ".sqlite", ".mdb", ".bak", ".sql"},
}
BACKUP_MARKERS = ("backup", "бэкап", "резерв", ".bak", "_copy", "копия", "old")


class SourceUnavailable(Exception):
    pass


def classify(ext: str) -> str:
    for category, exts in TYPE_BY_EXT.items():
        if ext in exts:
            return category
    return "Прочее"


def file_digest(path: Path):
    """Однопроходный подсчёт MD5 и SHA-256 и оценка сжимаемости."""
    md5, sha = hashlib.md5(), hashlib.sha256()
    sample = b""
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(CHUNK)
            if not chunk:
                break
            if len(sample) < SAMPLE:
                sample += chunk[: SAMPLE - len(sample)]
            md5.update(chunk)
            sha.update(chunk)
    ratio = len(zlib.compress(sample, 6)) / len(sample) if sample else 1.0
    return md5.hexdigest(), sha.hexdigest(), min(ratio, 1.0)


def preserve_atime(path: Path, st):
    """Чтение файла при хешировании обновляет atime; возвращаем исходное значение,
    иначе инвентаризация «оживила» бы тёмные данные."""
    try:
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    except OSError:
        pass


def check_source(location: str) -> Path:
    path = Path(location).expanduser()
    if not path.exists():
        raise SourceUnavailable(f"Каталог «{location}» не найден.")
    if not path.is_dir():
        raise SourceUnavailable(f"«{location}» не является каталогом.")
    if not os.access(path, os.R_OK | os.X_OK):
        raise SourceUnavailable(f"Нет прав на чтение каталога «{location}».")
    return path


def scan_source(source: DataSource, user_id=None):
    """Полная инвентаризация источника. Возвращает словарь со статистикой.

    Записи, которых больше нет в источнике, помечаются как удалённые;
    изменённые файлы (другой размер или дата изменения) пересчитываются.
    """
    root = check_source(source.location)
    started = time.perf_counter()
    existing = {o.rel_path: o for o in source.objects.filter(DataObject.status != "deleted")}
    seen, added, updated, errors, total_bytes = set(), 0, 0, [], 0

    for dirpath, _dirs, files in os.walk(root):
        for fname in files:
            full = Path(dirpath) / fname
            rel = full.relative_to(root).as_posix()
            try:
                st = full.stat()
            except OSError as exc:
                errors.append(f"{rel}: {exc.strerror}")
                continue
            seen.add(rel)
            total_bytes += st.st_size
            modified = datetime.fromtimestamp(st.st_mtime).replace(microsecond=0)
            obj = existing.get(rel)
            if obj and obj.size_bytes == st.st_size and obj.modified_at == modified:
                obj.accessed_at = datetime.fromtimestamp(st.st_atime).replace(microsecond=0)
                continue
            try:
                md5, sha, ratio = file_digest(full)
                preserve_atime(full, st)
            except OSError as exc:
                errors.append(f"{rel}: {exc.strerror}")
                continue
            ext = full.suffix.lower()
            parts = Path(rel).parts
            department = parts[0] if (source.dept_from_path and len(parts) > 1) else ""
            created = datetime.fromtimestamp(min(st.st_ctime, st.st_mtime)).replace(microsecond=0)
            if obj is None:
                obj = DataObject(source_id=source.id, rel_path=rel)
                db.session.add(obj)
                added += 1
            else:
                updated += 1
            obj.name = fname[:256]
            obj.ext = ext[:16]
            obj.obj_type = ext.lstrip(".").upper() or "—"
            obj.category = classify(ext)
            obj.department = department[:64]
            obj.owner = obj.owner or department
            obj.size_bytes = st.st_size
            obj.created_at = created
            obj.modified_at = modified
            obj.accessed_at = datetime.fromtimestamp(st.st_atime).replace(microsecond=0)
            obj.md5, obj.sha256, obj.compress_ratio = md5, sha, round(ratio, 4)
            low = rel.lower()
            obj.is_backup_copy = any(m in low for m in BACKUP_MARKERS)
            obj.scanned_at = now()
            if obj.status == "deleted":
                obj.status = "active"

    removed = 0
    for rel, obj in existing.items():
        if rel not in seen and obj.status not in ("archived",):
            obj.status = "deleted"
            removed += 1

    elapsed = time.perf_counter() - started
    source.last_scan_at = now()
    source.last_scan_files = len(seen)
    source.last_scan_bytes = total_bytes
    source.last_scan_seconds = round(elapsed, 2)
    source.status = "ошибки чтения" if errors else "ok"
    db.session.commit()
    return {"files": len(seen), "added": added, "updated": updated, "removed": removed,
            "bytes": total_bytes, "seconds": elapsed, "errors": errors[:20]}
