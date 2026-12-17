def register_blueprints(app):
    from .admin import bp as admin_bp
    from .analysis import bp as analysis_bp
    from .audit import bp as audit_bp
    from .auth import bp as auth_bp
    from .backups import bp as backups_bp
    from .lifecycle import bp as lifecycle_bp
    from .main import bp as main_bp
    from .objects import bp as objects_bp
    from .sources import bp as sources_bp
    from .tco import bp as tco_bp

    for bp in (auth_bp, main_bp, objects_bp, sources_bp, analysis_bp, tco_bp,
               lifecycle_bp, backups_bp, admin_bp, audit_bp):
        app.register_blueprint(bp)
