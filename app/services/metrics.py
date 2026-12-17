"""Метрики экологичности (токсичности) данных и интегральный индекс.

Группы метрик: объёмные, избыточности, актуальности, качества.
Каждая группа сводится к частному показателю токсичности T ∈ [0; 1],
интегральный индекс экологичности E = 100 · (1 − Σ wᵢ·Tᵢ).
Веса wᵢ получены методом анализа иерархий (МАИ, Т. Саати).
"""
import math
from collections import defaultdict
from datetime import datetime, timedelta
from statistics import quantiles

from ..models import RetentionRule, get_setting
from .redundancy import redundancy_report

CRITERIA = ["redundancy", "actuality", "quality", "volume"]
CRITERIA_TITLES = {
    "redundancy": "Избыточность",
    "actuality": "Актуальность",
    "quality": "Качество",
    "volume": "Объём и рост",
}
# Матрица парных сравнений (шкала Саати 1–9), порядок как в CRITERIA
AHP_MATRIX = [
    [1, 1, 2, 3],
    [1, 1, 2, 2],
    [1 / 2, 1 / 2, 1, 2],
    [1 / 3, 1 / 2, 1 / 2, 1],
]
RANDOM_INDEX = {1: 0, 2: 0, 3: 0.58, 4: 0.90, 5: 1.12, 6: 1.24, 7: 1.32}


def ahp_weights(matrix=AHP_MATRIX):
    """Веса по среднему геометрическому строк, λmax, индекс и отношение согласованности."""
    n = len(matrix)
    geo = [math.prod(row) ** (1 / n) for row in matrix]
    s = sum(geo)
    w = [g / s for g in geo]
    aw = [sum(matrix[i][j] * w[j] for j in range(n)) for i in range(n)]
    lam = sum(aw[i] / w[i] for i in range(n)) / n
    ci = (lam - n) / (n - 1)
    cr = ci / RANDOM_INDEX[n] if RANDOM_INDEX[n] else 0
    return {"weights": dict(zip(CRITERIA, w)), "lambda_max": lam, "ci": ci, "cr": cr}


WEIGHTS = ahp_weights()["weights"]

TEMP_MARKERS = ("~$", ".tmp", ".~lock")


def _bytes_share(objs, total):
    return sum(o.size_bytes for o in objs) / total if total else 0.0


def quality_issues(objects, iqr_k=None, today=None):
    """Проверка записей метаданных по правилам предметной области."""
    iqr_k = iqr_k if iqr_k is not None else get_setting("anomaly_iqr_k")
    today = today or datetime.now()
    by_cat = defaultdict(list)
    for o in objects:
        if o.size_bytes > 0:
            by_cat[o.category].append(math.log10(o.size_bytes))
    bounds = {}
    for cat, vals in by_cat.items():
        if len(vals) >= 8:
            q1, _q2, q3 = quantiles(vals, n=4)
            bounds[cat] = (q1 - iqr_k * (q3 - q1), q3 + iqr_k * (q3 - q1))
    sha_ext = defaultdict(set)
    for o in objects:
        if o.sha256:
            sha_ext[o.sha256].add(o.ext)
    issues = {}
    for o in objects:
        found = []
        # 1. незаполненные обязательные поля
        if not o.owner:
            found.append(("missing", "не указан владелец"))
        if not o.department:
            found.append(("missing", "не указано подразделение"))
        if not o.sha256:
            found.append(("missing", "нет контрольной суммы"))
        # 2. верификация по правилам предметной области
        if o.size_bytes == 0:
            found.append(("invalid", "пустой файл"))
        if o.category == "Прочее":
            found.append(("invalid", "неизвестный тип файла"))
        if any(m in o.name.lower() for m in TEMP_MARKERS):
            found.append(("invalid", "временный файл"))
        if len(o.rel_path) > 200:
            found.append(("invalid", "слишком длинный путь"))
        # 3. противоречивые и аномальные значения
        if o.created_at and o.modified_at and o.created_at > o.modified_at:
            found.append(("conflict", "создан позже, чем изменён"))
        if o.modified_at and o.modified_at > today + timedelta(days=1):
            found.append(("conflict", "дата изменения в будущем"))
        if o.sha256 and len(sha_ext[o.sha256]) > 1:
            found.append(("conflict", "одинаковое содержимое с разными расширениями"))
        b = bounds.get(o.category)
        if b and o.size_bytes > 0:
            lv = math.log10(o.size_bytes)
            if lv < b[0] or lv > b[1]:
                found.append(("conflict", "аномальный размер для своей категории"))
        if found:
            issues[o.id] = found
    return issues


def expired_objects(objects, today=None):
    today = today or datetime.now()
    rules = {r.category: r for r in RetentionRule.query.all()}
    out = []
    for o in objects:
        r = rules.get(o.category)
        ref = o.modified_at or o.created_at
        if r and ref and ref + timedelta(days=r.retention_days) < today:
            out.append(o)
    return out


def growth_series(objects, months=36, today=None):
    """Накопленный объём по месяцам (по дате создания) за последние months месяцев."""
    today = today or datetime.now()
    first = (today.replace(day=1) - timedelta(days=31 * (months - 1))).replace(day=1)
    labels, values = [], []
    cur = first
    while cur <= today:
        nxt = (cur + timedelta(days=32)).replace(day=1)
        vol = sum(o.size_bytes for o in objects if (o.created_at or today) < nxt)
        labels.append(cur.strftime("%m.%Y"))
        values.append(vol)
        cur = nxt
    return labels, values


def compute_metrics(objects, today=None, dark_days=None, history=None):
    """objects — объекты в активном хранении; history — все когда-либо
    зарегистрированные объекты (включая архивированные и удалённые): по ним
    считается темп прироста, чтобы очистка не искажала оценку притока данных."""
    today = today or datetime.now()
    hist = history if history is not None else objects
    n = len(objects)
    total = sum(o.size_bytes for o in objects)
    red = redundancy_report(objects, dark_days)

    # --- объёмные метрики ---
    by_cat, by_dept = defaultdict(lambda: [0, 0]), defaultdict(lambda: [0, 0])
    for o in objects:
        by_cat[o.category][0] += o.size_bytes
        by_cat[o.category][1] += 1
        by_dept[o.department or "не указано"][0] += o.size_bytes
        by_dept[o.department or "не указано"][1] += 1
    year_ago = today - timedelta(days=365)
    new_bytes = sum(o.size_bytes for o in hist if o.created_at and o.created_at >= year_ago)
    old_bytes = sum(o.size_bytes for o in hist) - new_bytes
    growth = new_bytes / old_bytes if old_bytes else 0.0
    g_crit = get_setting("growth_critical")
    labels, series = growth_series(objects, today=today)

    # --- избыточность ---
    backup_objs = [o for o in objects if o.is_backup_copy and o.id not in red["dup_ids"]]
    dup_share = red["duplicate_bytes"] / total if total else 0
    ver_share = red["version_bytes"] / total if total else 0
    backup_share = _bytes_share(backup_objs, total)
    weighted = sum(o.size_bytes * (o.compress_ratio or 1) for o in objects)
    compress_k = weighted / total if total else 1.0

    # --- актуальность ---
    dark_ids = red["dark_ids"]
    expired = expired_objects(objects, today)
    expired_ids = {o.id for o in expired}
    stale_bytes = sum(o.size_bytes for o in objects if o.id in dark_ids or o.id in expired_ids)
    ages = [(today - (o.modified_at or today)).days for o in objects]
    hot_days = get_setting("hot_days")
    hot_b = sum(o.size_bytes for o in objects
                if (today - (o.accessed_at or today)).days <= hot_days)
    cool_b = sum(o.size_bytes for o in objects
                 if hot_days < (today - (o.accessed_at or today)).days and o.id not in dark_ids)

    # --- качество ---
    issues = quality_issues(objects, today=today)
    kinds = defaultdict(int)
    for found in issues.values():
        for kind in {k for k, _ in found}:
            kinds[kind] += 1

    t = {
        "redundancy": min(1.0, dup_share + ver_share + 0.5 * backup_share),
        "actuality": stale_bytes / total if total else 0.0,
        "quality": len(issues) / n if n else 0.0,
        "volume": min(1.0, growth / g_crit) if g_crit else 0.0,
    }
    index = 100 * (1 - sum(WEIGHTS[k] * t[k] for k in CRITERIA))
    return {
        "objects": n, "total_bytes": total,
        "volume": {
            "by_category": sorted(([k, v[0], v[1]] for k, v in by_cat.items()), key=lambda r: -r[1]),
            "by_department": sorted(([k, v[0], v[1]] for k, v in by_dept.items()), key=lambda r: -r[1]),
            "growth_rate": growth, "new_bytes_year": new_bytes,
            "series_labels": labels, "series_values": series,
        },
        "redundancy": {
            "duplicate_share": dup_share, "duplicate_files": red["duplicate_files"],
            "duplicate_groups": len(red["duplicates"]),
            "version_share": ver_share, "version_files": red["version_files"],
            "backup_share": backup_share, "backup_files": len(backup_objs),
            "compress_k": compress_k, "compress_saving": 1 - compress_k,
        },
        "actuality": {
            "dark_share": red["dark_bytes"] / total if total else 0, "dark_files": red["dark_files"],
            "expired_share": _bytes_share(expired, total), "expired_files": len(expired),
            "stale_share": t["actuality"],
            "avg_age_days": sum(ages) / n if n else 0, "max_age_days": max(ages) if ages else 0,
            "hot_share": hot_b / total if total else 0, "cool_share": cool_b / total if total else 0,
        },
        "quality": {
            "bad_share": t["quality"], "bad_records": len(issues),
            "missing_share": kinds["missing"] / n if n else 0,
            "invalid_share": kinds["invalid"] / n if n else 0,
            "conflict_share": kinds["conflict"] / n if n else 0,
        },
        "toxicity": t, "weights": WEIGHTS, "index": index,
        "_red": red, "_issues": issues, "_expired_ids": expired_ids,
    }


def index_class(index):
    if index >= 75:
        return "good", "высокая экологичность"
    if index >= 55:
        return "mid", "умеренная токсичность"
    return "bad", "высокая токсичность"


def recommendations(objects, metrics, unit_costs=None, scale=1.0, today=None, history=None):
    """Практические рекомендации и прогноз эффекта.

    unit_costs — удельные показатели из базового сценария TCO:
      {"onprem": ₽/ТБ·год, "cloud": ₽/ТБ·год, "kwh": кВт·ч/ТБ·год, "ice": ₽/ТБ·год}.
    scale — коэффициент пересчёта объёма выборки в объём организации (ТБ на 1 ТБ выборки).
    """
    red = metrics["_red"]
    issues = metrics["_issues"]
    total = metrics["total_bytes"] or 1
    plans = [
        ("dup", "Удалить подтверждённые полные дубликаты",
         "Оставить по одному экземпляру в каждой группе совпадающих SHA-256.", red["dup_ids"], "delete"),
        ("ver", "Перенести устаревшие версии в архив",
         "Хранить в рабочей зоне только последнюю версию документа.", red["ver_ids"], "archive"),
        ("dark", "Архивировать тёмные данные",
         "Объекты без обращений дольше порога переносятся в ледяной класс или на ленту.",
         red["dark_ids"] - red["dup_ids"] - red["ver_ids"], "archive"),
        ("exp", "Удалить данные с истёкшим сроком хранения",
         "Исполнить правила retention после подтверждения администратором.",
         metrics["_expired_ids"] - red["dup_ids"], "delete"),
        ("qual", "Исправить метаданные",
         "Заполнить владельца и подразделение, удалить временные и пустые файлы.",
         set(issues), "fix"),
    ]
    out, removed = [], set()
    for code, title, how, ids, kind in plans:
        ids = set(ids) - removed
        freed = sum(o.size_bytes for o in objects if o.id in ids) if kind != "fix" else 0
        removed |= ids if kind != "fix" else set()
        remaining = [o for o in objects if o.id not in removed]
        if kind == "fix":
            # после исправления метаданных частный показатель качества обнуляется
            tox = dict(compute_metrics(remaining, today=today, history=history)["toxicity"], quality=0.0)
            new_index = 100 * (1 - sum(WEIGHTS[k] * tox[k] for k in CRITERIA))
        else:
            new_index = compute_metrics(remaining, today=today, history=history)["index"] if remaining else 100.0
        tb = freed / 1024 ** 4 * scale
        effect = {}
        if unit_costs and kind != "fix":
            keep_cost = unit_costs["ice"] if kind == "archive" else 0.0
            effect = {
                "onprem_rub_year": tb * (unit_costs["onprem"] - keep_cost),
                "cloud_rub_year": tb * (unit_costs["cloud"] - keep_cost),
                "kwh_year": tb * unit_costs["kwh"],
            }
        out.append({"code": code, "title": title, "how": how, "objects": len(ids),
                    "freed_bytes": freed, "freed_share": freed / total, "freed_tb_org": tb,
                    "index_after": new_index, "effect": effect, "kind": kind})
    return out
