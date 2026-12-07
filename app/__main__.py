"""Entry point.

    python -m app                 # serve (waitress) on $LISTEN_HOST:$LISTEN_PORT
    python -m app hash-password   # print a password hash for ADMIN_PASSWORD_HASH
"""
from __future__ import annotations

import getpass
import os
import sys


def main(argv: list[str]) -> int:
    if argv[:1] == ["hash-password"]:
        from .auth import hash_password

        pw = argv[1] if len(argv) > 1 else os.environ.get("PASSWORD") or getpass.getpass("Password: ")
        if len(argv) <= 1 and not os.environ.get("PASSWORD"):
            if getpass.getpass("Repeat: ") != pw:
                print("Passwords do not match.", file=sys.stderr)
                return 1
        print(hash_password(pw))
        return 0

    from waitress import serve

    from . import create_app
    from .config import ConfigError

    try:
        app = create_app()
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    host = os.environ.get("LISTEN_HOST", "0.0.0.0")
    port = int(os.environ.get("LISTEN_PORT", "8080"))
    # trusted_proxy lets X-Forwarded-* be honoured when TRUSTED_PROXY is set
    kwargs = {}
    if os.environ.get("TRUSTED_PROXY"):
        kwargs.update(trusted_proxy=os.environ["TRUSTED_PROXY"],
                      trusted_proxy_headers="x-forwarded-for x-forwarded-proto x-forwarded-host")
    serve(app, host=host, port=port, threads=4, ident="hapedit", **kwargs)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
