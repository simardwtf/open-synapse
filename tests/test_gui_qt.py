"""Qt regression coverage for explicit DPI preset application."""

from __future__ import annotations

import os
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QComboBox, QPushButton, QTabWidget

from openrazer_synapse.gui import OpenRazerWindow


class _Provider:
    def __init__(self) -> None:
        self.applied: list[tuple[str, int, int]] = []

    async def list_devices(self) -> tuple[dict[str, object], ...]:
        return (
            {
                "path": "/org/razer/device/naga",
                "name": "Razer Naga V2 Pro",
                "vid": 0x1532,
                "pid": 0x00A8,
                "serial": "NAGA",
                "firmware": "v1.1",
                "capabilities": ("dpi",),
                "dpi_x": 15000,
                "dpi_y": 15000,
                "max_dpi": 30000,
                "dpi_stages": ((15000, 15000), (15700, 15700)),
            },
        )

    async def set_dpi(self, path: str, dpi_x: int, dpi_y: int) -> None:
        self.applied.append((path, dpi_x, dpi_y))


class DpiPresetApplicationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_selected_preset_is_sent_by_apply_dpi(self) -> None:
        provider = _Provider()
        window = OpenRazerWindow(provider)
        window.show()
        try:
            self._wait_for(lambda: window.findChild(QTabWidget) is not None)
            tabs = window.findChild(QTabWidget)
            assert tabs is not None
            tabs.setCurrentIndex(1)
            self.app.processEvents()
            presets = window.findChild(QComboBox, "dpiPreset")
            apply = window.findChild(QPushButton, "applyDpi")
            assert presets is not None
            assert apply is not None

            presets.setCurrentIndex(1)
            apply.click()
            self._wait_for(lambda: bool(provider.applied))

            self.assertEqual(
                provider.applied,
                [("/org/razer/device/naga", 15700, 15700)],
            )
        finally:
            window.close()

    def _wait_for(self, predicate: object) -> None:
        assert callable(predicate)
        deadline = time.monotonic() + 2
        while not predicate():
            if time.monotonic() >= deadline:
                self.fail("Qt UI did not reach the expected state")
            self.app.processEvents()
            time.sleep(0.01)


if __name__ == "__main__":
    unittest.main()
