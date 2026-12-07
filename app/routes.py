"""HTTP routes: login, dashboard, editor, validation, save, delete, reload trigger and templates."""
from __future__ import annotations

import difflib
import logging
import os
import time
from dataclasses import asdict
from urllib.parse import urlparse

from flask import (Blueprint, abort, current_app, flash, g, jsonify, redirect, render_template,
                   request, session, url_for)

from . import haproxy
from .auth import login_required, verify_credentials
from .files import ConflictError, FileAccessError, FileRegistry, permission_hint
from .snippet_store import TemplateError, TemplateStore

bp = Blueprint("main", __name__)
audit = logging.getLogger("audit")


def registry() -> FileRegistry:
    return current_app.extensions["registry"]


def settings():
    return current_app.config["SETTINGS"]


def templates() -> TemplateStore:
    return current_app.extensions["templates"]


def _client() -> str:
    return request.remote_addr or "unknown"


def _all_configs() -> list[tuple[str, str]]:
    out = []
    for f in registry().config_files():
        try:
            out.append((f.path, registry().read(f)[0]))
        except FileAccessError:
            continue
    return out


def _result_json(result: haproxy.ValidationResult, **extra):
    return {
        "ok": result.ok,
        "messages": [asdict(m) for m in result.messages],
        "haproxy_ran": result.haproxy_ran,
        "haproxy_output": result.haproxy_output,
        **extra,
    }


def _get_file(fid: str):
    try:
        return registry().get(fid)
    except FileAccessError:
        abort(404)


# --------------------------------------------------------------------- auth
@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        throttle = current_app.extensions["throttle"]
        key = _client()
        username = request.form.get("username", "")
        if throttle.locked(key):
            audit.warning("login locked out user=%s client=%s", username, key)
            flash("Too many failed attempts. Try again later.", "danger")
            return render_template("login.html", username=username), 429
        if verify_credentials(username, request.form.get("password", "")):
            throttle.reset(key)
            session.clear()
            session.permanent = True
            session["user"] = username
            session["last_seen"] = time.time()
            audit.info("login ok user=%s client=%s", username, key)
            nxt = request.args.get("next", "")
            parsed = urlparse(nxt)
            if not nxt.startswith("/") or nxt.startswith("//") or parsed.netloc:
                nxt = url_for("main.dashboard")
            return redirect(nxt)
        throttle.fail(key)
        audit.warning("login failed user=%s client=%s", username, key)
        flash("Invalid username or password.", "danger")
        return render_template("login.html", username=username), 401
    return render_template("login.html", username="")


@bp.post("/logout")
def logout():
    audit.info("logout user=%s", session.get("user"))
    session.clear()
    flash("You have been logged out.", "info")
    return redirect(url_for("main.login"))


@bp.get("/healthz")
def healthz():
    return {"status": "ok"}


# ----------------------------------------------------------------- dashboard
@bp.get("/")
@login_required
def dashboard():
    files = registry().list()
    summaries = {}
    for f in files:
        if f.kind == "config" and f.exists:
            try:
                secs = haproxy.parse_sections(registry().read(f)[0])
            except FileAccessError:
                continue
            counts = {}
            for s in secs:
                counts[s.kind] = counts.get(s.kind, 0) + 1
            summaries[f.id] = counts
    return render_template(
        "dashboard.html",
        files=files,
        summaries=summaries,
        dirs=registry().dir_status(),
        editor_uid=os.getuid(),
        trigger=haproxy.trigger_status(settings().trigger_file),
        haproxy_bin=haproxy.haproxy_available(settings().haproxy_bin),
        validate_before_reload=settings().validate_before_reload,
    )


@bp.post("/files/new")
@login_required
def new_file():
    try:
        f = registry().create(request.form.get("directory", ""), request.form.get("name", "").strip())
    except FileAccessError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("main.dashboard"))
    audit.info("create file=%s user=%s", f.path, g.user)
    flash(f"Created {f.name}.", "success")
    return redirect(url_for("main.edit", fid=f.id))


@bp.post("/files/<fid>/delete")
@login_required
def delete_file(fid):
    f = _get_file(fid)
    try:
        registry().delete(f)
    except FileAccessError as exc:
        audit.warning("delete failed file=%s user=%s error=%s", f.path, g.user, exc)
        flash(str(exc), "danger")
        return redirect(url_for("main.dashboard"))
    audit.info("delete file=%s user=%s", f.path, g.user)
    flash(f"Deleted {f.name}. Reload HAProxy to apply the change.", "success")
    return redirect(url_for("main.dashboard"))


@bp.post("/reload")
@login_required
def reload():
    s = settings()
    if s.validate_before_reload:
        problems = []
        configs = _all_configs()
        corpus = [t for _, t in configs]
        for path, text in configs:
            problems += [f"{path}: {m.text}" + (f" (line {m.line})" if m.line else "")
                         for m in haproxy.lint(text, corpus) if m.level == "error"]
        binary = haproxy.haproxy_available(s.haproxy_bin)
        if binary and configs:
            ok, output = haproxy.run_haproxy_check(binary, [p for p, _ in configs])
            if not ok:
                problems.append(output)
        if problems and request.form.get("force") != "1":
            audit.warning("reload blocked by validation user=%s", g.user)
            flash("Reload NOT requested - the configuration has errors:", "danger")
            for p in problems[:10]:
                flash(p, "danger-detail")
            return redirect(url_for("main.dashboard"))
    try:
        when = haproxy.touch_trigger(s.trigger_file, g.user)
    except OSError as exc:
        audit.error("reload trigger failed user=%s error=%s", g.user, exc)
        msg = f"Could not touch trigger file {s.trigger_file}: {exc.strerror or exc}."
        if isinstance(exc, PermissionError):
            msg += " " + permission_hint(s.trigger_file)
        flash(msg, "danger")
        return redirect(url_for("main.dashboard"))
    audit.info("reload requested trigger=%s user=%s", s.trigger_file, g.user)
    flash(f"HAProxy reload requested at {when:%H:%M:%S} UTC.", "success")
    return redirect(url_for("main.dashboard"))


# -------------------------------------------------------------------- editor
@bp.get("/files/<fid>")
@login_required
def edit(fid):
    f = _get_file(fid)
    try:
        text, digest = registry().read(f)
    except FileAccessError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("main.dashboard"))
    sections = haproxy.parse_sections(text) if f.kind == "config" else []
    snippets = []
    if f.kind == "config":
        try:
            snippets = templates().list()
        except TemplateError as exc:
            flash(str(exc), "warning")
    return render_template("editor.html", file=f, text=text, digest=digest, sections=sections,
                           snippets=snippets, templates_writable=templates().writable,
                           validate_on_save=settings().validate_on_save,
                           readonly_hint=None if f.writable else permission_hint(f.path))


def _payload():
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get("content"), str):
        abort(400, description="Expected JSON body with 'content'.")
    return data


@bp.post("/api/files/<fid>/validate")
@login_required
def api_validate(fid):
    f = _get_file(fid)
    data = _payload()
    old, _ = registry().read(f)
    res = haproxy.validate(f.kind, data["content"], path=f.path, all_configs=_all_configs(),
                           haproxy_bin=settings().haproxy_bin)
    diff = "".join(difflib.unified_diff(old.splitlines(True), data["content"].replace("\r\n", "\n").splitlines(True),
                                        fromfile=f"{f.name} (on disk)", tofile=f"{f.name} (edited)"))
    sections = [asdict(s) for s in haproxy.parse_sections(data["content"])] if f.kind == "config" else []
    return jsonify(_result_json(res, diff=diff, sections=sections))


@bp.post("/api/files/<fid>")
@login_required
def api_save(fid):
    f = _get_file(fid)
    if not f.writable:
        return jsonify({"ok": False, "error": f"{f.path} is read-only for the editor. {permission_hint(f.path)}"}), 403
    data = _payload()
    content = data["content"]
    res = None
    if settings().validate_on_save and f.kind in ("config", "cert"):
        res = haproxy.validate(f.kind, content, path=f.path, all_configs=_all_configs(),
                               haproxy_bin=settings().haproxy_bin)
        if not res.ok and not data.get("force"):
            return jsonify(_result_json(res, saved=False, error="Validation failed - not saved.")), 422
    try:
        digest = registry().write(f, content, data.get("hash"))
    except ConflictError as exc:
        return jsonify({"ok": False, "saved": False, "conflict": True, "error": str(exc)}), 409
    except FileAccessError as exc:
        return jsonify({"ok": False, "saved": False, "error": str(exc)}), 400
    audit.info("save file=%s bytes=%d forced=%s user=%s", f.path, len(content),
               bool(data.get("force")), g.user)
    body = _result_json(res) if res else {"ok": True, "messages": []}
    body.update(saved=True, hash=digest)
    return jsonify(body)


# ----------------------------------------------------------------- templates
@bp.get("/templates")
@login_required
def template_list():
    store = templates()
    try:
        items = store.list()
    except TemplateError as exc:
        flash(str(exc), "danger")
        items = []
    return render_template("templates.html", templates=items, writable=store.writable,
                           unwritable_reason=None if store.writable else store.unwritable_reason(),
                           customized=store.customized, path=store.path)


@bp.get("/templates/new")
@bp.get("/templates/<tid>/edit")
@login_required
def template_edit(tid=None):
    t = {"id": "", "label": "", "text": ""}
    if tid:
        try:
            t = templates().get(tid)
        except TemplateError as exc:
            flash(str(exc), "danger")
            return redirect(url_for("main.template_list"))
    store = templates()
    return render_template("template_edit.html", template=t, writable=store.writable,
                           unwritable_reason=None if store.writable else store.unwritable_reason())


@bp.post("/templates/save")
@login_required
def template_save():
    tid = request.form.get("id") or None
    label, text = request.form.get("label", ""), request.form.get("text", "")
    try:
        t = templates().save(label, text, tid)
    except TemplateError as exc:
        flash(str(exc), "danger")
        store = templates()
        return render_template("template_edit.html", template={"id": tid or "", "label": label, "text": text},
                               writable=store.writable,
                               unwritable_reason=None if store.writable else store.unwritable_reason()), 400
    audit.info("template %s id=%s label=%r user=%s", "update" if tid else "create", t["id"], t["label"], g.user)
    flash(f"Saved template '{t['label']}'.", "success")
    return redirect(url_for("main.template_list"))


@bp.post("/templates/<tid>/delete")
@login_required
def template_delete(tid):
    try:
        t = templates().delete(tid)
    except TemplateError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("main.template_list"))
    audit.info("template delete id=%s label=%r user=%s", tid, t["label"], g.user)
    flash(f"Deleted template '{t['label']}'.", "success")
    return redirect(url_for("main.template_list"))


@bp.post("/templates/reset")
@login_required
def template_reset():
    try:
        templates().reset()
    except TemplateError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("main.template_list"))
    audit.info("template reset user=%s", g.user)
    flash("Restored the built-in templates.", "success")
    return redirect(url_for("main.template_list"))


@bp.post("/api/templates")
@login_required
def api_template_create():
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get("label"), str) or not isinstance(data.get("text"), str):
        abort(400, description="Expected JSON body with 'label' and 'text'.")
    try:
        t = templates().save(data["label"], data["text"])
    except TemplateError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    audit.info("template create id=%s label=%r user=%s", t["id"], t["label"], g.user)
    return jsonify({"ok": True, "template": t})


@bp.app_errorhandler(400)
@bp.app_errorhandler(401)
@bp.app_errorhandler(404)
@bp.app_errorhandler(413)
def http_error(err):
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "error": err.description}), err.code
    return render_template("error.html", error=err), err.code
