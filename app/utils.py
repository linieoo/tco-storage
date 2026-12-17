"""Вспомогательные функции: форматирование, разбор чисел из форм."""
from datetime import datetime

from markupsafe import Markup


def human_bytes(n):
    if n is None:
        return "—"
    n = float(n)
    for unit in ("Б", "КБ", "МБ", "ГБ", "ТБ", "ПБ"):
        if abs(n) < 1024 or unit == "ПБ":
            return f"{n:,.0f} {unit}".replace(",", " ") if unit == "Б" else f"{n:,.2f} {unit}".replace(",", " ").replace(".", ",")
        n /= 1024


def money(x, digits=0):
    if x is None:
        return "—"
    s = f"{x:,.{digits}f}".replace(",", " ").replace(".", ",")
    return Markup(s.replace(" ", "&nbsp;") + "&nbsp;₽")


def num(x, digits=2):
    if x is None:
        return "—"
    return f"{x:,.{digits}f}".replace(",", " ").replace(".", ",")


def pct(x, digits=1):
    if x is None:
        return "—"
    return f"{x * 100:.{digits}f} %".replace(".", ",")


def dt(value, fmt="%d.%m.%Y %H:%M"):
    if not value:
        return "—"
    if isinstance(value, str):
        return value
    return value.strftime(fmt)


def register_filters(app):
    app.jinja_env.filters.update(bytes=human_bytes, money=money, num=num, pct=pct, dt=dt)


class FormError(ValueError):
    """Ошибка проверки введённых пользователем данных."""


def parse_float(form, name, title, min_value=None, max_value=None, default=None):
    raw = (form.get(name) or "").strip().replace(",", ".").replace(" ", "")
    if raw == "":
        if default is not None:
            return default
        raise FormError(f"Поле «{title}» не заполнено.")
    try:
        value = float(raw)
    except ValueError:
        raise FormError(f"Поле «{title}»: «{form.get(name)}» не является числом.")
    if value != value or value in (float("inf"), float("-inf")):
        raise FormError(f"Поле «{title}»: недопустимое значение.")
    if min_value is not None and value < min_value:
        raise FormError(f"Поле «{title}» не может быть меньше {min_value}.")
    if max_value is not None and value > max_value:
        raise FormError(f"Поле «{title}» не может быть больше {max_value}.")
    return value


def parse_int(form, name, title, min_value=None, max_value=None, default=None):
    value = parse_float(form, name, title, min_value, max_value, default)
    if int(value) != value:
        raise FormError(f"Поле «{title}» должно быть целым числом.")
    return int(value)


def parse_date(raw, title):
    raw = (raw or "").strip()
    if not raw:
        return None
    for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            pass
    raise FormError(f"Поле «{title}»: дата должна быть в формате ДД.ММ.ГГГГ.")
