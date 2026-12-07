"""Runtime configuration, read from environment variables (12-factor style).

Every secret value may also be supplied through a ``<NAME>_FILE`` variable that
points at a file containing the value (works with Podman/Docker secrets).
"""
from __future__ import annotations

import logging
import os
import re
import secrets
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

_SPLIT = re.compile(r"[,\n]+")


def _env(name: str, default: str | None = None) -> str | None:
    """Return env var NAME, or the contents of the file named by NAME_FILE."""
    path = os.environ.get(f"{name}_FILE")
    if path:
        with open(path, encoding="utf-8") as fh:
            return fh.read().strip()
    value = os.environ.get(name)
    return value if value not in (None, "") else default


def _list(name: str) -> list[str]:
    raw = _env(name, "") or ""
    return [p.strip() for p in _SPLIT.split(raw) if p.strip()]


def _bool(name: str, default: bool) -> bool:
    raw = _env(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


class ConfigError(RuntimeError):
    pass


@dataclass
class Settings:
    config_files: list[str] = field(default_factory=list)
    config_dirs: list[str] = field(default_factory=list)
    trigger_file: str = "/run/haproxy-editor/reload.trigger"
    haproxy_bin: str = "haproxy"
    validate_on_save: bool = True
    validate_before_reload: bool = True
    admin_username: str = "admin"
    admin_password_hash: str | None = None
    admin_password: str | None = None
    secret_key: str = ""
    session_timeout_minutes: int = 60
    cookie_secure: bool = False
    max_file_bytes: int = 5 * 1024 * 1024
    login_max_attempts: int = 5
    login_lockout_seconds: int = 300
    templates_file: str = "/var/lib/haproxy-editor/templates.json"

    @classmethod
    def from_env(cls) -> "Settings":
        s = cls(
            config_files=_list("HAPROXY_CONFIG_FILES"),
            config_dirs=_list("HAPROXY_CONFIG_DIRS"),
            trigger_file=_env("HAPROXY_TRIGGER_FILE", cls.trigger_file),
            haproxy_bin=_env("HAPROXY_BIN", cls.haproxy_bin),
            validate_on_save=_bool("VALIDATE_ON_SAVE", True),
            validate_before_reload=_bool("VALIDATE_BEFORE_RELOAD", True),
            admin_username=_env("ADMIN_USERNAME", "admin"),
            admin_password_hash=_env("ADMIN_PASSWORD_HASH"),
            admin_password=_env("ADMIN_PASSWORD"),
            secret_key=_env("SECRET_KEY", "") or "",
            session_timeout_minutes=int(_env("SESSION_TIMEOUT_MINUTES", "60")),
            cookie_secure=_bool("COOKIE_SECURE", False),
            max_file_bytes=int(_env("MAX_FILE_BYTES", str(5 * 1024 * 1024))),
            login_max_attempts=int(_env("LOGIN_MAX_ATTEMPTS", "5")),
            login_lockout_seconds=int(_env("LOGIN_LOCKOUT_SECONDS", "300")),
            templates_file=_env("TEMPLATES_FILE", cls.templates_file),
        )
        s.finalize()
        return s

    def finalize(self) -> None:
        if not (self.admin_password_hash or self.admin_password):
            raise ConfigError(
                "No credentials configured: set ADMIN_PASSWORD_HASH (recommended) "
                "or ADMIN_PASSWORD (or their *_FILE variants)."
            )
        if self.admin_password and not self.admin_password_hash:
            log.warning("ADMIN_PASSWORD is set in plain text; prefer ADMIN_PASSWORD_HASH.")
        if not self.secret_key:
            log.warning("SECRET_KEY not set; generated a random key. Sessions end on restart.")
            self.secret_key = secrets.token_hex(32)
        if not self.config_files and not self.config_dirs:
            log.warning("Neither HAPROXY_CONFIG_FILES nor HAPROXY_CONFIG_DIRS is set; nothing to edit.")
