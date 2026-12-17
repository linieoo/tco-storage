"""Автотесты: модель TCO, метрики, избыточность, безопасность, резервное копирование."""
import os
import shutil
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.models import Backup, DataObject, DataSource, User
from app.services import tco
from app.services.backup import restore_backup, run_backup, verify_backup
from app.services.inventory import scan_source
from app.services.metrics import ahp_weights, compute_metrics
from app.services.redundancy import base_name, find_duplicates

TARIFF = dict(std_gb_month=2.376, cold_gb_month=1.2672, ice_gb_month=0.6336, put_10k_std=5.692,
              get_10k_std=0.46, put_10k_cold=13.9, get_10k_cold=1.15, put_10k_ice=27.9,
              get_10k_ice=2.3, egress_gb=1.68, egress_free_gb=100)


@pytest.fixture()
def app(tmp_path):
    class Cfg(TestConfig):
        BACKUP_DIR = str(tmp_path / "backups")
        ARCHIVE_DIR = str(tmp_path / "archive")
        RESTORE_DIR = str(tmp_path / "restore")
        FERNET_KEY_FILE = str(tmp_path / "fernet.key")
    application = create_app(Cfg)
    with application.app_context():
        for login, role in (("admin", "admin"), ("aud", "auditor"), ("own", "owner")):
            u = User(login=login, full_name=login, role=role)
            u.set_password("Passw0rd!")
            db.session.add(u)
        db.session.commit()
        yield application


def login(client, name):
    return client.post("/login", data={"login": name, "password": "Passw0rd!"})


# ---------- модель TCO ----------
def test_tco_variants_positive_and_discounting():
    res = tco.calculate({}, TARIFF)
    for v in res["variants"].values():
        assert v["total"] > 0
        assert v["npv"] < v["total"]  # дисконтирование уменьшает сумму
    assert res["best"] in tco.VARIANTS


def test_tco_more_volume_costs_more():
    small = tco.calculate({"volume_tb": 10}, TARIFF)["variants"]
    large = tco.calculate({"volume_tb": 100}, TARIFF)["variants"]
    for k in small:
        assert large[k]["npv"] > small[k]["npv"]


def test_cleanup_reduces_cost():
    a = tco.calculate({"cleanup_share": 0.0}, TARIFF)["variants"]["cloud_std"]["npv"]
    b = tco.calculate({"cleanup_share": 0.3}, TARIFF)["variants"]["cloud_std"]["npv"]
    assert b < a


def test_volume_break_even_is_consistent():
    v = tco.volume_break_even({}, TARIFF)
    assert v is not None
    lo = tco.calculate({"volume_tb": v * 0.8}, TARIFF)["variants"]
    hi = tco.calculate({"volume_tb": v * 1.2}, TARIFF)["variants"]
    assert lo["onprem"]["npv"] > lo["cloud_tiered"]["npv"]
    assert hi["onprem"]["npv"] < hi["cloud_tiered"]["npv"]


def test_invalid_params_rejected():
    with pytest.raises(ValueError):
        tco.calculate({"hot_share": 0.8, "cool_share": 0.5}, TARIFF)


# ---------- метрики ----------
def test_ahp_consistent():
    r = ahp_weights()
    assert abs(sum(r["weights"].values()) - 1) < 1e-9
    assert r["cr"] < 0.1


def test_base_name_versions():
    assert base_name("Смета_v3.xlsx") == base_name("смета (1).xlsx") == "смета.xlsx"
    assert base_name("отчёт - копия.docx") == "отчёт.docx"


def test_duplicates_and_index(app):
    now = datetime.now()
    objs = []
    for i, sha in enumerate(["a" * 64, "a" * 64, "b" * 64]):
        o = DataObject(name=f"f{i}.pdf", ext=".pdf", category="Документы", department="X", owner="X",
                       size_bytes=1000, sha256=sha, created_at=now - timedelta(days=10),
                       modified_at=now - timedelta(days=10), accessed_at=now - timedelta(days=5 + 500 * (i == 2)))
        db.session.add(o)
        objs.append(o)
    db.session.commit()
    dups = find_duplicates(objs)
    assert len(dups) == 1 and dups[0]["excess_bytes"] == 1000
    m = compute_metrics(objs)
    assert 0 <= m["index"] <= 100
    assert m["redundancy"]["duplicate_share"] == pytest.approx(1 / 3)


# ---------- безопасность ----------
def test_password_hashed_with_salt(app):
    u = db.session.query(User).filter_by(login="admin").first()
    assert "Passw0rd!" not in u.password_hash and u.password_hash.startswith("scrypt:")
    u2 = User(login="x", full_name="x")
    u2.set_password("Passw0rd!")
    assert u2.password_hash != u.password_hash  # разная соль


def test_contact_encrypted(app):
    u = db.session.query(User).filter_by(login="admin").first()
    u.contact = "admin@example.org"
    db.session.commit()
    assert "example" not in u.contact_enc and u.contact == "admin@example.org"


def test_anonymous_redirected_and_roles(app):
    c = app.test_client()
    assert c.get("/objects/").status_code == 302
    login(c, "aud")
    assert c.get("/audit/").status_code == 200
    assert c.get("/backups/").status_code == 403
    assert c.post("/objects/new", data={"name": "x.pdf", "size_mb": "1"}).status_code == 403


def test_login_rate_limit(app):
    c = app.test_client()
    for _ in range(5):
        c.post("/login", data={"login": "own", "password": "bad"})
    r = c.post("/login", data={"login": "own", "password": "Passw0rd!"})
    assert r.status_code == 429


def test_xss_escaped(app):
    c = app.test_client()
    login(c, "admin")
    payload = '<img src=x onerror="alert(1)">.pdf'
    r = c.post("/objects/new", data={"name": payload, "size_mb": "1", "category": "Документы"})
    assert r.status_code == 302
    page = c.get("/objects/?q=onerror").get_data(as_text=True)
    assert payload not in page and "&lt;img src=x onerror=" in page


def test_sql_injection_in_search(app):
    c = app.test_client()
    login(c, "admin")
    r = c.get("/objects/?q=%27%20OR%201%3D1%20--")
    assert r.status_code == 200 and "ничего не найдено" in r.get_data(as_text=True)


def test_bad_input_does_not_crash(app):
    c = app.test_client()
    login(c, "admin")
    r = c.post("/objects/new", data={"name": "", "size_mb": "абв"})
    assert r.status_code == 400
    assert c.get("/objects/?min_mb=abc&accessed_before=31.31.2020").status_code == 200
    assert c.get("/no/such/page").status_code == 404


# ---------- инвентаризация и резервное копирование ----------
def test_scan_backup_restore_cycle(app, tmp_path):
    src_dir = tmp_path / "src" / "Отдел"
    src_dir.mkdir(parents=True)
    (src_dir / "a.txt").write_text("первый файл " * 100, encoding="utf-8")
    (src_dir / "b.txt").write_text("второй файл", encoding="utf-8")
    shutil.copy(src_dir / "a.txt", src_dir / "a_copy.txt")
    old = (datetime.now() - timedelta(days=800)).timestamp()
    os.utime(src_dir / "b.txt", (old, old))

    s = DataSource(name="test", dept_from_path=True)
    s.location = str(tmp_path / "src")
    db.session.add(s)
    db.session.commit()
    stats = scan_source(s)
    assert stats["files"] == 3
    b_obj = DataObject.query.filter_by(name="b.txt").first()
    assert (datetime.now() - b_obj.accessed_at).days >= 799  # atime не испорчен чтением

    full = run_backup(s, "full")
    assert full.files_stored == 3
    (src_dir / "c.txt").write_text("новый", encoding="utf-8")
    inc = run_backup(s, "incremental")
    assert inc.files_stored == 1 and inc.files_total == 4
    ok, problems = verify_backup(inc)
    assert ok, problems
    res = restore_backup(inc)
    restored = Path(res["path"])
    assert res["restored"] == 4 and not res["mismatched"]
    assert (restored / "Отдел" / "a.txt").read_text(encoding="utf-8").startswith("первый")

    # порча тела копии обнаруживается проверкой целостности
    body = Path(full.path) / "data" / "Отдел" / "a.txt"
    body.write_text("испорчено", encoding="utf-8")
    ok, problems = verify_backup(db.session.get(Backup, full.id))
    assert not ok and any("SHA-256" in p for p in problems)
