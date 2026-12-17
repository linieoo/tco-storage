"""Источники данных и запуск инвентаризации; пороговые настройки."""
from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user

from ..extensions import db
from ..models import DEFAULT_SETTINGS, AppSetting, DataSource
from ..security import ROLE_ADMIN, ROLE_STEWARD, roles_required
from ..services.audit import log_action
from ..services.inventory import SourceUnavailable, check_source, scan_source
from ..utils import FormError, parse_float

bp = Blueprint("sources", __name__, url_prefix="/sources")


@bp.route("/")
@roles_required(ROLE_ADMIN, ROLE_STEWARD)
def index():
    sources = DataSource.query.order_by(DataSource.id).all()
    settings = {k: (db.session.get(AppSetting, k).value if db.session.get(AppSetting, k) else v[0], v[1])
                for k, v in DEFAULT_SETTINGS.items()}
    return render_template("sources/index.html", sources=sources, settings=settings)


@bp.route("/add", methods=["POST"])
@roles_required(ROLE_ADMIN, ROLE_STEWARD)
def add():
    name = (request.form.get("name") or "").strip()
    location = (request.form.get("location") or "").strip()
    if not name or not location:
        flash("Укажите наименование и путь к каталогу.", "danger")
        return redirect(url_for("sources.index"))
    try:
        check_source(location)
    except SourceUnavailable as exc:
        flash(f"Источник недоступен: {exc} Проверьте путь и права доступа.", "danger")
        return redirect(url_for("sources.index"))
    src = DataSource(name=name[:128], created_by=current_user.id,
                     dept_from_path=bool(request.form.get("dept_from_path")))
    src.location = location
    db.session.add(src)
    db.session.commit()
    log_action("source_add", "source", src.id, f"подключён источник «{src.name}»")
    flash("Источник подключён. Запустите инвентаризацию.", "success")
    return redirect(url_for("sources.index"))


@bp.route("/<int:source_id>/scan", methods=["POST"])
@roles_required(ROLE_ADMIN, ROLE_STEWARD)
def scan(source_id):
    src = db.get_or_404(DataSource, source_id)
    try:
        stats = scan_source(src, current_user.id)
    except SourceUnavailable as exc:
        src.status = "недоступен"
        db.session.commit()
        flash(f"Инвентаризация не выполнена: {exc}", "danger")
        return redirect(url_for("sources.index"))
    log_action("scan", "source", src.id,
               f"файлов {stats['files']}, новых {stats['added']}, изменённых {stats['updated']}, "
               f"удалённых {stats['removed']}, {stats['seconds']:.1f} с")
    flash(f"Инвентаризация завершена: {stats['files']} файлов, новых {stats['added']}, "
          f"изменённых {stats['updated']}, исчезнувших {stats['removed']} за {stats['seconds']:.1f} с.", "success")
    for err in stats["errors"]:
        flash(f"Не прочитан: {err}", "warning")
    return redirect(url_for("sources.index"))


@bp.route("/settings", methods=["POST"])
@roles_required(ROLE_ADMIN, ROLE_STEWARD)
def settings():
    limits = {"dark_days": (1, 10000), "hot_days": (1, 3650), "anomaly_iqr_k": (0.5, 10),
              "growth_critical": (0.01, 10)}
    try:
        values = {k: parse_float(request.form, k, DEFAULT_SETTINGS[k][1], *limits[k]) for k in limits}
    except FormError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("sources.index"))
    if values["hot_days"] >= values["dark_days"]:
        flash("Порог «горячих» данных должен быть меньше порога «тёмных».", "danger")
        return redirect(url_for("sources.index"))
    for k, v in values.items():
        row = db.session.get(AppSetting, k) or AppSetting(key=k, title=DEFAULT_SETTINGS[k][1])
        row.value = str(int(v) if k.endswith("days") else v)
        db.session.add(row)
    db.session.commit()
    log_action("settings", "settings", None, ", ".join(f"{k}={v}" for k, v in values.items()))
    flash("Пороговые значения сохранены.", "success")
    return redirect(url_for("sources.index"))
