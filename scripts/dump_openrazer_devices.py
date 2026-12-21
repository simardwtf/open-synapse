#!/usr/bin/env python3
"""Dump every device class of the installed OpenRazer daemon as a JSON snapshot.

The snapshot reflects OpenRazer 3.12.1 plus the unmerged Mouse Dock Pro support
(openrazer#2817), as installed on the author's machine. Abstract base classes
(no device type) are skipped.

Run with the Python that can import ``openrazer_daemon`` (the distro package
path is added if present). Output holds model names, device type, USB ids and
the ``razer.device.*`` interfaces; it never contains serial numbers.
"""

from __future__ import annotations

import argparse
import collections
import importlib
import json
import pkgutil
import re
import sys
from pathlib import Path

DISTRO_PATH = "/usr/lib/python3/dist-packages"
MISC_INTERFACE = "razer.device.misc"
MISC_METHODS = {"getDeviceName", "getVidPid", "getDeviceType", "hasMatrix"}


def _load():
    if DISTRO_PATH not in sys.path:
        sys.path.append(DISTRO_PATH)
    import openrazer_daemon.dbus_services.dbus_methods as methods
    import openrazer_daemon.hardware as hardware

    return hardware, methods


def device_classes(hardware):
    for module_info in pkgutil.iter_modules(hardware.__path__):
        module = importlib.import_module(f"openrazer_daemon.hardware.{module_info.name}")
        for obj in vars(module).values():
            if isinstance(obj, type) and hasattr(obj, "USB_PID") and obj.__module__ == module.__name__:
                yield obj


def device_name(cls) -> str:
    lines = (cls.__doc__ or "").strip().splitlines()
    doc = lines[0] if lines else cls.__name__
    doc = re.sub(r"^Class for (the )?", "", doc)
    doc = re.sub(r"\.$", "", doc)
    return doc if doc.lower().startswith("razer") else "Razer " + doc


def device_type(cls) -> str | None:
    for method in cls.METHODS:
        if method.startswith("get_device_type_"):
            return method[len("get_device_type_"):]
    return None


def device_interfaces(cls, methods) -> list[str]:
    found: dict[str, set[str]] = collections.defaultdict(set)
    for name in cls.METHODS:
        fn = getattr(methods, name, None)
        if fn is not None and getattr(fn, "interface", None):
            found[fn.interface].add(fn.name)
    found[MISC_INTERFACE].update(MISC_METHODS)
    return sorted(found)


LIGHTING_PREFIX = "razer.device.lighting."


def zone_methods(cls, methods) -> dict[str, list[str]]:
    """Method names of every ``razer.device.lighting.*`` interface, keyed by short name."""

    found: dict[str, set[str]] = collections.defaultdict(set)
    for name in cls.METHODS:
        fn = getattr(methods, name, None)
        interface = getattr(fn, "interface", None)
        if interface and interface.startswith(LIGHTING_PREFIX):
            found[interface[len(LIGHTING_PREFIX):]].add(fn.name)
    return {key: sorted(found[key]) for key in sorted(found)}


def build() -> list[dict[str, object]]:
    hardware, methods = _load()
    entries = []
    for cls in device_classes(hardware):
        if device_type(cls) is None:
            continue
        entry = {
            "name": device_name(cls),
            "device_type": device_type(cls),
            "vid": cls.USB_VID,
            "pid": cls.USB_PID,
            "interfaces": device_interfaces(cls, methods),
        }
        entry["zone_methods"] = zone_methods(cls, methods)
        entries.append(entry)
    entries.sort(key=lambda e: (e["name"], e["vid"], e["pid"]))
    return entries


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="JSON file to write")
    args = parser.parse_args()
    entries = build()
    args.output.write_text(json.dumps(entries, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {len(entries)} devices to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
