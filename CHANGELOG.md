# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `deploy/setup-host.sh` sets up a host to run the prebuilt image in one
  step, and works when piped from `curl` into `sudo bash`. It installs missing
  packages, grants file access, creates the reload trigger and units, pulls the
  image, stores the admin login as a hash, and runs the editor as a Podman
  Quadlet service that starts at boot. Each step explains itself and asks
  first. Re-running it only changes what is missing or different. Supports
  `--dry-run`, `--yes` and rootless Podman (`--rootless USER`).
- Templates for the editor's **Insert…** menu can be managed. A new
  **Templates** page lists them. You can add your own, edit or delete any
  template, including the built-in ones, and restore the built-in set. In the
  editor, **Save as template** turns the selected lines into a template, and
  **Manage templates…** at the bottom of the menu opens the Templates page.
  Template changes are written to the audit log.
- Template fields. A template can contain `<name>` placeholders. When you
  insert it, a form asks for each value and shows a preview; the values
  replace the placeholders. `<name_default_VALUE>` fills in VALUE. Repeated
  fields start with the first entry's value and can be changed individually.
  Values are not stored. `\<` inserts a literal `<`.
- `TEMPLATES_FILE` (default `/var/lib/haproxy-editor/templates.json`) sets
  where templates are stored. The image declares `/var/lib/haproxy-editor` as
  a volume owned by UID 1001, and the compose file mounts the named volume
  `haproxy-editor-data` there. Add
  `-v haproxy-editor-data:/var/lib/haproxy-editor` to a plain `podman run`.
  Without a writable volume the built-in templates still work, but changes
  cannot be saved.
- Files in a configured directory (`HAPROXY_CONFIG_DIRS`) can be deleted from
  the dashboard. A confirmation dialog asks first, and each deletion is written
  to the audit log. Files listed in `HAPROXY_CONFIG_FILES` cannot be deleted,
  because they are usually individual bind mounts. Reload HAProxy afterwards to
  apply the change.

## [0.2.0] - 2026-11-30

### Changed

- The compose file publishes the editor on `0.0.0.0` (all interfaces) instead
  of `127.0.0.1`. The new `EDITOR_BIND` variable controls this; set
  `EDITOR_BIND=127.0.0.1` to get the old behaviour back. The README's plain
  `podman run` example changed the same way.
- The tmpfiles.d entry is now a template. `install-host-units.sh` fills in the
  correct host UID, and the trigger directory and file are owned by that UID
  instead of being group-writable for a hard-coded GID 1001.

### Fixed

- `haproxy.cfg` showed as read-only, the trigger file was "not writable", and
  creating files in `conf.d/` failed with "Permission denied" under rootless
  Podman. Container UID 1001 maps to a sub-UID on the host (for example
  101000), but the setup only granted access to host UID 1001.
  `deploy/install-host-units.sh` now:
  - works out the host UID (rootless, rootful or explicit `--uid`)
  - grants ACLs on the editable files and directories, with default ACLs on
    the directories
  - creates missing directories such as `certs/`
  - sets ownership of the trigger directory
  - supports `--dry-run`

### Added

- Permission errors in the UI (dashboard, editor, save, create and reload)
  name the UID the editor runs as and point to the host setup script.
- The dashboard's **New file** card marks missing or read-only directories and
  disables them.
- A Troubleshooting section in the README and this changelog.
- Tests for the permission-error paths.

## [0.1.0] - 2026-11-29

- Initial release: login, dashboard, editor with validation, snippets,
  certificate checks, file creation, reload trigger, container and systemd
  units.
