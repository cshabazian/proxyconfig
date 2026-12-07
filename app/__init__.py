"""HAProxy configuration editor - Flask application factory."""
from __future__ import annotations

import logging
from datetime import timedelta

from flask import Flask, g

from .auth import LoginThrottle, check_csrf, csrf_token
from .config import Settings
from .files import FileRegistry
from .snippet_store import TemplateStore

__version__ = "0.2.0"


def create_app(settings: Settings | None = None) -> Flask:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = settings or Settings.from_env()

    app = Flask(__name__)
    app.config.update(
        SETTINGS=settings,
        SECRET_KEY=settings.secret_key,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_SECURE=settings.cookie_secure,
        SESSION_COOKIE_NAME="hapedit_session",
        PERMANENT_SESSION_LIFETIME=timedelta(minutes=max(settings.session_timeout_minutes, 1)),
        MAX_CONTENT_LENGTH=settings.max_file_bytes + 64 * 1024,
    )
    app.extensions["registry"] = FileRegistry(settings.config_files, settings.config_dirs, settings.max_file_bytes)
    app.extensions["templates"] = TemplateStore(settings.templates_file)
    app.extensions["throttle"] = LoginThrottle(settings.login_max_attempts, settings.login_lockout_seconds)

    app.before_request(check_csrf)
    app.jinja_env.globals.update(csrf_token=csrf_token, app_version=__version__)

    @app.context_processor
    def inject_user():
        return {"current_user": g.get("user")}

    @app.after_request
    def security_headers(resp):
        resp.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
            "frame-ancestors 'none'; form-action 'self'; base-uri 'none'",
        )
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        if resp.mimetype == "text/html" or resp.mimetype == "application/json":
            resp.headers.setdefault("Cache-Control", "no-store")
        return resp

    from .routes import bp

    app.register_blueprint(bp)
    return app
