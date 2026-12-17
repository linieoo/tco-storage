"""Фабрика приложения «Система оценки совокупной стоимости владения
локальным и облачным хранилищем»."""
import logging
from pathlib import Path

from flask import Flask, render_template, request
from flask_wtf.csrf import CSRFError
from sqlalchemy.exc import SQLAlchemyError

from .config import Config, INSTANCE_DIR
from .extensions import csrf, db, login_manager
from .services.cache import cache
from .utils import register_filters


def create_app(config_class=Config):
    app = Flask(__name__, instance_path=str(INSTANCE_DIR))
    app.config.from_object(config_class)
    Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    for key in ("BACKUP_DIR", "ARCHIVE_DIR", "RESTORE_DIR"):
        Path(app.config[key]).mkdir(parents=True, exist_ok=True)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    db.init_app(app)
    login_manager.init_app(app)
    csrf.init_app(app)
    cache.init_app(app)
    register_filters(app)

    from .models import User

    @login_manager.user_loader
    def load_user(user_id):
        user = db.session.get(User, int(user_id))
        return user if user and user.active else None

    from .routes import register_blueprints
    register_blueprints(app)
    register_error_handlers(app)

    with app.app_context():
        db.create_all()
    return app


def register_error_handlers(app):
    messages = {
        400: ("Некорректный запрос", "Проверьте введённые данные и повторите попытку."),
        403: ("Доступ запрещён", "Для этого действия у вашей роли недостаточно прав. "
                                 "Обратитесь к администратору хранилища."),
        404: ("Страница не найдена", "Проверьте адрес или вернитесь на главную страницу."),
        405: ("Метод не поддерживается", "Действие выполняется только через форму приложения."),
        413: ("Слишком большой запрос", "Уменьшите объём передаваемых данных."),
        500: ("Внутренняя ошибка", "Операция не выполнена. Подробности записаны в журнал сервера; "
                                   "попробуйте повторить действие позже."),
    }

    def render(code):
        title, hint = messages[code]
        return render_template("errors/error.html", code=code, title=title, hint=hint), code

    for code in messages:
        app.register_error_handler(code, lambda e, c=code: render(c))

    @app.errorhandler(CSRFError)
    def csrf_error(e):
        return render_template("errors/error.html", code=400, title="Форма устарела",
                               hint="Обновите страницу и отправьте форму ещё раз."), 400

    @app.errorhandler(SQLAlchemyError)
    def db_error(e):
        db.session.rollback()
        app.logger.exception("Ошибка БД на %s", request.path)
        return render_template("errors/error.html", code=500, title="Ошибка базы данных",
                               hint="Изменения не сохранены. Проверьте доступность СУБД."), 500

    @app.errorhandler(Exception)
    def unhandled(e):
        from werkzeug.exceptions import HTTPException
        if isinstance(e, HTTPException):
            return e
        db.session.rollback()
        app.logger.exception("Необработанная ошибка на %s", request.path)
        return render(500)
