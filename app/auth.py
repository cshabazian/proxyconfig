"""Local username/password authentication, CSRF protection and login throttling."""
from __future__ import annotations

import hmac
import secrets
import threading
import time
from functools import wraps

from flask import abort, current_app, flash, g, redirect, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

CSRF_KEY = "_csrf"


def hash_password(password: str) -> str:
    return generate_password_hash(password, method="scrypt")


class LoginThrottle:
    """In-memory lockout after N failed attempts per client address."""

    def __init__(self, max_attempts: int, lockout_seconds: int):
        self.max_attempts = max_attempts
        self.lockout = lockout_seconds
        self._fails: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _recent(self, key: str) -> list[float]:
        cutoff = time.monotonic() - self.lockout
        fails = [t for t in self._fails.get(key, []) if t > cutoff]
        self._fails[key] = fails
        return fails

    def locked(self, key: str) -> bool:
        with self._lock:
            return len(self._recent(key)) >= self.max_attempts

    def fail(self, key: str) -> None:
        with self._lock:
            self._recent(key).append(time.monotonic())

    def reset(self, key: str) -> None:
        with self._lock:
            self._fails.pop(key, None)


def verify_credentials(username: str, password: str) -> bool:
    s = current_app.config["SETTINGS"]
    user_ok = hmac.compare_digest(username.encode(), s.admin_username.encode())
    if s.admin_password_hash:
        pw_ok = check_password_hash(s.admin_password_hash, password)
    else:
        pw_ok = hmac.compare_digest(password.encode(), (s.admin_password or "").encode())
    return user_ok and pw_ok


def csrf_token() -> str:
    token = session.get(CSRF_KEY)
    if not token:
        token = session[CSRF_KEY] = secrets.token_urlsafe(32)
    return token


def check_csrf() -> None:
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    expected = session.get(CSRF_KEY)
    sent = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token")
    if not expected or not sent or not hmac.compare_digest(expected, sent):
        abort(400, description="Invalid or missing CSRF token. Reload the page and try again.")


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        user = session.get("user")
        timeout = current_app.config["SETTINGS"].session_timeout_minutes * 60
        last = session.get("last_seen", 0)
        if not user or (timeout and time.time() - last > timeout):
            session.clear()
            if request.accept_mimetypes.best == "application/json" or request.is_json:
                abort(401)
            flash("Please log in." if not user else "Your session expired. Please log in again.", "info")
            return redirect(url_for("main.login", next=request.full_path))
        session["last_seen"] = time.time()
        g.user = user
        return view(*args, **kwargs)

    return wrapped
