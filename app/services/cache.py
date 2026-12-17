"""Нереляционное хранилище Redis.

Используется для трёх задач:
* кэш результатов расчёта TCO (ключ — хеш параметров сценария);
* кэш сводных показателей дашборда;
* счётчик неудачных попыток входа (защита от перебора паролей).

Если сервер Redis недоступен, подключается fakeredis с тем же API,
чтобы приложение не завершалось аварийно (в журнал пишется предупреждение).
"""
import hashlib
import json
import logging

log = logging.getLogger(__name__)


class Cache:
    def __init__(self):
        self.client = None
        self.backend = "none"

    def init_app(self, app):
        url = app.config.get("REDIS_URL", "")
        if not url.startswith("fake"):
            try:
                import redis
                client = redis.Redis.from_url(url, socket_connect_timeout=1, decode_responses=True)
                client.ping()
                self.client, self.backend = client, "redis"
                return
            except Exception as exc:  # сервер не запущен или недоступен
                log.warning("Redis недоступен (%s), используется fakeredis", exc)
        import fakeredis
        self.client = fakeredis.FakeRedis(decode_responses=True)
        self.backend = "fakeredis"

    @staticmethod
    def make_key(prefix: str, payload: dict) -> str:
        raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
        return f"{prefix}:{hashlib.sha256(raw.encode()).hexdigest()[:24]}"

    def get_json(self, key):
        try:
            value = self.client.get(key)
            return json.loads(value) if value else None
        except Exception:
            return None

    def set_json(self, key, value, ttl=3600):
        try:
            self.client.setex(key, ttl, json.dumps(value, ensure_ascii=False, default=str))
        except Exception as exc:
            log.warning("Не удалось записать в кэш: %s", exc)

    def invalidate(self, prefix):
        try:
            for key in self.client.scan_iter(f"{prefix}:*"):
                self.client.delete(key)
        except Exception:
            pass

    # --- ограничение числа попыток входа ---
    def register_failed_login(self, login, window):
        key = f"login_fail:{login.lower()}"
        n = self.client.incr(key)
        if n == 1:
            self.client.expire(key, window)
        return n

    def failed_logins(self, login):
        value = self.client.get(f"login_fail:{login.lower()}")
        return int(value or 0)

    def reset_failed_logins(self, login):
        self.client.delete(f"login_fail:{login.lower()}")


cache = Cache()
