#!/bin/bash
# Install or remove the DeckSight panel restart service.
#
#   sudo bash tools/install-panel-service.sh install    copy the files and start it now
#   sudo bash tools/install-panel-service.sh enable     also start it at every boot
#   sudo bash tools/install-panel-service.sh disable    stop it, and don't start it at boot
#   sudo bash tools/install-panel-service.sh uninstall  remove everything
#   sudo bash tools/install-panel-service.sh reset      clear crash protection and the off switch
#   bash tools/install-panel-service.sh status          show its state and recent log
#
# "install" does not turn on starting at boot. Run "enable" once it works.
#
# The service runs as root, so it uses its own root-owned copy of the scripts.
# Changing the repository does not change the installed copy: run "install"
# again to update it. /var and /etc are writable on SteamOS, so this doesn't
# turn off the read-only system protection.
set -euo pipefail

NAME=decksight-panel.service
ROOT="${DESTDIR:-}"                       # set only by the tests
LIB="$ROOT/var/local/lib/decksight-panel"
STATE="$ROOT/var/lib/decksight-panel"
UNIT="$ROOT/etc/systemd/system/$NAME"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPTS=(decksight-panel-service.py decksight-dsi-restart.py
         decksight-anx-status.py decksight-display-cycle.py)
OWNER=(-o root -g root)
[[ -n "$ROOT" ]] && OWNER=()

say() { printf '%s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }
ctl() { if [[ -n "$ROOT" ]]; then say "systemctl $*"; else systemctl "$@"; fi; }
need_root() { [[ -n "$ROOT" || "$(id -u)" -eq 0 ]] || die "run this with sudo"; }
need_install() { [[ -f "$UNIT" ]] || die "not installed; run install first"; }

do_install() {
    local file
    for file in "${SCRIPTS[@]}" bios/decksight_panel.py "$NAME"; do
        [[ -f "$HERE/$file" ]] || die "missing $HERE/$file"
    done
    if [[ -z "$ROOT" ]] && pgrep -f 'decksight-panel-service\.py run' >/dev/null \
            && ! systemctl is-active --quiet "$NAME"; then
        die "another copy is running. Stop it first (Ctrl+C in its terminal, or: sudo systemctl stop decksight-panel-test)"
    fi
    if [[ -f "$UNIT" ]]; then ctl stop "$NAME"; fi

    # Start from an empty folder, so no old or unexpected modules are left in it.
    rm -rf -- "$LIB"
    install -d -m 755 "${OWNER[@]}" "$LIB" "$LIB/bios"
    for file in "${SCRIPTS[@]}" bios/decksight_panel.py; do
        install -m 644 "${OWNER[@]}" -T "$HERE/$file" "$LIB/$file"
    done
    # Check the copies that will run, without creating any files.
    python3 -I -B - "$LIB" <<'PY' || die "a copied script is not valid Python; not starting"
import ast, pathlib, sys
for path in pathlib.Path(sys.argv[1]).rglob("*.py"):
    ast.parse(path.read_text(), str(path))
PY
    install -d -m 755 "${OWNER[@]}" "$(dirname "$UNIT")"
    install -m 644 "${OWNER[@]}" -T "$HERE/$NAME" "$UNIT"
    ctl daemon-reload
    ctl start "$NAME"
    say "Installed and started. It will not start at boot until you run: enable"
}

do_uninstall() {
    if [[ -f "$UNIT" ]]; then ctl disable --now "$NAME"; fi
    rm -f -- "$UNIT"
    rm -rf -- "$LIB" "$STATE"
    ctl daemon-reload
    say "Removed. The brightness service was not changed."
}

case "${1:-}" in
    install)   need_root; do_install ;;
    enable)    need_root; need_install; ctl enable "$NAME"
               say "It will now start at every boot." ;;
    disable)   need_root; need_install; ctl disable --now "$NAME"
               say "Stopped. It will not start at boot." ;;
    reset)     need_root; need_install
               rm -f -- "$STATE/unfinished-starts" "$STATE/disabled"
               say "Crash protection and the off switch are cleared. To start it now: sudo systemctl start $NAME" ;;
    uninstall) need_root; do_uninstall ;;
    status)    systemctl status "$NAME" --no-pager || true
               say "Starts at boot: $(systemctl is-enabled "$NAME" 2>/dev/null || true)"
               say "Unfinished starts (it stops running at 2): $(cat "$STATE/unfinished-starts" 2>/dev/null || echo 0)"
               journalctl -u "$NAME" -b --no-pager -n 30 || true ;;
    *)         sed -n '2,17p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
