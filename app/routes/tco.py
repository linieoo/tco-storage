"""Сценарии расчёта TCO и тарифы облачных хранилищ."""
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from ..extensions import db
from ..models import CloudTariff, TcoScenario
from ..security import ROLE_ADMIN, ROLE_STEWARD, roles_required
from ..services import tco
from ..services.audit import log_action
from ..services.cache import cache
from ..services.metrics import compute_metrics
from ..services.summary import history_objects, objects_for_metrics, run_scenario, tariff_dict
from ..utils import FormError, parse_float

bp = Blueprint("tco", __name__, url_prefix="/tco")

TARIFF_FIELDS = [
    ("provider", "Провайдер", None), ("std_gb_month", "Стандартный, ₽/ГБ·мес", (0, 1000)),
    ("cold_gb_month", "Холодный, ₽/ГБ·мес", (0, 1000)), ("ice_gb_month", "Ледяной, ₽/ГБ·мес", (0, 1000)),
    ("put_10k_std", "PUT std, ₽/10 тыс.", (0, 10000)), ("get_10k_std", "GET std, ₽/10 тыс.", (0, 10000)),
    ("put_10k_cold", "PUT cold, ₽/10 тыс.", (0, 10000)), ("get_10k_cold", "GET cold, ₽/10 тыс.", (0, 10000)),
    ("put_10k_ice", "PUT ice, ₽/10 тыс.", (0, 10000)), ("get_10k_ice", "GET ice, ₽/10 тыс.", (0, 10000)),
    ("egress_gb", "Исходящий трафик, ₽/ГБ", (0, 1000)), ("egress_free_gb", "Бесплатный трафик, ГБ/мес", (0, 1e6)),
    ("source_note", "Источник цен", None),
]


def read_params(form):
    params = {}
    for key, (title, _unit, _group, lo, hi) in tco.PARAM_META.items():
        v = parse_float(form, key, title, lo, hi)
        params[key] = int(v) if key in tco.INT_PARAMS else v
    errors = tco.validate_params(tco.merge_params(params))
    if errors:
        raise FormError(" ".join(errors))
    return params


def grouped_meta():
    groups = {"general": [], "onprem": [], "cloud": []}
    for key, meta in tco.PARAM_META.items():
        groups[meta[2]].append((key, meta))
    return groups


@bp.route("/")
@login_required
def index():
    scenarios = TcoScenario.query.order_by(TcoScenario.id).all()
    return render_template("tco/index.html", scenarios=scenarios)


@bp.route("/new", methods=["GET", "POST"])
@bp.route("/<int:sid>/edit", methods=["GET", "POST"])
@roles_required(ROLE_ADMIN, ROLE_STEWARD)
def edit(sid=None):
    sc = db.get_or_404(TcoScenario, sid) if sid else TcoScenario(params=tco.DEFAULT_PARAMS)
    tariffs = CloudTariff.query.order_by(CloudTariff.id).all()
    if not tariffs:
        flash("Сначала добавьте хотя бы один тариф облачного хранилища.", "warning")
        return redirect(url_for("tco.tariffs"))
    if request.method == "POST":
        try:
            name = (request.form.get("name") or "").strip()
            if not name:
                raise FormError("Укажите название сценария.")
            tariff = db.session.get(CloudTariff, request.form.get("tariff_id", type=int) or 0)
            if tariff is None:
                raise FormError("Выберите тариф облака.")
            sc.params = read_params(request.form)
        except FormError as exc:
            flash(str(exc), "danger")
            return render_template("tco/form.html", sc=sc, values=request.form, groups=grouped_meta(),
                                   tariffs=tariffs), 400
        sc.name, sc.tariff_id = name[:128], tariff.id
        sc.description = (request.form.get("description") or "").strip()[:512]
        if not sc.id:
            sc.created_by = current_user.id
            db.session.add(sc)
        db.session.commit()
        log_action("tco_save", "scenario", sc.id, f"сценарий «{sc.name}»")
        flash("Сценарий сохранён.", "success")
        return redirect(url_for("tco.view", sid=sc.id))
    values = dict(tco.merge_params(sc.params), name=sc.name or "", description=sc.description or "",
                  tariff_id=sc.tariff_id or tariffs[0].id)
    return render_template("tco/form.html", sc=sc, values=values, groups=grouped_meta(), tariffs=tariffs)


@bp.route("/<int:sid>")
@login_required
def view(sid):
    sc = db.get_or_404(TcoScenario, sid)
    try:
        res = run_scenario(sc)
        tariff = tariff_dict(sc.tariff)
        sens = tco.sensitivity(sc.params, tariff)
        vbe = tco.volume_break_even(sc.params, tariff)
    except ValueError as exc:
        flash(f"Расчёт невозможен: {exc}", "danger")
        return redirect(url_for("tco.edit", sid=sid))
    return render_template("tco/view.html", sc=sc, res=res, sens=sens, vbe=vbe,
                           variants=tco.VARIANTS, meta=tco.PARAM_META)


@bp.route("/<int:sid>/from-inventory", methods=["POST"])
@roles_required(ROLE_ADMIN, ROLE_STEWARD)
def from_inventory(sid):
    """Подставляет в сценарий параметры, измеренные на проинвентаризированных данных:
    доли горячих и тёплых данных, годовой прирост и (по запросу) долю очистки.
    Средний размер объекта не переносится: в выборке он может быть искажён."""
    sc = db.get_or_404(TcoScenario, sid)
    objs = objects_for_metrics()
    if not objs:
        flash("Нет данных инвентаризации.", "warning")
        return redirect(url_for("tco.view", sid=sid))
    m = compute_metrics(objs, history=history_objects())
    p = tco.merge_params(sc.params)
    act, red = m["actuality"], m["redundancy"]
    p["hot_share"] = round(act["hot_share"], 3)
    p["cool_share"] = round(act["cool_share"], 3)
    p["growth_rate"] = round(min(max(m["volume"]["growth_rate"], 0.0), 3.0), 3)
    if request.form.get("with_cleanup"):
        p["cleanup_share"] = round(min(red["duplicate_share"] + red["version_share"], 0.95), 3)
    sc.params = {k: v for k, v in p.items() if k in tco.DEFAULT_PARAMS}
    db.session.commit()
    log_action("tco_inventory", "scenario", sc.id, f"параметры из инвентаризации: hot={p['hot_share']}, "
               f"cool={p['cool_share']}, g={p['growth_rate']}, cleanup={p['cleanup_share']}")
    flash("Параметры сценария обновлены по данным инвентаризации.", "success")
    return redirect(url_for("tco.view", sid=sid))


@bp.route("/<int:sid>/base", methods=["POST"])
@roles_required(ROLE_ADMIN, ROLE_STEWARD)
def make_base(sid):
    sc = db.get_or_404(TcoScenario, sid)
    TcoScenario.query.update({TcoScenario.is_base: False})
    sc.is_base = True
    db.session.commit()
    log_action("tco_base", "scenario", sc.id, "назначен базовым")
    flash("Сценарий назначен базовым: его удельные показатели используются на дашборде.", "success")
    return redirect(url_for("tco.index"))


@bp.route("/<int:sid>/copy", methods=["POST"])
@roles_required(ROLE_ADMIN, ROLE_STEWARD)
def copy(sid):
    src = db.get_or_404(TcoScenario, sid)
    sc = TcoScenario(name=f"{src.name} (копия)"[:128], description=src.description,
                     tariff_id=src.tariff_id, params_json=src.params_json, created_by=current_user.id)
    db.session.add(sc)
    db.session.commit()
    log_action("tco_copy", "scenario", sc.id, f"копия сценария #{src.id}")
    return redirect(url_for("tco.edit", sid=sc.id))


@bp.route("/<int:sid>/delete", methods=["POST"])
@roles_required(ROLE_ADMIN, ROLE_STEWARD)
def delete(sid):
    sc = db.get_or_404(TcoScenario, sid)
    if sc.is_base and TcoScenario.query.count() > 1:
        flash("Базовый сценарий нельзя удалить: сначала назначьте базовым другой.", "warning")
        return redirect(url_for("tco.index"))
    db.session.delete(sc)
    db.session.commit()
    log_action("tco_delete", "scenario", sid, sc.name)
    flash("Сценарий удалён.", "success")
    return redirect(url_for("tco.index"))


@bp.route("/tariffs", methods=["GET", "POST"])
@login_required
def tariffs():
    if request.method == "POST":
        if current_user.role not in (ROLE_ADMIN, ROLE_STEWARD):
            abort(403)
        tid = request.form.get("id", type=int)
        t = db.session.get(CloudTariff, tid) if tid else CloudTariff()
        if tid and t is None:
            abort(404)
        try:
            for key, title, rng in TARIFF_FIELDS:
                if rng is None:
                    value = (request.form.get(key) or "").strip()
                    if key == "provider" and not value:
                        raise FormError("Укажите провайдера.")
                    setattr(t, key, value[:256])
                else:
                    setattr(t, key, parse_float(request.form, key, title, *rng))
        except FormError as exc:
            db.session.rollback()
            flash(str(exc), "danger")
            return redirect(url_for("tco.tariffs"))
        db.session.add(t)
        db.session.commit()
        cache.invalidate("tco")
        log_action("tariff_save", "tariff", t.id, t.provider)
        flash("Тариф сохранён.", "success")
        return redirect(url_for("tco.tariffs"))
    return render_template("tco/tariffs.html", tariffs=CloudTariff.query.order_by(CloudTariff.id).all(),
                           fields=TARIFF_FIELDS)
