"""Журнал действий и выгрузка отчётов (аудитор и администратор)."""
import csv
import io
from datetime import datetime

from flask import Blueprint, Response, current_app, render_template, request
from flask_login import login_required

from ..models import AuditLog
from ..security import ROLE_ADMIN, ROLE_AUDITOR, ROLE_STEWARD, roles_required
from ..services.audit import log_action
from ..services.metrics import CRITERIA, CRITERIA_TITLES, compute_metrics, recommendations
from ..services.summary import history_objects, objects_for_metrics, scale_factor, unit_costs
from ..utils import FormError, parse_date
from .objects import apply_filters, visible_query

bp = Blueprint("audit", __name__, url_prefix="/audit")


def csv_response(rows, header, filename):
    buf = io.StringIO()
    buf.write("\ufeff")  # BOM, чтобы Excel корректно открыл кириллицу
    w = csv.writer(buf, delimiter=";")
    w.writerow(header)
    w.writerows(rows)
    return Response(buf.getvalue(), mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename={filename}"})


def filtered_logs(args):
    q = AuditLog.query
    if args.get("user"):
        q = q.filter(AuditLog.user_login == args["user"])
    if args.get("action"):
        q = q.filter(AuditLog.action == args["action"])
    try:
        d_from = parse_date(args.get("date_from"), "Дата с")
        d_to = parse_date(args.get("date_to"), "Дата по")
    except FormError:
        d_from = d_to = None
    if d_from:
        q = q.filter(AuditLog.ts >= d_from)
    if d_to:
        q = q.filter(AuditLog.ts < d_to.replace(hour=23, minute=59, second=59))
    return q.order_by(AuditLog.id.desc())


@bp.route("/")
@roles_required(ROLE_ADMIN, ROLE_AUDITOR)
def index():
    page = request.args.get("page", 1, type=int)
    pagination = filtered_logs(request.args).paginate(page=max(page, 1), per_page=50, error_out=False)
    users = [r[0] for r in AuditLog.query.with_entities(AuditLog.user_login).distinct()]
    actions = [r[0] for r in AuditLog.query.with_entities(AuditLog.action).distinct()]
    return render_template("audit/index.html", pagination=pagination, args=request.args,
                           users=sorted(u for u in users if u), actions=sorted(a for a in actions if a))


@bp.route("/export/log")
@roles_required(ROLE_ADMIN, ROLE_AUDITOR)
def export_log():
    rows = [(l.id, l.ts, l.user_login, l.action, l.entity, l.entity_id, l.details, l.ip)
            for l in filtered_logs(request.args).limit(50000)]
    log_action("export", "log", None, f"выгружено записей журнала: {len(rows)}")
    return csv_response(rows, ["id", "время", "пользователь", "действие", "сущность", "id сущности", "детали", "ip"],
                        f"audit_log_{datetime.now():%Y%m%d}.csv")


@bp.route("/export/objects")
@roles_required(ROLE_ADMIN, ROLE_AUDITOR, ROLE_STEWARD)
def export_objects():
    q, _errors = apply_filters(visible_query(), request.args)
    rows = [(o.id, o.rel_path, o.name, o.obj_type, o.category, o.department, o.owner, o.size_bytes,
             o.created_at, o.modified_at, o.accessed_at, o.md5, o.sha256, o.status_title) for o in q.limit(100000)]
    log_action("export", "objects", None, f"выгружено объектов: {len(rows)}")
    return csv_response(rows, ["id", "путь", "имя", "тип", "категория", "подразделение", "владелец", "объём, Б",
                               "создан", "изменён", "обращение", "md5", "sha256", "статус"],
                        f"objects_{datetime.now():%Y%m%d}.csv")


@bp.route("/report")
@login_required
@roles_required(ROLE_ADMIN, ROLE_AUDITOR)
def eco_report():
    """Печатная форма отчёта об экологичности данных."""
    objs = objects_for_metrics()
    hist = history_objects()
    m = compute_metrics(objs, history=hist)
    units, scenario = unit_costs()
    recs = recommendations(objs, m, units, scale_factor(m["total_bytes"], units), history=hist) if objs else []
    log_action("report", "eco", None, f"сформирован отчёт, индекс {m['index']:.1f}")
    return render_template("audit/report.html", m=m, recs=recs, units=units, scenario=scenario,
                           criteria=CRITERIA, titles=CRITERIA_TITLES, now=datetime.now(),
                           app_name=current_app.name)
