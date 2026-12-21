# open-synapse

`open-synapse` is a Linux desktop app for configuring Razer devices: lighting, key
and button remapping, macros, profiles, DPI and polling rate, plus volume and
lighting for the Leviathan V2 X speaker and image controls for the Kiyo Pro webcam.
It is built on the upstream [OpenRazer](https://openrazer.github.io/) kernel driver
and daemon, and is a separate application, not a fork or replacement for them.

> **Not affiliated with Razer.** open-synapse is an independent community project.
> "Razer", "Razer Synapse", "Chroma" and the product names are trademarks of
> Razer Inc., used here only to say which hardware the software works with.

This is version 0.1.0: early, but working. It has been developed and tested on one
machine (Pop!_OS 26.04, COSMIC on Wayland, Python 3.14) with the five devices in
the table below.

## Current status

| Available now | Not implemented yet |
|---|---|
| Device discovery with reconnect handling; only controls a device really supports are shown | Importing Synapse data: only a read-only source browser exists (see `IMPORT-FORMATS.md`) |
| Lighting: native effects, brightness and a per-key editor, saved per profile and re-applied after reconnects and reboots | Automatic per-application profile switching: rules are stored, nothing switches yet |
| Key and button remapping, a Hypershift layer, macro recording and playback | Syncing profiles between machines |
| Named profiles with `.osprofile` import and export | Packaging: there is no PyPI, deb or Flatpak release, only the development install |
| DPI stages and X/Y DPI, polling rate, battery and charging | |
| Leviathan speaker volume, mute and lighting; Kiyo camera controls | |

Controls for OpenRazer devices go through the OpenRazer D-Bus API. The speaker's
lighting goes through OpenRGB and the camera through the pinned CameraCtrls helper.
open-synapse does not write firmware, reverse engineer flashing protocols, bypass
encryption, or modify source import files.

## Supported hardware

| Device | USB ID | Backend | Controls | Checked on hardware |
|---|---|---|---|---|
| BlackWidow V4 Pro | `1532:028d` | OpenRazer | Lighting (effects, per-key editor), brightness, polling rate, keyboard toggles, key remapping, M1-M5 macro keys, macros | Yes |
| Naga V2 Pro (wireless, on the dock) | via `1532:00a4` | OpenRazer, dock-capable build | Battery and charging, DPI stages and X/Y, polling rate, idle sleep, lighting, brightness, button remapping including the thumb grid | Yes. Remapping of side buttons 1-4 was seen working; 5-12 were not confirmed |
| Mouse Dock Pro | `1532:00a4` | OpenRazer, dock-capable build | Lighting, brightness | Yes |
| Leviathan V2 X (speaker) | `1532:054a` | PipeWire/PulseAudio, OpenRGB | Volume, mute, lighting (static, breathing, spectrum, wave, off, brightness), keep-awake tone | Yes |
| Kiyo Pro (webcam) | `1532:0e05` | V4L2 through CameraCtrls | Standard image controls, HDR, field of view, autofocus mode | Standard controls yes; HDR, field of view and autofocus mode cannot be read back, so they are unconfirmed |

Every other device your OpenRazer daemon lists appears too, with the app kind and
tabs shown below and only the controls the daemon advertises for it. That is
checked in simulation only; apart from the five devices above, nothing has been
tried on real hardware.

### Coverage by device family

Counts are device definitions of OpenRazer 3.12.1 plus the unmerged Mouse Dock Pro
support (openrazer#2817), as installed on the author's machine (297 in total). Tabs are the
per-device tabs the app offers; **Info** is always present.

| Family | OpenRazer devices | App kind | Tabs offered | Per-key lighting | Hardware-tested |
|---|---|---|---|---|---|
| Keyboards | 70 | keyboard | Customize, Info on all; Lighting on 63; Power on 15 | Desktop keyboards that advertise an LED matrix (60 of 70): per-key editor drawn as the BlackWidow V4 Pro board (the exact key map is only verified for the V4 Pro); the others get zone and effect lighting | BlackWidow V4 Pro; the rest simulation only |
| Laptops (Razer Blade, Razer Book) | 49 | keyboard | Customize, Lighting, Info | No; laptops get zone and effect lighting only | Simulation only |
| Mice | 134 | mouse | Customize and Info on all; Performance on 133; Lighting on 79; Power on 85 | No | Naga V2 Pro; the rest simulation only |
| Keypads | 7 | keypad | Customize, Info on all; Lighting on 6 | No; zone and effect lighting | Simulation only |
| Headsets | 8 | headset | Lighting, Info | No | Simulation only |
| Mouse mats | 8 | mousemat | Lighting, Info | No | Simulation only |
| Accessories | 19 | accessory (12) or dock (7) | Lighting, Info | No | Mouse Dock Pro; the rest simulation only |
| Core/other | 2 | generic | Info; Lighting on 2 | No | Simulation only |

The Leviathan V2 X and Kiyo Pro are not OpenRazer devices; they have their own
pages (see below) and are not counted here.

### How coverage was checked

All 297 device definitions in OpenRazer 3.12.1 plus the unmerged Mouse Dock Pro
support (openrazer#2817) were run through the app's device
classification and tab logic in a regression test
(`tests/test_device_coverage.py`; the fixture is regenerated with
`scripts/dump_openrazer_devices.py`). This proves that the right tabs appear for
each model's advertised interfaces. Lighting zone support is verified against the
real D-Bus method names of all 297 devices, still not against hardware. None of this proves that each device works.

### Not supported

- Lighting interfaces that are still ignored: Kraken (5 devices), charging pad
  (`charging`, `fast_charging`, `fully_charged`: 1 device each, the same device),
  `profile_led` (6), `bw2013` (9), the separate lighting `power` interface (14),
  `channel` (1).
- Devices whose lighting can only be switched on or off, or has no colour or effect
  method the app can use (17 older Abyssus, DeathAdder, Imperator, Naga, Orochi,
  Ouroboros and Taipan models). They get no Lighting tab.
- The Razer Orbweaver gets a Lighting tab whose only effect is Off: the only lighting
  interface the app uses on it exposes nothing else.
- Razer devices OpenRazer does not support.
- Remapping needs input nodes your user can read; see Security and permissions
  below.
- Kiyo Pro controls are limited to those the CameraCtrls helper exposes.

The Mouse Dock Pro, and the Naga docked on it, need an OpenRazer build with dock
support. When this was written that was the open upstream pull request
[openrazer#2817](https://github.com/openrazer/openrazer/pull/2817); the author runs
OpenRazer 3.12.1 with it.

## Development install

Requirements:

- Linux with systemd and a graphical session, and Python 3.14 or newer (the only
  version the test suite has been run on).
- The OpenRazer driver and daemon running on your user D-Bus, and your user in the
  `plugdev` group. The Mouse Dock Pro needs a dock-capable build (see above).
- For the speaker tab, `pactl` (`pulseaudio-utils`, which also works with
  `pipewire-pulse`). For the keep-awake tone, PipeWire's `pw-cat`. Speaker
  lighting also needs OpenRGB (optional, see below).
- For the camera tab, `git` once at install time to fetch its helper. The
  installer contacts github.com for that; the app itself makes no network
  connections.
- The install hints below use `apt`; the project was developed on Pop!_OS and
  has not been tried on other distributions.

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
`~/.local/share/applications/open-synapse.desktop` and the user service
`open-synapse.service` (templates in `data/`), and enables it together with
`openrazer-daemon.service`. It also installs the speaker keep-awake and OpenRGB
services described below when their requirements are present. The services are
tied to the graphical session: they start at login and stop at logout. The
installed units and desktop entry contain the absolute path of this clone's
`.venv`, so moving the clone breaks them; re-run the installer afterwards. With
systemd lingering enabled the user manager survives logout, so after adding
yourself to `plugdev` a re-login is not enough: reboot.

To remove it, run
`systemctl --user disable --now open-synapse.service open-synapse-speaker-keepalive.service open-synapse-openrgb.service`
and delete:

- `~/.config/systemd/user/open-synapse*.service`,
- `~/.local/share/applications/open-synapse.desktop` and
  `~/.local/share/icons/hicolor/scalable/apps/open-synapse.svg`,
- `~/.local/share/open-synapse/` (the camera helper) and
  `~/.local/state/open-synapse/` (OpenRGB settings and logs),
- `~/.config/open-synapse/` if you also want your settings gone,
- and, if you installed them, the root-owned
  `/etc/udev/rules.d/70-open-synapse-input.rules` and
  `/etc/udev/rules.d/60-openrgb.rules`.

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

The Leviathan V2 X powers itself off when idle: about 46 minutes after it appeared
on the author's unit, however it was used. A continuous inaudible tone keeps it on
much longer but not indefinitely: in one run it stayed on for 2 h 34 min and then
still dropped off USB while the tone was playing. `scripts/install-user.sh`
therefore installs and enables `open-synapse-speaker-keepalive.service` (template in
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

Permissions: copy `data/udev/70-open-synapse-input.rules` to `/etc/udev/rules.d/`, run `sudo udevadm control --reload-rules`, and replug the devices (or `sudo udevadm trigger`). It gives the active desktop user read and write access to Razer input nodes and `/dev/uinput`; read **Security and permissions** below first. Text actions assume a US keyboard layout.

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
- Configuration: `~/.config/open-synapse/` (a fixed path; the daemon does not
  honour `XDG_CONFIG_HOME`, although the installer does for the unit files)
- Application data: `$XDG_DATA_HOME/open-synapse/` (default `~/.local/share/open-synapse/`)
- OpenRGB settings and logs: `$XDG_STATE_HOME/open-synapse/` (default `~/.local/state/open-synapse/`)
- User services: `open-synapse.service`, `open-synapse-openrgb.service`,
  `open-synapse-speaker-keepalive.service`
- Application D-Bus name: `net.it247.OpenSynapse`
- Profile export extension: `.osprofile`

The canonical schema is versioned JSON, validated strictly, migrated by exact
schema version, and written atomically with backups. Future schema versions
fail closed rather than being silently discarded.

## Security and permissions

open-synapse runs as your own user and needs no root, but the pieces it relies on
widen what your session can do. Read this before installing.

- **Input rule.** `data/udev/70-open-synapse-input.rules` gives the logged-in
  desktop user read and write access to every Razer input event node and to
  `/dev/uinput`. Any process running as you can then read the keystrokes and
  button presses of those devices and create virtual input devices. Remapping
  cannot work without that, and the rule is unsuitable for shared or untrusted
  sessions.
- **Launch-program actions.** A binding can run any command as your user. Bindings
  come from your configuration and from whichever process on your session D-Bus
  talks to the daemon, and profile import can add them too. Only import
  `.osprofile` files you trust.
- **OpenRGB.** The speaker-lighting server listens on `127.0.0.1:16742` only, but
  the OpenRGB SDK has no authentication, so any local process can use it.
- **Camera helper.** CameraCtrls is pinned to a tag and commit and verified by
  SHA-256 before every run, with a scrubbed environment. The app never downloads it.
- **No firmware writes, no network.** The app makes no network connections of its
  own. The installer fetches the camera helper from GitHub once.

## Verification

Run the complete test suite:

```bash
env QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests -v
```

It has more than 450 tests: schema migration and storage, OpenRazer discovery and
events, the daemon's D-Bus interfaces, lighting, the input engine against
simulated devices, macros and profiles, the OpenRGB client against a fake server and
a captured speaker response, audio, camera, the keep-awake tone and the Qt
interface rendered offscreen. One test group needs `dbus-daemon` and is skipped
without it, so a run on a machine without it is not full coverage. No test touches
real hardware; behaviour on the devices above was checked by hand.

## Roadmap

1. Finish the LevelDB macro importer for Synapse data, with dry-run reports and
   no modification of the source.
2. Switch profiles automatically per application.
3. Package it so a development install is no longer needed.
4. Check it on more hardware. Reports and patches for other Razer devices are welcome.

## Licence

open-synapse is licensed under the GNU General Public License, version 3 or (at
your option) any later version; see `LICENSE`. It talks to OpenRazer, OpenRGB and
the pinned CameraCtrls helper but does not include them, and they keep their own
licences. PySide6 is used under its LGPL terms.
