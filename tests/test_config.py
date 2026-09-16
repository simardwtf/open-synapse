"""Behavioral tests for atomic canonical configuration storage."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from openrazer_synapse.config import ConfigStore
from openrazer_synapse.schema import (
    Config,
    DeviceAssociation,
    DeviceSettings,
    HardwareLightingEffect,
    PerformanceSettings,
    Profile,
    RgbColor,
    BindingLayer,
    deserialize_config,
)


def make_config(*, dpi: int) -> Config:
    profile = Profile(
        id="desktop",
        name="Desktop",
        devices=(
            DeviceSettings(
                id="keyboard",
                association=DeviceAssociation(
                    model="Razer BlackWidow V4 Pro",
                    pid=0x028D,
                ),
                performance=PerformanceSettings(dpi=dpi),
                lighting=HardwareLightingEffect(
                    effect="static",
                    color=RgbColor(red=255, green=64, blue=0),
                ),
            ),
        ),
        layers=(BindingLayer(id="base", name="Base", is_base=True),),
    )
    return Config(profiles=(profile,))


class ConfigStoreTests(unittest.TestCase):
    def test_injected_path_writes_atomic_backup_and_loads_without_rewrite(self) -> None:
        first = make_config(dpi=800)
        replacement = make_config(dpi=1_600)

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nested" / "config.json"
            store = ConfigStore(path)

            store.save(first)
            first_bytes = path.read_bytes()
            self.assertFalse(store.backup_path.exists())

            store.save(replacement)
            bytes_before_load = path.read_bytes()

            self.assertEqual(store.load(), replacement)
            self.assertEqual(path.read_bytes(), bytes_before_load)
            self.assertEqual(store.backup_path.read_bytes(), first_bytes)
            self.assertEqual(
                deserialize_config(store.backup_path.read_text(encoding="utf-8")),
                first,
            )
            self.assertEqual(list(path.parent.glob(f".{path.name}.*.tmp")), [])


if __name__ == "__main__":
    unittest.main()