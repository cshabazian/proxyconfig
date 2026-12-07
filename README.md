# HAProxy Editor

# Quickstart:
```
curl -fsSL https://raw.githubusercontent.com/cshabazian/proxyconfig/main/deploy/setup-host.sh | sudo bash
```
This will configure your system as needed, explaining what it is doing and prompting for confirmation before executing, and when complete will ensure your environment is properly configured and the container is deployed with a quadlet for automatically starting.

# Description
Version 0.2.0. See [CHANGELOG.md](CHANGELOG.md) for release notes.

A small, browser-based editor for HAProxy configuration files. It runs in a
container, edits the HAProxy files mounted into it, and asks the host to
reload HAProxy by touching a trigger file. A systemd path unit on the host
watches that file, validates the configuration with `haproxy -c`, then reloads
`haproxy.service`.

```
 browser ──HTTPS──▶ [ haproxy-editor container ] ──writes──▶ /etc/haproxy/*.cfg, certs/*.pem
                                   │
                                   └─touches──▶ /run/haproxy-editor/reload.trigger
                                                          │ (inotify)
                    host: haproxy-editor-reload.path ─────┘
                          └─▶ haproxy-editor-reload.service: haproxy -c && systemctl reload haproxy
```

## Features

| ID | Requirement | Where |
|----|-------------|-------|
| FR-1 | Local username/password login and logout; session timeout; lockout after repeated failures | `app/auth.py`, `/login` |
| FR-2 | Dashboard listing every editable file with type, number of frontends/backends/listens, size and modification time | `/` |
| FR-3 | Edit a file in the browser: line numbers, HAProxy syntax highlighting, auto-indent, Tab/Shift+Tab, Ctrl+S to save, warning about unsaved changes | `/files/<id>` |
| FR-4 | Validate before saving: built-in checks (directives outside a section, duplicate or unnamed sections, frontend with no `bind`, `use_backend` pointing at an unknown backend, unbalanced quotes) plus `haproxy -c` over the whole file set when the binary is available. Saving an invalid file needs an explicit **Save anyway** | `app/haproxy.py` |
| FR-5 | Section outline (global, defaults, frontend, backend, listen, …) with click-to-jump | editor sidebar |
| FR-6 | **Insert…** templates. The built-in set covers common frontends, backends, listen sections, ACL routing, server lines and the stats page. You can edit or delete any template, add your own on the **Templates** page or with **Save as template** in the editor, and restore the defaults | `/templates`, `app/snippet_store.py` |
| FR-7 | Certificate files (`.pem`, `.crt`, `.key`, …): load a file from your computer, check the PEM structure, show subject and expiry date, and check that the key matches the certificate | editor, `check_pem` |
| FR-8 | Create new files in configured directories (for example `conf.d/` or `certs/`) | dashboard, **New file** |
| FR-9 | **Reload HAProxy** button with a confirmation dialog. It touches the trigger file and is blocked if the configuration has errors | `/reload` |
| FR-10 | Shows a diff of your changes against the file on disk. A save is refused if the file changed on disk since you opened it | **Changes** tab |
| FR-11 | Audit log on stdout: logins, saves, file creation and deletion, template changes and reload requests | `audit` logger |
| FR-12 | `/healthz` endpoint and a container HEALTHCHECK | |

## Configuration (environment variables)

| Variable | Default | Purpose |
|----------|---------|---------|
| `HAPROXY_CONFIG_FILES` | `/etc/haproxy/haproxy.cfg` (image) | Comma-separated files that can be edited. Their order is the `-f` order used by `haproxy -c` |
| `HAPROXY_CONFIG_DIRS` | `/etc/haproxy/conf.d,/etc/haproxy/certs` (image) | Comma-separated directories. Every regular file directly inside them can be edited, and new files can be created there |
| `HAPROXY_TRIGGER_FILE` | `/run/haproxy-editor/reload.trigger` | File rewritten to request a reload |
| `ADMIN_USERNAME` | `admin` | Login name |
| `ADMIN_PASSWORD_HASH` | – | **Required** (or `ADMIN_PASSWORD`). Generate it with `hash-password` (see below) |
| `ADMIN_PASSWORD` | – | Plain-text alternative to the hash. Not recommended; the app logs a warning |
| `SECRET_KEY` | random per start | Signs session cookies. Set it, or every restart logs users out |
| `SESSION_TIMEOUT_MINUTES` | `60` | Idle timeout |
| `COOKIE_SECURE` | `false` | Set to `true` when the editor is served over HTTPS |
| `LOGIN_MAX_ATTEMPTS` / `LOGIN_LOCKOUT_SECONDS` | `5` / `300` | Login throttling per client address |
| `HAPROXY_BIN` | `haproxy` | Binary used for `haproxy -c`. Without it, only the built-in checks run |
| `VALIDATE_ON_SAVE` / `VALIDATE_BEFORE_RELOAD` | `true` / `true` | Turn validation gates on or off |
| `TEMPLATES_FILE` | `/var/lib/haproxy-editor/templates.json` | Where your templates for the **Insert…** menu are stored. The directory must be writable; the compose file mounts the `haproxy-editor-data` volume there |
| `MAX_FILE_BYTES` | `5242880` | Largest file the editor will open or save |
| `LISTEN_HOST` / `LISTEN_PORT` | `0.0.0.0` / `8080` | Address and port inside the container |
| `EDITOR_BIND` / `EDITOR_PORT` | `0.0.0.0` / `8080` | Compose only: host address and port the editor is published on. Set `EDITOR_BIND=127.0.0.1` to keep it local |
| `TRUSTED_PROXY` | – | IP of a TLS-terminating reverse proxy whose `X-Forwarded-*` headers are trusted |

Every secret can also be read from a file through a `*_FILE` variable, for
example `ADMIN_PASSWORD_HASH_FILE=/run/secrets/hapedit_hash` or
`SECRET_KEY_FILE`. This works with `podman secret` and Docker secrets.

## Build

```bash
podman build -t haproxy-editor -f Containerfile .
```

The image builds on the Red Hat Hardened Image
`registry.access.redhat.com/hi/python:latest`, which is used for both the
build stage and the runtime stage. Every `RUN` step uses exec form, so the
build works even if the image has no shell. The build stage needs `pip`. If
your copy of the image doesn't include it, point `BUILDER_IMAGE` at the
image's builder variant, which must have the same Python version:

```bash
podman build --build-arg BUILDER_IMAGE=registry.access.redhat.com/hi/python:latest-builder -t haproxy-editor -f Containerfile .
```

To build on a different base image entirely:

```bash
podman build --build-arg BUILDER_IMAGE=docker.io/library/python:3.12-slim --build-arg RUNTIME_IMAGE=docker.io/library/python:3.12-slim -t haproxy-editor -f Containerfile .
```

The runtime image has no shell and no pip. It runs as UID 1001 with a
read-only root filesystem.

## Quick install (prebuilt image)

To set up a HAProxy host without cloning or building anything, run:

```bash
curl -fsSL https://raw.githubusercontent.com/cshabazian/proxyconfig/main/deploy/setup-host.sh | sudo bash
```

[`deploy/setup-host.sh`](deploy/setup-host.sh) explains each step and asks
before it changes anything. It:

1. installs `podman`, `acl` and `haproxy` if they are missing
2. works out the host UID of the container's user (rootful by default, or `--rootless USER`)
3. grants that UID access to the HAProxy files with POSIX ACLs
4. creates the reload trigger directory and the `haproxy-editor-reload` units
5. pulls the image (`docker.io/cshabazian/proxyconfig:latest`, change it with `--image`)
6. asks for the admin password and stores only its hash, in
   `/etc/haproxy-editor/haproxy-editor.env` (mode 0600)
7. installs the editor as a Podman Quadlet service, `haproxy-editor.service`,
   which starts at boot
8. opens the port in firewalld and checks that the editor answers

Running it again is safe. Steps that are already done are reported and
skipped, so you can also re-run it to change a setting, update the image or
reset the password. Pass options after `bash -s --`:

```bash
curl -fsSL https://raw.githubusercontent.com/cshabazian/proxyconfig/main/deploy/setup-host.sh | sudo bash -s -- --dry-run
curl -fsSL https://raw.githubusercontent.com/cshabazian/proxyconfig/main/deploy/setup-host.sh | sudo bash -s -- --bind 127.0.0.1 --port 9090
```

Run it with `--help` to see every option. `--yes` runs it unattended; without
`--password-file`, it then generates an admin password and prints it once.

If you'd rather read the script before running it:

```bash
curl -fsSLO https://raw.githubusercontent.com/cshabazian/proxyconfig/main/deploy/setup-host.sh
less setup-host.sh
sudo bash setup-host.sh
```

The sections below describe the manual setup for a self-built image.

## Host setup (once, as root on the HAProxy host)

The editor runs as **UID 1001 inside the container**. That user needs write
access on the host to the HAProxy files and to the trigger directory. If it
doesn't have it, you will see:

- `haproxy.cfg` shown as **Read-only** after logging in
- "The trigger file is not writable by the editor" in **Apply changes**
- "Could not create web.cfg: Permission denied" when you create a file

The install script sets all of this up:

```bash
sudo ./deploy/install-host-units.sh --dry-run   # show what it would do
sudo ./deploy/install-host-units.sh
podman restart haproxy-editor
```

The script:

1. **Works out the host UID.** Container UID 1001 maps to a different UID on
   the host, depending on how the container runs:

   | How the container runs | Host UID for container UID 1001 | Script option |
   |------------------------|---------------------------------|---------------|
   | Rootless Podman as `alice`, `/etc/subuid` has `alice:100000:65536` | `100000 + 1001 - 1` = **101000** | `--rootless alice` (the default when started with `sudo` by a user that has a sub-UID range) |
   | Rootful Podman or Docker | **1001** | `--rootful` |
   | Anything else, for example `--userns=keep-id:uid=1001,gid=1001` | your choice | `--uid N` |

   To check the mapping of a running rootless container, run
   `podman top haproxy-editor huser user`.

2. **Grants access with POSIX ACLs.** It gives `rw` on `haproxy.cfg`, and
   `rwx` plus a default ACL on `conf.d/` and `certs/`. It creates any
   directory that is missing (`certs/` gets mode `0750`). Ownership and the
   normal mode bits stay as they are, so HAProxy and other tools are not
   affected. Use `--config-files` and `--config-dirs` for other paths.

3. **Creates the trigger directory.** It installs
   `/etc/tmpfiles.d/haproxy-editor.conf`, which creates
   `/run/haproxy-editor/reload.trigger` owned by the editor UID. The entry is
   re-applied at every boot, because `/run` is a tmpfs.

4. **Installs the systemd units.** `haproxy-editor-reload.path` watches the
   trigger file. `haproxy-editor-reload.service` runs `haproxy -c` and then
   `systemctl reload-or-restart haproxy`. If the check fails, HAProxy is
   **not** reloaded, and the error goes to
   `journalctl -u haproxy-editor-reload.service`. Use `--no-units` to change
   permissions only.

Notes:

- Some editors (for example vim with `backupcopy=no`) save by replacing the
  file, which can drop its ACL. If `haproxy.cfg` turns read-only again after
  you edit it by hand, re-run the script. The HAProxy Editor itself rewrites
  files in place, so it keeps ACLs.
- **SELinux:** do not mount the HAProxy files with `:Z` or `:z`. Relabelling
  them to `container_file_t` stops HAProxy itself from reading them. The
  compose file uses `security_opt: label=disable` for this container instead.

## Run

### With compose

```bash
cp .env.example .env
```

```bash
podman run --rm -it haproxy-editor hash-password
```

Put the printed hash in `ADMIN_PASSWORD_HASH` in `.env`, and set `SECRET_KEY`
(for example from `openssl rand -hex 32`). Then start it:

```bash
podman-compose up -d
```

`docker compose up -d` works too. The editor listens on all interfaces at
`http://<host>:8080`. The login page sends the password in clear text over
plain HTTP, so on anything but a trusted network, either:

- put it behind a TLS reverse proxy and set `COOKIE_SECURE=true`, or
- set `EDITOR_BIND=127.0.0.1` in `.env` to publish it on localhost only.

Open the port in the host firewall if you need to (for example
`sudo firewall-cmd --add-port=8080/tcp --permanent && sudo firewall-cmd --reload`).

### With plain podman

```bash
podman run -d --name haproxy-editor --read-only --tmpfs /tmp --cap-drop ALL --security-opt label=disable --security-opt no-new-privileges -p 8080:8080 -e ADMIN_PASSWORD_HASH="$HASH" -e SECRET_KEY="$(openssl rand -hex 32)" -v /etc/haproxy:/etc/haproxy -v /run/haproxy-editor:/run/haproxy-editor -v haproxy-editor-data:/var/lib/haproxy-editor haproxy-editor
```

### Local development (no container)

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
```

```bash
ADMIN_PASSWORD=dev SECRET_KEY=dev HAPROXY_CONFIG_FILES=examples/haproxy.cfg HAPROXY_CONFIG_DIRS=examples/conf.d,examples/certs HAPROXY_TRIGGER_FILE=/tmp/reload.trigger TEMPLATES_FILE=/tmp/hapedit-templates.json LISTEN_HOST=127.0.0.1 .venv/bin/python -m app
```

## Test

```bash
.venv/bin/python -m pytest -q
```

The smoke tests cover: login, lockout, CSRF and open-redirect protection, the
dashboard, the editor page, validation, saving, conflict detection, the
invalid-config gate, templates (create, edit, delete, restore, the editor's
**Save as template**, and an unwritable or corrupt store), file creation (including path-traversal and symlink
attempts), the reload trigger and the reload gate. If `openssl` is installed
they also check certificates, and if `haproxy` is installed they run a real
`haproxy -c` integration test.

## Usage

1. Log in. The overview lists every file the editor can reach.
2. Open a file. Use **Sections** to jump around and **Insert…** to add a new
   frontend, backend and so on. **Validate** shows problems, with links to the
   offending lines, the `haproxy -c` output and a diff.
3. **Save** (or press Ctrl+S). Invalid files are not saved unless you
   confirm **Save anyway**.
4. Back on the overview, click **Reload HAProxy**. The host validates the
   configuration again before it reloads.

### Templates

The **Insert…** menu in the editor lists your templates. Choosing one inserts
it below the cursor line. To manage them, open **Templates** in the sidebar,
or choose **Manage templates…** at the bottom of the menu:

- **New template** adds one. Indent lines that belong inside a section, such
  as `server` or `acl` lines, so they can go into an existing frontend or
  backend.
- Click a template's name to change its name or text. The built-in templates
  can be changed too, for example to use your own backend names or addresses.
- **Delete** removes a template from the menu. Files that already contain its
  text are not changed.
- **Restore defaults** brings back the built-in set and removes your own
  templates.

In the editor you can also select some lines and click **Save as template**.

#### Template fields

A template can ask for values when you insert it. Write a field name in angle
brackets:

```
    server <hostname> <address_default_10.0.0.10>:8080 check inter 2s fall 3 rise 2
```

Choosing this template opens a form with one entry per field: `hostname` is
empty, and `address` is filled in with `10.0.0.10`. The values replace the
fields, without the angle brackets. A field name starts with a letter and may
contain letters, digits, `_`, `.` and `-`; `_default_` separates the name
from its default value.

When a field appears more than once, each place gets its own entry. The later
entries start with the first entry's value (its default, or what you type into
it) and you can still change them one by one. A later occurrence with its own
`_default_` starts with that value instead. The values are used for that one
insertion only and are not stored, so the next insertion starts again with
blank or default values. To insert a literal `<`, write `\<`.

Templates are stored in one JSON file, `TEMPLATES_FILE`. The compose file
keeps it on the named volume `haproxy-editor-data`, so it survives rebuilding
the container. If the directory is not writable, the built-in templates still
work, and the Templates page explains how to fix it. To back up your
templates:

```bash
podman cp haproxy-editor:/var/lib/haproxy-editor/templates.json .
```

### Certificates

To update a certificate, open the `.pem` file under `certs/`, choose **Load
from disk…**, check the subject and expiry shown by **Validate**, then save
and reload.

## Assumptions

1. **Stack:** Python 3.12 with Flask, Jinja2 and waitress. Pages are rendered
   on the server, with a little plain JavaScript for the editor; there is no
   build step and nothing is loaded from a CDN. Red Hat Hardened Images ship
   Python, which satisfies "deployable in a Red Hat Hardened Image".
2. **No database.** The configuration files are the only data. Credentials and
   settings come from environment variables or secret files.
3. **Single user, single role.** The authenticated user is the "proxy admin"
   with full access. There is no user management UI.
4. **Files are passed as env vars** in the form `HAPROXY_CONFIG_FILES`
   (explicit files) plus `HAPROXY_CONFIG_DIRS` (directories, for `conf.d` and
   certificates), and are bind-mounted into the container.
5. **Reload mechanism:** "touch" means opening the trigger file, writing a
   timestamp line and closing it. That raises IN_CLOSE_WRITE, which a systemd
   `PathChanged=` unit reliably sees. The sample units reload with
   `systemctl reload-or-restart haproxy.service` after `haproxy -c` passes.
6. **No backups or history** (the spec says retention: none). Safeguards are
   instead the conflict check, the diff preview and validation gates on save
   and reload. Files are rewritten in place (same inode) so single-file bind
   mounts keep working.
7. **Validation:** `haproxy -c` runs only if a `haproxy` binary exists in the
   container. The hardened Python image does not include one, so in the
   default image the editor runs its built-in checks and the host unit does
   the authoritative `haproxy -c`.
8. **Security defaults:** scrypt password hashes, a CSRF token on every POST,
   a strict Content-Security-Policy (no inline scripts), SameSite=Strict
   HttpOnly cookies, login throttling, editable paths restricted to an
   allow-list (no paths from the browser, symlink escapes ignored, safe file
   names only), a non-root user, a read-only root filesystem and all
   capabilities dropped. Since 0.2.0 the port is published on all interfaces
   (`0.0.0.0`) by default. Use `EDITOR_BIND=127.0.0.1` to limit it. TLS is
   expected to be provided by a reverse proxy, for example HAProxy itself.
9. **Out of scope:** editing arbitrary host files, starting or stopping
   services directly from the container, HAProxy runtime API and stats,
   multi-user roles, file deletion, file history, and generating or ordering
   certificates (ACME).
10. **Non-functional:** one user, one instance, no horizontal scaling. Pages
    respond within a second for files up to 5 MB. The UI is English only and
    targets current Chrome, Firefox, Edge and Safari. It follows the light or
    dark preference of the operating system.
11. **Testing:** basic pytest smoke tests, per the spec. There is no coverage
    target.
12. **Milestones followed:** M1 was login, file list, edit and save, and
    reload trigger, built end to end. M2 added validation, conflict detection
    and diff. M3 added outline, snippets, certificate checks, new files and
    styling. M4 added the container, compose, systemd units and docs.

## Troubleshooting

| Symptom | Cause | Fix |
|---------|-------|-----|
| `haproxy.cfg` is **Read-only**, or saving gives "Permission denied writing …" | The editor's host UID has no write access to the file | `sudo ./deploy/install-host-units.sh`, then restart the container |
| "The trigger file is not writable by the editor" | `/run/haproxy-editor` is missing, not mounted, or owned by another UID (after a reboot without the tmpfiles entry, for example) | As above. Check that the container mounts `/run/haproxy-editor` |
| "Could not create *name*: permission denied" | The editor cannot write to the directory | As above |
| "… does not exist on the host" when creating a file | A directory in `HAPROXY_CONFIG_DIRS` (for example `certs/`) is missing | As above; the script creates missing directories |
| Reload requested, but HAProxy did not reload | The host unit's `haproxy -c` failed, or the units are not installed | `journalctl -u haproxy-editor-reload.service`, `systemctl status haproxy-editor-reload.path` |

The error messages in the UI name the UID the editor runs as inside the
container. See [Host setup](#host-setup-once-as-root-on-the-haproxy-host) for
how that maps to a host UID.

## Limitations

- `registry.access.redhat.com/hi/python:latest` could not be pulled in the
  build environment because the network blocked that host. The same
  `Containerfile` was built and tested end to end with `python:3.12-slim`
  through the build arguments. The hardened image must provide `python3` on
  `PATH`, and `pip` in the build stage.
- The systemd units were written against the stock RHEL `haproxy.service`
  (`/etc/haproxy/haproxy.cfg` plus `/etc/haproxy/conf.d`) but have not been run
  on a live RHEL host.
