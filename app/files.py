"""Allow-listed access to HAProxy configuration files.

Only files named in HAPROXY_CONFIG_FILES, or regular files directly inside a
directory named in HAPROXY_CONFIG_DIRS, can ever be read or written. Paths
coming from the browser are never used directly: the browser only sees opaque
file ids which are looked up in the allow-list.
"""
from __future__ import annotations

import hashlib
import os
import re
import stat
from dataclasses import dataclass
from datetime import datetime, timezone

CONFIG_EXT = (".cfg", ".conf")
CERT_EXT = (".pem", ".crt", ".key", ".cer", ".ca", ".issuer", ".ocsp", ".sctl")
SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class FileAccessError(Exception):
    """Raised for anything the user should see as a friendly error."""


class ConflictError(FileAccessError):
    pass


def permission_hint(path: str) -> str:
    """Explain how to fix a host-side permission problem for ``path``."""
    return (
        f"The editor runs as UID {os.getuid()} inside the container and has no write access to "
        f"{path} on the host. Run deploy/install-host-units.sh on the host (see 'Host setup' in "
        "the README) to grant it."
    )


def file_id(path: str) -> str:
    return hashlib.sha256(path.encode()).hexdigest()[:16]


def content_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def classify(path: str) -> str:
    lower = path.lower()
    if lower.endswith(CONFIG_EXT):
        return "config"
    if lower.endswith(CERT_EXT):
        return "cert"
    if lower.endswith((".map", ".lst", ".acl")):
        return "map"
    return "other"


@dataclass
class ManagedFile:
    id: str
    path: str
    kind: str
    origin: str  # "file" (explicitly listed) or the directory it was found in
    exists: bool
    size: int
    mtime: datetime | None
    writable: bool
    deletable: bool = False

    @property
    def name(self) -> str:
        return os.path.basename(self.path)

    @property
    def directory(self) -> str:
        return os.path.dirname(self.path)


class FileRegistry:
    def __init__(self, files: list[str], dirs: list[str], max_bytes: int):
        self.files = [os.path.abspath(f) for f in files]
        self.dirs = [os.path.abspath(d) for d in dirs]
        self.max_bytes = max_bytes

    # ---------------------------------------------------------------- listing
    def _describe(self, path: str, origin: str) -> ManagedFile:
        try:
            st = os.stat(path)
            exists = stat.S_ISREG(st.st_mode)
            size, mtime = st.st_size, datetime.fromtimestamp(st.st_mtime, tz=timezone.utc)
            writable = os.access(path, os.W_OK)
        except FileNotFoundError:
            exists, size, mtime = False, 0, None
            writable = os.access(os.path.dirname(path) or ".", os.W_OK)
        # Only files found in a configured directory can be deleted: explicitly
        # listed files are usually individual bind mounts (unlink fails with
        # EBUSY) and are expected to exist, such as the main haproxy.cfg.
        deletable = (exists and origin != "file"
                     and os.access(os.path.dirname(path), os.W_OK | os.X_OK))
        return ManagedFile(file_id(path), path, classify(path), origin, exists, size, mtime, writable,
                           deletable)

    def list(self) -> list[ManagedFile]:
        seen: dict[str, ManagedFile] = {}
        for path in self.files:
            seen.setdefault(path, self._describe(path, "file"))
        for d in self.dirs:
            try:
                names = sorted(os.listdir(d))
            except OSError:
                continue
            for n in names:
                if n.startswith("."):
                    continue
                p = os.path.join(d, n)
                if os.path.isfile(p) and self._inside(p, d):
                    seen.setdefault(p, self._describe(p, d))
        return list(seen.values())

    def dir_status(self) -> list[dict]:
        """Existence and writability of each configured directory (for the UI)."""
        out = []
        for d in self.dirs:
            exists = os.path.isdir(d)
            out.append({"path": d, "exists": exists,
                        "writable": exists and os.access(d, os.W_OK | os.X_OK)})
        return out

    def config_files(self) -> list[ManagedFile]:
        """HAProxy config files in load order (explicit list first, then dirs)."""
        return [f for f in self.list() if f.kind == "config" and f.exists]

    def get(self, fid: str) -> ManagedFile:
        for f in self.list():
            if f.id == fid:
                return f
        raise FileAccessError("Unknown file.")

    @staticmethod
    def _inside(path: str, directory: str) -> bool:
        real = os.path.realpath(path)
        base = os.path.realpath(directory)
        return os.path.commonpath([real, base]) == base

    # ------------------------------------------------------------- reading
    def read(self, f: ManagedFile) -> tuple[str, str]:
        """Return (text, sha256) of a managed file. Missing files read as empty."""
        if not f.exists:
            return "", content_hash(b"")
        if f.size > self.max_bytes:
            raise FileAccessError(f"{f.name} is larger than the {self.max_bytes} byte limit.")
        with open(f.path, "rb") as fh:
            data = fh.read()
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise FileAccessError(f"{f.name} is not a UTF-8 text file.") from exc
        return text, content_hash(data)

    # ------------------------------------------------------------- writing
    def write(self, f: ManagedFile, text: str, expected_hash: str | None) -> str:
        """Write text to f in place; returns the new hash.

        The file is rewritten in place (same inode) rather than replaced via
        rename, because files are typically individual bind mounts into the
        container and a rename over a bind mount fails with EBUSY.
        """
        data = text.replace("\r\n", "\n").encode("utf-8")
        if data and not data.endswith(b"\n"):
            data += b"\n"  # haproxy warns about a missing final newline
        if len(data) > self.max_bytes:
            raise FileAccessError("Content exceeds the maximum file size.")
        if expected_hash is not None:
            _, current = self.read(self._describe(f.path, f.origin))
            if current != expected_hash:
                raise ConflictError(
                    f"{f.name} was changed on disk since you opened it. "
                    "Reload the page to get the latest version (copy your edits first)."
                )
        mode = 0o640 if f.kind == "cert" else 0o644
        flags = os.O_WRONLY | os.O_CREAT
        try:
            fd = os.open(f.path, flags, mode)
        except PermissionError as exc:
            raise FileAccessError(f"Permission denied writing {f.path}. {permission_hint(f.path)}") from exc
        try:
            os.ftruncate(fd, 0)
            view = memoryview(data)
            while view:
                n = os.write(fd, view)
                view = view[n:]
            os.fsync(fd)
        finally:
            os.close(fd)
        return content_hash(data)

    def create(self, directory: str, name: str) -> ManagedFile:
        directory = os.path.abspath(directory)
        if directory not in self.dirs:
            raise FileAccessError("New files can only be created in a configured directory.")
        if not SAFE_NAME.match(name):
            raise FileAccessError(
                "Invalid file name. Use letters, digits, '.', '_' or '-' (no slashes)."
            )
        if not os.path.isdir(directory):
            raise FileAccessError(f"Could not create {name}: {directory} does not exist on the host.")
        path = os.path.join(directory, name)
        if os.path.exists(path):
            raise FileAccessError(f"{name} already exists.")
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640 if classify(name) == "cert" else 0o644)
            os.close(fd)
        except PermissionError as exc:
            raise FileAccessError(f"Could not create {name}: permission denied. {permission_hint(directory)}") from exc
        except OSError as exc:
            raise FileAccessError(f"Could not create {name}: {exc.strerror}.") from exc
        return self._describe(path, directory)

    def delete(self, f: ManagedFile) -> None:
        """Remove a file that was found in one of the configured directories."""
        if f.origin == "file" or f.origin not in self.dirs:
            raise FileAccessError(
                f"{f.name} is listed explicitly in HAPROXY_CONFIG_FILES and cannot be deleted from the editor."
            )
        if not os.path.isfile(f.path) or os.path.islink(f.path) or not self._inside(f.path, f.origin):
            raise FileAccessError(f"{f.name} no longer exists.")
        try:
            os.unlink(f.path)
        except PermissionError as exc:
            raise FileAccessError(
                f"Could not delete {f.name}: permission denied. {permission_hint(f.directory)}"
            ) from exc
        except OSError as exc:
            raise FileAccessError(f"Could not delete {f.name}: {exc.strerror}.") from exc
