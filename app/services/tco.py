"""Модель совокупной стоимости владения (TCO) хранилищем.

Сравниваются архитектуры:
* «Локальное» — собственная СХД (серверы с дисками, RAID6, отдельная копия);
* «Облако (стандарт)» — все данные в стандартном классе объектного хранилища;
* «Облако (классы)» — данные распределены по классам по частоте обращений;
* «Гибрид» — горячие и тёплые данные локально, холодные в ледяном классе облака.

Расчёт ведётся по годам. Капитальные затраты (CAPEX) относятся к началу года
и дисконтируются множителем (1+r)^(t-1), операционные (OPEX) — к концу года,
множитель (1+r)^t. Итоговый показатель — дисконтированная TCO (NPV затрат).
"""
import math
from copy import deepcopy

HOURS_YEAR = 8760
GB_IN_TB = 1024

DEFAULT_PARAMS = {
    # общие
    "horizon_years": 5,
    "volume_tb": 40.0,
    "growth_rate": 0.25,
    "discount_rate": 0.16,
    "hot_share": 0.25,
    "cool_share": 0.25,
    "cleanup_share": 0.0,
    "electricity_price": 9.5,
    "electricity_growth": 0.11,
    "salary_growth": 0.08,
    "admin_salary": 180000.0,
    "payroll_tax": 0.302,
    # локальное хранилище
    "disk_tb": 16.0,
    "disk_price": 72000.0,
    "disk_price_trend": -0.05,
    "disk_watts": 9.5,
    "afr": 0.015,
    "bays_per_server": 12,
    "server_price": 650000.0,
    "server_watts": 220.0,
    "server_units": 2,
    "raid_group": 12,
    "raid_parity": 2,
    "free_reserve": 0.20,
    "backup_copies": 1.0,
    "infra_capex": 350000.0,
    "pue": 1.6,
    "rack_unit_month": 1200.0,
    "onprem_admin_fte": 0.5,
    "support_rate": 0.08,
    "software_year": 120000.0,
    "refresh_years": 5,
    # облако
    "cloud_price_growth": 0.08,
    "cloud_backup_ratio": 1.0,
    "monthly_read_share": 0.10,
    "cool_read_share": 0.02,
    "avg_object_mb": 4.0,
    "channel_month": 45000.0,
    "migration_capex": 250000.0,
    "cloud_admin_fte": 0.15,
    "cloud_kwh_tb_year": 30.0,
}

PARAM_META = {
    "horizon_years": ("Горизонт расчёта", "лет", "general", 1, 10),
    "volume_tb": ("Начальный объём данных", "ТБ", "general", 0.1, 100000),
    "growth_rate": ("Годовой прирост объёма", "доля", "general", 0, 3),
    "discount_rate": ("Ставка дисконтирования", "доля", "general", 0, 1),
    "hot_share": ("Доля «горячих» данных", "доля", "general", 0, 1),
    "cool_share": ("Доля «тёплых» данных", "доля", "general", 0, 1),
    "cleanup_share": ("Доля объёма, удаляемого при очистке", "доля", "general", 0, 0.95),
    "electricity_price": ("Тариф на электроэнергию", "₽/кВт·ч", "general", 0, 100),
    "electricity_growth": ("Рост тарифа на электроэнергию", "доля/год", "general", -0.5, 1),
    "salary_growth": ("Индексация оплаты труда", "доля/год", "general", -0.5, 1),
    "admin_salary": ("Оклад администратора", "₽/мес", "general", 0, 10_000_000),
    "payroll_tax": ("Страховые взносы", "доля", "general", 0, 1),
    "disk_tb": ("Ёмкость диска", "ТБ", "onprem", 0.5, 100),
    "disk_price": ("Цена диска", "₽", "onprem", 0, 10_000_000),
    "disk_price_trend": ("Изменение цены диска", "доля/год", "onprem", -0.5, 0.5),
    "disk_watts": ("Мощность диска", "Вт", "onprem", 0, 100),
    "afr": ("Годовая доля отказов дисков (AFR)", "доля", "onprem", 0, 0.5),
    "bays_per_server": ("Дисковых отсеков в сервере", "шт.", "onprem", 1, 200),
    "server_price": ("Цена сервера хранения без дисков", "₽", "onprem", 0, 100_000_000),
    "server_watts": ("Мощность сервера без дисков", "Вт", "onprem", 0, 5000),
    "server_units": ("Высота сервера", "U", "onprem", 1, 10),
    "raid_group": ("Дисков в RAID-группе", "шт.", "onprem", 3, 64),
    "raid_parity": ("Дисков чётности в группе", "шт.", "onprem", 0, 4),
    "free_reserve": ("Резерв свободного места", "доля", "onprem", 0, 1),
    "backup_copies": ("Число резервных копий (отдельная СХД)", "шт.", "onprem", 0, 3),
    "infra_capex": ("Сеть, ИБП, стойка (разово)", "₽", "onprem", 0, 100_000_000),
    "pue": ("Коэффициент PUE помещения", "—", "onprem", 1, 3),
    "rack_unit_month": ("Аренда/содержание 1U в месяц", "₽", "onprem", 0, 100000),
    "onprem_admin_fte": ("Занятость администратора", "ставки", "onprem", 0, 10),
    "support_rate": ("Поддержка и ремонт", "доля CAPEX/год", "onprem", 0, 1),
    "software_year": ("ПО резервного копирования и мониторинга", "₽/год", "onprem", 0, 100_000_000),
    "refresh_years": ("Срок службы оборудования", "лет", "onprem", 1, 15),
    "cloud_price_growth": ("Индексация тарифов облака", "доля/год", "cloud", -0.5, 1),
    "cloud_backup_ratio": ("Копия в ледяном классе (доля объёма)", "доля", "cloud", 0, 3),
    "monthly_read_share": ("Чтение горячих данных за месяц", "доля объёма", "cloud", 0, 10),
    "cool_read_share": ("Чтение тёплых/холодных данных за месяц", "доля объёма", "cloud", 0, 10),
    "avg_object_mb": ("Средний размер объекта", "МБ", "cloud", 0.001, 100000),
    "channel_month": ("Расширение интернет-канала", "₽/мес", "cloud", 0, 10_000_000),
    "migration_capex": ("Миграция данных (разово)", "₽", "cloud", 0, 100_000_000),
    "cloud_admin_fte": ("Занятость администратора (облако)", "ставки", "cloud", 0, 10),
    "cloud_kwh_tb_year": ("Удельное энергопотребление облака", "кВт·ч/ТБ·год", "cloud", 0, 1000),
}

INT_PARAMS = {"horizon_years", "bays_per_server", "server_units", "raid_group", "raid_parity",
              "refresh_years"}

VARIANTS = {
    "onprem": "Локальное хранилище",
    "cloud_std": "Облако (стандартный класс)",
    "cloud_tiered": "Облако (распределение по классам)",
    "hybrid": "Гибрид (локально + ледяной класс)",
}

SENSITIVITY_PARAMS = ["volume_tb", "growth_rate", "disk_price", "server_price",
                      "electricity_price", "admin_salary", "tariff_scale",
                      "monthly_read_share", "discount_rate", "channel_month"]


def merge_params(params):
    p = deepcopy(DEFAULT_PARAMS)
    p.update({k: v for k, v in (params or {}).items() if k in DEFAULT_PARAMS or k == "tariff_scale"})
    for k in INT_PARAMS:
        p[k] = int(p[k])
    p.setdefault("tariff_scale", 1.0)
    return p


def validate_params(p):
    errors = []
    if p["hot_share"] + p["cool_share"] > 1 + 1e-9:
        errors.append("Сумма долей горячих и тёплых данных не может превышать 1.")
    if p["raid_parity"] >= p["raid_group"]:
        errors.append("Дисков чётности должно быть меньше, чем дисков в RAID-группе.")
    for key, (title, _u, _g, lo, hi) in PARAM_META.items():
        v = p.get(key)
        if v is None or not (lo <= v <= hi):
            errors.append(f"Параметр «{title}» вне допустимого диапазона [{lo}; {hi}].")
    return errors


def _volumes(p):
    """Объём на начало, конец и в среднем за каждый год, ТБ (после очистки)."""
    v0 = p["volume_tb"] * (1 - p["cleanup_share"])
    g = p["growth_rate"]
    rows = []
    for t in range(1, p["horizon_years"] + 1):
        start = v0 * (1 + g) ** (t - 1)
        end = v0 * (1 + g) ** t
        avg = (end - start) / math.log(1 + g) if g > 0 else start
        rows.append((start, end, avg))
    return rows


def _labor(p, fte, t):
    return fte * p["admin_salary"] * 12 * (1 + p["payroll_tax"]) * (1 + p["salary_growth"]) ** (t - 1)


def _disc(p, t, capex=False):
    return (1 + p["discount_rate"]) ** ((t - 1) if capex else t)


def onprem_costs(p, share=1.0, label="onprem"):
    """Локальное хранилище для доли `share` общего объёма."""
    raid_eff = (p["raid_group"] - p["raid_parity"]) / p["raid_group"]
    installed_disks = installed_servers = 0
    hw_base = 0.0  # стоимость установленного оборудования (для поддержки)
    years = []
    for t, (_s, end, _avg) in enumerate(_volumes(p), start=1):
        usable_need = end * share * (1 + p["free_reserve"])
        raw_need = usable_need / raid_eff * (1 + p["backup_copies"])
        disks_need = max(math.ceil(raw_need / p["disk_tb"]), p["raid_group"] if share > 0 else 0)
        servers_need = math.ceil(disks_need / p["bays_per_server"]) if disks_need else 0
        disk_price = p["disk_price"] * (1 + p["disk_price_trend"]) ** (t - 1)
        refresh = t > 1 and (t - 1) % p["refresh_years"] == 0
        if refresh:
            installed_disks = installed_servers = 0
            hw_base = 0.0
        failures = installed_disks * p["afr"]
        new_disks = max(0, disks_need - installed_disks)
        new_servers = max(0, servers_need - installed_servers)
        capex_disks = (new_disks + failures) * disk_price
        capex_servers = new_servers * p["server_price"]
        capex_infra = p["infra_capex"] if (t == 1 or refresh) and share > 0 else 0.0
        installed_disks, installed_servers = disks_need, servers_need
        hw_base += new_disks * disk_price + capex_servers + capex_infra
        watts = installed_disks * p["disk_watts"] + installed_servers * p["server_watts"]
        kwh = watts * HOURS_YEAR * p["pue"] / 1000
        tariff = p["electricity_price"] * (1 + p["electricity_growth"]) ** (t - 1)
        opex = {
            "energy": kwh * tariff,
            "space": installed_servers * p["server_units"] * p["rack_unit_month"] * 12,
            "labor": _labor(p, p["onprem_admin_fte"], t) if share > 0 else 0.0,
            "support": p["support_rate"] * hw_base,
            "software": p["software_year"] if share > 0 else 0.0,
        }
        capex = {"disks": capex_disks, "servers": capex_servers, "infra": capex_infra}
        years.append(_year_row(p, t, capex, opex, kwh, extra={
            "disks": installed_disks, "servers": installed_servers, "raw_tb": installed_disks * p["disk_tb"]}))
    return years


def cloud_costs(p, tariff, mode="std", share=1.0, with_fixed=True):
    """Облачное хранилище. mode: std — всё в стандартном классе;
    tiered — горячее/тёплое/холодное в std/cold/ice; ice — всё в ледяном классе."""
    k = p.get("tariff_scale", 1.0)
    hot, cool = p["hot_share"], p["cool_share"]
    cold = max(0.0, 1 - hot - cool)
    if mode == "std":
        mix = {"std": 1.0, "cold": 0.0, "ice": 0.0}
    elif mode == "tiered":
        mix = {"std": hot, "cold": cool, "ice": cold}
    else:
        mix = {"std": 0.0, "cold": 0.0, "ice": 1.0}
    read_share = {"std": p["monthly_read_share"], "cold": p["cool_read_share"], "ice": p["cool_read_share"]}
    if mode == "std":  # в стандартном классе читаются те же горячие данные
        read_share["std"] = p["monthly_read_share"] * hot + p["cool_read_share"] * (1 - hot)
    years = []
    for t, (start, end, avg) in enumerate(_volumes(p), start=1):
        idx = k * (1 + p["cloud_price_growth"]) ** (t - 1)
        avg_gb = avg * share * GB_IN_TB
        new_gb = (end - start) * share * GB_IN_TB
        storage = sum(avg_gb * mix[c] * tariff[f"{c}_gb_month"] for c in mix) * 12 * idx
        backup = avg_gb * p["cloud_backup_ratio"] * tariff["ice_gb_month"] * 12 * idx
        reads_gb_month = sum(avg_gb * mix[c] * read_share[c] for c in mix)
        obj_gb = p["avg_object_mb"] / 1024
        puts = (new_gb * (1 + p["cloud_backup_ratio"])) / obj_gb
        gets = reads_gb_month * 12 / obj_gb
        put_price = sum(mix[c] * tariff[f"put_10k_{c}"] for c in mix)
        get_price = sum(mix[c] * read_share[c] * tariff[f"get_10k_{c}"] for c in mix) / max(
            sum(mix[c] * read_share[c] for c in mix), 1e-9)
        ops = (puts / 1e4 * put_price + gets / 1e4 * get_price) * idx
        egress = max(0.0, reads_gb_month - tariff["egress_free_gb"]) * tariff["egress_gb"] * 12 * idx
        opex = {
            "storage": storage, "backup": backup, "operations": ops, "egress": egress,
            "channel": p["channel_month"] * 12 if with_fixed else 0.0,
            "labor": _labor(p, p["cloud_admin_fte"], t) if with_fixed else 0.0,
        }
        capex = {"migration": p["migration_capex"] if (t == 1 and with_fixed) else 0.0}
        kwh = avg * share * (1 + p["cloud_backup_ratio"]) * p["cloud_kwh_tb_year"]
        years.append(_year_row(p, t, capex, opex, kwh, extra={"avg_tb": avg * share}))
    return years


def _year_row(p, t, capex, opex, kwh, extra=None):
    c, o = sum(capex.values()), sum(opex.values())
    row = {"year": t, "capex": capex, "opex": opex, "capex_total": c, "opex_total": o,
           "total": c + o, "discounted": c / _disc(p, t, True) + o / _disc(p, t), "kwh": kwh}
    row.update(extra or {})
    return row


def _combine(a, b):
    rows = []
    for ra, rb in zip(a, b):
        capex = {**{f"лок_{k}": v for k, v in ra["capex"].items()}, **{f"обл_{k}": v for k, v in rb["capex"].items()}}
        opex = {**{f"лок_{k}": v for k, v in ra["opex"].items()}, **{f"обл_{k}": v for k, v in rb["opex"].items()}}
        rows.append({"year": ra["year"], "capex": capex, "opex": opex,
                     "capex_total": ra["capex_total"] + rb["capex_total"],
                     "opex_total": ra["opex_total"] + rb["opex_total"],
                     "total": ra["total"] + rb["total"],
                     "discounted": ra["discounted"] + rb["discounted"],
                     "kwh": ra["kwh"] + rb["kwh"]})
    return rows


def _summary(p, years):
    vol = _volumes(p)
    tb_years = sum(v[2] for v in vol) or 1
    total = sum(y["total"] for y in years)
    cum, cumulative = 0.0, []
    for y in years:
        cum += y["total"]
        cumulative.append(cum)
    return {
        "years": years,
        "capex": sum(y["capex_total"] for y in years),
        "opex": sum(y["opex_total"] for y in years),
        "total": total,
        "npv": sum(y["discounted"] for y in years),
        "kwh": sum(y["kwh"] for y in years),
        "unit_cost_tb_year": total / tb_years,
        "unit_kwh_tb_year": sum(y["kwh"] for y in years) / tb_years,
        "cumulative": cumulative,
    }


def calculate(params, tariff):
    """Полный расчёт всех вариантов. tariff — словарь цен облака."""
    p = merge_params(params)
    errors = validate_params(p)
    if errors:
        raise ValueError("; ".join(errors))
    results = {
        "onprem": _summary(p, onprem_costs(p)),
        "cloud_std": _summary(p, cloud_costs(p, tariff, "std")),
        "cloud_tiered": _summary(p, cloud_costs(p, tariff, "tiered")),
    }
    hot_cool = p["hot_share"] + p["cool_share"]
    hybrid_local = onprem_costs(p, share=hot_cool)
    q = dict(p, channel_month=p["channel_month"] * 0.5, cloud_admin_fte=p["cloud_admin_fte"] * 0.5)
    hybrid_cloud = cloud_costs(q, tariff, "ice", share=1 - hot_cool)
    results["hybrid"] = _summary(p, _combine(hybrid_local, hybrid_cloud))
    best = min(results, key=lambda k: results[k]["npv"])
    return {
        "params": p,
        "volumes": [{"year": i + 1, "start": s, "end": e, "avg": a} for i, (s, e, a) in enumerate(_volumes(p))],
        "variants": results,
        "best": best,
        "break_even": break_even_year(results["onprem"], results["cloud_tiered"]),
    }


def break_even_year(a, b):
    """Первый год, начиная с которого накопленные затраты варианта a
    не превышают затраты варианта b (None — если не наступает)."""
    for i, (ca, cb) in enumerate(zip(a["cumulative"], b["cumulative"]), start=1):
        if ca <= cb:
            return i
    return None


def npv_only(params, tariff, variant):
    res = calculate(params, tariff)
    return res["variants"][variant]["npv"]


def volume_break_even(params, tariff, a="onprem", b="cloud_tiered", lo=0.5, hi=5000.0):
    """Объём (ТБ), при котором NPV двух вариантов совпадают (метод бисекции)."""
    def diff(v):
        r = calculate(dict(params, volume_tb=v), tariff)["variants"]
        return r[a]["npv"] - r[b]["npv"]
    f_lo, f_hi = diff(lo), diff(hi)
    if f_lo * f_hi > 0:
        return None
    for _ in range(40):
        mid = (lo + hi) / 2
        f_mid = diff(mid)
        if f_lo * f_mid <= 0:
            hi, f_hi = mid, f_mid
        else:
            lo, f_lo = mid, f_mid
    return round((lo + hi) / 2, 2)


def sensitivity(params, tariff, a="onprem", b="cloud_tiered", delta=0.2):
    """Торнадо-анализ: как меняется разница NPV(a) − NPV(b) при ±delta каждого параметра."""
    base_p = merge_params(params)
    base = calculate(base_p, tariff)["variants"]
    base_diff = base[a]["npv"] - base[b]["npv"]
    rows = []
    for key in SENSITIVITY_PARAMS:
        vals = []
        for sign in (-1, 1):
            q = dict(base_p)
            q[key] = base_p[key] * (1 + sign * delta)
            if key in INT_PARAMS:
                q[key] = max(1, round(q[key]))
            try:
                r = calculate(q, tariff)["variants"]
                vals.append(r[a]["npv"] - r[b]["npv"])
            except ValueError:
                vals.append(base_diff)
        title = PARAM_META.get(key, ("Масштаб тарифов облака",))[0]
        rows.append({"param": key, "title": title, "low": vals[0], "high": vals[1],
                     "swing": abs(vals[1] - vals[0])})
    rows.sort(key=lambda r: r["swing"], reverse=True)
    return {"base_diff": base_diff, "rows": rows, "delta": delta}
