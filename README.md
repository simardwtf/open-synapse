# open-synapse

`open-synapse` is a Linux desktop configuration application built on the
upstream [OpenRazer](https://openrazer.github.io/) kernel driver and daemon. It
is a separate application, not a fork or replacement for the upstream driver.

## Current status

This repository is an early working foundation, not a complete Synapse
replacement.

| Available now | Not implemented yet |
|---|---|
| OpenRazer D-Bus device discovery and reconnect polling | Full macro recording, playback, and input remapping |
| Capability-gated desktop device view | Native lighting controls |
| Firmware, serial, battery and charging visibility when upstream exposes them | Named profiles, `.osprofile` import/export, and app switching |
| Naga DPI presets and explicit X/Y DPI control | Synapse data conversion and dry-run import |
| Advertised polling-rate selection | Profile synchronization |
| In-app **Import settings…** source browser | Official Windows-updater VM workflow |
| Versioned canonical JSON config schema and atomic backup storage | Packaging, permissions installer, and production service installation |

Only upstream OpenRazer D-Bus interfaces are used for supported hardware
controls. The application does not write firmware, reverse engineer flashing
protocols, bypass encryption, or modify source import files.

## Supported hardware observed during development

The current upstream OpenRazer daemon publishes:

- Razer Naga V2 Pro (Wireless): battery/charging, DPI, polling rate, and native
  lighting capabilities.
- Razer BlackWidow V4 Pro: polling rate, keyboard/macro-device controls, and
  native lighting capabilities.
- Razer Goliathus Chroma 3XL: native lighting capabilities.

The Razer Leviathan V2 X speaker and Kiyo Pro webcam are not OpenRazer devices
today. open-synapse adds them from the desktop sound server and the V4L2/UVC
interface instead; see **Speaker and camera** below.

## Development install

Requirements: Python 3.12 or later, a running OpenRazer daemon on the user
D-Bus, and a graphical session for the Qt interface. The speaker tab needs
`pactl` (`pulseaudio-utils`, which works with `pipewire-pulse`); the camera tab
needs `git` once at install time to fetch its helper.

```bash
python3 -m venv .venv
.venv/bin/pip install -e .
```

Start the app-owned background daemon in one terminal:

```bash
.venv/bin/open-synapse daemon
```

Then use another terminal for either the GUI or a device snapshot:

```bash
.venv/bin/open-synapse gui
.venv/bin/open-synapse devices
```

To get an app-menu entry and start the daemon automatically at login, run
`scripts/install-user.sh` (no root). It installs the icon,
`~/.local/share/applications/open-synapse.desktop`, and the user service
`open-synapse.service` (templates in `data/`), and enables it together with
`openrazer-daemon.service`. The service is tied to the graphical session: it
starts at login and stops at logout. The OpenRazer daemon needs your user in the
`plugdev` group. With systemd lingering enabled the user manager survives
logout, so a re-login is not enough: reboot after adding the group. Remove with
`systemctl --user disable --now open-synapse.service` and delete the installed
files.

## Device controls

The selected-device **Performance** page shows only controls the upstream
OpenRazer daemon advertises.

- DPI: choose a reported stage or type a value, optionally unlock X/Y axes, then
  select **Apply DPI**.
- Polling rate: select only from the device's advertised rates, then select
  **Apply polling rate**.

The Naga DPI-preset apply/readback path has been verified against physical
hardware. All controls require an explicit Apply action.

## Speaker and camera

Two extra device pages are shown only when their device is found.

- **Audio** (Razer Leviathan V2 X, USB `1532:054a`): a 0-100 % volume slider and a
  mute switch for that speaker's PipeWire/PulseAudio output. The slider writes
  once when you release it; a level above 100 % set elsewhere is shown as is
  and can be lowered here. The tab re-reads the sink whenever it is shown or the
  device list is refreshed. Volume and mute follow your desktop sound settings;
  the app only changes this speaker's sink and never changes the default output
  device. There is no hardware equaliser, so there are no EQ controls.
- **Speaker lighting** goes through OpenRGB (next section). While the OpenRGB
  service sees the speaker, its card has Audio, Lighting and Info tabs (never a
  second card). Otherwise the card shows Audio and Info only, with a note naming
  the reason (service not running, speaker not detected, OpenRGB not installed).
  If OpenRazer itself ever lists the Leviathan, OpenRazer wins and the OpenRGB
  entry is dropped. Exactly one lighting entry for `1532:054a` and exactly one
  sound output with that USB ID
  are joined into one card. If OpenRazer lists several such speakers, the entries
  stay separate and the sound controls get their own card. If more than one sound
  output matches, none is attached: the OpenRazer speaker's card (or, without one,
  an Info-only card) says to unplug or disable the extras. Writes are never routed from one entry to another.
- **Camera** (Razer Kiyo Pro, USB `1532:0e05`): the camera's brightness, contrast
  and other standard controls with the hardware's own ranges, plus the Kiyo's HDR,
  field-of-view and autofocus-mode settings. Standard controls are read back
  after each change. Vendor settings cannot be read from the camera, so they show
  **unknown** until you apply them and **last applied** afterwards. Nothing is
  saved to the camera. A control that is read-only or inactive in the current
  camera mode is shown disabled.
- Camera control uses the pinned [CameraCtrls](https://github.com/soyersoyer/cameractrls)
  helper (`v0.6.10`, commit `d2770572513ed38b52e9eb72c8d0466aa53045a3`).
  `scripts/install-user.sh` clones it to
  `~/.local/share/open-synapse/cameractrls`, checks out the tag, and refuses to
  continue unless the commit matches. The app never downloads it. Without the
  helper the camera card shows Info only, with the reason.

A missing, busy or unplugged speaker or camera only affects its own card.

### Keeping the speaker awake

The Leviathan V2 X powers itself off after a fixed idle time (about 46 minutes on
the author's unit), however it is used. `scripts/install-user.sh` therefore
installs and enables `open-synapse-speaker-keepalive.service` (template in
`data/systemd/`; run by `open-synapse speaker-keepalive`). While the speaker's
sound output exists it plays a 20 Hz sine at about -54 dBFS to that sink only,
through `pw-cat`; while it does not exist the service just waits. It never
changes volume, mute or the default output. On some desks the tone can be a faint
hum at high volume. It needs PipeWire's `pw-cat` and `pactl`, otherwise the
installer skips it. To turn it off: `systemctl --user disable --now
open-synapse-speaker-keepalive`, and run the installer with
`OPEN_SYNAPSE_NO_KEEPALIVE=1` so it does not enable it again.

### Speaker lighting through OpenRGB

The Leviathan's lighting is driven through an OpenRGB SDK server that
`scripts/install-user.sh` sets up as the user service
`open-synapse-openrgb.service` (template in `data/systemd/`). It listens on
`127.0.0.1:16742` (not the default 6742, never `0.0.0.0`). The bind address is
the only network restriction: systemd's IP filters are not applied in a user
manager, and the OpenRGB SDK has no authentication, so any local process can use
it. The unit runs with `NoNewPrivileges` and keeps its settings and logs under
`$XDG_STATE_HOME/open-synapse/` (default `~/.local/state/open-synapse/`). It starts and stops with
the graphical session. The installer sets it up only when `openrgb` is already
installed; otherwise it installs nothing OpenRGB-related, still succeeds, and
prints the one-time root steps, in this order:

1. `sudo install -m 644 data/udev/60-openrgb-leviathan.rules /etc/udev/rules.d/60-openrgb.rules`, then `sudo udevadm control --reload-rules` (and replug the speaker).
2. `sudo apt install --no-install-recommends openrgb`
3. Re-run `scripts/install-user.sh` (idempotent). It warns if the packaged
   `openrgb.service` is enabled (it listens on `0.0.0.0:6742` without
   authentication); disable it with `systemctl --user disable --now openrgb.service`
   and `sudo systemctl --global disable openrgb.service`. It also warns if the
   override is missing while `openrgb` is installed, and removes a stale
   `open-synapse-openrgb.service` if `openrgb` is gone.

Why the override: the `openrgb` package ships its own
`/usr/lib/udev/rules.d/60-openrgb.rules` (about 2000 lines) that grants the
logged-in user raw access to every I2C/SMBus bus and every supported HID device,
including the keyboard and dock that OpenRazer owns. Installing the one-line
Leviathan-only rule under the same name in `/etc/udev/rules.d/` shadows it, so
only USB `1532:054a` is opened up. The packaged `openrgb.service` listens on all
interfaces without authentication; it is never enabled by the installer and
should not be enabled. Running another OpenRGB (GUI or server) against the
speaker at the same time is unsupported.

OpenRGB cannot read the speaker's lighting back, so the app watches the USB side: when the speaker is power-cycled it asks OpenRGB to rescan and re-applies your saved lighting. Expect it back about 13 to 20 s after the speaker reappears (worst case about 27 s). If the speaker was power-cycled while open-synapse was stopped but the OpenRGB service kept running, the OpenRGB service may hold a stale entry and lighting will not respond; run `systemctl --user restart open-synapse-openrgb`.

## Lighting, remapping, macros and profiles

The GUI follows the Synapse 3 layout: **Devices**, **Profiles**, **Macros** and **Dashboard** tabs, with **Customize**, **Lighting**, **Performance**, **Power** and **Info** tabs per device. Only controls a device actually supports are shown.

- **Lighting:** native OpenRazer effects (static, spectrum cycling, wave, breathing, reactive, starlight, ripple, off), brightness, and a per-key editor for the keyboard. Settings are saved per profile and re-applied when the daemon starts, a device reconnects, or the profile changes. The daemon turns OpenRazer's "sync effects" option off for its session so each device keeps its own lighting.
- **Remapping:** keyboard keys and mouse buttons (including the Naga thumb grid) can be assigned a key chord, mouse button, macro, text, program, layer switch, or disabled, on a base layer and a Hypershift layer. The input engine runs in the unprivileged daemon through `evdev` and `uinput`. It grabs a device only while the active profile binds something on it, or while recording or capturing; with no bindings nothing is grabbed.
- **Known conflict:** while a keyboard has bindings, open-synapse grabs its event nodes, so openrazer-daemon can no longer read them. OpenRazer features that depend on key events from those nodes, such as the software ripple effect and any Fn or game-mode key handling it does, stop working until the bindings are removed. This follows from how evdev grabs work and has not been measured on this keyboard.
- **Failsafe:** holding Left Ctrl + Left Alt + Left Shift + Esc for 3 seconds releases every grab and disables remapping. Stopping the daemon (`systemctl --user stop open-synapse`) also releases everything.
- **Macros:** record from the Razer input devices, edit the event list, and play or assign them with once, repeat-while-held or toggle modes.
- **Profiles:** create, duplicate, rename, delete and switch profiles; export and import `.osprofile` files.

Permissions: copy `data/udev/70-open-synapse-input.rules` to `/etc/udev/rules.d/`, run `sudo udevadm control --reload-rules`, and replug the devices (or `sudo udevadm trigger`). It gives the active desktop user read access to Razer input nodes and `/dev/uinput`. Text actions assume a US keyboard layout.

`OPEN_SYNAPSE_DEMO=1 open-synapse gui` starts the GUI with built-in sample data and no daemon.

## Import source selection

Select **Import settings…** from the app sidebar to browse to Synapse export
files or a Razer local-data folder. The dialog queues paths in its current
window only; it does not copy, modify, parse, or import a source yet. It is
explicitly read-only until dry-run import review is implemented.

`IMPORT-FORMATS.md` records the evidence-based research against the available
Windows RazerAppEngine data. It identifies Chromium IndexedDB LevelDB as a
partial macro-data source and distinguishes it from unimportable browser and
signed feature-flag files. No encrypted or deliberately obfuscated data will
be bypassed.

## Configuration locations

Stable identifiers:

- Python package: `open_synapse`
- Configuration: `~/.config/open-synapse/`
- Application data: `~/.local/share/open-synapse/`
- User service: `open-synapse.service`
- Application D-Bus name: `net.it247.OpenSynapse`
- Profile export extension: `.osprofile`

The canonical schema is versioned JSON, validated strictly, migrated by exact
schema version, and written atomically with backups. Future schema versions
fail closed rather than being silently discarded.

## Verification

Run the complete current test suite:

```bash
env QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests -v
```

The suite covers schema migration/storage, OpenRazer discovery/event handling,
D-Bus snapshot validation, performance bounds, DPI preset application, and
import-source UI state.

## Continuing development

1. Finish the LevelDB macro-only importer with dry-run reports and no source
   modification.
2. Build macro recording/remapping through `evdev` and `uinput`, including the
   mandatory failsafe release chord.
3. Add native lighting and remaining performance controls only where upstream
   OpenRazer exposes them.
4. Add portable profiles, application switching, official-updater VM guidance,
   synchronization, permissions setup, packaging, and complete user
   documentation.

See `PLAN.md` for the staged design and `IMPORT-FORMATS.md` for the current
import-research results.
