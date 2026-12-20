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

# Pinned CameraCtrls helper for the Kiyo Pro camera tab. Fetched only here, never
# by the app or the login service; refuses to continue unless the checkout is
# exactly the reviewed commit and script.
cam_tag=v0.6.10
cam_commit=d2770572513ed38b52e9eb72c8d0466aa53045a3
cam_sha256=5c0b899b4fe32229c9e6e58fe1132cce8b84660aed073a6fb1728e1675da68b6
cam_dir="$data/open-synapse/cameractrls"
if [ -d "$cam_dir/.git" ] && [ "$(git -C "$cam_dir" rev-parse HEAD 2>/dev/null)" = "$cam_commit" ] \
    && [ "$(git -C "$cam_dir" status --porcelain --untracked-files=no)" = "" ]; then
    echo "cameractrls $cam_tag already installed"
else
    command -v git >/dev/null || { echo "git is required to fetch cameractrls" >&2; exit 1; }
    [ ! -e "$cam_dir" ] || [ -d "$cam_dir/.git" ] || { echo "$cam_dir exists but is not a git checkout; move it away" >&2; exit 1; }
    mkdir -p "$data/open-synapse"
    if [ -d "$cam_dir/.git" ]; then
        git -C "$cam_dir" fetch --quiet --tags origin
    else
        git clone --quiet https://github.com/soyersoyer/cameractrls "$cam_dir"
    fi
    git -C "$cam_dir" checkout --quiet --force "refs/tags/$cam_tag"
    [ "$(git -C "$cam_dir" rev-parse HEAD)" = "$cam_commit" ] \
        || { echo "cameractrls $cam_tag is not commit $cam_commit; refusing to continue" >&2; exit 1; }
    [ "$(sha256sum "$cam_dir/cameractrls.py" | cut -d" " -f1)" = "$cam_sha256" ] \
        || { echo "cameractrls.py checksum mismatch; refusing to continue" >&2; exit 1; }
    echo "installed cameractrls $cam_tag"
fi

systemctl --user daemon-reload
systemctl --user disable open-synapse.service 2>/dev/null || true
systemctl --user enable open-synapse.service openrazer-daemon.service
echo "installed. The daemon starts with each graphical session; start it now with: systemctl --user restart open-synapse.service"
