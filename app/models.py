"""ORM-модели (SQLAlchemy). Запросы строятся через ORM, поэтому
параметры всегда передаются в СУБД отдельно от текста SQL."""
import json
from datetime import datetime

from flask_login import UserMixin
from werkzeug.security import check_password_hash, generate_password_hash

from .extensions import db
from .security import ROLE_OWNER, ROLE_TITLES, FieldCipher


def now():
    return datetime.now().replace(microsecond=0)


class User(UserMixin, db.Model):
    __tablename__ = "users"
    id = db.Column(db.Integer, primary_key=True)
    login = db.Column(db.String(64), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(256), nullable=False)
    full_name = db.Column(db.String(128), nullable=False)
    department = db.Column(db.String(64), default="")
    role = db.Column(db.String(16), nullable=False, default=ROLE_OWNER)
    contact_enc = db.Column(db.Text, default="")  # e-mail/телефон в зашифрованном виде
    active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=now)
    last_login = db.Column(db.DateTime)

    def set_password(self, password):
        # scrypt с индивидуальной солью (формат werkzeug: метод$соль$хеш)
        self.password_hash = generate_password_hash(password, method="scrypt")

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    @property
    def is_active(self):
        return bool(self.active)

    @property
    def role_title(self):
        return ROLE_TITLES.get(self.role, self.role)

    @property
    def contact(self):
        return FieldCipher.decrypt(self.contact_enc)

    @contact.setter
    def contact(self, value):
        self.contact_enc = FieldCipher.encrypt(value or "")


class DataSource(db.Model):
    __tablename__ = "data_sources"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(128), nullable=False)
    kind = db.Column(db.String(16), default="directory")
    location_enc = db.Column(db.Text, nullable=False)  # путь хранится зашифрованным
    dept_from_path = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=now)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    last_scan_at = db.Column(db.DateTime)
    last_scan_files = db.Column(db.Integer, default=0)
    last_scan_bytes = db.Column(db.BigInteger, default=0)
    last_scan_seconds = db.Column(db.Float, default=0)
    status = db.Column(db.String(32), default="не сканировался")

    objects = db.relationship("DataObject", backref="source", lazy="dynamic")

    @property
    def location(self):
        return FieldCipher.decrypt(self.location_enc)

    @location.setter
    def location(self, value):
        self.location_enc = FieldCipher.encrypt(value)


OBJECT_STATUSES = {
    "active": "Активный",
    "duplicate_confirmed": "Дубликат (подтверждён)",
    "pending": "Ожидает решения",
    "archived": "В архиве",
    "deleted": "Удалён",
}


class DataObject(db.Model):
    __tablename__ = "data_objects"
    id = db.Column(db.Integer, primary_key=True)
    source_id = db.Column(db.Integer, db.ForeignKey("data_sources.id"), index=True)
    rel_path = db.Column(db.String(512), default="")
    name = db.Column(db.String(256), nullable=False, index=True)
    ext = db.Column(db.String(16), default="", index=True)
    obj_type = db.Column(db.String(32), default="")
    category = db.Column(db.String(64), default="", index=True)
    department = db.Column(db.String(64), default="", index=True)
    owner = db.Column(db.String(128), default="")
    owner_user_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    size_bytes = db.Column(db.BigInteger, default=0, index=True)
    created_at = db.Column(db.DateTime)
    modified_at = db.Column(db.DateTime)
    accessed_at = db.Column(db.DateTime, index=True)
    md5 = db.Column(db.String(32), default="")
    sha256 = db.Column(db.String(64), default="", index=True)
    compress_ratio = db.Column(db.Float)  # размер после сжатия / исходный (по выборке)
    status = db.Column(db.String(24), default="active", index=True)
    is_backup_copy = db.Column(db.Boolean, default=False)
    notes = db.Column(db.Text, default="")
    scanned_at = db.Column(db.DateTime, default=now)
    updated_at = db.Column(db.DateTime, default=now, onupdate=now)

    @property
    def status_title(self):
        return OBJECT_STATUSES.get(self.status, self.status)

    def to_row(self):
        return {
            "id": self.id, "name": self.name, "path": self.rel_path, "type": self.obj_type,
            "ext": self.ext, "category": self.category, "department": self.department,
            "owner": self.owner, "size_bytes": self.size_bytes,
            "created": self.created_at, "modified": self.modified_at, "accessed": self.accessed_at,
            "sha256": self.sha256, "md5": self.md5, "status": self.status,
        }


class AuditLog(db.Model):
    __tablename__ = "audit_log"
    id = db.Column(db.Integer, primary_key=True)
    ts = db.Column(db.DateTime, default=now, index=True)
    user_id = db.Column(db.Integer)
    user_login = db.Column(db.String(64), default="система")
    action = db.Column(db.String(32), index=True)
    entity = db.Column(db.String(32))
    entity_id = db.Column(db.Integer)
    details = db.Column(db.Text, default="")
    ip = db.Column(db.String(45), default="")


class RetentionRule(db.Model):
    __tablename__ = "retention_rules"
    id = db.Column(db.Integer, primary_key=True)
    category = db.Column(db.String(64), unique=True, nullable=False)
    retention_days = db.Column(db.Integer, nullable=False)
    archive_after_days = db.Column(db.Integer, nullable=False, default=365)
    action = db.Column(db.String(16), default="delete")  # что делать по истечении срока
    description = db.Column(db.String(256), default="")


class LifecycleRequest(db.Model):
    """Заявка на архивирование или удаление; исполняется после подтверждения."""
    __tablename__ = "lifecycle_requests"
    id = db.Column(db.Integer, primary_key=True)
    object_id = db.Column(db.Integer, db.ForeignKey("data_objects.id"), nullable=False)
    kind = db.Column(db.String(16), default="delete")  # delete | archive
    reason = db.Column(db.String(256), default="")
    status = db.Column(db.String(16), default="pending")  # pending|approved|rejected|done|error
    requested_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    created_at = db.Column(db.DateTime, default=now)
    decided_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    decided_at = db.Column(db.DateTime)
    result = db.Column(db.String(256), default="")

    obj = db.relationship("DataObject")


class Backup(db.Model):
    __tablename__ = "backups"
    id = db.Column(db.Integer, primary_key=True)
    source_id = db.Column(db.Integer, db.ForeignKey("data_sources.id"), nullable=False)
    kind = db.Column(db.String(16), nullable=False)  # full | incremental
    parent_id = db.Column(db.Integer, db.ForeignKey("backups.id"))
    created_at = db.Column(db.DateTime, default=now)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    path = db.Column(db.String(512))
    files_total = db.Column(db.Integer, default=0)
    files_stored = db.Column(db.Integer, default=0)
    bytes_stored = db.Column(db.BigInteger, default=0)
    seconds = db.Column(db.Float, default=0)
    status = db.Column(db.String(16), default="ok")
    verified_at = db.Column(db.DateTime)
    verify_ok = db.Column(db.Boolean)
    verify_message = db.Column(db.String(256), default="")

    source = db.relationship("DataSource")
    parent = db.relationship("Backup", remote_side=[id])


class CloudTariff(db.Model):
    """Тарифы облачного объектного хранилища (₽ с НДС)."""
    __tablename__ = "cloud_tariffs"
    id = db.Column(db.Integer, primary_key=True)
    provider = db.Column(db.String(64), nullable=False)
    std_gb_month = db.Column(db.Float, nullable=False)
    cold_gb_month = db.Column(db.Float, nullable=False)
    ice_gb_month = db.Column(db.Float, nullable=False)
    put_10k_std = db.Column(db.Float, default=0)
    get_10k_std = db.Column(db.Float, default=0)
    put_10k_cold = db.Column(db.Float, default=0)
    get_10k_cold = db.Column(db.Float, default=0)
    put_10k_ice = db.Column(db.Float, default=0)
    get_10k_ice = db.Column(db.Float, default=0)
    egress_gb = db.Column(db.Float, default=0)
    egress_free_gb = db.Column(db.Float, default=0)
    source_note = db.Column(db.String(256), default="")
    updated_at = db.Column(db.DateTime, default=now, onupdate=now)

    def as_dict(self):
        return {c.name: getattr(self, c.name) for c in self.__table__.columns
                if c.name not in ("updated_at",)}


class TcoScenario(db.Model):
    __tablename__ = "tco_scenarios"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(128), nullable=False)
    description = db.Column(db.String(512), default="")
    tariff_id = db.Column(db.Integer, db.ForeignKey("cloud_tariffs.id"))
    params_json = db.Column(db.Text, nullable=False)
    is_base = db.Column(db.Boolean, default=False)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    created_at = db.Column(db.DateTime, default=now)
    updated_at = db.Column(db.DateTime, default=now, onupdate=now)

    tariff = db.relationship("CloudTariff")

    @property
    def params(self):
        return json.loads(self.params_json or "{}")

    @params.setter
    def params(self, value):
        self.params_json = json.dumps(value, ensure_ascii=False)


class MetricSnapshot(db.Model):
    """История значений метрик токсичности (для графика динамики)."""
    __tablename__ = "metric_snapshots"
    id = db.Column(db.Integer, primary_key=True)
    ts = db.Column(db.DateTime, default=now, index=True)
    index_value = db.Column(db.Float)
    total_bytes = db.Column(db.BigInteger)
    objects = db.Column(db.Integer)
    metrics_json = db.Column(db.Text)

    @property
    def metrics(self):
        return json.loads(self.metrics_json or "{}")


class AppSetting(db.Model):
    """Настраиваемые пороги и удельные показатели."""
    __tablename__ = "app_settings"
    key = db.Column(db.String(64), primary_key=True)
    value = db.Column(db.String(256), nullable=False)
    title = db.Column(db.String(256), default="")


DEFAULT_SETTINGS = {
    "dark_days": ("365", "Порог «тёмных» данных, дней без обращений"),
    "hot_days": ("90", "Порог «горячих» данных, дней с последнего обращения"),
    "anomaly_iqr_k": ("3", "Коэффициент IQR для поиска аномальных размеров"),
    "growth_critical": ("0.5", "Критический годовой прирост объёма (доля)"),
}


def get_setting(key, cast=float):
    row = db.session.get(AppSetting, key)
    raw = row.value if row else DEFAULT_SETTINGS[key][0]
    try:
        return cast(raw)
    except (TypeError, ValueError):
        return cast(DEFAULT_SETTINGS[key][0])
