"""User-editable templates offered by the editor's "Insert" menu.

Templates live in a single JSON file (TEMPLATES_FILE). Until the first change
the file does not exist and the built-in starter snippets are used; after
that the file is the only source, so built-ins can be edited or deleted like
any other template. "Restore defaults" removes the file again.
"""
from __future__ import annotations

import copy
import json
import os
import re
import secrets
import tempfile
import threading

from .snippets import SNIPPETS

MAX_TEMPLATES = 200
MAX_LABEL = 80
MAX_TEXT = 64 * 1024
_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class TemplateError(Exception):
    """Raised for anything the user should see as a friendly error."""


def normalize_text(text: str) -> str:
    """LF line endings, no leading blank lines, exactly one trailing newline.

    Leading indentation is kept: a template may be a fragment that belongs
    inside a section (for example a server line).
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"^(?:[ \t]*\n)+", "", text).rstrip()
    return text + "\n" if text else ""


def _defaults() -> list[dict]:
    return [{"id": s["id"], "label": s["label"], "text": normalize_text(s["text"])}
            for s in copy.deepcopy(SNIPPETS)]


class TemplateStore:
    def __init__(self, path: str):
        self.path = os.path.abspath(path)
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- state
    @property
    def customized(self) -> bool:
        """True once the templates have been changed from the built-in set."""
        return os.path.exists(self.path)

    @property
    def writable(self) -> bool:
        # Saving replaces the file via rename, so the directory must be writable.
        d = os.path.dirname(self.path)
        return os.path.isdir(d) and os.access(d, os.W_OK | os.X_OK)

    def unwritable_reason(self) -> str:
        d = os.path.dirname(self.path)
        if not os.path.isdir(d):
            return (f"Templates cannot be saved because {d} does not exist in the container. "
                    f"Mount a volume there (see 'Templates' in the README) or set TEMPLATES_FILE.")
        return (f"Templates cannot be saved because the editor (UID {os.getuid()}) has no write access "
                f"to {d}. Mount a writable volume there (see 'Templates' in the README).")

    # -------------------------------------------------------------- reading
    def list(self) -> list[dict]:
        with self._lock:
            return self._load()

    def get(self, tid: str) -> dict:
        for t in self.list():
            if t["id"] == tid:
                return t
        raise TemplateError("Unknown template.")

    def _load(self) -> list[dict]:
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
        except FileNotFoundError:
            return _defaults()
        except (OSError, ValueError) as exc:
            raise TemplateError(f"Could not read {self.path}: {exc}") from exc
        items = data.get("templates") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise TemplateError(f"{self.path} is not a valid templates file.")
        out = []
        for t in items:
            if (isinstance(t, dict) and isinstance(t.get("id"), str) and _ID.match(t["id"])
                    and isinstance(t.get("label"), str) and isinstance(t.get("text"), str)):
                out.append({"id": t["id"], "label": t["label"], "text": t["text"]})
        return out

    # -------------------------------------------------------------- writing
    def _write(self, items: list[dict]) -> None:
        if not self.writable:
            raise TemplateError(self.unwritable_reason())
        d = os.path.dirname(self.path)
        payload = json.dumps({"version": 1, "templates": items}, indent=2, ensure_ascii=False) + "\n"
        try:
            fd, tmp = tempfile.mkstemp(prefix=".templates-", suffix=".tmp", dir=d)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(payload)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.chmod(tmp, 0o644)
                os.replace(tmp, self.path)
            except BaseException:
                if os.path.exists(tmp):
                    os.unlink(tmp)
                raise
        except OSError as exc:
            raise TemplateError(f"Could not save templates to {self.path}: {exc.strerror or exc}.") from exc

    def save(self, label: str, text: str, tid: str | None = None) -> dict:
        """Create a template (tid None) or update an existing one. Returns it."""
        label = " ".join((label or "").split())
        text = normalize_text(text or "")
        if not label:
            raise TemplateError("Give the template a name.")
        if len(label) > MAX_LABEL:
            raise TemplateError(f"The name is longer than {MAX_LABEL} characters.")
        if not text.strip():
            raise TemplateError("The template is empty.")
        if len(text.encode("utf-8")) > MAX_TEXT:
            raise TemplateError(f"The template is larger than {MAX_TEXT // 1024} KB.")
        with self._lock:
            items = self._load()
            if any(t["label"].casefold() == label.casefold() and t["id"] != tid for t in items):
                raise TemplateError(f"A template named '{label}' already exists.")
            if tid:
                for t in items:
                    if t["id"] == tid:
                        t.update(label=label, text=text)
                        self._write(items)
                        return dict(t)
                raise TemplateError("Unknown template. It may have been deleted.")
            if len(items) >= MAX_TEMPLATES:
                raise TemplateError(f"There are already {MAX_TEMPLATES} templates. Delete some first.")
            ids = {t["id"] for t in items}
            new_id = secrets.token_hex(4)
            while new_id in ids:
                new_id = secrets.token_hex(4)
            t = {"id": new_id, "label": label, "text": text}
            items.append(t)
            self._write(items)
            return dict(t)

    def delete(self, tid: str) -> dict:
        with self._lock:
            items = self._load()
            for i, t in enumerate(items):
                if t["id"] == tid:
                    del items[i]
                    self._write(items)
                    return t
        raise TemplateError("Unknown template. It may already have been deleted.")

    def reset(self) -> None:
        """Go back to the built-in templates, discarding all changes."""
        with self._lock:
            if not self.customized:
                return
            if not self.writable:
                raise TemplateError(self.unwritable_reason())
            try:
                os.unlink(self.path)
            except OSError as exc:
                raise TemplateError(f"Could not remove {self.path}: {exc.strerror or exc}.") from exc
