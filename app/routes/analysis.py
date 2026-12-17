"""Анализ избыточности и метрики экологичности."""
import json

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from ..extensions import db
from ..models import MetricSnapshot
from ..services.lifecycle import create_requests
from ..security import ROLE_ADMIN, ROLE_OWNER, ROLE_STEWARD, roles_required
from ..services.audit import log_action
from ..services.metrics import (AHP_MATRIX, CRITERIA, CRITERIA_TITLES, ahp_weights, compute_metrics,
                                index_class, recommendations)
from ..services.redundancy import redundancy_report
from ..services.summary import history_objects, objects_for_metrics, scale_factor, unit_costs

bp = Blueprint("analysis", __name__, url_prefix="/analysis")


def owner_filter():
    if current_user.role != ROLE_OWNER:
        return None
    return lambda o: (o.owner_user_id == current_user.id
                      or bool(current_user.department and o.department == current_user.department))


def scoped_objects():
    """Владелец данных видит оценку только своих данных."""
    f = owner_filter()
    objs = objects_for_metrics()
    return [o for o in objs if f(o)] if f else objs


@bp.route("/redundancy")
@login_required
def redundancy():
    rep = redundancy_report(scoped_objects())
    return render_template("analysis/redundancy.html", rep=rep)


@bp.route("/metrics")
@login_required
def metrics():
    objs = scoped_objects()
    hist = history_objects(owner_filter())
    m = compute_metrics(objs, history=hist)
    units, scenario = unit_costs()
    scale = scale_factor(m["total_bytes"], units)
    recs = recommendations(objs, m, units, scale, history=hist) if objs else []
    ahp = ahp_weights()
    cls, cls_title = index_class(m["index"])
    return render_template("analysis/metrics.html", m=m, recs=recs, ahp=ahp, matrix=AHP_MATRIX,
                           criteria=CRITERIA, titles=CRITERIA_TITLES, units=units, scale=scale,
                           scenario=scenario, cls=cls, cls_title=cls_title)


@bp.route("/snapshot", methods=["POST"])
@roles_required(ROLE_ADMIN, ROLE_STEWARD)
def snapshot():
    m = compute_metrics(objects_for_metrics(), history=history_objects())
    plain = {k: v for k, v in m.items() if not k.startswith("_")}
    snap = MetricSnapshot(index_value=round(m["index"], 2), total_bytes=m["total_bytes"],
                          objects=m["objects"], metrics_json=json.dumps(plain, ensure_ascii=False, default=str))
    db.session.add(snap)
    db.session.commit()
    log_action("metrics_snapshot", "snapshot", snap.id, f"индекс {snap.index_value}")
    flash(f"Снимок метрик сохранён (индекс {snap.index_value}).", "success")
    return redirect(url_for("analysis.metrics"))


@bp.route("/requests", methods=["POST"])
@roles_required(ROLE_ADMIN, ROLE_STEWARD)
def bulk_requests():
    """Заявки по результатам анализа: удаление дубликатов, архивирование версий и тёмных данных."""
    rep = redundancy_report(objects_for_metrics())
    what = request.form.get("what")
    if what == "duplicates":
        pairs = [(c, None) for g in rep["duplicates"] for c in g["copies"]]
        n = create_requests(pairs, "delete", current_user.id, "полный дубликат (совпадает SHA-256)")
    elif what == "versions":
        pairs = [(o, None) for g in rep["versions"] for o in g["older"]]
        n = create_requests(pairs, "archive", current_user.id, "устаревшая версия документа")
    elif what == "dark":
        skip = rep["dup_ids"] | rep["ver_ids"]
        pairs = [(o, None) for o in rep["dark"] if o.id not in skip]
        n = create_requests(pairs, "archive", current_user.id, "тёмные данные: нет обращений дольше порога")
    else:
        flash("Неизвестный тип заявок.", "danger")
        return redirect(url_for("analysis.redundancy"))
    log_action("bulk_request", "analysis", None, f"{what}: создано заявок {n}")
    flash(f"Создано заявок: {n}. Они исполняются после подтверждения администратором в разделе «Жизненный цикл».", "info")
    return redirect(url_for("analysis.redundancy"))
