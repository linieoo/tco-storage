"""Резервное копирование и восстановление (только администратор хранилища)."""
from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user

from ..extensions import db
from ..models import Backup, DataSource
from ..security import ROLE_ADMIN, roles_required
from ..services.audit import log_action
from ..services.backup import BackupError, restore_backup, run_backup, verify_backup
from ..services.inventory import SourceUnavailable

bp = Blueprint("backups", __name__, url_prefix="/backups")


@bp.route("/")
@roles_required(ROLE_ADMIN)
def index():
    backups = Backup.query.order_by(Backup.id.desc()).all()
    sources = DataSource.query.order_by(DataSource.id).all()
    return render_template("backups/index.html", backups=backups, sources=sources,
                           restored=request.args.get("restored"))


@bp.route("/run", methods=["POST"])
@roles_required(ROLE_ADMIN)
def run():
    src = db.session.get(DataSource, request.form.get("source_id", type=int) or 0)
    kind = request.form.get("kind", "full")
    if src is None:
        flash("Выберите источник данных.", "danger")
        return redirect(url_for("backups.index"))
    try:
        b = run_backup(src, kind, current_user.id)
    except (BackupError, SourceUnavailable) as exc:
        flash(f"Резервное копирование не выполнено: {exc}", "danger")
        return redirect(url_for("backups.index"))
    log_action(f"backup_{kind}", "backup", b.id,
               f"файлов в манифесте {b.files_total}, скопировано {b.files_stored}, {b.bytes_stored} Б, {b.seconds} с")
    flash(f"{'Полная' if kind == 'full' else 'Инкрементальная'} копия #{b.id}: скопировано {b.files_stored} "
          f"из {b.files_total} файлов за {b.seconds} с.", "success")
    return redirect(url_for("backups.index"))


@bp.route("/<int:bid>/verify", methods=["POST"])
@roles_required(ROLE_ADMIN)
def verify(bid):
    b = db.get_or_404(Backup, bid)
    ok, problems = verify_backup(b)
    log_action("backup_verify", "backup", b.id, b.verify_message)
    flash(b.verify_message, "success" if ok else "danger")
    return redirect(url_for("backups.index"))


@bp.route("/<int:bid>/restore", methods=["POST"])
@roles_required(ROLE_ADMIN)
def restore(bid):
    b = db.get_or_404(Backup, bid)
    try:
        res = restore_backup(b)
    except (BackupError, OSError) as exc:
        flash(f"Восстановление не выполнено: {exc}", "danger")
        return redirect(url_for("backups.index"))
    log_action("backup_restore", "backup", b.id,
               f"восстановлено {res['restored']} файлов в {res['path']}, несовпадений {len(res['mismatched'])}")
    if res["mismatched"]:
        flash(f"Восстановлено {res['restored']} файлов, но у {len(res['mismatched'])} не совпали контрольные суммы.", "danger")
    else:
        flash(f"Восстановлено {res['restored']} файлов в каталог {res['path']}; контрольные суммы всех файлов совпали.", "success")
    return redirect(url_for("backups.index"))
