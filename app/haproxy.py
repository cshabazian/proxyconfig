"""HAProxy-specific helpers: outline parsing, validation and the reload trigger."""
from __future__ import annotations

import os
import re
import shutil
import ssl
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone

# Section keywords recognised by HAProxy 2.x / 3.x
SECTION_KEYWORDS = (
    "global", "defaults", "frontend", "backend", "listen", "resolvers", "peers",
    "userlist", "program", "http-errors", "ring", "cache", "mailers", "crt-store",
    "traces", "log-forward", "fcgi-app", "dynamic-update", "acme",
)
_SECTION_RE = re.compile(r"^(%s)(?:\s+(\S+))?" % "|".join(re.escape(k) for k in SECTION_KEYWORDS))
_BACKEND_REF_RE = re.compile(r"^\s*(use_backend|default_backend)\s+(\S+)")


@dataclass
class Section:
    kind: str
    name: str
    line: int  # 1-based
    directives: int = 0
    binds: list[str] = field(default_factory=list)
    servers: int = 0


def parse_sections(text: str) -> list[Section]:
    sections: list[Section] = []
    for i, raw in enumerate(text.splitlines(), start=1):
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        m = _SECTION_RE.match(line)
        if m and not raw[:1].isspace():
            sections.append(Section(m.group(1), m.group(2) or "", i))
            continue
        if sections:
            cur = sections[-1]
            cur.directives += 1
            words = line.split()
            if words[0] == "bind" and len(words) > 1:
                cur.binds.append(words[1])
            elif words[0] in ("server", "server-template"):
                cur.servers += 1
    return sections


@dataclass
class Message:
    level: str  # "error" | "warning" | "info"
    text: str
    line: int | None = None


@dataclass
class ValidationResult:
    ok: bool
    messages: list[Message]
    haproxy_output: str | None = None
    haproxy_ran: bool = False


def lint(text: str, all_texts: list[str] | None = None) -> list[Message]:
    """Fast built-in sanity checks that do not need the haproxy binary."""
    msgs: list[Message] = []
    sections = parse_sections(text)
    corpus = all_texts if all_texts is not None else [text]
    backends = {s.name for t in corpus for s in parse_sections(t) if s.kind in ("backend", "listen")}

    first_section_line = sections[0].line if sections else None
    names: dict[tuple[str, str], int] = {}
    for s in sections:
        if s.kind in ("frontend", "backend", "listen") and not s.name:
            msgs.append(Message("error", f"'{s.kind}' section needs a name.", s.line))
        key = (s.kind, s.name)
        if s.name and key in names:
            msgs.append(Message("error", f"Duplicate {s.kind} '{s.name}' (first defined on line {names[key]}).", s.line))
        names.setdefault(key, s.line)
        if s.kind == "frontend" and not s.binds:
            msgs.append(Message("warning", f"frontend '{s.name}' has no 'bind' line.", s.line))
        if s.kind == "backend" and s.servers == 0:
            msgs.append(Message("info", f"backend '{s.name}' has no servers.", s.line))

    for i, raw in enumerate(text.splitlines(), start=1):
        code = raw.split("#", 1)[0].rstrip()
        if not code.strip():
            continue
        if first_section_line is None or i < first_section_line:
            msgs.append(Message("error", "Directive appears before any section header.", i))
            break
        m = _BACKEND_REF_RE.match(code)
        if m and "%[" not in m.group(2) and m.group(2) not in backends:
            msgs.append(Message("warning", f"{m.group(1)} refers to unknown backend '{m.group(2)}'.", i))
        if code.count('"') % 2:
            msgs.append(Message("warning", "Unbalanced double quote.", i))
    return msgs


def check_pem(text: str) -> list[Message]:
    """Validate a PEM bundle (certificate + key) using Python's ssl module."""
    msgs: list[Message] = []
    if "-----BEGIN" not in text:
        return [Message("error", "File does not contain any PEM block.")]
    has_cert = "BEGIN CERTIFICATE" in text
    has_key = re.search(r"BEGIN (?:RSA |EC |ENCRYPTED )?PRIVATE KEY", text) is not None
    if not has_cert:
        msgs.append(Message("warning", "No certificate block found."))
    if not has_key:
        msgs.append(Message("info", "No private key in this file (HAProxy then expects a separate .key file)."))
    with tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False) as tmp:
        tmp.write(text)
        path = tmp.name
    try:
        if has_cert:
            try:
                info = ssl._ssl._test_decode_cert(path)  # type: ignore[attr-defined]
                subject = ", ".join("=".join(x) for rdn in info.get("subject", ()) for x in rdn)
                not_after = info.get("notAfter")
                msgs.append(Message("info", f"Certificate subject: {subject or '(none)'}"))
                if not_after:
                    exp = datetime.fromtimestamp(ssl.cert_time_to_seconds(not_after), tz=timezone.utc)
                    days = (exp - datetime.now(timezone.utc)).days
                    level = "error" if days < 0 else "warning" if days < 30 else "info"
                    msgs.append(Message(level, f"Certificate expires {exp:%Y-%m-%d} ({days} days)."))
            except Exception as exc:  # noqa: BLE001 - surface any decode problem
                msgs.append(Message("error", f"Certificate could not be parsed: {exc}"))
        if has_cert and has_key:
            try:
                ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(path)
                msgs.append(Message("info", "Private key matches the certificate."))
            except ssl.SSLError as exc:
                msgs.append(Message("error", f"Certificate/key problem: {exc.reason or exc}"))
    finally:
        os.unlink(path)
    return msgs


def haproxy_available(binary: str) -> str | None:
    return shutil.which(binary)


def run_haproxy_check(binary: str, config_paths: list[str], override: tuple[str, str] | None = None,
                      timeout: int = 20) -> tuple[bool, str]:
    """Run `haproxy -c` over the full set of config files.

    ``override`` is (real_path, new_text): that file is replaced with new_text in
    a temporary copy so unsaved edits can be validated in context.
    """
    with tempfile.TemporaryDirectory(prefix="hapedit-") as tmpdir:
        args = [binary, "-c"]
        for p in config_paths:
            if override and p == override[0]:
                tmp = os.path.join(tmpdir, os.path.basename(p))
                with open(tmp, "w", encoding="utf-8") as fh:
                    fh.write(override[1] if override[1].endswith("\n") else override[1] + "\n")
                p = tmp
            args += ["-f", p]
        if override and override[0] not in config_paths:
            tmp = os.path.join(tmpdir, os.path.basename(override[0]))
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(override[1] + "\n")
            args += ["-f", tmp]
        try:
            proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            return False, "haproxy -c timed out."
        output = (proc.stdout + proc.stderr).strip().replace(tmpdir + os.sep, "")
        if proc.returncode == 0 and not output:
            output = "Configuration file is valid."
        return proc.returncode == 0, output


def validate(kind: str, text: str, *, path: str, all_configs: list[tuple[str, str]],
             haproxy_bin: str) -> ValidationResult:
    """Validate one file. all_configs is [(path, current_text_on_disk), ...]."""
    if kind == "cert":
        msgs = check_pem(text)
        return ValidationResult(not any(m.level == "error" for m in msgs), msgs)
    if kind != "config":
        return ValidationResult(True, [Message("info", "No validation available for this file type.")])

    corpus = [text] + [t for p, t in all_configs if p != path]
    msgs = lint(text, corpus)
    result = ValidationResult(not any(m.level == "error" for m in msgs), msgs)
    binary = haproxy_available(haproxy_bin)
    if binary:
        ok, output = run_haproxy_check(binary, [p for p, _ in all_configs], (path, text))
        result.haproxy_ran = True
        result.haproxy_output = output
        result.ok = result.ok and ok
    else:
        msgs.append(Message("info", f"'{haproxy_bin}' not found in the container; only built-in checks were run. "
                                    "The host reload unit still runs 'haproxy -c' before reloading."))
    return result


def touch_trigger(path: str, user: str) -> datetime:
    """Signal the host to reload HAProxy by rewriting the trigger file.

    The file is opened for writing and closed, which raises IN_CLOSE_WRITE and
    IN_ATTRIB so both PathChanged= and PathModified= systemd path units fire.
    """
    now = datetime.now(timezone.utc)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(f"{now.isoformat()} reload requested by {user}\n")
    os.utime(path, None)
    return now


def trigger_status(path: str) -> dict:
    try:
        st = os.stat(path)
        last = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc)
    except FileNotFoundError:
        last = None
    parent = os.path.dirname(path) or "."
    writable = os.access(path, os.W_OK) if last else os.access(parent, os.W_OK)
    return {"path": path, "last": last, "writable": writable}
