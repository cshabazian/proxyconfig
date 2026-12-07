#!/usr/bin/env bash
# HAProxy Editor - one-shot host setup.
#
# Sets up a HAProxy host to run the prebuilt HAProxy Editor container image:
# packages, file permissions, the reload trigger, the systemd reload units,
# the admin login, and a systemd-managed container (Podman Quadlet) that
# starts at boot.
#
# Run it straight from GitHub:
#
#   curl -fsSL https://raw.githubusercontent.com/cshabazian/proxyconfig/main/deploy/setup-host.sh | sudo bash
#
# Pass options after "bash -s --", for example:
#
#   curl -fsSL .../setup-host.sh | sudo bash -s -- --port 9090 --bind 127.0.0.1
#
# Every step checks what is already in place, explains what it is about to
# change, and asks before changing anything. Running it again is safe: steps
# that are already done are skipped.
#
# The whole script is inside main(), which runs only after bash has read the
# entire file, so a download that breaks off halfway runs nothing.

main() {
set -euo pipefail

# ------------------------------------------------------------------ defaults
local IMAGE="${HAPROXY_EDITOR_IMAGE:-docker.io/cshabazian/proxyconfig:latest}"
local NAME="haproxy-editor"
local CONTAINER_UID=1001
local HAPROXY_DIR="/etc/haproxy"
local CONFIG_FILES="/etc/haproxy/haproxy.cfg"
local CONFIG_DIRS="/etc/haproxy/conf.d,/etc/haproxy/certs"
local TRIGGER_DIR="/run/haproxy-editor"
local BIND="0.0.0.0"
local PORT=8080
local MODE=""            # rootful | rootless
local RUN_USER=""        # rootless only
local ASSUME_YES=0
local DRY_RUN=0
local ADMIN_USER_OPT=""
local PASSWORD_FILE=""
local COOKIE_SECURE="false"

usage() {
  cat <<EOF
HAProxy Editor host setup

Usage: curl -fsSL <url>/setup-host.sh | sudo bash -s -- [options]
   or: sudo bash setup-host.sh [options]

  --image REF           Container image (default: $IMAGE,
                        or \$HAPROXY_EDITOR_IMAGE)
  --rootful             Run the container as a system service with rootful Podman (default)
  --rootless USER       Run the container with rootless Podman as USER
  --bind ADDR           Host address to publish the editor on (default: $BIND)
  --port PORT           Host port to publish the editor on (default: $PORT)
  --admin-user NAME     Login name (default: admin, or the current one)
  --password-file FILE  Read the admin password from FILE instead of asking
  --cookie-secure       Mark the session cookie Secure (use behind HTTPS)
  --config-files LIST   Comma-separated editable files (default: $CONFIG_FILES)
  --config-dirs LIST    Comma-separated editable dirs  (default: $CONFIG_DIRS)
  -y, --yes             Answer yes to every question (unattended). Without a
                        password file, a random admin password is generated
                        and printed once.
  --dry-run             Show what would be done; change nothing
  -h, --help            Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --image)         IMAGE="${2:?--image needs a value}"; shift 2 ;;
    --rootful)       MODE=rootful; shift ;;
    --rootless)      MODE=rootless; RUN_USER="${2:?--rootless needs a user name}"; shift 2 ;;
    --bind)          BIND="${2:?--bind needs an address}"; shift 2 ;;
    --port)          PORT="${2:?--port needs a number}"; shift 2 ;;
    --admin-user)    ADMIN_USER_OPT="${2:?--admin-user needs a name}"; shift 2 ;;
    --password-file) PASSWORD_FILE="${2:?--password-file needs a path}"; shift 2 ;;
    --cookie-secure) COOKIE_SECURE="true"; shift ;;
    --config-files)  CONFIG_FILES="${2:?}"; shift 2 ;;
    --config-dirs)   CONFIG_DIRS="${2:?}"; shift 2 ;;
    -y|--yes)        ASSUME_YES=1; shift ;;
    --dry-run)       DRY_RUN=1; shift ;;
    -h|--help)       usage; return 0 ;;
    *)               echo "Unknown option: $1" >&2; usage >&2; return 2 ;;
  esac
done

# ------------------------------------------------------------------- output
local B="" D="" G="" Y="" R="" C="" N=""
if [[ -t 1 ]]; then
  B=$'\e[1m'; D=$'\e[2m'; G=$'\e[32m'; Y=$'\e[33m'; R=$'\e[31m'; C=$'\e[36m'; N=$'\e[0m'
fi
local STEP=0 CHANGED=0 SKIPPED=0 DECLINED=0

step()  { STEP=$((STEP + 1)); printf '\n%s== Step %d: %s ==%s\n' "$B$C" "$STEP" "$1" "$N"; }
info()  { printf '%s\n' "$*"; }
ok()    { printf '%s✔ %s%s\n' "$G" "$*" "$N"; }
warn()  { printf '%s! %s%s\n' "$Y" "$*" "$N" >&2; }
die()   { printf '%s✘ %s%s\n' "$R" "$*" "$N" >&2; exit 1; }
cmd()   { printf '%s    $ %s%s\n' "$D" "$*" "$N"; }
already() { ok "$* - already done, nothing to change."; SKIPPED=$((SKIPPED + 1)); }

# Prompts read from the terminal, not stdin: with "curl | bash", stdin is the
# script itself.
local TTY=""
if { : </dev/tty; } 2>/dev/null; then TTY=/dev/tty; fi

# ask "Question" [Y|N] -> 0 for yes
ask() {
  local q="$1" def="${2:-Y}" ans hint
  if (( DRY_RUN )); then info "${D}(dry run) $q -> assuming yes${N}"; return 0; fi
  if (( ASSUME_YES )); then info "$q ${D}[yes: --yes]${N}"; return 0; fi
  [[ -n "$TTY" ]] || die "No terminal to ask \"$q\". Re-run with --yes for an unattended setup."
  [[ "$def" == Y ]] && hint="[Y/n]" || hint="[y/N]"
  while true; do
    printf '%s%s %s %s' "$B" "$q" "$hint" "$N" >/dev/tty
    IFS= read -r ans </dev/tty || ans=""
    ans="${ans:-$def}"
    case "${ans,,}" in
      y|yes) return 0 ;;
      n|no)  return 1 ;;
    esac
  done
}

# prompt "Question" default -> echoes the answer
prompt() {
  local q="$1" def="$2" ans
  if (( ASSUME_YES || DRY_RUN )) || [[ -z "$TTY" ]]; then printf '%s' "$def"; return; fi
  printf '%s%s [%s]: %s' "$B" "$q" "$def" "$N" >/dev/tty
  IFS= read -r ans </dev/tty || ans=""
  printf '%s' "${ans:-$def}"
}

declined() { warn "Skipped at your request. $*"; DECLINED=$((DECLINED + 1)); }

run() {
  cmd "$*"
  (( DRY_RUN )) && return 0
  "$@"
}

# Write CONTENT to DEST if it differs. Returns 0 when the file was written.
#   write_file DEST MODE OWNER "description" <<< "$content"
write_file() {
  local dest="$1" mode="$2" owner="$3" what="$4" content
  content="$(cat)"
  if [[ -f "$dest" ]] && [[ "$(cat "$dest")" == "$content" ]]; then
    already "$what ($dest)"
    return 1
  fi
  if [[ -f "$dest" ]]; then
    info "$dest exists but differs from what this version of the setup installs:"
    diff -u --label "current $dest" --label "new $dest" "$dest" <(printf '%s\n' "$content") | sed 's/^/    /' || true
  else
    info "This creates $dest:"
    printf '%s\n' "$content" | sed 's/^/    /'
  fi
  if ask "Write $dest?"; then
    if (( ! DRY_RUN )); then
      install -d -m 0755 "$(dirname "$dest")"
      local tmp; tmp="$(mktemp "${dest}.XXXXXX")"
      printf '%s\n' "$content" >"$tmp"
      chmod "$mode" "$tmp"
      chown "$owner" "$tmp"
      mv -f "$tmp" "$dest"
    fi
    ok "Wrote $dest"; CHANGED=$((CHANGED + 1))
    return 0
  fi
  declined "$what was not written."
  return 1
}

# -------------------------------------------------------------- preflight
printf '%sHAProxy Editor - host setup%s\n' "$B" "$N"
cat <<EOF

This script prepares this machine to run the HAProxy Editor container:

  1. Install required packages (podman, acl, haproxy) if they are missing
  2. Work out which host UID the container's user ($CONTAINER_UID) appears as
  3. Give that UID write access to the HAProxy configuration (POSIX ACLs)
  4. Create the reload trigger directory ($TRIGGER_DIR) at every boot
  5. Install systemd units that check and reload HAProxy on request
  6. Pull the editor image ($IMAGE)
  7. Set the admin login (password stored only as a hash)
  8. Install the editor as a systemd service that starts at boot
  9. Open the firewall port, if firewalld is running
 10. Start the editor and check that it answers

Each step checks first and asks before it changes anything.
EOF
(( DRY_RUN )) && info "${Y}Dry run: nothing will be changed.${N}"

if (( ! DRY_RUN )) && [[ $EUID -ne 0 ]]; then
  die "Run this as root, for example:  curl -fsSL <url>/setup-host.sh | sudo bash"
fi
[[ -n "$TTY" || $ASSUME_YES -eq 1 || $DRY_RUN -eq 1 ]] \
  || die "No terminal available for questions. Re-run with --yes for an unattended setup."
# shellcheck disable=SC2015  # die if either check fails
[[ "$PORT" =~ ^[0-9]+$ ]] && (( PORT > 0 && PORT < 65536 )) || die "Invalid port '$PORT'."
[[ -z "$PASSWORD_FILE" || -r "$PASSWORD_FILE" ]] || die "Cannot read password file '$PASSWORD_FILE'."
command -v systemctl >/dev/null && [[ -d /run/systemd/system ]] || die "This host does not run systemd, which the setup needs."
command -v curl >/dev/null || die "curl is needed for the final check. Install it and run this again."

local f d
local -a FILES DIRS
IFS=',' read -r -a FILES <<<"$CONFIG_FILES"
IFS=',' read -r -a DIRS <<<"$CONFIG_DIRS"
for f in "${FILES[@]}" "${DIRS[@]}"; do
  [[ -z "$f" || "$f" == "$HAPROXY_DIR"/* ]] || die "$f is outside $HAPROXY_DIR. Only paths under $HAPROXY_DIR are mounted into the container."
done

local PKG=""
if command -v dnf >/dev/null; then PKG=dnf
elif command -v yum >/dev/null; then PKG=yum
elif command -v apt-get >/dev/null; then PKG=apt-get
fi

# ---------------------------------------------------------------- packages
step "Required packages"
local -a missing=()
command -v podman  >/dev/null || missing+=(podman)
command -v setfacl >/dev/null || missing+=(acl)
[[ -x /usr/sbin/haproxy ]] || command -v haproxy >/dev/null || missing+=(haproxy)
if (( ${#missing[@]} == 0 )); then
  already "podman, acl and haproxy are installed"
else
  info "Missing: ${missing[*]}"
  info "  podman  runs the editor container"
  info "  acl     provides setfacl, used to grant the container access to the HAProxy files"
  info "  haproxy is the proxy the editor configures"
  [[ -n "$PKG" ]] || die "No supported package manager (dnf, yum, apt-get). Install ${missing[*]} by hand and run this again."
  local install_cmd="$PKG install -y ${missing[*]}"
  [[ "$PKG" == apt-get ]] && install_cmd="apt-get update && apt-get install -y ${missing[*]}"
  cmd "$install_cmd"
  if ask "Install ${missing[*]} now?"; then
    (( DRY_RUN )) || bash -c "$install_cmd"
    ok "Installed ${missing[*]}"; CHANGED=$((CHANGED + 1))
  else
    die "Cannot continue without ${missing[*]}."
  fi
fi

if (( ! DRY_RUN )) || command -v podman >/dev/null; then
  local pv
  pv="$(podman version --format '{{.Client.Version}}' 2>/dev/null || podman --version | awk '{print $NF}')"
  local major="${pv%%.*}" rest="${pv#*.}"; local minor="${rest%%.*}"
  if (( major < 4 || (major == 4 && minor < 4) )); then
    die "Podman $pv is too old. The editor service uses Quadlet, which needs Podman 4.4 or newer."
  fi
  ok "Podman $pv supports Quadlet"
fi

if ! systemctl list-unit-files haproxy.service 2>/dev/null | grep '^haproxy.service' >/dev/null; then
  warn "haproxy.service is not known to systemd. Reloads requested from the editor will fail until HAProxy is installed as a service."
elif ! systemctl is-enabled --quiet haproxy.service 2>/dev/null; then
  info "haproxy.service is installed but not enabled at boot."
  cmd "systemctl enable --now haproxy.service"
  if ask "Enable and start haproxy.service?" N; then
    run systemctl enable --now haproxy.service || warn "haproxy did not start - check 'journalctl -u haproxy'. The editor can help you fix the configuration."
    CHANGED=$((CHANGED + 1))
  fi
fi

# ---------------------------------------------------------- run mode / UID
step "How the container runs"
local existing_mode=""
[[ -f /etc/containers/systemd/$NAME.container ]] && existing_mode=rootful
if [[ -z "$MODE" ]]; then
  if [[ -n "$existing_mode" ]]; then
    MODE=$existing_mode
    info "Found an existing rootful installation; keeping that."
  else
    local u home
    while IFS=: read -r u _ _ _ _ home _; do
      if [[ -f "$home/.config/containers/systemd/$NAME.container" ]]; then
        MODE=rootless; RUN_USER="$u"
        info "Found an existing rootless installation for user '$u'; keeping that."
        break
      fi
    done < <(getent passwd)
  fi
fi
if [[ -z "$MODE" ]]; then
  cat <<EOF
The editor can run as:
  rootful   a system service under root's Podman. The container's UID $CONTAINER_UID is
            host UID $CONTAINER_UID. Simplest, and the default.
  rootless  under an unprivileged user's Podman (--rootless USER). The container's
            UID maps to one of that user's sub-UIDs.
EOF
  MODE=rootful
  info "Using: ${B}rootful${N} (re-run with --rootless USER to change)."
fi

local HOST_UID RUN_UID="" RUN_HOME=""
if [[ "$MODE" == rootless ]]; then
  id "$RUN_USER" >/dev/null 2>&1 || die "User '$RUN_USER' does not exist."
  RUN_UID="$(id -u "$RUN_USER")"
  RUN_HOME="$(getent passwd "$RUN_USER" | cut -d: -f6)"
  local start
  start="$(awk -F: -v u="$RUN_USER" -v n="$RUN_UID" '($1 == u || $1 == n) { print $2; exit }' /etc/subuid 2>/dev/null || true)"
  [[ -n "$start" ]] || die "'$RUN_USER' has no /etc/subuid range, which rootless Podman needs. Add one with: usermod --add-subuids 100000-165535 --add-subgids 100000-165535 $RUN_USER"
  HOST_UID=$((start + CONTAINER_UID - 1))
  info "Rootless as '$RUN_USER': container UID $CONTAINER_UID is host UID ${B}$HOST_UID${N} (sub-UID range starts at $start)."
else
  HOST_UID=$CONTAINER_UID
  info "Rootful: container UID $CONTAINER_UID is host UID ${B}$HOST_UID${N}."
fi

# What to type for this mode's systemctl/journalctl (for messages).
local SYSTEMCTL="systemctl" JOURNALCTL="journalctl"
if [[ "$MODE" == rootless ]]; then
  SYSTEMCTL="systemctl --user -M $RUN_USER@"; JOURNALCTL="journalctl --user -M $RUN_USER@"
fi

# Helpers that act as the container's owner.
as_owner() {
  if [[ "$MODE" == rootless ]]; then
    (cd "$RUN_HOME" && runuser -u "$RUN_USER" -- env XDG_RUNTIME_DIR="/run/user/$RUN_UID" "$@")
  else
    "$@"
  fi
}
svc() {
  if [[ "$MODE" == rootless ]]; then systemctl --user -M "$RUN_USER@" "$@"; else systemctl "$@"; fi
}

if [[ "$MODE" == rootless ]]; then
  if [[ "$(loginctl show-user "$RUN_USER" -p Linger --value 2>/dev/null)" == yes ]]; then
    already "Lingering for '$RUN_USER' (lets the user's services run without a login)"
  else
    info "Rootless services stop when '$RUN_USER' logs out unless lingering is enabled."
    cmd "loginctl enable-linger $RUN_USER"
    if ask "Enable lingering for '$RUN_USER'?"; then
      run loginctl enable-linger "$RUN_USER"
      (( DRY_RUN )) || for _ in 1 2 3 4 5 6 7 8 9 10; do [[ -d /run/user/$RUN_UID ]] && break; sleep 1; done
      ok "Lingering enabled"; CHANGED=$((CHANGED + 1))
    else
      die "The rootless service cannot run at boot without lingering."
    fi
  fi
fi

# ------------------------------------------------------------ file access
step "Access to the HAProxy configuration"
info "The editor needs to read and write the HAProxy files as host UID $HOST_UID."
info "This uses POSIX ACLs, so the files' owner and mode stay as they are."
# grep without -q reads all input, so pipefail never sees getfacl hit SIGPIPE.
has_acl() { getfacl -cp "$2" 2>/dev/null | grep -x -- "$1" >/dev/null; }

local -a acl_todo=()
local perm
for f in "${FILES[@]}"; do
  [[ -n "$f" ]] || continue
  if [[ ! -f "$f" ]]; then
    warn "$f does not exist yet. Create it, then run this script again to grant access."
  elif ! has_acl "user:$HOST_UID:rw-" "$f"; then
    acl_todo+=("setfacl -m u:$HOST_UID:rw $f")
  fi
done
for d in "${DIRS[@]}"; do
  [[ -n "$d" ]] || continue
  if [[ ! -d "$d" ]]; then
    # Certificate directories hold private keys, so keep them closed to others.
    case "$d" in */certs|*/certs/) perm=0750 ;; *) perm=0755 ;; esac
    acl_todo+=("install -d -m $perm -o root -g root $d")
    acl_todo+=("setfacl -m u:$HOST_UID:rwx,d:u:$HOST_UID:rw $d")
    continue
  fi
  if ! has_acl "user:$HOST_UID:rwx" "$d" || ! has_acl "default:user:$HOST_UID:rw-" "$d"; then
    acl_todo+=("setfacl -m u:$HOST_UID:rwx,d:u:$HOST_UID:rw $d")
  fi
  while IFS= read -r -d '' f; do
    has_acl "user:$HOST_UID:rw-" "$f" || acl_todo+=("setfacl -m u:$HOST_UID:rw $f")
  done < <(find "$d" -maxdepth 1 -type f -print0)
done
if (( ${#acl_todo[@]} == 0 )); then
  already "UID $HOST_UID can edit ${FILES[*]} and ${DIRS[*]}"
else
  info "Directories get rwx plus a default ACL, so files created there later are editable too."
  local c
  for c in "${acl_todo[@]}"; do cmd "$c"; done
  if ask "Apply these ${#acl_todo[@]} permission changes?"; then
    (( DRY_RUN )) || for c in "${acl_todo[@]}"; do bash -c "$c"; done
    ok "Permissions granted"; CHANGED=$((CHANGED + 1))
  else
    declined "The editor will show the files as read-only."
  fi
fi

# --------------------------------------------------------- reload trigger
step "Reload trigger directory"
info "The editor asks for a reload by touching $TRIGGER_DIR/reload.trigger. /run is"
info "emptied at boot, so a tmpfiles.d entry re-creates it, owned by UID $HOST_UID."
if write_file /etc/tmpfiles.d/haproxy-editor.conf 0644 root:root "tmpfiles.d entry" <<EOF
# Created by HAProxy Editor setup-host.sh: reload trigger for the editor container.
d $TRIGGER_DIR 0755 $HOST_UID root -
f $TRIGGER_DIR/reload.trigger 0644 $HOST_UID root -
EOF
then :; fi
if [[ -f "$TRIGGER_DIR/reload.trigger" ]] && [[ "$(stat -c %u "$TRIGGER_DIR")" == "$HOST_UID" ]] \
   && [[ "$(stat -c %u "$TRIGGER_DIR/reload.trigger")" == "$HOST_UID" ]]; then
  already "$TRIGGER_DIR exists and belongs to UID $HOST_UID"
elif [[ ! -f /etc/tmpfiles.d/haproxy-editor.conf ]] && (( ! DRY_RUN )); then
  declined "Without the tmpfiles.d entry, $TRIGGER_DIR is not created."
else
  cmd "systemd-tmpfiles --create /etc/tmpfiles.d/haproxy-editor.conf"
  cmd "chown $HOST_UID:root $TRIGGER_DIR $TRIGGER_DIR/reload.trigger"
  if ask "Create $TRIGGER_DIR now?"; then
    if (( ! DRY_RUN )); then
      systemd-tmpfiles --create /etc/tmpfiles.d/haproxy-editor.conf
      chown "$HOST_UID:root" "$TRIGGER_DIR" "$TRIGGER_DIR/reload.trigger"
    fi
    ok "Created $TRIGGER_DIR"; CHANGED=$((CHANGED + 1))
  else
    declined "The Reload HAProxy button will not work."
  fi
fi

# ----------------------------------------------------------- reload units
step "HAProxy reload units"
info "A systemd path unit watches the trigger file. When it changes, a service"
info "runs 'haproxy -c' and reloads haproxy.service only if the check passes."
local units_changed=0 haproxy_bin
haproxy_bin="$(command -v haproxy 2>/dev/null || echo /usr/sbin/haproxy)"
if write_file /etc/systemd/system/haproxy-editor-reload.path 0644 root:root "Reload path unit" <<EOF
# Created by HAProxy Editor setup-host.sh.
# Watches the trigger file written by the HAProxy Editor container.
[Unit]
Description=Watch for HAProxy reload requests from the HAProxy Editor

[Path]
PathChanged=$TRIGGER_DIR/reload.trigger
Unit=haproxy-editor-reload.service

[Install]
WantedBy=multi-user.target
EOF
then units_changed=1; fi
if write_file /etc/systemd/system/haproxy-editor-reload.service 0644 root:root "Reload service unit" <<EOF
# Created by HAProxy Editor setup-host.sh.
# Validates the HAProxy configuration and reloads haproxy.service.
[Unit]
Description=Reload HAProxy after a change made in the HAProxy Editor
After=haproxy.service

[Service]
Type=oneshot
# Same files the stock RHEL haproxy.service loads (CONFIG / CFGDIR).
Environment=CONFIG=$HAPROXY_DIR/haproxy.cfg CFGDIR=$HAPROXY_DIR/conf.d
EnvironmentFile=-/etc/sysconfig/haproxy
# Refuse to reload an invalid configuration (haproxy keeps running the old one).
ExecStartPre=$haproxy_bin -c -q -f \${CONFIG} -f \${CFGDIR}
ExecStart=/usr/bin/systemctl reload-or-restart haproxy.service
EOF
then units_changed=1; fi
(( units_changed )) && run systemctl daemon-reload
if systemctl is-enabled --quiet haproxy-editor-reload.path 2>/dev/null \
   && systemctl is-active --quiet haproxy-editor-reload.path 2>/dev/null && (( ! units_changed )); then
  already "haproxy-editor-reload.path is enabled and watching"
elif [[ -f /etc/systemd/system/haproxy-editor-reload.path ]] || (( DRY_RUN )); then
  cmd "systemctl enable haproxy-editor-reload.path && systemctl restart haproxy-editor-reload.path"
  if ask "Enable and start the reload watcher?"; then
    run systemctl enable haproxy-editor-reload.path
    run systemctl restart haproxy-editor-reload.path
    ok "Reload watcher running"; CHANGED=$((CHANGED + 1))
  else
    declined "Reload requests from the editor will not be acted on."
  fi
fi

# ------------------------------------------------------------------- image
step "Editor image"
image_id() { as_owner podman image inspect --format '{{.Id}}' "$IMAGE" 2>/dev/null || true; }
local img_before="" image_updated=0
(( DRY_RUN )) || img_before="$(image_id)"
if [[ -n "$img_before" ]]; then
  info "$IMAGE is already present."
  cmd "podman pull $IMAGE"
  if ask "Check the registry for a newer version?" N; then
    as_owner podman pull -q "$IMAGE" >/dev/null || die "Could not pull $IMAGE."
    if [[ "$(image_id)" != "$img_before" ]]; then
      ok "Downloaded a newer image"; CHANGED=$((CHANGED + 1)); image_updated=1
    else
      already "The image is the latest version"
    fi
  else
    SKIPPED=$((SKIPPED + 1))
  fi
else
  info "Downloads the prebuilt editor image into $([[ $MODE == rootless ]] && echo "$RUN_USER's" || echo "root's") Podman storage."
  cmd "podman pull $IMAGE"
  if ask "Pull $IMAGE?"; then
    (( DRY_RUN )) || as_owner podman pull "$IMAGE" || die "Could not pull $IMAGE. Check the name, your network and, for a private registry, 'podman login'."
    ok "Pulled $IMAGE"; CHANGED=$((CHANGED + 1))
  else
    die "The editor cannot run without its image."
  fi
fi

# -------------------------------------------------------------- credentials
step "Admin login"
local CONF_DIR ENV_FILE OWNER
if [[ "$MODE" == rootless ]]; then
  CONF_DIR="$RUN_HOME/.config/$NAME"; OWNER="$RUN_USER:$(id -gn "$RUN_USER")"
else
  CONF_DIR="/etc/$NAME"; OWNER="root:root"
fi
ENV_FILE="$CONF_DIR/$NAME.env"
info "Credentials are kept in $ENV_FILE (mode 0600). The password is stored"
info "only as a scrypt hash; the file is read by Podman, not by a shell, so the"
info "'\$' signs in the hash need no quoting."

envget() { [[ -f "$ENV_FILE" ]] && sed -n "s/^$1=//p" "$ENV_FILE" | tail -n1 || true; }
local cur_user cur_hash cur_secret
cur_user="$(envget ADMIN_USERNAME)"; cur_hash="$(envget ADMIN_PASSWORD_HASH)"; cur_secret="$(envget SECRET_KEY)"
local admin_user="${ADMIN_USER_OPT:-${cur_user:-admin}}"
local new_hash="" new_secret="" generated_pw=""

if [[ -n "$cur_hash" && -z "$PASSWORD_FILE" ]]; then
  info "An admin password is already set for user '${cur_user:-admin}'."
  if (( ! ASSUME_YES && ! DRY_RUN )) && ask "Set a new admin password?" N; then cur_hash=""; fi
fi
if [[ -z "$cur_hash" || -n "$PASSWORD_FILE" ]]; then
  [[ -n "$ADMIN_USER_OPT" ]] || admin_user="$(prompt "Admin user name" "$admin_user")"
  local pw="" pw2=""
  if [[ -n "$PASSWORD_FILE" ]]; then
    pw="$(head -n1 "$PASSWORD_FILE")"
  elif (( ASSUME_YES )) || (( DRY_RUN )); then
    pw="$(od -An -tx1 -N12 /dev/urandom | tr -d ' \n')"; generated_pw="$pw"
  else
    while true; do
      printf '%sNew password for %s: %s' "$B" "$admin_user" "$N" >/dev/tty
      IFS= read -rs pw </dev/tty; printf '\n' >/dev/tty
      printf '%sRepeat it: %s' "$B" "$N" >/dev/tty
      IFS= read -rs pw2 </dev/tty; printf '\n' >/dev/tty
      if [[ "$pw" != "$pw2" ]]; then warn "The passwords do not match."; continue; fi
      if (( ${#pw} < 8 )); then warn "Use at least 8 characters."; continue; fi
      break
    done
  fi
  [[ -n "$pw" ]] || die "Empty password."
  if (( DRY_RUN )); then
    new_hash="<scrypt hash>"
  else
    # The password reaches the container through the environment, never the command line.
    new_hash="$(PASSWORD="$pw" as_owner podman run --rm -e PASSWORD "$IMAGE" hash-password | tr -d '\r\n')"
    [[ "$new_hash" == scrypt:* ]] || die "Could not hash the password with the editor image."
  fi
  unset pw pw2
else
  new_hash="$cur_hash"
fi
new_secret="${cur_secret:-$(od -An -tx1 -N32 /dev/urandom | tr -d ' \n')}"

local env_changed=0
mkdir_owned() {  # create each missing directory, owned by the container's owner
  local dir
  for dir in "$@"; do
    [[ -d "$dir" ]] || (( DRY_RUN )) || install -d -m "${DIR_MODE:-0755}" -o "${OWNER%%:*}" -g "${OWNER##*:}" "$dir"
  done
}
[[ "$MODE" == rootless ]] && mkdir_owned "$RUN_HOME/.config"
DIR_MODE=0700 mkdir_owned "$CONF_DIR"
local env_content
env_content="# HAProxy Editor login. Created by setup-host.sh - keep this file private.
ADMIN_USERNAME=$admin_user
ADMIN_PASSWORD_HASH=$new_hash
SECRET_KEY=$new_secret"
if [[ -f "$ENV_FILE" ]] && [[ "$(cat "$ENV_FILE")" == "$env_content" ]]; then
  already "Admin login for '$admin_user'"
else
  info "Writing $ENV_FILE (user '$admin_user'$([[ -n "$cur_secret" ]] && echo ", keeping the session key" || echo ", new random session key"))."
  if ask "Save the admin login?"; then
    if (( ! DRY_RUN )); then
      local tmp; tmp="$(mktemp "$ENV_FILE.XXXXXX")"
      printf '%s\n' "$env_content" >"$tmp"; chmod 0600 "$tmp"; chown "$OWNER" "$tmp"; mv -f "$tmp" "$ENV_FILE"
    fi
    ok "Saved $ENV_FILE"; CHANGED=$((CHANGED + 1)); env_changed=1
  else
    [[ -n "$cur_hash" ]] || die "The editor cannot start without an admin login."
    declined "The login was not changed."
  fi
fi

# ------------------------------------------------------------ the service
step "Editor service"
local QUADLET
if [[ "$MODE" == rootless ]]; then
  QUADLET="$RUN_HOME/.config/containers/systemd/$NAME.container"
  mkdir_owned "$RUN_HOME/.config/containers" "$RUN_HOME/.config/containers/systemd"
else
  QUADLET="/etc/containers/systemd/$NAME.container"
fi
info "Podman Quadlet turns $QUADLET into the systemd service $NAME.service,"
info "which starts at boot and restarts the container if it stops."
local q_changed=0
if write_file "$QUADLET" 0644 "$OWNER" "Quadlet container unit" <<EOF
# Created by HAProxy Editor setup-host.sh. Re-run the script to change it.
[Unit]
Description=HAProxy Editor (browser-based HAProxy configuration editor)
Wants=network-online.target
After=network-online.target

[Container]
Image=$IMAGE
ContainerName=$NAME
EnvironmentFile=$ENV_FILE
Environment=HAPROXY_CONFIG_FILES=$CONFIG_FILES
Environment=HAPROXY_CONFIG_DIRS=$CONFIG_DIRS
Environment=HAPROXY_TRIGGER_FILE=$TRIGGER_DIR/reload.trigger
Environment=COOKIE_SECURE=$COOKIE_SECURE
PublishPort=$BIND:$PORT:8080
# No :Z relabelling - that would make the files unreadable for haproxy under
# SELinux. SELinux separation is disabled for this container instead.
Volume=$HAPROXY_DIR:$HAPROXY_DIR
Volume=$TRIGGER_DIR:$TRIGGER_DIR
Volume=$NAME-data:/var/lib/$NAME
SecurityLabelDisable=true
NoNewPrivileges=true
DropCapability=ALL
ReadOnly=true
Tmpfs=/tmp
AutoUpdate=registry

[Service]
Restart=always
TimeoutStartSec=300

[Install]
WantedBy=$([[ $MODE == rootless ]] && echo default.target || echo multi-user.target)
EOF
then q_changed=1; fi

local verb=""
if (( DRY_RUN )); then
  verb="start"
elif ! svc is-active --quiet "$NAME.service" 2>/dev/null; then
  verb="start"
elif (( q_changed || env_changed || image_updated )); then
  verb="restart"
fi
if (( q_changed )) || (( DRY_RUN )); then
  cmd "$SYSTEMCTL daemon-reload"
  (( DRY_RUN )) || svc daemon-reload
  if (( ! DRY_RUN )) && ! svc cat "$NAME.service" >/dev/null 2>&1; then
    die "Quadlet did not generate $NAME.service. See: /usr/libexec/podman/quadlet -dryrun$([[ $MODE == rootless ]] && echo ' -user')"
  fi
fi
if [[ -z "$verb" ]]; then
  already "$NAME.service is running with the current settings"
else
  cmd "$SYSTEMCTL $verb $NAME.service"
  if ask "${verb^} the editor now?"; then
    (( DRY_RUN )) || svc "$verb" "$NAME.service" || die "$NAME.service failed to $verb. See: $JOURNALCTL -u $NAME.service"
    ok "${verb^}ed $NAME.service"; CHANGED=$((CHANGED + 1))
  else
    declined "Start it later with: $SYSTEMCTL start $NAME.service"
  fi
fi

# Automatic image updates (podman-auto-update.timer pulls a newer image daily).
local timer_on=0
svc is-enabled --quiet podman-auto-update.timer 2>/dev/null && timer_on=1
if (( timer_on )); then
  already "Automatic image updates (podman-auto-update.timer)"
else
  info "Optional: podman-auto-update.timer checks once a day for a newer $IMAGE"
  info "and restarts the editor on it, rolling back if it fails to start."
  cmd "$SYSTEMCTL enable --now podman-auto-update.timer"
  if ask "Enable automatic image updates?" N; then
    (( DRY_RUN )) || svc enable --now podman-auto-update.timer
    ok "Automatic updates enabled"; CHANGED=$((CHANGED + 1))
  fi
fi

# ----------------------------------------------------------------- firewall
step "Firewall"
if [[ "$BIND" == 127.* || "$BIND" == "::1" ]]; then
  already "The editor is published on $BIND only; no firewall change needed"
elif command -v firewall-cmd >/dev/null && firewall-cmd --state >/dev/null 2>&1; then
  if firewall-cmd --query-port="$PORT/tcp" >/dev/null 2>&1; then
    already "Port $PORT/tcp is open in firewalld"
  else
    info "firewalld is running and port $PORT/tcp is closed, so the editor is unreachable from other machines."
    cmd "firewall-cmd --permanent --add-port=$PORT/tcp && firewall-cmd --reload"
    if ask "Open port $PORT/tcp?"; then
      run firewall-cmd --permanent --add-port="$PORT/tcp" >/dev/null
      run firewall-cmd --reload >/dev/null
      ok "Opened $PORT/tcp"; CHANGED=$((CHANGED + 1))
    else
      declined "Reach the editor from this machine, or open the port later."
    fi
  fi
else
  info "firewalld is not running. If another firewall is active, allow TCP port $PORT."
fi

# ------------------------------------------------------------------ verify
step "Check"
if (( DRY_RUN )); then
  info "Dry run: not checking the service."
elif svc is-active --quiet "$NAME.service" 2>/dev/null; then
  local url_host="$BIND"; [[ "$url_host" == 0.0.0.0 ]] && url_host=127.0.0.1
  local healthy=0
  for _ in $(seq 1 30); do
    if curl -fsS -o /dev/null "http://$url_host:$PORT/healthz" 2>/dev/null; then healthy=1; break; fi
    sleep 1
  done
  if (( healthy )); then
    ok "The editor answers on http://$url_host:$PORT/healthz"
  else
    warn "The editor did not answer within 30 seconds. See: $JOURNALCTL -u $NAME.service"
  fi
else
  warn "$NAME.service is not running."
fi

# ----------------------------------------------------------------- summary
local shown_host="$BIND"
[[ "$shown_host" == 0.0.0.0 ]] && shown_host="$(hostname -f 2>/dev/null || hostname)"
printf '\n%s== Summary ==%s\n' "$B" "$N"
if (( DRY_RUN )); then info "Would change: $CHANGED   Already in place: $SKIPPED"
else info "Changed: $CHANGED   Already in place: $SKIPPED   Skipped by you: $DECLINED"; fi
cat <<EOF

  Editor:       http://$shown_host:$PORT/
  Login:        $admin_user
  Credentials:  $ENV_FILE
  Service:      $NAME.service ($MODE$([[ $MODE == rootless ]] && echo " as $RUN_USER"))
  Logs:         $JOURNALCTL -u $NAME.service
  Reload log:   journalctl -u haproxy-editor-reload.service
EOF
if [[ -n "$generated_pw" ]] && (( ! DRY_RUN )); then
  printf '\n%sGenerated admin password (shown once - store it now): %s%s\n' "$B$Y" "$generated_pw" "$N"
fi
if [[ "$COOKIE_SECURE" != true && "$BIND" != 127.* ]]; then
  cat <<EOF

${Y}The login page sends the password over plain HTTP. On an untrusted network,
put the editor behind a TLS reverse proxy and re-run with --cookie-secure,
or re-run with --bind 127.0.0.1.${N}
EOF
fi
info ""
info "Run this script again at any time: it only changes what is missing or different."
}

main "$@" </dev/null
