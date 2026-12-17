"""Сводные показатели: базовый сценарий TCO, удельные стоимости,
пересчёт эффекта от выборки на объём организации. Результаты кэшируются в Redis."""
from ..models import CloudTariff, DataObject, TcoScenario
from . import tco
from .cache import cache
from .redundancy import active_objects

TB = 1024 ** 4


def tariff_dict(tariff: CloudTariff):
    return tariff.as_dict() if tariff else None


def run_scenario(scenario: TcoScenario):
    tariff = tariff_dict(scenario.tariff or CloudTariff.query.first())
    if tariff is None:
        raise ValueError("Не задан ни один тариф облачного хранилища.")
    key = cache.make_key("tco", {"p": scenario.params, "t": tariff})
    result = cache.get_json(key)
    if result is None:
        result = tco.calculate(scenario.params, tariff)
        cache.set_json(key, result)
        result["_cached"] = False
    else:
        result["_cached"] = True
    return result


def base_scenario():
    return (TcoScenario.query.filter_by(is_base=True).first()
            or TcoScenario.query.order_by(TcoScenario.id).first())


def unit_costs():
    """Удельная стоимость ₽/ТБ·год и энергопотребление кВт·ч/ТБ·год по базовому сценарию."""
    sc = base_scenario()
    if sc is None:
        return None, None
    res = run_scenario(sc)
    v = res["variants"]
    tariff = sc.tariff or CloudTariff.query.first()
    ice_year = tariff.ice_gb_month * 1024 * 12 if tariff else 0.0
    return {
        "onprem": v["onprem"]["unit_cost_tb_year"],
        "cloud": v["cloud_tiered"]["unit_cost_tb_year"],
        "kwh": v["onprem"]["unit_kwh_tb_year"],
        "ice": ice_year,
        "volume_tb": res["params"]["volume_tb"],
    }, sc


def scale_factor(total_bytes, units):
    """Сколько ТБ организации соответствует 1 ТБ проинвентаризированной выборки."""
    if not units or not total_bytes:
        return 1.0
    return units["volume_tb"] / (total_bytes / TB)


def storage_cost_split(metrics, units):
    """Годовая стоимость и энергопотребление: всего и приходящиеся на избыточные и неактуальные данные."""
    if not units:
        return None
    vol = units["volume_tb"]
    red = metrics["redundancy"]
    act = metrics["actuality"]
    redundant = min(1.0, red["duplicate_share"] + red["version_share"])
    stale = max(0.0, min(1.0 - redundant, act["stale_share"]))
    rows = []
    for title, share in (("Все данные", 1.0), ("Избыточные (дубликаты и версии)", redundant),
                         ("Неактуальные (тёмные и просроченные)", stale)):
        rows.append({"title": title, "share": share, "tb": vol * share,
                     "onprem": vol * share * units["onprem"],
                     "cloud": vol * share * units["cloud"],
                     "kwh": vol * share * units["kwh"]})
    return rows


def objects_for_metrics():
    return active_objects(DataObject.query)


def history_objects(owner_scope=None):
    """Все записи (включая архивированные и удалённые) — для оценки темпа прироста."""
    q = DataObject.query
    objs = q.all()
    if owner_scope:
        objs = [o for o in objs if owner_scope(o)]
    return objs
