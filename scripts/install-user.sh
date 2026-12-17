#!/usr/bin/env sh
# Install open-synapse for the current user: app-menu entry, icon, and a
# systemd user service that starts the daemon at login. Idempotent; no root.
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
bin="$root/.venv/bin/open-synapse"
[ -x "$bin" ] || { echo "missing $bin; create the venv and install first" >&2; exit 1; }

data=${XDG_DATA_HOME:-$HOME/.local/share}
conf=${XDG_CONFIG_HOME:-$HOME/.config}
mkdir -p "$data/applications" "$data/icons/hicolor/scalable/apps" "$conf/systemd/user"

install -m 644 "$root/data/icons/open-synapse.svg" "$data/icons/hicolor/scalable/apps/open-synapse.svg"
sed "s|@BIN@|$bin|g" "$root/data/applications/open-synapse.desktop.in" > "$data/applications/open-synapse.desktop"
sed "s|@BIN@|$bin|g" "$root/data/systemd/open-synapse.service" > "$conf/systemd/user/open-synapse.service"

command -v update-desktop-database >/dev/null && update-desktop-database "$data/applications" || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q -t "$data/icons/hicolor" || true

systemctl --user daemon-reload
systemctl --user disable open-synapse.service 2>/dev/null || true
systemctl --user enable open-synapse.service openrazer-daemon.service
echo "installed. The daemon starts with each graphical session; start it now with: systemctl --user restart open-synapse.service"
