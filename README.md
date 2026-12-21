# open-synapse

I wanted Razer Synapse on Linux that doesn't feel like an afterthought, so I'm building it.

Lighting, key and button remapping, macros, profiles, DPI, polling rate, battery. It
also does volume and lighting for the Leviathan V2 X speaker and image controls for
the Kiyo Pro webcam. It sits on top of [OpenRazer](https://openrazer.github.io/): they
do the hardware, this is the app. Not a fork of theirs.

> **Not affiliated with Razer.** Independent community project. "Razer", "Synapse",
> "Chroma" and product names belong to Razer Inc. and are only here to say what
> hardware it works with.

Version 0.1.0. It works for me. I built and tested it on one machine (Pop!_OS 26.04,
COSMIC on Wayland, Python 3.14) with five devices, so expect rough edges anywhere else.

## What works

- **Lighting:** native effects, brightness, and a per-key editor. Saved per profile and
  re-applied after reconnects and reboots.
- **Remapping:** keys and mouse buttons (Naga thumb grid too), with a Hypershift layer.
  Actions: key chord, mouse button, text, program, macro, layer switch, or disabled.
- **Macros:** record, edit, play (once, repeat while held, or toggle).
- **Profiles:** create, switch, import and export `.osprofile` files.
- **Performance and power:** DPI stages and X/Y, polling rate, battery, charging, idle sleep.
- **Leviathan V2 X:** volume, mute, lighting, and a keep-awake tone (it shuts itself
  off after about 46 minutes otherwise).
- **Kiyo Pro:** standard image controls, HDR, field of view, autofocus mode.

The app only shows controls the device actually advertises.

**Not there yet:** importing Synapse data (there's only a read-only browser, see
`IMPORT-FORMATS.md`), switching profiles per app (rules are stored, nothing switches),
syncing between machines, and packaging. No deb, Flatpak or PyPI yet.

## Hardware

| Device | Hardware-tested |
|---|---|
| BlackWidow V4 Pro | Yes |
| Naga V2 Pro (on the dock) | Yes. Side buttons 1-4 confirmed, 5-12 not |
| Mouse Dock Pro | Yes |
| Leviathan V2 X speaker | Yes |
| Kiyo Pro webcam | Standard controls yes. HDR, FOV and autofocus mode can't be read back, so unconfirmed |

Every other device your OpenRazer daemon lists shows up too: all 297 definitions in
OpenRazer 3.12.1 (plus the unmerged dock support) run through the app's tab and
lighting logic in a test. That proves the right tabs appear. It does **not** prove
the device works. Nothing beyond the five above has touched real hardware. If you
try one, tell me how it went.

Known gaps: Kraken, charging pad, `profile_led`, `bw2013` and a few other lighting
interfaces are ignored. 17 older mice only support on/off lighting and get no
Lighting tab. The Orbweaver's Lighting tab can only turn it off. The per-key editor
is drawn as the V4 Pro board, so on other keyboards the key map is a guess.

The Mouse Dock Pro and a docked Naga need an OpenRazer build with dock support, which
at the time of writing is the open PR
[openrazer#2817](https://github.com/openrazer/openrazer/pull/2817).

## Install

You need Linux with systemd and a graphical session, Python 3.14+, the OpenRazer
driver and daemon on your user D-Bus, and your user in the `plugdev` group.
Optional: `pactl` for the speaker tab, `pw-cat` for the keep-awake tone, OpenRGB for
speaker lighting, `git` once for the camera helper. I only tried it on Pop!_OS.

```bash
python3 -m venv .venv
.venv/bin/pip install -e .
scripts/install-user.sh
```

The installer is idempotent and needs no root. It adds an app-menu entry and icon,
and starts the daemon at login (it stops at logout). The units contain the absolute
path of your clone, so if you move it, re-run the script. With systemd lingering on,
a re-login after joining `plugdev` isn't enough: reboot.

Run by hand instead:

```bash
.venv/bin/open-synapse daemon     # one terminal
.venv/bin/open-synapse gui        # another
.venv/bin/open-synapse devices    # JSON snapshot
```

`OPEN_SYNAPSE_DEMO=1 open-synapse gui` runs the GUI on fake data with no daemon.

**Uninstall:** `systemctl --user disable --now open-synapse.service open-synapse-speaker-keepalive.service open-synapse-openrgb.service`,
then delete `~/.config/systemd/user/open-synapse*.service`, the `.desktop` file and
icon, `~/.local/share/open-synapse/`, `~/.local/state/open-synapse/`, and
`~/.config/open-synapse/` if you want your settings gone too. If you installed them,
remove `/etc/udev/rules.d/70-open-synapse-input.rules` and `60-openrgb.rules` as well.

## Remapping needs permissions. Read this.

Remapping uses `evdev` and `uinput`. Copy `data/udev/70-open-synapse-input.rules` to
`/etc/udev/rules.d/`, run `sudo udevadm control --reload-rules`, and replug.

That rule gives your logged-in user read/write on every Razer input node and on
`/dev/uinput`. Anything running as you can then read those devices' keystrokes and
create virtual input devices. Don't use it on a shared or untrusted machine.

- The app grabs a device only while the active profile binds something on it (or
  while recording). No bindings, no grab.
- While a keyboard is grabbed, openrazer-daemon can't read it, so OpenRazer features
  that need key events (software ripple, Fn handling) stop. I haven't measured this.
- **Failsafe:** hold Left Ctrl + Left Alt + Left Shift + Esc for 3 seconds. Every
  grab is released and remapping turns off.
- "Launch program" actions run any command as you, and profile import can add them.
  Only import `.osprofile` files you trust.
- Text actions assume a US keyboard layout.

## Speaker and camera

**Audio** (Leviathan): a volume slider that writes when you let go, and a mute switch
for that speaker's sink only. It never touches your default output. There's no
hardware EQ, so there are no EQ controls.

**Keep-awake:** the installer sets up `open-synapse-speaker-keepalive.service`, which
plays a 20 Hz tone around -54 dBFS to that sink while it exists. In my tests it
stretched the 46 minutes to about 2.5 hours, but it still dropped off eventually. At
high volume it can be a faint hum. To turn it off, disable the service and install
with `OPEN_SYNAPSE_NO_KEEPALIVE=1`.

**Speaker lighting** goes through OpenRGB, because OpenRazer doesn't drive this
speaker. The installer sets up `open-synapse-openrgb.service` on `127.0.0.1:16742`
only if `openrgb` is already installed; otherwise it prints the root steps:

1. `sudo install -m 644 data/udev/60-openrgb-leviathan.rules /etc/udev/rules.d/60-openrgb.rules`, then `sudo udevadm control --reload-rules` and replug the speaker.
2. `sudo apt install --no-install-recommends openrgb`
3. Re-run `scripts/install-user.sh`.

Step 1 matters. The distro's own `openrgb` rule opens raw access to every I2C bus and
HID device to your user, including the keyboard and dock. The override opens only the
speaker. Never enable the packaged `openrgb.service`: it listens on all interfaces
with no authentication. The OpenRGB SDK has no auth at all, so any local process can
use the loopback server.

OpenRGB can't read the speaker's lighting back. When the speaker power-cycles, the app
asks OpenRGB to rescan and re-applies your saved colour, usually within 13-20 seconds.
If lighting stops responding, `systemctl --user restart open-synapse-openrgb`.

**Camera** (Kiyo Pro) uses the pinned [CameraCtrls](https://github.com/soyersoyer/cameractrls)
helper (v0.6.10, commit `d2770572513ed38b52e9eb72c8d0466aa53045a3`). The installer
clones it and refuses to continue if the commit doesn't match. The app itself never
downloads anything. Vendor settings show "unknown" until you apply them.

A missing or unplugged speaker or camera only affects its own card.

## Where things live

- Config: `~/.config/open-synapse/` (fixed path)
- Data: `$XDG_DATA_HOME/open-synapse/` (camera helper)
- State: `$XDG_STATE_HOME/open-synapse/` (OpenRGB settings and logs)
- D-Bus name: `net.it247.OpenSynapse`
- Config is versioned JSON, validated strictly, written atomically with backups. A
  newer schema than the app knows fails closed instead of being dropped.

## Tests

```bash
env QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests -v
```

About 500 tests: storage and migration, OpenRazer discovery, the daemon's D-Bus
interfaces, lighting, the input engine on simulated devices, macros, profiles, the
OpenRGB client against a fake server, audio, camera, and the Qt UI rendered offscreen.
One group needs `dbus-daemon` and is skipped without it. No test touches real
hardware. I checked that part by hand.

## Roadmap

1. Synapse data importer (LevelDB macros), dry-run only, never touching the source.
2. Per-application profile switching.
3. Real packaging.
4. More hardware. Reports and patches for other Razer devices are very welcome.

## Licence

GPL-3.0-or-later, see `LICENSE`. It talks to OpenRazer, OpenRGB and CameraCtrls but
doesn't include them; they keep their own licences. PySide6 is used under LGPL.
