"""Генератор демонстрационного файлового ресурса условного проектного бюро.

Создаёт дерево каталогов подразделений с файлами разных типов. Размеры
файлов уменьшены относительно реальных: для анализа важна структура данных
(доли дубликатов, версий, тёмных данных), а пересчёт на фактический объём
организации система выполняет по объёму, заданному в сценарии TCO.
Моделируются: полные дубликаты, версии документов, резервные копии в рабочих
папках, «тёмные» данные (давние даты обращения), временные и пустые файлы,
файлы неизвестных типов и с датой изменения в будущем.

Запуск:  python scripts/make_demo_source.py demo_source --seed 42
"""
import argparse
import math
import os
import random
import shutil
from datetime import datetime, timedelta
from pathlib import Path

WORDS = ("проект смета расчёт нагрузка фундамент перекрытие колонна балка узел лист чертёж раздел "
         "договор акт счёт оплата сотрудник отпуск приказ заявка поставка материал бетон арматура "
         "кабель освещение вентиляция отопление водоснабжение согласование экспертиза замечание "
         "ведомость спецификация объём стоимость график этап заказчик подрядчик").split()

DEPARTMENTS = {
    "Проектный_отдел": {"Чертежи и модели": 260, "Документы": 220, "Таблицы": 90, "Изображения": 160, "Архивы": 25},
    "Сметный_отдел": {"Таблицы": 260, "Документы": 120, "Архивы": 10},
    "Бухгалтерия": {"Таблицы": 200, "Документы": 180, "Базы данных": 8, "Архивы": 12},
    "Отдел_кадров": {"Документы": 170, "Таблицы": 40, "Изображения": 60},
    "Маркетинг": {"Изображения": 190, "Видео": 14, "Презентации": 45, "Документы": 50},
    "ИТ_отдел": {"Логи": 120, "Базы данных": 10, "Архивы": 20, "Документы": 30},
    "Общая_папка": {"Документы": 90, "Изображения": 70, "Презентации": 20, "Видео": 6},
}
EXT = {
    "Документы": [".docx", ".pdf", ".txt", ".doc"], "Таблицы": [".xlsx", ".csv", ".xls"],
    "Презентации": [".pptx"], "Чертежи и модели": [".dwg", ".ifc", ".dxf"],
    "Изображения": [".jpg", ".png", ".tif"], "Видео": [".mp4", ".mov"],
    "Архивы": [".zip", ".7z"], "Логи": [".log"], "Базы данных": [".bak", ".sqlite"],
}
SIZE_KB = {  # (min, max) в КБ
    "Документы": (4, 180), "Таблицы": (3, 240), "Презентации": (80, 1200),
    "Чертежи и модели": (60, 1800), "Изображения": (30, 900), "Видео": (1200, 6000),
    "Архивы": (400, 3200), "Логи": (8, 600), "Базы данных": (600, 2800),
}
COMPRESSIBLE = {"Документы", "Таблицы", "Логи", "Базы данных"}
SUBDIRS = {"Проектный_отдел": ["ЖК_Северный", "Школа_на_1100_мест", "Склад_Логистик", "Поликлиника", "Архив_проектов"],
           "Сметный_отдел": ["2022", "2023", "2024", "2025", "2026"],
           "Бухгалтерия": ["Отчётность", "Первичка", "Банк", "Зарплата"],
           "Отдел_кадров": ["Приказы", "Личные_дела", "Отпуска"],
           "Маркетинг": ["Фото_объектов", "Буклеты", "Видео", "Выставки"],
           "ИТ_отдел": ["logs", "backup", "Скрипты"],
           "Общая_папка": ["Разное", "Обмен", "Сканы"]}


def text_bytes(rng, size):
    out, n = [], 0
    while n < size:
        line = " ".join(rng.choice(WORDS) for _ in range(rng.randint(6, 14))) + f" {rng.randint(1, 99999)}\n"
        out.append(line)
        n += len(line.encode())
    return "".join(out).encode()[:size]


def make_content(rng, category):
    lo, hi = SIZE_KB[category]
    # логарифмически равномерное распределение в пределах [lo, hi]
    kb = math.exp(rng.uniform(math.log(lo), math.log(hi)))
    size = int(kb * 1024)
    if category in COMPRESSIBLE:
        return text_bytes(rng, size)
    return rng.randbytes(size)


def stamp(path, today, rng, created_days, access_days):
    mtime = today - timedelta(days=created_days, seconds=rng.randint(0, 86000))
    atime = today - timedelta(days=access_days, seconds=rng.randint(0, 86000))
    if atime < mtime:
        atime = mtime
    os.utime(path, (atime.timestamp(), mtime.timestamp()))


def age_days(rng):
    """Возраст файла: больше свежих файлов (рост объёма), хвост до 9 лет."""
    r = rng.random()
    if r < 0.30:
        return rng.randint(1, 365)
    if r < 0.55:
        return rng.randint(366, 730)
    if r < 0.75:
        return rng.randint(731, 1460)
    return rng.randint(1461, 3300)


def access_lag(rng, age):
    """Сколько дней назад было последнее обращение (не раньше изменения)."""
    r = rng.random()
    if r < 0.30:
        return rng.randint(0, min(age, 89))
    if r < 0.50:
        return rng.randint(min(age, 90), max(min(age, 364), min(age, 90)))
    return age if rng.random() < 0.6 else rng.randint(min(age, 365), age)


def generate(root: Path, seed=42):
    rng = random.Random(seed)
    today = datetime.now()
    if root.exists():
        shutil.rmtree(root)
    created = []
    for dept, cats in DEPARTMENTS.items():
        for cat, count in cats.items():
            for i in range(count):
                sub = rng.choice(SUBDIRS[dept])
                ext = rng.choice(EXT[cat])
                stem = f"{rng.choice(WORDS)}_{rng.choice(WORDS)}_{i:04d}"
                path = root / dept / sub / f"{stem}{ext}"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(make_content(rng, cat))
                age = age_days(rng)
                stamp(path, today, rng, age, access_lag(rng, age))
                created.append((path, cat, age))

    # версии документов: _v1, _v2, _final с разным содержимым
    docs = [c for c in created if c[1] in ("Документы", "Таблицы", "Чертежи и модели")]
    for path, cat, age in rng.sample(docs, 140):
        for j, suffix in enumerate(rng.choice([["_v1", "_v2"], ["_v2", "_final"], ["_v1", "_v2", "_v3"], [" (1)"], ["_old"]])):
            vpath = path.with_name(path.stem + suffix + path.suffix)
            vpath.write_bytes(make_content(rng, cat))
            vage = age + (j + 1) * rng.randint(20, 120)
            stamp(vpath, today, rng, vage, vage)

    # полные дубликаты: копии в общую папку, «на всякий случай», рабочие столы
    for path, cat, age in rng.sample(created, 260):
        target_dir = root / rng.choice(["Общая_папка/Обмен", "Общая_папка/Разное", path.parent.relative_to(root).as_posix(),
                                        "ИТ_отдел/backup", "Проектный_отдел/Архив_проектов"])
        target_dir.mkdir(parents=True, exist_ok=True)
        name = path.name if target_dir != path.parent else path.stem + " - копия" + path.suffix
        dest = target_dir / name
        if dest.exists():
            dest = target_dir / (path.stem + f"_copy{rng.randint(1, 9)}" + path.suffix)
        shutil.copyfile(path, dest)
        cage = rng.randint(0, age)
        stamp(dest, today, rng, cage, cage if rng.random() < 0.7 else rng.randint(0, cage))

    # резервные выгрузки в рабочих папках
    for k in range(12):
        p = root / "ИТ_отдел" / "backup" / f"db_backup_{2019 + k // 2}_{k:02d}.bak"
        p.write_bytes(make_content(rng, "Базы данных"))
        a = 3300 - k * 230
        stamp(p, today, rng, a, a)

    # проблемы качества: временные, пустые, неизвестные типы, файлы без подразделения, даты в будущем
    for k in range(15):
        p = root / rng.choice(list(DEPARTMENTS)) / f"~$документ_{k}.docx"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(rng.randbytes(162))
        stamp(p, today, rng, rng.randint(10, 900), rng.randint(5, 10))
    for k in range(12):
        p = root / rng.choice(list(DEPARTMENTS)) / f"пустой_{k}.txt"
        p.write_bytes(b"")
        stamp(p, today, rng, rng.randint(10, 2000), rng.randint(10, 2000))
    for k in range(18):
        p = root / rng.choice(list(DEPARTMENTS)) / f"данные_{k}.{rng.choice(['dat', 'tmp', 'xyz', 'bin'])}"
        p.write_bytes(rng.randbytes(rng.randint(4000, 80000)))
        stamp(p, today, rng, rng.randint(30, 2500), rng.randint(30, 2500))
    for k in range(10):
        p = root / f"без_папки_{k}.pdf"
        p.write_bytes(rng.randbytes(rng.randint(10000, 60000)))
        stamp(p, today, rng, rng.randint(100, 1500), rng.randint(100, 1500))
    for k in range(4):
        p = root / "Сметный_отдел" / "2026" / f"смета_будущее_{k}.xlsx"
        p.write_bytes(text_bytes(rng, 6000))
        future = today + timedelta(days=200 + k * 30)
        os.utime(p, (future.timestamp(), future.timestamp()))

    files = list(root.rglob("*"))
    total = sum(f.stat().st_size for f in files if f.is_file())
    return sum(1 for f in files if f.is_file()), total


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("target", nargs="?", default="demo_source")
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()
    n, total = generate(Path(args.target), args.seed)
    print(f"Создано файлов: {n}, общий объём: {total / 1024 ** 2:.1f} МБ в {args.target}")
