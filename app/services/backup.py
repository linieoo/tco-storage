"""Многоуровневое резервное копирование источника данных.

* Полная копия — все файлы источника и манифест с SHA-256 каждого файла.
* Инкрементальная копия — только файлы, изменившиеся с предыдущей копии
  цепочки; в манифесте для каждого файла указано, в какой копии лежит его тело.
* Проверка целостности — пересчёт SHA-256 сохранённых тел и сверка с манифестом.
* Восстановление — сборка состояния по манифесту выбранной копии в новый каталог
  с проверкой контрольных сумм каждого восстановленного файла.
Также в каждую копию кладётся снимок базы данных системы (для SQLite).
"""
import hashlib
import json
import os
import shutil
import time
from datetime import datetime
from pathlib import Path

from flask import current_app

from ..extensions import db
from ..models import Backup, DataSource, now
from .inventory import check_source, preserve_atime

MANIFEST = "manifest.json"


class BackupError(Exception):
    pass


def sha256_file(path: Path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _backup_root():
    return Path(current_app.config["BACKUP_DIR"])


def load_manifest(backup: Backup):
    path = Path(backup.path) / MANIFEST
    if not path.exists():
        raise BackupError(f"У копии #{backup.id} отсутствует манифест.")
    return json.loads(path.read_text(encoding="utf-8"))


def last_backup(source_id):
    return (Backup.query.filter_by(source_id=source_id, status="ok")
            .order_by(Backup.created_at.desc(), Backup.id.desc()).first())


def _snapshot_db(target: Path):
    uri = current_app.config["SQLALCHEMY_DATABASE_URI"]
    if uri.startswith("sqlite:///") and ":memory:" not in uri:
        db_file = Path(uri.replace("sqlite:///", ""))
        if db_file.exists():
            import sqlite3
            src = sqlite3.connect(db_file)
            dst = sqlite3.connect(target / "system_db.sqlite")
            src.backup(dst)  # согласованная копия без остановки приложения
            dst.close()
            src.close()


def run_backup(source: DataSource, kind: str, user_id=None):
    if kind not in ("full", "incremental"):
        raise BackupError("Неизвестный тип копии.")
    root = check_source(source.location)
    parent = last_backup(source.id) if kind == "incremental" else None
    if kind == "incremental" and parent is None:
        raise BackupError("Нет полной копии: сначала выполните полное резервное копирование.")
    prev = load_manifest(parent)["files"] if parent else {}

    started = time.perf_counter()
    backup = Backup(source_id=source.id, kind=kind, parent_id=parent.id if parent else None,
                    created_by=user_id, status="running")
    db.session.add(backup)
    db.session.commit()
    target = _backup_root() / f"{backup.id:05d}_{kind}_{datetime.now():%Y%m%d_%H%M%S}"
    data_dir = target / "data"
    data_dir.mkdir(parents=True)
    files, stored, stored_bytes = {}, 0, 0
    try:
        for dirpath, _d, names in os.walk(root):
            for name in names:
                full = Path(dirpath) / name
                rel = full.relative_to(root).as_posix()
                st = full.stat()
                old = prev.get(rel)
                if old and old["size"] == st.st_size and old["mtime"] == int(st.st_mtime):
                    files[rel] = dict(old)  # не изменился: тело в предыдущей копии
                    continue
                digest = sha256_file(full)
                preserve_atime(full, st)
                if old and old["sha256"] == digest:
                    files[rel] = dict(old, mtime=int(st.st_mtime))
                    continue
                dest = data_dir / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(full, dest)
                preserve_atime(full, st)
                files[rel] = {"sha256": digest, "size": st.st_size, "mtime": int(st.st_mtime),
                              "stored_in": backup.id}
                stored += 1
                stored_bytes += st.st_size
        _snapshot_db(target)
        manifest = {"backup_id": backup.id, "kind": kind, "parent_id": backup.parent_id,
                    "source": source.name, "created": now().isoformat(), "files": files}
        (target / MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
        backup.path = str(target)
        backup.files_total, backup.files_stored, backup.bytes_stored = len(files), stored, stored_bytes
        backup.seconds = round(time.perf_counter() - started, 2)
        backup.status = "ok"
    except OSError as exc:
        backup.status = "error"
        backup.verify_message = f"ошибка копирования: {exc}"[:256]
        shutil.rmtree(target, ignore_errors=True)
        db.session.commit()
        raise BackupError(f"Копирование прервано: {exc.strerror or exc}")
    db.session.commit()
    return backup


def _body_path(rel, entry):
    holder = db.session.get(Backup, entry["stored_in"])
    if holder is None or not holder.path:
        raise BackupError(f"Копия #{entry['stored_in']}, содержащая «{rel}», не найдена.")
    return Path(holder.path) / "data" / rel


def verify_backup(backup: Backup):
    """Пересчитывает SHA-256 всех тел, на которые ссылается манифест копии."""
    problems = []
    try:
        files = load_manifest(backup)["files"]
    except BackupError as exc:
        problems.append(str(exc))
        files = {}
    for rel, entry in files.items():
        try:
            body = _body_path(rel, entry)
            if not body.exists():
                problems.append(f"нет файла {rel}")
            elif sha256_file(body) != entry["sha256"]:
                problems.append(f"не совпадает SHA-256: {rel}")
        except BackupError as exc:
            problems.append(str(exc))
    backup.verified_at = now()
    backup.verify_ok = not problems
    backup.verify_message = ("целостность подтверждена: " + str(len(files)) + " файлов"
                             if not problems else "; ".join(problems[:5]))[:256]
    db.session.commit()
    return not problems, problems


def restore_backup(backup: Backup):
    """Восстанавливает состояние источника на момент копии в отдельный каталог."""
    files = load_manifest(backup)["files"]
    target = Path(current_app.config["RESTORE_DIR"]) / f"backup_{backup.id}_{datetime.now():%Y%m%d_%H%M%S}"
    target.mkdir(parents=True)
    restored, mismatched = 0, []
    for rel, entry in files.items():
        body = _body_path(rel, entry)
        dest = target / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(body, dest)
        os.utime(dest, (entry["mtime"], entry["mtime"]))
        if sha256_file(dest) != entry["sha256"]:
            mismatched.append(rel)
        restored += 1
    return {"path": str(target), "restored": restored, "mismatched": mismatched}
