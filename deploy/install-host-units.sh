#!/usr/bin/env bash
# Prepares the HAProxy host for the HAProxy Editor container. Run as root.
#
#   1. Works out which *host* UID the editor's container UID (1001) maps to.
#   2. Grants that UID write access (POSIX ACLs) to the editable HAProxy files
#      and directories, so the editor can save files and create new ones.
#   3. Installs a tmpfiles.d entry that creates the reload trigger directory
#      and file, owned by that UID (re-created at every boot, /run is a tmpfs).
#   4. Installs and enables the systemd path/service units that validate and
#      reload HAProxy when the editor touches the trigger file.
#
# UID mapping:
#   rootless Podman  container UID N (N >= 1) -> host UID <subuid start> + N - 1
#                    e.g. subuid "alice:100000:65536" -> 1001 maps to 101000
#   rootful Podman   container UID 1001 -> host UID 1001
#
# By default, when started through sudo by a user that has an /etc/subuid
# entry, rootless Podman for that user is assumed. Override with the options.
set -euo pipefail

usage() {
  cat <<EOF
Usage: sudo $0 [options]

  --rootless USER      Container runs under rootless Podman as USER (default when run via sudo)
  --rootful            Container runs under rootful Podman / Docker
  --uid HOST_UID       Use this host UID directly (e.g. with --userns=keep-id)
  --container-uid UID  UID the editor runs as inside the container (default: 1001)
  --config-files LIST  Comma-separated editable files   (default: /etc/haproxy/haproxy.cfg)
  --config-dirs LIST   Comma-separated editable dirs    (default: /etc/haproxy/conf.d,/etc/haproxy/certs)
  --trigger-dir DIR    Directory holding reload.trigger (default: /run/haproxy-editor)
  --no-units           Only fix permissions; do not install the systemd units
  --dry-run            Print what would be done without changing anything
  -h, --help           Show this help
EOF
}

here="$(cd "$(dirname "$0")" && pwd)"
container_uid=1001
mode=""
rootless_user=""
host_uid=""
config_files="/etc/haproxy/haproxy.cfg"
config_dirs="/etc/haproxy/conf.d,/etc/haproxy/certs"
trigger_dir="/run/haproxy-editor"
install_units=1
dry_run=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --rootless)      mode=rootless; rootless_user="${2:?--rootless needs a user name}"; shift 2 ;;
    --rootful)       mode=rootful; shift ;;
    --uid)           mode=explicit; host_uid="${2:?--uid needs a number}"; shift 2 ;;
    --container-uid) container_uid="${2:?--container-uid needs a number}"; shift 2 ;;
    --config-files)  config_files="${2?}"; shift 2 ;;
    --config-dirs)   config_dirs="${2?}"; shift 2 ;;
    --trigger-dir)   trigger_dir="${2:?}"; shift 2 ;;
    --no-units)      install_units=0; shift ;;
    --dry-run)       dry_run=1; shift ;;
    -h|--help)       usage; exit 0 ;;
    *)               echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

run() {
  if (( dry_run )); then printf '+ %s\n' "$*"; else "$@"; fi
}

# Print the first subordinate UID range start for a user (by name or UID).
subuid_start() {
  local user="$1" uid
  uid="$(id -u "$user" 2>/dev/null || true)"
  awk -F: -v u="$user" -v n="$uid" '($1 == u || ($1 == n && n != "")) { print $2; exit }' /etc/subuid 2>/dev/null
}

if [[ -z "$mode" ]]; then
  if [[ -n "${SUDO_USER:-}" && "${SUDO_USER}" != root && -n "$(subuid_start "$SUDO_USER")" ]]; then
    mode=rootless; rootless_user="$SUDO_USER"
    echo "Assuming rootless Podman for user '$SUDO_USER' (use --rootful or --uid to override)."
  else
    mode=rootful
    echo "Assuming rootful Podman/Docker (use --rootless USER or --uid to override)."
  fi
fi

case "$mode" in
  rootless)
    start="$(subuid_start "$rootless_user")"
    [[ -n "$start" ]] || { echo "No /etc/subuid entry for '$rootless_user'." >&2; exit 1; }
    if (( container_uid == 0 )); then host_uid="$(id -u "$rootless_user")"
    else host_uid=$(( start + container_uid - 1 )); fi ;;
  rootful)  host_uid="$container_uid" ;;
  explicit) ;;
esac
[[ "$host_uid" =~ ^[0-9]+$ ]] || { echo "Invalid host UID '$host_uid'." >&2; exit 1; }
echo "Container UID $container_uid -> host UID $host_uid"

if (( ! dry_run )) && [[ $EUID -ne 0 ]]; then
  echo "Run this script as root (sudo), or add --dry-run." >&2
  exit 1
fi
command -v setfacl >/dev/null || { echo "setfacl not found; install the 'acl' package." >&2; exit 1; }

# ------------------------------------------------------------ file access
IFS=',' read -r -a files <<<"$config_files"
IFS=',' read -r -a dirs <<<"$config_dirs"

for f in "${files[@]}"; do
  [[ -n "$f" ]] || continue
  if [[ -f "$f" ]]; then
    run setfacl -m "u:${host_uid}:rw" "$f"
  else
    echo "warning: $f does not exist; skipped" >&2
  fi
done

for d in "${dirs[@]}"; do
  [[ -n "$d" ]] || continue
  if [[ ! -d "$d" ]]; then
    # Certificate directories hold private keys, so keep them closed to others.
    case "$d" in */certs|*/certs/) perm=0750 ;; *) perm=0755 ;; esac
    run install -d -m "$perm" -o root -g root "$d"
  fi
  # rwx on the directory lets the editor create files; the default ACL keeps
  # files that someone else creates there later editable as well.
  run setfacl -m "u:${host_uid}:rwx,d:u:${host_uid}:rw" "$d"
  if [[ -d "$d" ]]; then
    while IFS= read -r -d '' existing; do
      run setfacl -m "u:${host_uid}:rw" "$existing"
    done < <(find "$d" -maxdepth 1 -type f -print0)
  fi
done

# --------------------------------------------------------- reload trigger
tmpfiles_conf="$(sed -e "s|@EDITOR_UID@|${host_uid}|g" -e "s|@TRIGGER_DIR@|${trigger_dir}|g" \
                     "$here/systemd/haproxy-editor.conf")"
if (( dry_run )); then
  printf '+ write /etc/tmpfiles.d/haproxy-editor.conf:\n%s\n' "$tmpfiles_conf"
else
  printf '%s\n' "$tmpfiles_conf" >/etc/tmpfiles.d/haproxy-editor.conf
  chmod 0644 /etc/tmpfiles.d/haproxy-editor.conf
fi
run systemd-tmpfiles --create /etc/tmpfiles.d/haproxy-editor.conf
# tmpfiles does not always re-own an existing file; make sure it matches.
run chown "${host_uid}:root" "$trigger_dir" "$trigger_dir/reload.trigger"

# ---------------------------------------------------------- systemd units
if (( install_units )); then
  run install -m 0644 "$here/systemd/haproxy-editor-reload.service" /etc/systemd/system/
  if [[ "$trigger_dir" == /run/haproxy-editor ]]; then
    run install -m 0644 "$here/systemd/haproxy-editor-reload.path" /etc/systemd/system/
  else
    path_unit="$(sed "s|/run/haproxy-editor|${trigger_dir}|g" "$here/systemd/haproxy-editor-reload.path")"
    if (( dry_run )); then printf '+ write /etc/systemd/system/haproxy-editor-reload.path\n'
    else printf '%s\n' "$path_unit" >/etc/systemd/system/haproxy-editor-reload.path; fi
  fi
  run systemctl daemon-reload
  run systemctl enable --now haproxy-editor-reload.path
fi

echo
echo "Done. Restart the editor container so it sees the new permissions, e.g.:"
echo "  podman restart haproxy-editor"
echo "Test the reload path with:"
echo "  touch ${trigger_dir}/reload.trigger && journalctl -u haproxy-editor-reload.service -n 20"
