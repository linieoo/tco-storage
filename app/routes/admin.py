"""Управление пользователями и ролями (только администратор)."""
from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user

from ..extensions import db
from ..models import User
from ..security import ROLE_ADMIN, ROLE_TITLES, roles_required
from ..services.audit import log_action

bp = Blueprint("admin", __name__, url_prefix="/admin")


@bp.route("/users")
@roles_required(ROLE_ADMIN)
def users():
    return render_template("admin/users.html", users=User.query.order_by(User.id).all(), roles=ROLE_TITLES)


@bp.route("/users/<int:uid>", methods=["POST"])
@roles_required(ROLE_ADMIN)
def update_user(uid):
    user = db.get_or_404(User, uid)
    role = request.form.get("role")
    active = bool(request.form.get("active"))
    if role not in ROLE_TITLES:
        flash("Неизвестная роль.", "danger")
        return redirect(url_for("admin.users"))
    if user.id == current_user.id and (role != ROLE_ADMIN or not active):
        flash("Нельзя снять роль администратора или заблокировать собственную учётную запись.", "warning")
        return redirect(url_for("admin.users"))
    changes = []
    if user.role != role:
        changes.append(f"роль {user.role} → {role}")
        user.role = role
    if user.active != active:
        changes.append("разблокирован" if active else "заблокирован")
        user.active = active
    department = (request.form.get("department") or "").strip()[:64]
    if department != (user.department or ""):
        changes.append(f"подразделение → {department}")
        user.department = department
    db.session.commit()
    if changes:
        log_action("user_update", "user", user.id, f"{user.login}: " + ", ".join(changes))
        flash(f"Пользователь {user.login}: " + ", ".join(changes), "success")
    return redirect(url_for("admin.users"))
