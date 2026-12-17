"""Дашборд и страница «Об авторе»."""
from flask import Blueprint, render_template
from flask_login import login_required
from sqlalchemy import func

from ..extensions import db
from ..models import AppSetting, DataObject, MetricSnapshot, RetentionRule, User
from ..services.cache import cache
from ..services.metrics import compute_metrics, index_class
from ..services.summary import history_objects, objects_for_metrics, storage_cost_split, unit_costs

bp = Blueprint("main", __name__)


def data_state_key():
    """Ключ кэша меняется при любом изменении объектов, правил или настроек."""
    q = db.session.query(func.count(DataObject.id), func.max(DataObject.updated_at),
                         func.max(DataObject.scanned_at)).one()
    rules = db.session.query(func.count(RetentionRule.id), func.sum(RetentionRule.retention_days)).one()
    settings = [(s.key, s.value) for s in AppSetting.query.order_by(AppSetting.key)]
    return cache.make_key("metrics", {"o": list(q), "r": list(rules), "s": settings})


def cached_metrics():
    key = data_state_key()
    m = cache.get_json(key)
    if m is None:
        full = compute_metrics(objects_for_metrics(), history=history_objects())
        m = {k: v for k, v in full.items() if not k.startswith("_")}
        cache.set_json(key, m, ttl=600)
    return m


@bp.route("/")
@login_required
def dashboard():
    m = cached_metrics()
    units, scenario = unit_costs()
    split = storage_cost_split(m, units) if m["objects"] else None
    history = MetricSnapshot.query.order_by(MetricSnapshot.ts).all()[-30:]
    stats = {
        "users": User.query.count(),
        "users_active": User.query.filter_by(active=True).count(),
        "objects_all": DataObject.query.count(),
    }
    cls, cls_title = index_class(m["index"])
    return render_template("dashboard.html", m=m, units=units, scenario=scenario, split=split,
                           history=history, stats=stats, cls=cls, cls_title=cls_title,
                           cache_backend=cache.backend)


@bp.route("/about")
@login_required
def about():
    return render_template("about.html")
