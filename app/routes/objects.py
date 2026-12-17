"""Объекты данных: таблица, поиск, сортировка, создание, редактирование, удаление."""
from datetime import datetime

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import or_

from ..extensions import db
from ..models import OBJECT_STATUSES, DataObject, LifecycleRequest
from ..security import ROLE_ADMIN, ROLE_OWNER, ROLE_STEWARD, roles_required
from ..services.audit import log_action
from ..services.inventory import TYPE_BY_EXT
from ..utils import FormError, parse_date, parse_float

bp = Blueprint("objects", __name__, url_prefix="/objects")

SORT_FIELDS = {
    "name": DataObject.name, "category": DataObject.category, "department": DataObject.department,
    "size": DataObject.size_bytes, "modified": DataObject.modified_at,
    "accessed": DataObject.accessed_at, "created": DataObject.created_at, "status": DataObject.status,
}
CATEGORIES = list(TYPE_BY_EXT) + ["Прочее"]


def visible_query():
    q = DataObject.query
    if current_user.role == ROLE_OWNER:
        q = q.filter(or_(DataObject.owner_user_id == current_user.id,
                         DataObject.department == (current_user.department or "—")))
    return q


def can_edit(obj):
    if current_user.role in (ROLE_ADMIN, ROLE_STEWARD):
        return True
    return current_user.role == ROLE_OWNER and obj.owner_user_id == current_user.id


def get_visible(obj_id):
    obj = visible_query().filter(DataObject.id == obj_id).first()
    if obj is None:
        abort(404)
    return obj


def apply_filters(q, args):
    """Поиск по имени/пути, типу, категории, подразделению, статусу, объёму и дате обращения."""
    errors = []
    text = (args.get("q") or "").strip()
    if text:
        like = f"%{text}%"
        q = q.filter(or_(DataObject.name.ilike(like), DataObject.rel_path.ilike(like),
                         DataObject.owner.ilike(like), DataObject.sha256 == text.lower()))
    for field in ("category", "department", "status", "ext"):
        value = (args.get(field) or "").strip()
        if value:
            q = q.filter(getattr(DataObject, field) == value)
    try:
        min_mb = parse_float(args, "min_mb", "Объём от, МБ", min_value=0, default=-1)
        max_mb = parse_float(args, "max_mb", "Объём до, МБ", min_value=0, default=-1)
        if min_mb >= 0:
            q = q.filter(DataObject.size_bytes >= min_mb * 1024 ** 2)
        if max_mb >= 0:
            q = q.filter(DataObject.size_bytes <= max_mb * 1024 ** 2)
        if 0 <= max_mb < min_mb:
            errors.append("Нижняя граница объёма больше верхней — результат будет пустым.")
        acc_before = parse_date(args.get("accessed_before"), "Последнее обращение до")
        acc_after = parse_date(args.get("accessed_after"), "Последнее обращение после")
        if acc_before:
            q = q.filter(DataObject.accessed_at < acc_before)
        if acc_after:
            q = q.filter(DataObject.accessed_at >= acc_after)
    except FormError as exc:
        errors.append(str(exc))
    return q, errors


@bp.route("/")
@login_required
def index():
    q, errors = apply_filters(visible_query(), request.args)
    for e in errors:
        flash(e, "warning")
    sort = request.args.get("sort", "size")
    direction = request.args.get("dir", "desc")
    col = SORT_FIELDS.get(sort, DataObject.size_bytes)
    q = q.order_by(col.desc() if direction == "desc" else col.asc(), DataObject.id)
    page = request.args.get("page", 1, type=int)
    pagination = q.paginate(page=max(page, 1), per_page=current_app.config["PER_PAGE"], error_out=False)
    departments = [d[0] for d in db.session.query(DataObject.department).distinct().order_by(DataObject.department) if d[0]]
    total_bytes = sum(o.size_bytes for o in q.with_entities(DataObject.size_bytes))
    return render_template("objects/index.html", pagination=pagination, args=request.args,
                           sort=sort, direction=direction, categories=CATEGORIES,
                           departments=departments, statuses=OBJECT_STATUSES,
                           total_bytes=total_bytes, can_edit=can_edit)


def fill_from_form(obj, form):
    name = (form.get("name") or "").strip()
    if not name or len(name) > 256 or "/" in name or "\\" in name:
        raise FormError("Наименование обязательно, до 256 символов, без символов «/» и «\\».")
    size_mb = parse_float(form, "size_mb", "Объём, МБ", min_value=0, max_value=1e9)
    category = form.get("category") or "Прочее"
    if category not in CATEGORIES:
        raise FormError("Выберите категорию из списка.")
    created = parse_date(form.get("created_at"), "Дата создания")
    modified = parse_date(form.get("modified_at"), "Дата изменения")
    accessed = parse_date(form.get("accessed_at"), "Дата последнего обращения")
    today = datetime.now()
    for d, title in ((created, "создания"), (modified, "изменения"), (accessed, "обращения")):
        if d and d > today:
            raise FormError(f"Дата {title} не может быть в будущем.")
    if created and modified and modified < created:
        raise FormError("Дата изменения не может быть раньше даты создания.")
    obj.name = name
    obj.ext = ("." + name.rsplit(".", 1)[1].lower())[:16] if "." in name else ""
    obj.obj_type = obj.ext.lstrip(".").upper() or "—"
    obj.category = category
    obj.department = (form.get("department") or "").strip()[:64]
    obj.owner = (form.get("owner") or "").strip()[:128]
    obj.size_bytes = int(size_mb * 1024 ** 2)
    obj.created_at = created or obj.created_at or today.replace(microsecond=0)
    obj.modified_at = modified or obj.modified_at or obj.created_at
    obj.accessed_at = accessed or obj.accessed_at or obj.modified_at
    obj.notes = (form.get("notes") or "").strip()[:2000]
    if not obj.rel_path:
        obj.rel_path = f"(ручной ввод)/{name}"


@bp.route("/new", methods=["GET", "POST"])
@roles_required(ROLE_ADMIN, ROLE_STEWARD, ROLE_OWNER)
def create():
    obj = DataObject(department=current_user.department, owner=current_user.full_name)
    if request.method == "POST":
        try:
            fill_from_form(obj, request.form)
        except FormError as exc:
            flash(str(exc), "danger")
            return render_template("objects/form.html", obj=obj, form=request.form,
                                   categories=CATEGORIES), 400
        obj.owner_user_id = current_user.id
        db.session.add(obj)
        db.session.commit()
        log_action("create", "object", obj.id, f"создан объект «{obj.name}», {obj.size_bytes} Б")
        flash("Объект добавлен.", "success")
        return redirect(url_for("objects.detail", obj_id=obj.id))
    return render_template("objects/form.html", obj=obj, form={}, categories=CATEGORIES)


@bp.route("/<int:obj_id>")
@login_required
def detail(obj_id):
    obj = get_visible(obj_id)
    same = DataObject.query.filter(DataObject.sha256 == obj.sha256, DataObject.id != obj.id,
                                   DataObject.sha256 != "").all() if obj.sha256 else []
    requests_ = LifecycleRequest.query.filter_by(object_id=obj.id).order_by(LifecycleRequest.id.desc()).all()
    return render_template("objects/detail.html", obj=obj, same=same, requests=requests_,
                           editable=can_edit(obj))


@bp.route("/<int:obj_id>/edit", methods=["GET", "POST"])
@roles_required(ROLE_ADMIN, ROLE_STEWARD, ROLE_OWNER)
def edit(obj_id):
    obj = get_visible(obj_id)
    if not can_edit(obj):
        abort(403)
    if request.method == "POST":
        before = obj.to_row()
        try:
            fill_from_form(obj, request.form)
        except FormError as exc:
            db.session.rollback()
            flash(str(exc), "danger")
            return render_template("objects/form.html", obj=obj, form=request.form,
                                   categories=CATEGORIES), 400
        after = obj.to_row()
        changes = [f"{k}: {before[k]} → {after[k]}" for k in after if before[k] != after[k]]
        db.session.commit()
        log_action("update", "object", obj.id, "; ".join(changes) or "без изменений")
        flash("Изменения сохранены.", "success")
        return redirect(url_for("objects.detail", obj_id=obj.id))
    return render_template("objects/form.html", obj=obj, form={}, categories=CATEGORIES)


@bp.route("/<int:obj_id>/delete", methods=["POST"])
@roles_required(ROLE_ADMIN, ROLE_STEWARD, ROLE_OWNER)
def delete(obj_id):
    """Запись без файла (ручной ввод) удаляется сразу; объект источника —
    только через заявку, которую подтверждает администратор."""
    obj = get_visible(obj_id)
    if not can_edit(obj):
        abort(403)
    if obj.source_id is None and current_user.role in (ROLE_ADMIN, ROLE_STEWARD, ROLE_OWNER):
        name = obj.name
        LifecycleRequest.query.filter_by(object_id=obj.id).delete()
        db.session.delete(obj)
        db.session.commit()
        log_action("delete", "object", obj_id, f"удалена запись «{name}» (ручной ввод)")
        flash("Запись удалена.", "success")
        return redirect(url_for("objects.index"))
    return request_lifecycle(obj_id)


@bp.route("/<int:obj_id>/request", methods=["POST"])
@roles_required(ROLE_ADMIN, ROLE_STEWARD, ROLE_OWNER)
def request_lifecycle(obj_id):
    obj = get_visible(obj_id)
    kind = request.form.get("kind", "delete")
    if kind not in ("delete", "archive"):
        abort(400)
    if obj.status in ("deleted", "archived"):
        flash("Объект уже удалён или находится в архиве.", "warning")
        return redirect(url_for("objects.detail", obj_id=obj.id))
    if LifecycleRequest.query.filter_by(object_id=obj.id, status="pending").first():
        flash("По объекту уже есть заявка, ожидающая решения.", "warning")
        return redirect(url_for("objects.detail", obj_id=obj.id))
    req = LifecycleRequest(object_id=obj.id, kind=kind, requested_by=current_user.id,
                           reason=(request.form.get("reason") or "запрос пользователя").strip()[:256])
    obj.status = "pending"
    db.session.add(req)
    db.session.commit()
    log_action("request_" + kind, "object", obj.id, f"заявка #{req.id}: {req.reason}")
    flash("Заявка создана и передана администратору хранилища на подтверждение.", "info")
    return redirect(url_for("objects.detail", obj_id=obj.id))


@bp.route("/<int:obj_id>/confirm-duplicate", methods=["POST"])
@roles_required(ROLE_STEWARD, ROLE_ADMIN)
def confirm_duplicate(obj_id):
    obj = get_visible(obj_id)
    obj.status = "duplicate_confirmed"
    db.session.commit()
    log_action("confirm_duplicate", "object", obj.id, f"SHA-256 {obj.sha256[:16]}…")
    flash("Дубликат подтверждён.", "success")
    return redirect(request.referrer or url_for("analysis.redundancy"))
