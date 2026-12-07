"""Smoke tests for the HAProxy editor (run with: pytest -q)."""
from __future__ import annotations

import os
import re
import shutil
import subprocess

import pytest

from app import create_app
from app.auth import hash_password
from app.config import ConfigError, Settings
from app.files import file_id

VALID_CFG = """global
    maxconn 100

defaults
    mode http
    timeout connect 5s
    timeout client 30s
    timeout server 30s

frontend fe
    bind 127.0.0.1:18080
    default_backend be

backend be
    server s1 127.0.0.1:9000
"""


@pytest.fixture
def env(tmp_path):
    cfg = tmp_path / "haproxy.cfg"
    cfg.write_text(VALID_CFG)
    confd = tmp_path / "conf.d"
    confd.mkdir()
    (confd / "50-extra.cfg").write_text("backend be_extra\n    server x 127.0.0.1:9001\n")
    certs = tmp_path / "certs"
    certs.mkdir()
    trigger_dir = tmp_path / "run"
    trigger_dir.mkdir()
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    settings = Settings(
        config_files=[str(cfg)],
        config_dirs=[str(confd), str(certs)],
        trigger_file=str(trigger_dir / "reload.trigger"),
        haproxy_bin=os.environ.get("TEST_HAPROXY_BIN", "haproxy-not-installed"),
        admin_username="admin",
        admin_password_hash=hash_password("s3cret-pass"),
        secret_key="test-secret",
        login_max_attempts=3,
        templates_file=str(data_dir / "templates.json"),
    )
    settings.finalize()
    app = create_app(settings)
    app.testing = True
    return {"app": app, "client": app.test_client(), "cfg": cfg, "confd": confd, "certs": certs,
            "trigger": trigger_dir / "reload.trigger", "settings": settings,
            "templates": data_dir / "templates.json"}


def csrf(client, path="/login"):
    html = client.get(path).get_data(as_text=True)
    return re.search(r'name="csrf-token" content="([^"]+)"', html).group(1)


def login(client, password="s3cret-pass"):
    token = csrf(client)
    return client.post("/login", data={"username": "admin", "password": password, "csrf_token": token})


@pytest.fixture
def authed(env):
    resp = login(env["client"])
    assert resp.status_code == 302
    env["token"] = csrf(env["client"], "/")
    return env


def api(env, path, **body):
    return env["client"].post(path, json=body, headers={"X-CSRF-Token": env["token"], "Accept": "application/json"})


# ------------------------------------------------------------------- startup
def test_requires_credentials():
    with pytest.raises(ConfigError):
        Settings(admin_password_hash=None, admin_password=None).finalize()


def test_healthz(env):
    assert env["client"].get("/healthz").get_json() == {"status": "ok"}


# --------------------------------------------------------------------- auth
def test_dashboard_requires_login(env):
    resp = env["client"].get("/")
    assert resp.status_code == 302 and "/login" in resp.headers["Location"]


def test_bad_password_rejected_and_throttled(env):
    for _ in range(3):
        assert login(env["client"], "wrong").status_code == 401
    assert login(env["client"]).status_code == 429  # locked out even with right password


def test_login_without_csrf_rejected(env):
    resp = env["client"].post("/login", data={"username": "admin", "password": "s3cret-pass"})
    assert resp.status_code == 400


def test_open_redirect_blocked(env):
    token = csrf(env["client"])
    resp = env["client"].post("/login?next=//evil.example/", data={
        "username": "admin", "password": "s3cret-pass", "csrf_token": token})
    assert resp.headers["Location"] == "/"


def test_logout(authed):
    authed["client"].post("/logout", data={"csrf_token": authed["token"]})
    assert authed["client"].get("/").status_code == 302


# ---------------------------------------------------------------- dashboard
def test_dashboard_lists_files(authed):
    html = authed["client"].get("/").get_data(as_text=True)
    assert "haproxy.cfg" in html and "50-extra.cfg" in html
    assert "1 frontend" in html and "Reload HAProxy" in html
    assert "Content-Security-Policy" in authed["client"].get("/").headers


def test_editor_page_loads(authed):
    fid = file_id(str(authed["cfg"]))
    html = authed["client"].get(f"/files/{fid}").get_data(as_text=True)
    assert "frontend" in html and 'id="code"' in html and "fe</span>" in html


def test_unknown_file_404(authed):
    assert authed["client"].get("/files/deadbeefdeadbeef").status_code == 404
    assert api(authed, "/api/files/deadbeefdeadbeef", content="x").status_code == 404


# ------------------------------------------------------------- edit & save
def test_validate_reports_lint_problems(authed):
    fid = file_id(str(authed["cfg"]))
    r = api(authed, f"/api/files/{fid}/validate", content=VALID_CFG.replace("default_backend be", "default_backend nope"))
    data = r.get_json()
    assert r.status_code == 200
    assert any("unknown backend 'nope'" in m["text"] for m in data["messages"])
    assert "+    default_backend nope" in data["diff"]


def test_save_roundtrip(authed):
    fid = file_id(str(authed["cfg"]))
    client = authed["client"]
    html = client.get(f"/files/{fid}").get_data(as_text=True)
    digest = re.search(r'"hash": "([0-9a-f]+)"', html).group(1)
    new = VALID_CFG + "\nbackend be2\n    server s2 127.0.0.1:9002\n"
    r = api(authed, f"/api/files/{fid}", content=new, hash=digest)
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["saved"] is True
    assert authed["cfg"].read_text() == new


def test_save_conflict_detected(authed):
    fid = file_id(str(authed["cfg"]))
    r = api(authed, f"/api/files/{fid}", content=VALID_CFG, hash="0" * 64)
    assert r.status_code == 409 and r.get_json()["conflict"]


def test_invalid_config_blocked_unless_forced(authed):
    fid = file_id(str(authed["cfg"]))
    bad = "    maxconn 10\n" + VALID_CFG  # directive before any section
    r = api(authed, f"/api/files/{fid}", content=bad)
    assert r.status_code == 422 and r.get_json()["saved"] is False
    assert authed["cfg"].read_text() == VALID_CFG
    r = api(authed, f"/api/files/{fid}", content=bad, force=True)
    assert r.status_code == 200 and authed["cfg"].read_text() == bad


def test_save_requires_csrf(authed):
    fid = file_id(str(authed["cfg"]))
    r = authed["client"].post(f"/api/files/{fid}", json={"content": "x"})
    assert r.status_code == 400


def test_create_file_in_dir(authed):
    r = authed["client"].post("/files/new", data={"directory": str(authed["confd"]), "name": "60-new.cfg",
                                                  "csrf_token": authed["token"]})
    assert r.status_code == 302
    assert (authed["confd"] / "60-new.cfg").exists()


@pytest.mark.parametrize("name", ["../evil.cfg", "a/b.cfg", ".hidden", ""])
def test_create_file_rejects_bad_names(authed, name):
    authed["client"].post("/files/new", data={"directory": str(authed["confd"]), "name": name,
                                              "csrf_token": authed["token"]})
    assert not (authed["confd"].parent / "evil.cfg").exists()
    assert sorted(p.name for p in authed["confd"].iterdir()) == ["50-extra.cfg"]


def test_create_file_rejects_unlisted_dir(authed, tmp_path):
    authed["client"].post("/files/new", data={"directory": str(tmp_path), "name": "x.cfg",
                                              "csrf_token": authed["token"]})
    assert not (tmp_path / "x.cfg").exists()


def test_delete_file_in_dir(authed):
    target = authed["confd"] / "50-extra.cfg"
    html = authed["client"].get("/").get_data(as_text=True)
    assert f"/files/{file_id(str(target))}/delete" in html
    r = authed["client"].post(f"/files/{file_id(str(target))}/delete", data={"csrf_token": authed["token"]},
                              follow_redirects=True)
    assert r.status_code == 200
    assert "Deleted 50-extra.cfg" in r.get_data(as_text=True)
    assert not target.exists()


def test_delete_explicit_file_refused(authed):
    fid = file_id(str(authed["cfg"]))
    assert f"/files/{fid}/delete" not in authed["client"].get("/").get_data(as_text=True)
    r = authed["client"].post(f"/files/{fid}/delete", data={"csrf_token": authed["token"]}, follow_redirects=True)
    assert "cannot be deleted" in r.get_data(as_text=True)
    assert authed["cfg"].exists()


def test_delete_requires_csrf(authed):
    target = authed["confd"] / "50-extra.cfg"
    r = authed["client"].post(f"/files/{file_id(str(target))}/delete")
    assert r.status_code in (400, 403)
    assert target.exists()


def test_delete_unknown_file_404(authed):
    r = authed["client"].post("/files/0000000000000000/delete", data={"csrf_token": authed["token"]})
    assert r.status_code == 404


def test_delete_in_unwritable_dir_explains_fix(authed):
    if os.geteuid() == 0:
        pytest.skip("root ignores directory permissions")
    target = authed["confd"] / "50-extra.cfg"
    authed["confd"].chmod(0o555)
    try:
        html = authed["client"].get("/").get_data(as_text=True)
        assert f"/files/{file_id(str(target))}/delete" not in html
        r = authed["client"].post(f"/files/{file_id(str(target))}/delete", data={"csrf_token": authed["token"]},
                                  follow_redirects=True)
        html = r.get_data(as_text=True)
        assert "Could not delete 50-extra.cfg: permission denied" in html and "install-host-units.sh" in html
        assert target.exists()
    finally:
        authed["confd"].chmod(0o755)


def test_symlink_escape_not_listed(authed, tmp_path):
    secret = tmp_path / "outside.txt"
    secret.write_text("secret")
    os.symlink(secret, authed["confd"] / "link.cfg")
    html = authed["client"].get("/").get_data(as_text=True)
    assert "link.cfg" not in html


# -------------------------------------------------------------------- reload
def test_reload_touches_trigger(authed):
    r = authed["client"].post("/reload", data={"csrf_token": authed["token"]})
    assert r.status_code == 302
    assert authed["trigger"].exists()
    assert "reload requested by admin" in authed["trigger"].read_text()


def test_reload_blocked_when_config_invalid(authed):
    authed["cfg"].write_text("    stray directive\n" + VALID_CFG)
    authed["client"].post("/reload", data={"csrf_token": authed["token"]})
    assert not authed["trigger"].exists()
    html = authed["client"].get("/").get_data(as_text=True)
    assert "Reload NOT requested" in html


# ---------------------------------------------------------------- certificates
@pytest.mark.skipif(not shutil.which("openssl"), reason="openssl not installed")
def test_certificate_validation(authed, tmp_path):
    key, crt = tmp_path / "k.pem", tmp_path / "c.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key),
                    "-out", str(crt), "-days", "90", "-subj", "/CN=test.example"], check=True, capture_output=True)
    bundle = crt.read_text() + key.read_text()
    pem = authed["certs"] / "test.example.pem"
    pem.write_text("")
    fid = file_id(str(pem))
    data = api(authed, f"/api/files/{fid}/validate", content=bundle).get_json()
    texts = " ".join(m["text"] for m in data["messages"])
    assert data["ok"] and "test.example" in texts and "matches" in texts
    assert api(authed, f"/api/files/{fid}/validate", content="garbage").get_json()["ok"] is False


# ------------------------------------------------------------ real haproxy -c
@pytest.mark.skipif(not shutil.which("haproxy"), reason="haproxy not installed")
def test_haproxy_check_integration(authed):
    authed["settings"].haproxy_bin = "haproxy"
    fid = file_id(str(authed["cfg"]))
    ok = api(authed, f"/api/files/{fid}/validate", content=VALID_CFG).get_json()
    assert ok["haproxy_ran"] and ok["ok"], ok
    bad = api(authed, f"/api/files/{fid}/validate", content=VALID_CFG.replace("maxconn 100", "maxconnx 100")).get_json()
    assert bad["haproxy_ran"] and not bad["ok"]
    assert "maxconnx" in bad["haproxy_output"]


# ------------------------------------------------------- host permissions
needs_non_root = pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file permissions")


@needs_non_root
def test_readonly_file_explains_fix(authed):
    authed["cfg"].chmod(0o444)
    fid = file_id(str(authed["cfg"]))
    html = authed["client"].get(f"/files/{fid}").get_data(as_text=True)
    assert "Read-only" in html and "install-host-units.sh" in html
    r = api(authed, f"/api/files/{fid}", content=VALID_CFG)
    assert r.status_code == 403 and f"UID {os.getuid()}" in r.get_json()["error"]


@needs_non_root
def test_create_in_unwritable_dir_explains_fix(authed):
    authed["confd"].chmod(0o555)
    try:
        r = authed["client"].post("/files/new", data={"directory": str(authed["confd"]), "name": "web.cfg",
                                                      "csrf_token": authed["token"]}, follow_redirects=True)
        html = r.get_data(as_text=True)
        assert "Could not create web.cfg: permission denied" in html and "install-host-units.sh" in html
        assert "(read-only)" in html
    finally:
        authed["confd"].chmod(0o755)


def test_create_in_missing_dir_reported(authed):
    shutil.rmtree(authed["certs"])
    r = authed["client"].post("/files/new", data={"directory": str(authed["certs"]), "name": "a.pem",
                                                  "csrf_token": authed["token"]}, follow_redirects=True)
    html = r.get_data(as_text=True)
    assert "does not exist on the host" in html and "(missing)" in html


@needs_non_root
def test_unwritable_trigger_explains_fix(authed):
    authed["trigger"].parent.chmod(0o555)
    try:
        html = authed["client"].get("/").get_data(as_text=True)
        assert "trigger file is not writable" in html and f"UID {os.getuid()}" in html
    finally:
        authed["trigger"].parent.chmod(0o755)


# ------------------------------------------------------------------ templates
def _template_ids(env):
    return {t["label"]: t["id"] for t in env["app"].extensions["templates"].list()}


def test_builtin_templates_in_insert_menu(authed):
    fid = file_id(str(authed["cfg"]))
    html = authed["client"].get(f"/files/{fid}").get_data(as_text=True)
    assert "Backend (round-robin)" in html and "Manage templates" in html and "Save as template" in html
    assert not authed["templates"].exists()  # nothing written until the first change


def test_create_template_appears_in_editor(authed):
    r = authed["client"].post("/templates/save", data={
        "label": "My backend", "text": "\r\n\nbackend be_mine\r\n    server a 10.1.1.1:80 check\n\n  ",
        "csrf_token": authed["token"]})
    assert r.status_code == 302
    t = authed["app"].extensions["templates"].get(_template_ids(authed)["My backend"])
    assert t["text"] == "backend be_mine\n    server a 10.1.1.1:80 check\n"
    fid = file_id(str(authed["cfg"]))
    html = authed["client"].get(f"/files/{fid}").get_data(as_text=True)
    assert "My backend" in html and "Backend (round-robin)" in html


def test_edit_builtin_template(authed):
    tid = _template_ids(authed)["Server line"]
    authed["client"].post("/templates/save", data={
        "id": tid, "label": "Server line (fast checks)", "text": "    server s 10.0.0.1:80 check inter 500ms",
        "csrf_token": authed["token"]})
    ids = _template_ids(authed)
    assert "Server line" not in ids and ids["Server line (fast checks)"] == tid
    assert "inter 500ms" in authed["client"].get(f"/templates/{tid}/edit").get_data(as_text=True)


def test_delete_and_restore_templates(authed):
    tid = _template_ids(authed)["Stats page"]
    r = authed["client"].post(f"/templates/{tid}/delete", data={"csrf_token": authed["token"]}, follow_redirects=True)
    assert "Deleted template" in r.get_data(as_text=True)
    assert "Stats page" not in _template_ids(authed)
    fid = file_id(str(authed["cfg"]))
    assert "Stats page" not in authed["client"].get(f"/files/{fid}").get_data(as_text=True)
    authed["client"].post("/templates/reset", data={"csrf_token": authed["token"]})
    assert "Stats page" in _template_ids(authed) and not authed["templates"].exists()


@pytest.mark.parametrize("label,text,error", [
    ("", "backend x", "Give the template a name"),
    ("Empty", "   \n ", "The template is empty"),
    ("backend (ROUND-robin)", "backend x", "already exists"),
])
def test_template_validation(authed, label, text, error):
    r = authed["client"].post("/templates/save", data={"label": label, "text": text, "csrf_token": authed["token"]})
    assert r.status_code == 400 and error in r.get_data(as_text=True)
    assert not authed["templates"].exists()


def test_template_api_from_editor(authed):
    r = api(authed, "/api/templates", label="ACL block", text="    acl a path_beg /api\n    use_backend be if a\n")
    data = r.get_json()
    assert r.status_code == 200 and data["ok"] and data["template"]["label"] == "ACL block"
    assert data["template"]["text"].startswith("    acl a")
    r = api(authed, "/api/templates", label="ACL block", text="x")
    assert r.status_code == 400 and "already exists" in r.get_json()["error"]


def test_template_changes_require_csrf(authed):
    tid = _template_ids(authed)["Stats page"]
    assert authed["client"].post(f"/templates/{tid}/delete").status_code == 400
    assert authed["client"].post("/api/templates", json={"label": "x", "text": "y"}).status_code == 400
    assert "Stats page" in _template_ids(authed)


def test_templates_require_login(env):
    assert env["client"].get("/templates").status_code == 302


def test_templates_unwritable_explained(authed, tmp_path):
    authed["app"].extensions["templates"].path = str(tmp_path / "missing" / "templates.json")
    html = authed["client"].get("/templates").get_data(as_text=True)
    assert "does not exist in the container" in html and "New template" not in html
    r = authed["client"].post("/templates/save", data={"label": "x", "text": "y", "csrf_token": authed["token"]})
    assert r.status_code == 400 and "does not exist in the container" in r.get_data(as_text=True)
    fid = file_id(str(authed["cfg"]))
    html = authed["client"].get(f"/files/{fid}").get_data(as_text=True)
    assert "Backend (round-robin)" in html and "Save as template" not in html


def test_corrupt_templates_file_reported(authed):
    authed["templates"].write_text("{not json")
    html = authed["client"].get("/templates").get_data(as_text=True)
    assert "Could not read" in html
    fid = file_id(str(authed["cfg"]))
    assert authed["client"].get(f"/files/{fid}").status_code == 200


def test_template_fields_kept_verbatim(authed):
    """Field placeholders are stored as written; the editor fills them in on insert."""
    text = "    server <hostname> <addr_default_10.0.0.10>:8080 check # <hostname>\n"
    r = authed["client"].post("/templates/save", data={
        "label": "Server with fields", "text": text, "csrf_token": authed["token"]})
    assert r.status_code == 302
    t = authed["app"].extensions["templates"].get(_template_ids(authed)["Server with fields"])
    assert t["text"] == text
    fid = file_id(str(authed["cfg"]))
    html = authed["client"].get(f"/files/{fid}").get_data(as_text=True)
    assert 'id="fields-dialog"' in html
    # the template reaches the page as JSON with "<" escaped, never as markup
    assert "\\u003chostname\\u003e" in html and "<hostname>" not in html
