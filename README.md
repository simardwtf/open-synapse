# OpenRazer

Linux desktop configuration application built on the upstream
[OpenRazer](https://openrazer.github.io/) kernel driver and daemon. It is not
the upstream driver or daemon; the app package is `openrazer_synapse` and the
CLI is `openrazer-synapse`.

Operation Lobotomy is the internal project codename. The product name shown to
users is **OpenRazer**.

## Current status

This repository is an early, working device-foundation build—not a complete
Synapse replacement yet.

| Available now | Not implemented yet |
|---|---|
| OpenRazer D-Bus device discovery and reconnect polling | Full macro recording, playback, and input remapping |
| Capability-gated desktop device view | Native lighting controls |
| Firmware, serial, battery and charging visibility when upstream exposes them | Named profiles, `.orprofile` import/export, and app switching |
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

The connected Leviathan V2 X and Kiyo Pro were not published by the installed
upstream daemon, so this app does not expose controls for them.

## Development install

Requirements: Python 3.12 or later, a running OpenRazer daemon on the user
D-Bus, and a graphical session for the Qt interface.

```bash
python3 -m venv .venv
.venv/bin/pip install -e .
```

Start the app-owned background daemon in one terminal:

```bash
.venv/bin/openrazer-synapse daemon
```

Then use another terminal for either the GUI or a device snapshot:

```bash
.venv/bin/openrazer-synapse gui
.venv/bin/openrazer-synapse devices
```

The provided user-service unit is `data/systemd/openrazer-synapse.service`.
It is source-controlled for future packaging; it is not installed by the
current development workflow.

## Device controls

The selected-device **Performance** page shows only controls the upstream
OpenRazer daemon advertises.

- DPI: choose a reported stage or type a value, optionally unlock X/Y axes, then
  select **Apply DPI**.
- Polling rate: select only from the device's advertised rates, then select
  **Apply polling rate**.

The Naga DPI-preset apply/readback path has been verified against physical
hardware. All controls require an explicit Apply action.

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

Planned stable locations:

- Configuration: `~/.config/openrazer-synapse/`
- Application data: `~/.local/share/openrazer-synapse/`
- User service: `openrazer-synapse.service`
- Application D-Bus name: `net.it247.OpenRazerSynapse`
- Profile export extension: `.orprofile`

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

See `PLAN.md` for the full staged design and `IMPORT-FORMATS.md` for the
current import-research results.
