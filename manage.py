"""Служебные команды.

    python manage.py init-demo   — создать БД, демо-пользователей, тарифы, правила, базовый сценарий
    python manage.py create-admin LOGIN — создать администратора (пароль запрашивается)
    python manage.py run         — запустить веб-сервер разработки на http://127.0.0.1:5000
"""
import getpass
import sys
from pathlib import Path

from app import create_app
from app.extensions import db
from app.models import CloudTariff, DataSource, RetentionRule, TcoScenario, User
from app.services.tco import DEFAULT_PARAMS

DEMO_USERS = [
    ("admin", "Администратор Хранилища", "admin", "ИТ_отдел", "Admin2026!"),
    ("steward", "Стюард Данных", "steward", "ИТ_отдел", "Steward2026!"),
    ("owner", "Владелец Проектного отдела", "owner", "Проектный_отдел", "Owner2026!"),
    ("auditor", "Внутренний Аудитор", "auditor", "", "Auditor2026!"),
]

TARIFFS = [
    dict(provider="Yandex Object Storage", std_gb_month=2.376, cold_gb_month=1.2672, ice_gb_month=0.6336,
         put_10k_std=5.692, get_10k_std=0.46, put_10k_cold=13.9, get_10k_cold=1.15,
         put_10k_ice=27.9, get_10k_ice=2.3, egress_gb=1.68, egress_free_gb=100,
         source_note="yandex.cloud/ru/docs/storage/pricing, регион Россия, с НДС"),
    dict(provider="Selectel S3", std_gb_month=2.56, cold_gb_month=1.25, ice_gb_month=0.89,
         put_10k_std=5.0, get_10k_std=0.4, put_10k_cold=12.0, get_10k_cold=1.0,
         put_10k_ice=25.0, get_10k_ice=2.0, egress_gb=1.5, egress_free_gb=0,
         source_note="стартовые ставки хранения selectel.ru; операции и трафик — оценка"),
]

RULES = [
    ("Логи", 365, 90, "журналы приложений: оперативный анализ — 3 месяца"),
    ("Базы данных", 1095, 180, "резервные выгрузки БД: 3 года"),
    ("Документы", 1825, 730, "внутренние документы: 5 лет"),
    ("Таблицы", 1825, 730, "первичные учётные документы: не менее 5 лет (402-ФЗ, ст. 29)"),
    ("Чертежи и модели", 3650, 1095, "проектная документация: 10 лет"),
    ("Изображения", 1825, 365, "фото объектов и сканы"),
    ("Видео", 1095, 365, "маркетинговые материалы"),
    ("Архивы", 1825, 365, "упакованные выгрузки"),
    ("Презентации", 1825, 365, "маркетинг и отчёты"),
]


def init_demo(app):
    with app.app_context():
        db.create_all()
        for login, name, role, dept, pwd in DEMO_USERS:
            if not User.query.filter_by(login=login).first():
                u = User(login=login, full_name=name, role=role, department=dept)
                u.set_password(pwd)
                u.contact = f"{login}@example.org"
                db.session.add(u)
        if not CloudTariff.query.first():
            for t in TARIFFS:
                db.session.add(CloudTariff(**t))
        for cat, keep, arch, desc in RULES:
            if not RetentionRule.query.filter_by(category=cat).first():
                db.session.add(RetentionRule(category=cat, retention_days=keep, archive_after_days=arch,
                                             description=desc))
        db.session.commit()
        if not TcoScenario.query.first():
            t = CloudTariff.query.first()
            base = TcoScenario(name="Проектное бюро, 40 ТБ, 5 лет", is_base=True, tariff_id=t.id,
                               description="Базовый сценарий: исходные удельные показатели")
            base.params = DEFAULT_PARAMS
            db.session.add(base)
        demo = Path(__file__).parent / "demo_source"
        if demo.exists() and not DataSource.query.first():
            src = DataSource(name="Файловый сервер проектного бюро", dept_from_path=True)
            src.location = str(demo.resolve())
            db.session.add(src)
        db.session.commit()
        print("Демонстрационные данные созданы. Учётные записи:")
        for login, _n, role, _d, pwd in DEMO_USERS:
            print(f"  {login:8s} / {pwd:13s} ({role})")


def create_admin(app, login):
    with app.app_context():
        if User.query.filter_by(login=login).first():
            sys.exit("Пользователь уже существует")
        pwd = getpass.getpass("Пароль: ")
        u = User(login=login, full_name=login, role="admin")
        u.set_password(pwd)
        db.session.add(u)
        db.session.commit()
        print("Администратор создан")


if __name__ == "__main__":
    application = create_app()
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "init-demo":
        init_demo(application)
    elif cmd == "create-admin" and len(sys.argv) > 2:
        create_admin(application, sys.argv[2])
    elif cmd == "run":
        application.run(host="127.0.0.1", port=5000, debug=False)
    else:
        print(__doc__)
