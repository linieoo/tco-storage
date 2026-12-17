"""Регистрация, вход и выход."""
import re

from flask import Blueprint, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required, login_user, logout_user

from ..extensions import db
from ..models import User, now
from ..security import ROLE_OWNER
from ..services.audit import log_action
from ..services.cache import cache

bp = Blueprint("auth", __name__)

LOGIN_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")


def validate_password(password):
    if len(password) < 8:
        return "Пароль должен содержать не менее 8 символов."
    if not re.search(r"\d", password) or not re.search(r"[A-Za-zА-Яа-я]", password):
        return "Пароль должен содержать буквы и цифры."
    return None


@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("main.dashboard"))
    if request.method == "POST":
        login_name = (request.form.get("login") or "").strip()
        password = request.form.get("password") or ""
        limit = current_app.config["LOGIN_MAX_ATTEMPTS"]
        window = current_app.config["LOGIN_LOCK_SECONDS"]
        if cache.failed_logins(login_name) >= limit:
            flash(f"Слишком много неудачных попыток. Повторите вход через {window // 60} мин.", "danger")
            return render_template("auth/login.html", login=login_name), 429
        user = User.query.filter_by(login=login_name).first()
        if user is None or not user.check_password(password):
            n = cache.register_failed_login(login_name, window)
            log_action("login_failed", "user", user.id if user else None, f"логин: {login_name[:64]}")
            flash(f"Неверный логин или пароль (попытка {n} из {limit}).", "danger")
            return render_template("auth/login.html", login=login_name), 401
        if not user.active:
            flash("Учётная запись заблокирована администратором.", "danger")
            return render_template("auth/login.html", login=login_name), 403
        cache.reset_failed_logins(login_name)
        login_user(user)
        user.last_login = now()
        db.session.commit()
        log_action("login", "user", user.id)
        nxt = request.args.get("next", "")
        if not nxt.startswith("/") or nxt.startswith("//"):
            nxt = url_for("main.dashboard")
        return redirect(nxt)
    return render_template("auth/login.html", login="")


@bp.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        return redirect(url_for("main.dashboard"))
    form = request.form
    if request.method == "POST":
        login_name = (form.get("login") or "").strip()
        full_name = (form.get("full_name") or "").strip()
        password = form.get("password") or ""
        errors = []
        if not LOGIN_RE.match(login_name):
            errors.append("Логин: 3–32 символа, латинские буквы, цифры, «_», «.», «-».")
        if len(full_name) < 3:
            errors.append("Укажите ФИО (не короче 3 символов).")
        if password != form.get("password2"):
            errors.append("Пароли не совпадают.")
        pwd_err = validate_password(password)
        if pwd_err:
            errors.append(pwd_err)
        if not errors and User.query.filter_by(login=login_name).first():
            errors.append("Пользователь с таким логином уже существует.")
        if errors:
            for e in errors:
                flash(e, "danger")
            return render_template("auth/register.html", form=form), 400
        user = User(login=login_name, full_name=full_name, role=ROLE_OWNER,
                    department=(form.get("department") or "").strip()[:64])
        user.set_password(password)
        user.contact = (form.get("contact") or "").strip()[:128]
        db.session.add(user)
        db.session.commit()
        log_action("register", "user", user.id, f"новый пользователь {login_name}")
        flash("Регистрация выполнена. Новым пользователям назначается роль «Владелец данных»; "
              "роль может изменить администратор.", "success")
        return redirect(url_for("auth.login"))
    return render_template("auth/register.html", form={})


@bp.route("/logout", methods=["POST"])
@login_required
def logout():
    log_action("logout", "user", current_user.id)
    logout_user()
    flash("Вы вышли из системы.", "info")
    return redirect(url_for("auth.login"))
