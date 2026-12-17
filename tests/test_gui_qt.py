"""Qt behaviour coverage for the Synapse-style window, driven by FakeClient."""

from __future__ import annotations

import os
import time
import unittest
from collections.abc import Callable

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QPushButton

from open_synapse.client import BACKEND_PROFILES, DOCK_PATH, KEYBOARD_PATH, MOUSE_PATH, FakeClient
from open_synapse.gui import OpenRazerWindow
from open_synapse.gui.customize_tab import CustomizeTab
from open_synapse.gui.lighting_tab import LightingTab
from open_synapse.gui.macros_page import MacrosPage
from open_synapse.gui.widgets import UnavailableState


class _Provider:
    """Device-only provider (the pre-existing GUI contract)."""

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


class _WindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def open(self, client: object | None = None, provider: object | None = None) -> object:
        window = OpenRazerWindow(provider, client)
        window.resize(1280, 800)
        window.show()
        self.addCleanup(window.close)
        self.wait_for(lambda: window.ctx.devices_loaded)
        return window

    def wait_for(self, predicate: Callable[[], object], timeout: float = 3.0) -> None:
        deadline = time.monotonic() + timeout
        while not predicate():
            if time.monotonic() >= deadline:
                self.fail("Qt UI did not reach the expected state")
            self.app.processEvents()
            time.sleep(0.005)

    def settle(self, seconds: float = 0.05) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.005)

    def device_tab(self, window: object, path: str, tab: str) -> object:
        window.show_page("DEVICES")
        window.devices.select_device(path)
        widget = window.devices.select_tab(tab)
        self.assertIsNotNone(widget, f"{tab} tab missing")
        self.settle()
        return widget

    @staticmethod
    def calls(client: FakeClient, name: str) -> list[tuple[object, ...]]:
        return [call for call in client.calls if call[0] == name]


class DevicesTests(_WindowTest):
    def test_tabs_follow_device_kind_and_capabilities(self) -> None:
        window = self.open(FakeClient())
        tabs = {}
        for path in (KEYBOARD_PATH, MOUSE_PATH, DOCK_PATH):
            window.devices.select_device(path)
            tabs[path] = window.devices.detail.state.tabs
        self.assertEqual(tabs[KEYBOARD_PATH], ("CUSTOMIZE", "LIGHTING", "PERFORMANCE", "INFO"))
        self.assertEqual(tabs[MOUSE_PATH], ("CUSTOMIZE", "LIGHTING", "PERFORMANCE", "POWER", "INFO"))
        self.assertEqual(tabs[DOCK_PATH], ("LIGHTING", "INFO"))

    def test_selected_dpi_stage_is_sent_by_apply(self) -> None:
        provider = _Provider()
        window = self.open(provider=provider)
        self.device_tab(window, "/org/razer/device/naga", "PERFORMANCE")
        stage = window.findChild(QPushButton, "dpiStage1")
        apply = window.findChild(QPushButton, "applyDpi")
        assert stage is not None and apply is not None
        stage.click()
        apply.click()
        self.wait_for(lambda: bool(provider.applied))
        self.assertEqual(provider.applied, [("/org/razer/device/naga", 15700, 15700)])

    def test_polling_rate_chip_applies_rate(self) -> None:
        client = FakeClient()
        window = self.open(client)
        self.device_tab(window, MOUSE_PATH, "PERFORMANCE")
        chip = window.findChild(QPushButton, "pollRate500")
        assert chip is not None
        chip.click()
        self.wait_for(lambda: self.calls(client, "set_poll_rate"))
        self.assertEqual(self.calls(client, "set_poll_rate"), [("set_poll_rate", MOUSE_PATH, 500)])


class CustomizeTests(_WindowTest):
    def customize(self, client: FakeClient, path: str = KEYBOARD_PATH) -> CustomizeTab:
        window = self.open(client)
        self.wait_for(lambda: window.ctx.profile_state is not None and window.ctx.input_devices)
        tab = self.device_tab(window, path, "CUSTOMIZE")
        assert isinstance(tab, CustomizeTab)
        self.wait_for(lambda: tab.findChild(QComboBox, "assignmentType") is not None)
        return tab

    def test_captured_chord_is_saved_as_key_binding(self) -> None:
        client = FakeClient()
        tab = self.customize(client)
        tab.select_code("KEY_F1")
        panel = tab.panel
        kind = panel.findChild(QComboBox, "assignmentType")
        kind.setCurrentIndex(kind.findData("key"))
        capture = panel.findChild(type(panel._capture), "chordCapture")
        QTest.mouseClick(capture, Qt.MouseButton.LeftButton)
        QTest.keyPress(capture, Qt.Key.Key_Control, Qt.KeyboardModifier.NoModifier)
        QTest.keyPress(capture, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
        QTest.keyRelease(capture, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
        QTest.keyRelease(capture, Qt.Key.Key_Control, Qt.KeyboardModifier.NoModifier)
        self.wait_for(lambda: self.calls(client, "set_binding"))
        self.assertEqual(
            self.calls(client, "set_binding"),
            [("set_binding", "base", "1532:028d/KEY_F1", {"type": "key", "keys": ["KEY_LEFTCTRL", "KEY_C"]})],
        )
        self.wait_for(lambda: "KEY_F1" in tab.view.bindings)
        self.assertEqual(tab.view.bindings["KEY_F1"][1], "Ctrl + C")

    def test_macro_assignment_on_hypershift_layer(self) -> None:
        client = FakeClient()
        tab = self.customize(client)
        tab.set_layer("hypershift")
        tab.select_code("KEY_G")
        kind = tab.panel.findChild(QComboBox, "assignmentType")
        kind.setCurrentIndex(kind.findData("macro"))
        self.wait_for(lambda: self.calls(client, "set_binding"))
        mode = tab.panel.findChild(QComboBox, "macroMode")
        mode.setCurrentIndex(mode.findData("toggle_repeat"))
        self.wait_for(lambda: len(self.calls(client, "set_binding")) == 2)
        self.assertEqual(
            [call[1:] for call in self.calls(client, "set_binding")],
            [
                ("hypershift", "1532:028d/KEY_G", {"type": "macro", "macro_id": "copy-paste", "mode": "once"}),
                ("hypershift", "1532:028d/KEY_G", {"type": "macro", "macro_id": "copy-paste", "mode": "toggle_repeat"}),
            ],
        )

    def test_default_clears_an_existing_binding(self) -> None:
        client = FakeClient()
        tab = self.customize(client)
        tab.select_code("KEY_CAPSLOCK")
        kind = tab.panel.findChild(QComboBox, "assignmentType")
        self.assertEqual(kind.currentData(), "hypershift")
        kind.setCurrentIndex(kind.findData("default"))
        self.wait_for(lambda: self.calls(client, "clear_binding"))
        self.assertEqual(self.calls(client, "clear_binding"), [("clear_binding", "base", "1532:028d/KEY_CAPSLOCK")])
        self.assertEqual(self.calls(client, "set_binding"), [])

    def test_mouse_grid_uses_the_dock_input_trigger_prefix(self) -> None:
        client = FakeClient()
        tab = self.customize(client, MOUSE_PATH)
        center = tab.view.hotspot("KEY_2").center().toPoint()
        QTest.mouseClick(tab.view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, center)
        self.wait_for(lambda: tab.panel.isVisible())
        self.assertEqual(tab.panel.trigger, "1532:00a4/KEY_2")
        kind = tab.panel.findChild(QComboBox, "assignmentType")
        kind.setCurrentIndex(kind.findData("disable"))
        self.wait_for(lambda: self.calls(client, "set_binding"))
        self.assertEqual(self.calls(client, "set_binding")[0][1:], ("base", "1532:00a4/KEY_2", {"type": "disable"}))

    def test_detect_physical_key_selects_captured_trigger(self) -> None:
        client = FakeClient()
        client.next_capture = "1532:028d/KEY_F13"
        tab = self.customize(client)
        tab.detect_key()
        self.wait_for(lambda: tab.panel.isVisible())
        self.assertEqual(tab.panel.trigger, "1532:028d/KEY_F13")
        self.assertEqual(self.calls(client, "capture_next_trigger"), [("capture_next_trigger", 5000)])


class LightingTests(_WindowTest):
    def lighting(self, client: FakeClient, path: str = KEYBOARD_PATH) -> LightingTab:
        window = self.open(client)
        tab = self.device_tab(window, path, "LIGHTING")
        assert isinstance(tab, LightingTab)
        self.wait_for(lambda: tab._built)
        return tab

    def test_effect_card_sends_contract_exact_payload_after_debounce(self) -> None:
        client = FakeClient()
        tab = self.lighting(client)
        tab.select_card("static")
        tab.select_card("reactive")
        self.assertEqual(self.calls(client, "set_effect"), [])
        self.wait_for(lambda: self.calls(client, "set_effect"))
        self.settle(0.2)
        self.assertEqual(
            self.calls(client, "set_effect"),
            [
                (
                    "set_effect",
                    KEYBOARD_PATH,
                    {
                        "type": "hardware",
                        "effect": "reactive",
                        "color": {"red": 68, "green": 214, "blue": 44},
                        "secondary_color": None,
                        "speed": 2,
                        "direction": None,
                    },
                )
            ],
        )

    def test_wave_direction_and_brightness(self) -> None:
        client = FakeClient()
        tab = self.lighting(client)
        direction = tab.findChild(QPushButton, "segment_left")
        assert direction is not None
        direction.click()
        tab._brightness.setValue(35)
        self.wait_for(lambda: self.calls(client, "set_effect") and self.calls(client, "set_brightness"))
        self.assertEqual(self.calls(client, "set_effect")[-1][2]["direction"], "left")
        self.assertEqual(self.calls(client, "set_effect")[-1][2]["speed"], None)
        self.assertEqual(self.calls(client, "set_brightness"), [("set_brightness", KEYBOARD_PATH, 35)])

    def test_per_key_painting_sends_matrix_cells(self) -> None:
        client = FakeClient()
        tab = self.lighting(client)
        tab._mode_switch.button("advanced").click()
        editor = tab._editor
        editor.brush = (255, 0, 0)
        self.settle()
        for code, modifier in (("KEY_ESC", Qt.KeyboardModifier.NoModifier), ("KEY_Q", Qt.KeyboardModifier.NoModifier), ("KEY_E", Qt.KeyboardModifier.ShiftModifier)):
            point = editor.key_rect(code).center().toPoint()
            QTest.mouseClick(editor, Qt.MouseButton.LeftButton, modifier, point)
        self.wait_for(lambda: self.calls(client, "set_effect") and self.calls(client, "set_effect")[-1][2]["cells"])
        self.settle(0.2)
        red = {"red": 255, "green": 0, "blue": 0}
        self.assertEqual(
            self.calls(client, "set_effect")[-1][2],
            {
                "type": "per_key",
                "background": {"red": 0, "green": 0, "blue": 0},
                "cells": [
                    {"row": 0, "col": 1, "color": red},
                    {"row": 2, "col": 2, "color": red},
                    {"row": 2, "col": 3, "color": red},
                    {"row": 2, "col": 4, "color": red},
                ],
            },
        )

    def test_mouse_has_no_per_key_editor(self) -> None:
        tab = self.lighting(FakeClient(), MOUSE_PATH)
        self.assertFalse(hasattr(tab, "_mode_switch"))
        self.assertNotIn("starlight", tab._cards)


class MacroTests(_WindowTest):
    def test_record_stop_and_save_new_macro(self) -> None:
        client = FakeClient()
        window = self.open(client)
        self.wait_for(lambda: window.ctx.profile_state is not None)
        page = window.show_page("MACROS")
        assert isinstance(page, MacrosPage)
        page.countdown_seconds = 0
        page.findChild(QPushButton, "newMacro").click()
        page.findChild(QPushButton, "recordMacro").click()
        self.wait_for(lambda: page._recording)
        self.wait_for(lambda: len(page.events()) == len(FakeClient.RECORDED_EVENTS))
        page.findChild(QPushButton, "stopRecording").click()
        self.wait_for(lambda: not page._recording)
        self.assertTrue(page.is_dirty)
        page.findChild(QPushButton, "insertDelay").click()
        page.findChild(QPushButton, "saveMacro").click()
        self.wait_for(lambda: self.calls(client, "save_macro"))
        expected = [*FakeClient.RECORDED_EVENTS, {"type": "delay", "milliseconds": 50}]
        self.assertEqual(self.calls(client, "save_macro"), [("save_macro", {"id": "", "name": "Macro 1", "events": expected})])
        self.wait_for(lambda: not page.is_dirty and page.macro_id == "macro-1")
        self.assertEqual([call[0] for call in client.calls[:2]], ["start_recording", "stop_recording"])
        self.wait_for(lambda: window.ctx.profile_state.macro("macro-1") is not None)

    def test_delete_of_referenced_macro_shows_error_toast(self) -> None:
        client = FakeClient()
        window = self.open(client)
        self.wait_for(lambda: window.ctx.profile_state is not None)
        page = window.show_page("MACROS")
        self.wait_for(lambda: page.macro_id == "copy-paste")
        delete = page.findChild(QPushButton, "deleteMacro")
        delete.click()
        delete.click()
        self.wait_for(lambda: any(toast.kind == "error" for toast in window.ctx.toasts.toasts))
        self.assertIn("Remove that assignment first", window.ctx.toasts.toasts[-1].text)


class ProfilesTests(_WindowTest):
    def test_export_then_import_round_trip(self) -> None:
        import tempfile

        client = FakeClient()
        window = self.open(client)
        self.wait_for(lambda: window.ctx.profile_state is not None)
        page = window.show_page("PROFILES")
        directory = tempfile.mkdtemp()
        target = os.path.join(directory, "default")
        page.ask_save_path = lambda _suggested: target
        page.findChild(QPushButton, "export:default").click()
        self.wait_for(lambda: os.path.exists(target + ".osprofile"))
        page.ask_open_path = lambda: target + ".osprofile"
        page.findChild(QPushButton, "importProfile").click()
        self.wait_for(lambda: len(window.ctx.profile_state.profiles) == 3)
        self.assertIn("Default (2)", [profile.name for profile in window.ctx.profile_state.profiles])

    def test_top_bar_selector_activates_profile(self) -> None:
        client = FakeClient()
        window = self.open(client)
        self.wait_for(lambda: window.ctx.profile_state is not None)
        selector = window.top.profiles
        index = selector.findData("fps")
        selector.setCurrentIndex(index)
        selector.activated.emit(index)
        self.wait_for(lambda: window.ctx.profile_state.active_profile_id == "fps")
        self.assertIn(("activate_profile", "fps"), client.calls)


class BackendUnavailableTests(_WindowTest):
    def test_missing_backends_show_unavailable_states(self) -> None:
        client = FakeClient(available=set())
        window = self.open(client)
        lighting = self.device_tab(window, KEYBOARD_PATH, "LIGHTING")
        self.assertIsNotNone(lighting.findChild(UnavailableState))
        customize = self.device_tab(window, KEYBOARD_PATH, "CUSTOMIZE")
        self.assertIsNotNone(customize.findChild(UnavailableState))
        for page_name in ("MACROS", "PROFILES"):
            page = window.show_page(page_name)
            self.assertIsNotNone(page.findChild(UnavailableState), page_name)
        self.assertEqual(window.top.status.text(), "PARTIAL")
        self.assertFalse(window.top.profiles.isEnabled())
        self.assertEqual(client.calls, [])

    def test_partial_backend_keeps_other_pages_working(self) -> None:
        client = FakeClient(available={BACKEND_PROFILES})
        window = self.open(client)
        self.wait_for(lambda: window.ctx.profile_state is not None)
        page = window.show_page("MACROS")
        self.assertEqual(page._built_state, "ready")
        self.assertFalse(page.findChild(QPushButton, "recordMacro").isEnabled())

    def test_device_list_failure_is_reported(self) -> None:
        class Broken:
            async def list_devices(self) -> tuple[dict[str, object], ...]:
                raise RuntimeError("daemon exploded")

        window = self.open(provider=Broken())
        self.assertIn("daemon exploded", window.devices.message_text())
        self.assertEqual(window.top.status.text(), "OFFLINE")


if __name__ == "__main__":
    unittest.main()
