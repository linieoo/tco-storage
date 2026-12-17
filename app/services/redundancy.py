"""Обнаружение избыточности: полные дубликаты, версии одного объекта,
«тёмные» данные. Формирует перечень кандидатов на архивирование или удаление."""
import re
from collections import defaultdict
from datetime import datetime, timedelta

from ..models import DataObject, get_setting

VERSION_PATTERNS = [
    r"[\s_-]*\(\d+\)$",               # отчёт (2)
    r"[\s_-]*(копия|copy)[\s_-]*\d*$",   # отчёт - копия
    r"[\s_-]+v\d+(\.\d+)?$",           # отчёт_v3
    r"[\s_-]+ver\d+$",
    r"[\s_-]+(final|финал|итог|new|old|старый|исправл\w*)$",
    r"[\s_-]+\d{4}[-_.]?\d{2}[-_.]?\d{2}$",  # отчёт_2024-05-01
    r"[\s_-]+ред\d+$",
]
_VERSION_RE = [re.compile(p, re.IGNORECASE) for p in VERSION_PATTERNS]


def base_name(name: str) -> str:
    """Нормализованное имя без признаков версии: «Смета_v3 (1).xlsx» → «смета»."""
    stem, _, ext = name.rpartition(".")
    if not stem:
        stem, ext = name, ""
    stem = stem.strip().lower()
    changed = True
    while changed:
        changed = False
        for rx in _VERSION_RE:
            new = rx.sub("", stem).strip()
            if new != stem and new:
                stem, changed = new, True
    return f"{stem}.{ext.lower()}" if ext else stem


def active_objects(query=None):
    q = query or DataObject.query
    return q.filter(DataObject.status.in_(("active", "duplicate_confirmed", "pending"))).all()


def find_duplicates(objects):
    """Группы полных дубликатов по совпадению SHA-256 и размера.
    В каждой группе оригиналом считается самый ранний по дате изменения."""
    groups = defaultdict(list)
    for o in objects:
        if o.sha256 and o.size_bytes > 0:
            groups[(o.sha256, o.size_bytes)].append(o)
    result = []
    for (sha, size), items in groups.items():
        if len(items) < 2:
            continue
        items.sort(key=lambda x: (x.modified_at or datetime.max, len(x.rel_path)))
        result.append({"sha256": sha, "size": size, "original": items[0], "copies": items[1:],
                       "excess_bytes": size * (len(items) - 1)})
    result.sort(key=lambda g: g["excess_bytes"], reverse=True)
    return result


def find_versions(objects, duplicate_ids=frozenset()):
    """Версии одного объекта: одинаковое нормализованное имя в одном каталоге
    при разном содержимом. Актуальной считается последняя изменённая."""
    groups = defaultdict(list)
    for o in objects:
        folder = o.rel_path.rpartition("/")[0]
        groups[(o.source_id, folder, base_name(o.name))].append(o)
    result = []
    for (_sid, folder, bname), items in groups.items():
        distinct = {i.sha256 for i in items}
        if len(items) < 2 or len(distinct) < 2:
            continue
        items.sort(key=lambda x: x.modified_at or datetime.min, reverse=True)
        old = [i for i in items[1:] if i.id not in duplicate_ids]
        if not old:
            continue
        result.append({"base": bname, "folder": folder, "latest": items[0], "older": old,
                       "excess_bytes": sum(i.size_bytes for i in old)})
    result.sort(key=lambda g: g["excess_bytes"], reverse=True)
    return result


def find_dark(objects, days=None, today=None):
    days = int(days if days is not None else get_setting("dark_days"))
    today = today or datetime.now()
    border = today - timedelta(days=days)
    return [o for o in objects if (o.accessed_at or o.modified_at or today) < border]


def redundancy_report(objects=None, dark_days=None):
    objects = objects if objects is not None else active_objects()
    dups = find_duplicates(objects)
    dup_ids = {c.id for g in dups for c in g["copies"]}
    versions = find_versions(objects, dup_ids)
    ver_ids = {o.id for g in versions for o in g["older"]}
    dark = find_dark(objects, dark_days)
    dark_ids = {o.id for o in dark}

    candidates = []
    for g in dups:
        for c in g["copies"]:
            candidates.append({"obj": c, "reason": "Полный дубликат", "action": "Удалить",
                               "ref": g["original"]})
    for g in versions:
        for o in g["older"]:
            action = "Архивировать" if o.id in dark_ids else "Проверить и архивировать"
            candidates.append({"obj": o, "reason": "Устаревшая версия", "action": action,
                               "ref": g["latest"]})
    for o in dark:
        if o.id not in dup_ids and o.id not in ver_ids:
            candidates.append({"obj": o, "reason": "Тёмные данные", "action": "Архивировать",
                               "ref": None})
    total = sum(o.size_bytes for o in objects) or 1
    dup_bytes = sum(g["excess_bytes"] for g in dups)
    ver_bytes = sum(g["excess_bytes"] for g in versions)
    dark_bytes = sum(o.size_bytes for o in dark)
    delete_bytes = dup_bytes
    archive_bytes = sum(c["obj"].size_bytes for c in candidates if c["action"] != "Удалить")
    return {
        "objects": len(objects), "total_bytes": total,
        "duplicates": dups, "duplicate_bytes": dup_bytes, "duplicate_files": len(dup_ids),
        "versions": versions, "version_bytes": ver_bytes, "version_files": len(ver_ids),
        "dark": dark, "dark_bytes": dark_bytes, "dark_files": len(dark),
        "candidates": candidates, "freed_delete_bytes": delete_bytes,
        "freed_archive_bytes": archive_bytes,
        "dup_ids": dup_ids, "ver_ids": ver_ids, "dark_ids": dark_ids,
    }
