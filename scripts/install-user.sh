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

# Inaudible tone that stops the Leviathan speaker powering itself off when idle.
# On by default when PipeWire's pw-cat and pactl exist; set OPEN_SYNAPSE_NO_KEEPALIVE=1
# to opt out (the installer then removes the unit).
keepalive_unit=open-synapse-speaker-keepalive.service
if [ -z "${OPEN_SYNAPSE_NO_KEEPALIVE:-}" ] && command -v pw-cat >/dev/null && command -v pactl >/dev/null; then
    want_keepalive=1
    sed "s|@BIN@|$bin|g" "$root/data/systemd/$keepalive_unit" > "$conf/systemd/user/$keepalive_unit"
else
    want_keepalive=
    systemctl --user disable --now "$keepalive_unit" 2>/dev/null || true
    rm -f "$conf/systemd/user/$keepalive_unit"
fi

# Optional OpenRGB server for the Leviathan speaker lighting. Only installed when
# openrgb is already present; never the packaged openrgb.service.
openrgb_bin=$(command -v openrgb || true)
if [ -n "$openrgb_bin" ]; then
    sed "s|/usr/bin/openrgb|$openrgb_bin|" "$root/data/systemd/open-synapse-openrgb.service" > "$conf/systemd/user/open-synapse-openrgb.service"
else
    # openrgb was removed: drop a stale unit from an earlier install.
    systemctl --user disable open-synapse-openrgb.service 2>/dev/null || true
    rm -f "$conf/systemd/user/open-synapse-openrgb.service"
fi

command -v update-desktop-database >/dev/null && update-desktop-database "$data/applications" || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q -t "$data/icons/hicolor" || true

systemctl --user daemon-reload
systemctl --user disable open-synapse.service 2>/dev/null || true
systemctl --user enable open-synapse.service openrazer-daemon.service
if [ -n "$want_keepalive" ]; then
    systemctl --user enable "$keepalive_unit"
fi
if [ -n "$openrgb_bin" ]; then
    systemctl --user enable open-synapse-openrgb.service
    if [ ! -e /etc/udev/rules.d/60-openrgb.rules ]; then
        cat >&2 <<EOT
WARNING: /etc/udev/rules.d/60-openrgb.rules does not exist, so the openrgb package's
2055-line udev rule is active: it gives your user raw I2C/SMBus access and access to
the keyboard and dock hidraw nodes OpenRazer owns. Install the Leviathan-only override:
  sudo install -m 644 $root/data/udev/60-openrgb-leviathan.rules /etc/udev/rules.d/60-openrgb.rules
  sudo udevadm control --reload-rules
EOT
    fi
else
    cat <<EOT
openrgb is not installed, so speaker lighting is not set up (everything else is installed).
To enable it, run these once, in this order:
  1. sudo install -m 644 $root/data/udev/60-openrgb-leviathan.rules /etc/udev/rules.d/60-openrgb.rules
     sudo udevadm control --reload-rules
  2. sudo apt install --no-install-recommends openrgb
  3. re-run scripts/install-user.sh
Do not enable the packaged openrgb.service.
EOT
fi
if systemctl --user is-enabled --quiet openrgb.service 2>/dev/null; then
    cat >&2 <<EOT
WARNING: the packaged openrgb.service is enabled. It listens on 0.0.0.0:6742 without
authentication. Disable it:
  systemctl --user disable --now openrgb.service
  sudo systemctl --global disable openrgb.service
EOT
fi
# Pinned CameraCtrls helper for the Kiyo Pro camera tab. Fetched only here, never
# by the app or the login service, and after the service is enabled so an offline
# run still leaves a working install. Refuses to continue unless the checkout is
# exactly the reviewed commit and script.
cam_tag=v0.6.10
cam_commit=d2770572513ed38b52e9eb72c8d0466aa53045a3
cam_sha256=5c0b899b4fe32229c9e6e58fe1132cce8b84660aed073a6fb1728e1675da68b6
cam_dir="$data/open-synapse/cameractrls"
cam_script_ok() {
    [ -f "$cam_dir/cameractrls.py" ] \
        && [ "$(sha256sum "$cam_dir/cameractrls.py" | cut -d" " -f1)" = "$cam_sha256" ]
}
# Every step ends in "|| return 1": set -e is ignored inside a function that is
# tested by `if`, and we want to report a failed fetch instead of dying silently.
install_camera_helper() {
    if cam_script_ok; then
        echo "cameractrls $cam_tag already installed"
        return 0
    fi
    command -v git >/dev/null || { echo "git is required to fetch cameractrls" >&2; return 1; }
    [ ! -e "$cam_dir" ] || [ -d "$cam_dir/.git" ] || { echo "$cam_dir exists but is not a git checkout; move it away" >&2; return 1; }
    mkdir -p "$data/open-synapse" || return 1
    [ -d "$cam_dir/.git" ] || git clone --quiet https://github.com/soyersoyer/cameractrls "$cam_dir" || return 1
    git -C "$cam_dir" rev-parse -q --verify "refs/tags/$cam_tag" >/dev/null \
        || git -C "$cam_dir" fetch --quiet --tags origin || return 1
    git -C "$cam_dir" checkout --quiet --force "refs/tags/$cam_tag" || return 1
    [ "$(git -C "$cam_dir" rev-parse HEAD)" = "$cam_commit" ] \
        || { echo "cameractrls $cam_tag is not commit $cam_commit; refusing to continue" >&2; return 1; }
    cam_script_ok || { echo "cameractrls.py checksum mismatch; refusing to continue" >&2; return 1; }
    echo "installed cameractrls $cam_tag"
}
if ! install_camera_helper; then
    echo "open-synapse and its service ARE installed and enabled (but not started yet: run 'systemctl --user restart open-synapse'); only the optional camera helper (Kiyo camera tab) is missing. Re-run scripts/install-user.sh when online to retry." >&2
    exit 1
fi

echo "installed. The daemon starts with each graphical session; start it now with: systemctl --user restart open-synapse.service"
