"""Правила хранения (retention) и заявки на архивирование/удаление."""
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from ..extensions import db
from ..models import LifecycleRequest, RetentionRule, now
from ..security import ROLE_ADMIN, ROLE_OWNER, ROLE_STEWARD, roles_required
from ..services.audit import log_action
from ..services.inventory import TYPE_BY_EXT
from ..services.lifecycle import create_requests, execute_request, plan_retention
from ..utils import FormError, parse_int

bp = Blueprint("lifecycle", __name__, url_prefix="/lifecycle")
CATEGORIES = list(TYPE_BY_EXT) + ["Прочее"]


@bp.route("/")
@login_required
def index():
    rules = RetentionRule.query.order_by(RetentionRule.category).all()
    q = LifecycleRequest.query.order_by(LifecycleRequest.id.desc())
    if current_user.role == ROLE_OWNER:
        q = q.filter_by(requested_by=current_user.id)
    pending = q.filter(LifecycleRequest.status == "pending").all()
    done = q.filter(LifecycleRequest.status != "pending").limit(50).all()
    plan = None
    if request.args.get("plan") and current_user.role in (ROLE_ADMIN, ROLE_STEWARD):
        plan = plan_retention()
    return render_template("lifecycle/index.html", rules=rules, pending=pending, done=done,
                           categories=CATEGORIES, plan=plan)


@bp.route("/rules", methods=["POST"])
@roles_required(ROLE_ADMIN, ROLE_STEWARD)
def save_rule():
    category = request.form.get("category")
    if category not in CATEGORIES:
        flash("Неизвестная категория.", "danger")
        return redirect(url_for("lifecycle.index"))
    try:
        days = parse_int(request.form, "retention_days", "Срок хранения, дней", 1, 36500)
        archive_days = parse_int(request.form, "archive_after_days", "Архивировать после, дней", 1, 36500)
    except FormError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("lifecycle.index"))
    if archive_days >= days:
        flash("Срок перевода в архив должен быть меньше срока хранения.", "danger")
        return redirect(url_for("lifecycle.index"))
    rule = RetentionRule.query.filter_by(category=category).first() or RetentionRule(category=category)
    rule.retention_days, rule.archive_after_days = days, archive_days
    rule.description = (request.form.get("description") or "").strip()[:256]
    db.session.add(rule)
    db.session.commit()
    log_action("retention_rule", "rule", rule.id, f"{category}: хранение {days} дн., архив после {archive_days} дн.")
    flash(f"Правило для категории «{category}» сохранено.", "success")
    return redirect(url_for("lifecycle.index"))


@bp.route("/rules/<int:rid>/delete", methods=["POST"])
@roles_required(ROLE_ADMIN, ROLE_STEWARD)
def delete_rule(rid):
    rule = db.get_or_404(RetentionRule, rid)
    db.session.delete(rule)
    db.session.commit()
    log_action("retention_rule_delete", "rule", rid, rule.category)
    flash("Правило удалено.", "success")
    return redirect(url_for("lifecycle.index"))


@bp.route("/apply", methods=["POST"])
@roles_required(ROLE_ADMIN, ROLE_STEWARD)
def apply_rules():
    to_archive, to_delete = plan_retention()
    a = create_requests(to_archive, "archive", current_user.id, "правило хранения: перевод в архив")
    d = create_requests(to_delete, "delete", current_user.id, "правило хранения: срок истёк")
    log_action("retention_apply", "rule", None, f"заявок на архив {a}, на удаление {d}")
    flash(f"Создано заявок: на архивирование {a}, на удаление {d}. Они исполняются после подтверждения администратором.", "info")
    return redirect(url_for("lifecycle.index"))


@bp.route("/requests/<int:rid>/<decision>", methods=["POST"])
@roles_required(ROLE_ADMIN)
def decide(rid, decision):
    req = db.get_or_404(LifecycleRequest, rid)
    if req.status != "pending":
        flash("Заявка уже обработана.", "warning")
        return redirect(url_for("lifecycle.index"))
    if decision == "reject":
        req.status, req.decided_by, req.decided_at = "rejected", current_user.id, now()
        req.obj.status = "active"
        db.session.commit()
        log_action("lifecycle_reject", "object", req.object_id, f"заявка #{req.id} отклонена")
        flash("Заявка отклонена.", "info")
    elif decision == "approve":
        execute_request(req, current_user.id)
        flash(f"Заявка #{req.id}: {req.result}", "success" if req.status == "done" else "danger")
    else:
        abort(404)
    return redirect(url_for("lifecycle.index"))


@bp.route("/requests/approve-all", methods=["POST"])
@roles_required(ROLE_ADMIN)
def approve_all():
    kind = request.form.get("kind")
    reqs = LifecycleRequest.query.filter_by(status="pending", kind=kind).all()
    ok = sum(1 for r in reqs if execute_request(r, current_user.id).status == "done")
    flash(f"Исполнено заявок: {ok} из {len(reqs)}.", "success" if ok == len(reqs) else "warning")
    return redirect(url_for("lifecycle.index"))
