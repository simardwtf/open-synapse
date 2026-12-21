"""Qt behaviour coverage for the Synapse-style window, driven by FakeClient."""

from __future__ import annotations

import os
import asyncio
import tempfile
import time
import unittest
from collections.abc import Callable
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QPushButton, QScrollArea

from open_synapse.audio import LeviathanAudio
from open_synapse.client import (
    AUDIO_ONLY_SPEAKER_PATH,
    BACKEND_PROFILES,
    CAMERA_PATH,
    DOCK_PATH,
    KEYBOARD_PATH,
    MOUSE_PATH,
    ClientError,
    FakeClient,
)
from open_synapse.gui import OpenRazerWindow
from open_synapse.gui.audio_tab import AudioTab
from open_synapse.gui.camera_tab import CameraTab
from open_synapse.gui.customize_tab import CustomizeTab
from open_synapse.gui.lighting_tab import LightingTab
from open_synapse.gui.macros_page import MacrosPage
from open_synapse.gui.widgets import NeonSlider, ToggleSwitch, UnavailableState
from open_synapse.lighting import LightingController
from open_synapse.openrgb_lighting import OpenRgbLightingBackend, OpenRgbSpeakerSource
from peripheral_support import CAMERA_BACKEND_PATH, FakeCamera, FakeRazer, World, busy_error, keyboard
from test_audio import LEV, FakePactl
from test_openrgb_lighting import FakeClient as FakeOpenRgbClient, FakeStore as FakeLightingStore, speaker_controller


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

    def keypad_client(self, triggers: list[str]) -> tuple[FakeClient, str]:
        client = FakeClient()
        path = "/org/razer/device/KEYPAD0001"
        client._devices.append(
            {
                "path": path,
                "name": "Razer Tartarus V2",
                "vid": 0x1532,
                "pid": 0x022B,
                "serial": "KEYPAD0001",
                "firmware": "v1.00",
                "capabilities": ["brightness"],
                "device_type": "keypad",
            }
        )
        client._input_devices.append(
            {"usb_id": "1532:022b", "name": "Razer Tartarus V2", "kind": "keypad", "device_path": path, "triggers": triggers, "grabbed": True}
        )
        return client, path

    def test_keypad_key_click_opens_assignment_panel(self) -> None:
        client, path = self.keypad_client(["KEY_1", "KEY_2", "KEY_LEFTSHIFT", "KEY_RIGHTSHIFT", "KEY_TAB"])
        window = self.open(client)
        self.wait_for(lambda: window.ctx.profile_state is not None and window.ctx.input_devices)
        tab = self.device_tab(window, path, "CUSTOMIZE")
        self.wait_for(lambda: tab.findChild(QComboBox, "assignmentType") is not None)
        rect = tab.view.key_rect("KEY_2")
        self.assertIsNotNone(rect)
        self.assertIsNotNone(tab.view.key_rect("KEY_LEFTSHIFT"))  # keypads have a Shift key
        self.assertIsNone(tab.view.key_rect("KEY_RIGHTSHIFT"))
        QTest.mouseClick(tab.view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, rect.center().toPoint())
        self.assertTrue(tab.panel.isVisible())
        self.assertEqual(tab.panel.trigger, "1532:022b/KEY_2")

    def test_keypad_without_keys_shows_note(self) -> None:
        client, path = self.keypad_client([])
        window = self.open(client)
        self.wait_for(lambda: window.ctx.profile_state is not None and window.ctx.input_devices)
        tab = self.device_tab(window, path, "CUSTOMIZE")
        self.wait_for(lambda: tab.findChild(QLabel, "noKeypadKeys") is not None)
        self.assertIn("No remappable keys", tab.findChild(QLabel, "noKeypadKeys").text())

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

    def test_laptop_keyboard_has_no_per_key_editor(self) -> None:
        client = FakeClient()
        client._devices[0].update({"name": "Razer Blade 15 (2018)", "device_type": "keyboard"})
        tab = self.lighting(client)
        self.assertFalse(hasattr(tab, "_mode_switch"))
        self.assertIsNone(tab._editor if hasattr(tab, "_editor") else None)

    def test_desktop_keyboard_keeps_per_key_editor(self) -> None:
        tab = self.lighting(FakeClient())
        self.assertTrue(hasattr(tab, "_mode_switch"))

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


def _slider_x(slider: NeonSlider, percent: float) -> int:
    track_left, track_width = 10, slider.width() - 20
    return round(track_left + percent * track_width)


def _drag(slider: NeonSlider, *fractions: float) -> None:
    """Press, drag through every fraction and release: many valueChanged, one release."""

    y = slider.height() - 12
    QTest.mousePress(slider, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(_slider_x(slider, fractions[0]), y))
    for fraction in fractions[1:]:
        QTest.mouseMove(slider, QPoint(_slider_x(slider, fraction), y))
    QTest.mouseRelease(slider, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(_slider_x(slider, fractions[-1]), y))


class PeripheralTabsTests(_WindowTest):
    def tab(self, client: FakeClient, path: str, name: str) -> object:
        window = self.open(client)
        return window, self.device_tab(window, path, name)

    def test_speaker_and_webcam_tabs_are_capability_gated(self) -> None:
        window = self.open(FakeClient(peripherals=True))
        tabs = {}
        for path in (AUDIO_ONLY_SPEAKER_PATH, CAMERA_PATH):
            window.devices.select_device(path)
            tabs[path] = window.devices.detail.state.tabs
        self.assertEqual(tabs[AUDIO_ONLY_SPEAKER_PATH], ("AUDIO", "INFO"))
        self.assertEqual(tabs[CAMERA_PATH], ("CAMERA", "INFO"))
        self.assertEqual(window.devices.tiles[CAMERA_PATH].kind, "webcam")
        self.assertEqual(window.devices.tiles[AUDIO_ONLY_SPEAKER_PATH].kind, "speaker")
        # Existing devices never gain the new tabs.
        window.devices.select_device(KEYBOARD_PATH)
        self.assertEqual(window.devices.detail.state.tabs, ("CUSTOMIZE", "LIGHTING", "PERFORMANCE", "INFO"))

    def test_matched_speaker_reuses_the_lighting_tab(self) -> None:
        client = FakeClient(peripherals=True)
        path = "/org/razer/device/LEVIATHANV2X0001"
        client._devices.append(
            {
                "path": path, "name": "Razer Leviathan V2 X", "vid": 0x1532, "pid": 0x054A,
                "serial": "LEV1", "firmware": "v1.0", "kind": "speaker",
                "capabilities": ["audio_controls", "brightness", "hardware_lighting"],
            }
        )
        client._lighting[path] = dict(client._lighting[DOCK_PATH], device_path=path)
        window = self.open(client)
        window.devices.select_device(path)
        self.assertEqual(window.devices.detail.state.tabs, ("AUDIO", "LIGHTING", "INFO"))
        lighting = self.device_tab(window, path, "LIGHTING")
        self.assertIsInstance(lighting, LightingTab)
        self.wait_for(lambda: lighting._built)

    def test_info_tab_shows_the_device_status(self) -> None:
        window = self.open(FakeClient(peripherals=True))
        info = self.device_tab(window, AUDIO_ONLY_SPEAKER_PATH, "INFO")
        texts = " ".join(label.text() for label in info.findChildren(QLabel))
        self.assertIn("Lighting is unavailable", texts)


class SpeakerLightingTests(_WindowTest):
    """The OpenRGB speaker's Lighting tab, fed by the real controller payload."""

    PATH = "/net/it247/OpenSynapse/openrgb/dc3b381138e97414"

    def client_with_speaker(self) -> tuple[FakeClient, FakeOpenRgbClient]:
        rgb = FakeOpenRgbClient((speaker_controller(),))
        with tempfile.TemporaryDirectory() as temporary:
            hidraw = Path(temporary) / "class" / "hidraw" / "hidraw13" / "device"
            hidraw.mkdir(parents=True)
            (hidraw / "uevent").write_text("HID_ID=0003:00001532:0000054A\n")

            async def payload() -> dict[str, object]:
                source = OpenRgbSpeakerSource(
                    rgb,  # type: ignore[arg-type]
                    usb_state=lambda: (1, 15),
                    sysfs_root=Path(temporary),
                )
                await source.poll()
                controller = LightingController(
                    [OpenRgbLightingBackend(rgb, source)],  # type: ignore[arg-type]
                    FakeLightingStore(None, None),
                )
                controller.sync_devices(source.current_devices)
                await controller.wait_idle()
                return await controller.get_lighting(self.PATH)

            lighting = asyncio.run(payload())
        client = FakeClient(peripherals=True)
        client._devices.append(
            {
                "path": self.PATH, "name": "Razer Leviathan V2 X", "vid": 0x1532, "pid": 0x054A,
                "serial": "SPEAKERFAKE0001", "firmware": "v1.7", "kind": "speaker",
                "capabilities": ["audio_controls", "brightness", "hardware_lighting"],
            }
        )
        client._lighting[self.PATH] = lighting
        return client, rgb

    def speaker_lighting(self, client: FakeClient) -> LightingTab:
        window = self.open(client)
        tab = self.device_tab(window, self.PATH, "LIGHTING")
        assert isinstance(tab, LightingTab)
        self.wait_for(lambda: tab._built)
        return tab

    def test_tab_offers_only_the_effects_the_speaker_lists_and_no_key_editor(self) -> None:
        client, _ = self.client_with_speaker()
        tab = self.speaker_lighting(client)
        self.assertEqual(set(tab._cards), {"static", "spectrum", "wave", "breathing", "none"})
        self.assertFalse(hasattr(tab, "_mode_switch"))
        self.assertFalse(hasattr(tab, "_editor"))
        self.assertEqual(tab._info.matrix, None)
        self.assertFalse(tab._info.per_key)

    def test_applying_an_effect_sends_exactly_one_set_effect_for_the_speaker(self) -> None:
        client, _ = self.client_with_speaker()
        tab = self.speaker_lighting(client)
        tab.select_card("wave")
        self.wait_for(lambda: self.calls(client, "set_effect"))
        self.settle(0.3)
        self.assertEqual(
            self.calls(client, "set_effect"),
            [
                (
                    "set_effect",
                    self.PATH,
                    {
                        "type": "hardware",
                        "effect": "wave",
                        "color": None,
                        "secondary_color": None,
                        "speed": None,
                        "direction": "right",
                    },
                )
            ],
        )
        self.assertEqual(self.calls(client, "set_brightness"), [])

    def test_fresh_install_shows_the_brightness_slider_and_one_move_sends_one_write(self) -> None:
        client, _ = self.client_with_speaker()  # empty store, nothing ever written
        self.assertEqual(client._lighting[self.PATH]["brightness"], 100)
        tab = self.speaker_lighting(client)
        self.assertIsNotNone(tab._brightness)
        self.assertEqual(tab._brightness.value(), 100)
        tab._brightness.setValue(35)
        self.wait_for(lambda: self.calls(client, "set_brightness"))
        self.settle(0.3)
        self.assertEqual(self.calls(client, "set_brightness"), [("set_brightness", self.PATH, 35)])
        self.assertEqual(self.calls(client, "set_effect"), [])

class AudioTabTests(_WindowTest):
    def audio(self, client: FakeClient) -> AudioTab:
        window = self.open(client)
        tab = self.device_tab(window, AUDIO_ONLY_SPEAKER_PATH, "AUDIO")
        assert isinstance(tab, AudioTab)
        return tab

    def test_drag_sends_exactly_one_write_after_release(self) -> None:
        client = FakeClient(peripherals=True)
        tab = self.audio(client)
        slider = tab.findChild(NeonSlider, "audioVolume")
        self.wait_for(lambda: slider.isEnabled())
        self.assertEqual(slider.value(), 55)
        _drag(slider, 0.55, 0.2, 0.3, 0.6, 0.8)
        self.wait_for(lambda: self.calls(client, "set_audio_volume") and tab.status_text == "Applied.")
        self.settle(0.1)
        expected = slider.value()
        self.assertEqual(self.calls(client, "set_audio_volume"), [("set_audio_volume", AUDIO_ONLY_SPEAKER_PATH, expected)])
        self.assertEqual(expected, round(0.8 * 100))
        self.assertIn(f"{expected}%", tab.findChild(QLabel, "audioCurrent").text())

    def test_mute_switch_sends_one_write_per_click_and_shows_the_confirmed_state(self) -> None:
        client = FakeClient(peripherals=True)
        tab = self.audio(client)
        mute = tab.findChild(ToggleSwitch, "audioMute")
        self.wait_for(lambda: mute.isEnabled())
        mute.click()
        self.wait_for(lambda: tab.status_text == "Applied.")
        self.assertEqual(self.calls(client, "set_audio_muted"), [("set_audio_muted", AUDIO_ONLY_SPEAKER_PATH, True)])
        self.assertTrue(mute.isChecked())
        self.assertIn("Muted", tab.findChild(QLabel, "audioCurrent").text())

    def test_failed_volume_write_shows_the_backend_message_and_restores_the_confirmed_value(self) -> None:
        client = FakeClient(peripherals=True)
        client.peripheral_errors["set_audio_volume"] = "Razer Leviathan V2 X: pactl failed (1): sink gone"
        tab = self.audio(client)
        slider = tab.findChild(NeonSlider, "audioVolume")
        self.wait_for(lambda: slider.isEnabled())
        _drag(slider, 0.55, 0.9)
        self.wait_for(lambda: tab.status_text.startswith("Not applied"))
        self.assertIn("sink gone", tab.status_text)
        self.assertEqual(slider.value(), 55)
        self.assertEqual(tab.findChild(QLabel, "audioCurrent").text(), "Current  55%")
        self.assertEqual(len(self.calls(client, "set_audio_volume")), 1)
        self.assertTrue(slider.isEnabled())

    def test_failed_mute_reverts_the_switch(self) -> None:
        client = FakeClient(peripherals=True)
        client.peripheral_errors["set_audio_muted"] = "Razer Leviathan V2 X: pactl timed out"
        tab = self.audio(client)
        mute = tab.findChild(ToggleSwitch, "audioMute")
        self.wait_for(lambda: mute.isEnabled())
        mute.click()
        self.wait_for(lambda: tab.status_text.startswith("Not applied"))
        self.assertIn("pactl timed out", tab.status_text)
        self.assertFalse(mute.isChecked())
        self.assertNotIn("Muted", tab.findChild(QLabel, "audioCurrent").text())

    def test_unavailable_speaker_disables_controls_and_can_reload(self) -> None:
        client = FakeClient(peripherals=True)
        client.peripheral_errors["get_audio"] = "Razer Leviathan V2 X audio is not connected"
        tab = self.audio(client)
        self.wait_for(lambda: tab.status_text.startswith("Sound controls are unavailable"))
        self.assertIn("not connected", tab.status_text)
        self.assertFalse(tab.findChild(NeonSlider, "audioVolume").isEnabled())
        client.peripheral_errors.clear()
        tab.reload_button.click()
        self.wait_for(lambda: tab.findChild(NeonSlider, "audioVolume").isEnabled())
        self.assertEqual(client.calls, [])

    def test_the_tab_says_there_is_no_eq_and_the_default_output_is_untouched(self) -> None:
        tab = self.audio(FakeClient(peripherals=True))
        text = " ".join(label.text() for label in tab.findChildren(QLabel))
        self.assertIn("no hardware equaliser", text)
        self.assertIn("never changes the default output", text)


class CameraTabTests(_WindowTest):
    def camera(self, client: FakeClient) -> CameraTab:
        window = self.open(client)
        tab = self.device_tab(window, CAMERA_PATH, "CAMERA")
        assert isinstance(tab, CameraTab)
        self.wait_for(lambda: tab.status_text == "Ready.")
        return tab

    def test_controls_render_by_type_with_hardware_ranges_and_flags(self) -> None:
        tab = self.camera(FakeClient(peripherals=True))
        brightness = tab.findChild(NeonSlider, "camera:brightness")
        self.assertEqual((brightness.minimum(), brightness.maximum(), brightness.value()), (0, 255, 128))
        focus = tab.findChild(NeonSlider, "camera:focus_absolute")
        self.assertFalse(focus.isEnabled())
        self.assertIn("inactive", tab.row("focus_absolute").source.text())
        self.assertIsInstance(tab.findChild(ToggleSwitch, "camera:auto_focus"), ToggleSwitch)
        self.assertTrue(tab.findChild(ToggleSwitch, "camera:auto_focus").isChecked())
        fov = tab.findChild(QComboBox, "camera:fov")
        self.assertEqual([fov.itemText(i) for i in range(fov.count())], ["— not set —", "65", "78", "90"])
        self.assertEqual(tab.row("brightness").source.text(), "Live")
        self.assertEqual(tab.row("hdr").source.text(), "Unknown until applied")
        self.assertEqual(tab.row("fov").source.text(), "Unknown until applied")

    def test_each_interaction_commits_exactly_one_write(self) -> None:
        client = FakeClient(peripherals=True)
        tab = self.camera(client)
        slider = tab.findChild(NeonSlider, "camera:brightness")
        _drag(slider, 0.5, 0.1, 0.2, 0.9)
        self.wait_for(lambda: tab.status_text == "Brightness applied.")
        toggle = tab.findChild(ToggleSwitch, "camera:hdr")
        toggle.click()
        self.wait_for(lambda: tab.status_text == "HDR applied.")
        fov = tab.findChild(QComboBox, "camera:fov")
        fov.setCurrentIndex(fov.findData("90"))
        fov.activated.emit(fov.currentIndex())
        self.wait_for(lambda: tab.status_text == "Field of view applied.")
        self.settle(0.1)
        calls = self.calls(client, "set_camera_control")
        self.assertEqual(
            calls,
            [
                ("set_camera_control", CAMERA_PATH, "brightness", round(0.9 * 255)),
                ("set_camera_control", CAMERA_PATH, "hdr", True),
                ("set_camera_control", CAMERA_PATH, "fov", "90"),
            ],
        )
        self.assertEqual(tab.row("hdr").source.text(), "Last applied")
        self.assertEqual(tab.row("fov").source.text(), "Last applied")
        self.assertEqual(tab.row("brightness").source.text(), "Live")

    def test_choosing_the_placeholder_or_the_current_choice_does_not_write(self) -> None:
        client = FakeClient(peripherals=True)
        tab = self.camera(client)
        fov = tab.findChild(QComboBox, "camera:fov")
        fov.setCurrentIndex(0)
        fov.activated.emit(0)
        self.settle(0.1)
        self.assertEqual(self.calls(client, "set_camera_control"), [])

    def test_failed_write_shows_the_backend_message_and_does_not_show_the_value_as_applied(self) -> None:
        client = FakeClient(peripherals=True)
        client.peripheral_errors["set_camera_control"] = "Razer Kiyo Pro: The camera is in use by another application."
        tab = self.camera(client)
        toggle = tab.findChild(ToggleSwitch, "camera:hdr")
        toggle.click()
        self.wait_for(lambda: "not applied" in tab.status_text)
        self.assertIn("in use by another application", tab.status_text)
        self.assertFalse(toggle.isChecked())
        self.assertEqual(tab.row("hdr").source.text(), "Unknown until applied")
        slider = tab.findChild(NeonSlider, "camera:brightness")
        _drag(slider, 0.5, 0.95)
        self.wait_for(lambda: "Brightness not applied" in tab.status_text)
        self.assertEqual(slider.value(), 128)
        self.assertTrue(slider.isEnabled())
        self.assertEqual(len(self.calls(client, "set_camera_control")), 2)

    def test_load_failure_is_shown_with_a_reload(self) -> None:
        client = FakeClient(peripherals=True)
        client.peripheral_errors["get_camera_controls"] = "Razer Kiyo Pro: permission denied opening the camera"
        window = self.open(client)
        tab = self.device_tab(window, CAMERA_PATH, "CAMERA")
        self.wait_for(lambda: "unavailable" in tab.status_text)
        self.assertIn("permission denied", tab.status_text)
        self.assertEqual(client.calls, [])


def _wheel(widget: object, notches: int = -1) -> QWheelEvent:
    event = QWheelEvent(
        QPointF(6, 6), QPointF(6, 6), QPoint(0, 0), QPoint(0, 120 * notches),
        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False,
    )
    event.accept()
    QApplication.sendEvent(widget, event)
    return event


def _scroll_area_of(widget: object) -> QScrollArea:
    while widget is not None and not isinstance(widget, QScrollArea):
        widget = widget.parentWidget()
    assert widget is not None
    return widget


class PeripheralTabBehaviourTests(_WindowTest):
    def many_controls(self, client: FakeClient, count: int = 18) -> None:
        template = next(c for c in client._camera_controls if c["id"] == "brightness")
        for index in range(count):
            client._camera_controls.append(dict(template, id=f"extra_{index}", label=f"Extra control {index}"))

    def test_wheel_over_unfocused_camera_editors_scrolls_the_page_and_never_writes(self) -> None:
        client = FakeClient(peripherals=True)
        self.many_controls(client)
        window = self.open(client)
        tab = self.device_tab(window, CAMERA_PATH, "CAMERA")
        self.wait_for(lambda: tab.status_text == "Ready.")
        self.settle(0.2)
        area = _scroll_area_of(tab)
        self.assertGreater(area.verticalScrollBar().maximum(), 0)
        slider = tab.findChild(NeonSlider, "camera:contrast")
        combo = tab.findChild(QComboBox, "camera:fov")
        self.assertFalse(slider.hasFocus() or combo.hasFocus())
        for editor in (slider, combo):
            for notches in (-1, 1):
                # An ignored wheel event is what lets Qt hand it to the scroll area.
                self.assertFalse(_wheel(editor, notches).isAccepted())
        self.settle(0.1)
        self.assertEqual(self.calls(client, "set_camera_control"), [])
        self.assertEqual(slider.value(), 32)
        self.assertEqual(combo.currentIndex(), 0)
        before = area.verticalScrollBar().value()
        self.assertTrue(_wheel(area.viewport(), -3).isAccepted())
        self.assertGreater(area.verticalScrollBar().value(), before)

    def test_writing_auto_focus_refreshes_dependent_controls(self) -> None:
        client = FakeClient(peripherals=True)
        window = self.open(client)
        tab = self.device_tab(window, CAMERA_PATH, "CAMERA")
        self.wait_for(lambda: tab.status_text == "Ready.")
        focus = tab.findChild(NeonSlider, "camera:focus_absolute")
        self.assertFalse(focus.isEnabled())
        tab.findChild(ToggleSwitch, "camera:auto_focus").click()
        self.wait_for(lambda: tab.status_text == "Auto focus applied.")
        self.assertTrue(focus.isEnabled())
        self.assertNotIn("inactive", tab.row("focus_absolute").source.text())
        self.assertTrue(tab.reload_button.isVisible())

    def test_speaker_above_100_percent_loads_and_can_be_lowered(self) -> None:
        client = FakeClient(peripherals=True)
        client._audio["percent"] = 120
        window = self.open(client)
        tab = self.device_tab(window, AUDIO_ONLY_SPEAKER_PATH, "AUDIO")
        slider = tab.findChild(NeonSlider, "audioVolume")
        self.wait_for(lambda: slider.isEnabled())
        self.assertEqual(slider.value(), 100)
        self.assertEqual(tab.findChild(QLabel, "audioCurrent").text(), "Current  120%")
        _drag(slider, 1.0, 0.5)
        self.wait_for(lambda: tab.status_text == "Applied.")
        self.assertEqual(self.calls(client, "set_audio_volume"), [("set_audio_volume", AUDIO_ONLY_SPEAKER_PATH, 50)])

    def test_audio_tab_follows_external_changes_and_can_set_the_displayed_value_back(self) -> None:
        client = FakeClient(peripherals=True)
        window = self.open(client)
        tab = self.device_tab(window, AUDIO_ONLY_SPEAKER_PATH, "AUDIO")
        slider = tab.findChild(NeonSlider, "audioVolume")
        self.wait_for(lambda: slider.isEnabled() and slider.value() == 55)
        client._audio.update(percent=80, muted=True)  # changed from the desktop sound settings
        window.ctx.refresh_devices()
        self.wait_for(lambda: slider.value() == 80)
        self.assertTrue(tab.findChild(ToggleSwitch, "audioMute").isChecked())
        self.assertIn("Muted", tab.findChild(QLabel, "audioCurrent").text())
        client._audio.update(percent=30, muted=False)
        window.show_page("PROFILES")
        window.show_page("DEVICES")  # showing the tab again re-reads the sink
        self.wait_for(lambda: slider.value() == 30)
        # Committing the number already on screen still writes (the confirmed value may be stale).
        client._audio["percent"] = 90
        _drag(slider, 0.3)
        self.wait_for(lambda: self.calls(client, "set_audio_volume"))
        self.assertEqual(self.calls(client, "set_audio_volume"), [("set_audio_volume", AUDIO_ONLY_SPEAKER_PATH, 30)])

    def test_long_status_wraps_on_the_info_tab(self) -> None:
        window = self.open(FakeClient(peripherals=True))
        info = self.device_tab(window, AUDIO_ONLY_SPEAKER_PATH, "INFO")
        status = next(l for l in info.findChildren(QLabel) if l.text().startswith("Lighting is unavailable"))
        self.assertTrue(status.wordWrap())

    def test_refresh_button_forces_rediscovery(self) -> None:
        forced: list[int] = []

        class Counting(FakeClient):
            async def refresh_devices(self):  # noqa: ANN202
                forced.append(1)
                return await self.list_devices()

        window = self.open(Counting(peripherals=True))
        window.findChild(QPushButton, "refreshDevices").click()
        self.wait_for(lambda: forced)


    def test_reload_arriving_during_a_write_does_not_unlock_the_rows(self) -> None:
        import asyncio

        class Gated(FakeClient):
            def __init__(self) -> None:
                super().__init__(peripherals=True)
                self.reload_gate: asyncio.Event | None = None
                self.write_gate: asyncio.Event | None = None

            async def get_camera_controls(self, path):  # noqa: ANN001, ANN202
                gate, self.reload_gate = self.reload_gate, None
                if gate is not None:
                    await gate.wait()
                return await super().get_camera_controls(path)

            async def set_camera_control(self, path, control_id, value):  # noqa: ANN001, ANN202
                if self.write_gate is not None:
                    await self.write_gate.wait()
                return await super().set_camera_control(path, control_id, value)

        client = Gated()
        window = self.open(client)
        tab = self.device_tab(window, CAMERA_PATH, "CAMERA")
        self.wait_for(lambda: tab.status_text == "Ready.")
        loop = window.ctx.runner._loop
        reload_gate = asyncio.run_coroutine_threadsafe(self._event(), loop).result()
        write_gate = asyncio.run_coroutine_threadsafe(self._event(), loop).result()
        client.reload_gate, client.write_gate = reload_gate, write_gate
        tab.reload()
        tab.findChild(ToggleSwitch, "camera:hdr").click()
        self.settle(0.05)
        loop.call_soon_threadsafe(reload_gate.set)  # the reload answers while the write is in flight
        self.settle(0.15)
        self.assertEqual(tab.status_text, "Applying HDR…")
        for control_id in ("brightness", "contrast", "auto_focus", "hdr", "fov"):
            row = tab.row(control_id)
            editor = row._toggle if row.info.type == "boolean" else row.editor
            self.assertFalse(editor.isEnabled(), control_id)
        loop.call_soon_threadsafe(write_gate.set)
        self.wait_for(lambda: tab.status_text == "HDR applied.")
        self.assertTrue(tab.findChild(NeonSlider, "camera:brightness").isEnabled())

    def test_failure_reason_survives_a_reload_that_answered_during_the_write(self) -> None:
        import asyncio

        class Gated(FakeClient):
            def __init__(self) -> None:
                super().__init__(peripherals=True)
                self.reload_gate: asyncio.Event | None = None
                self.write_gate: asyncio.Event | None = None
                self.fail_reads = False
                self.reads = 0

            async def get_camera_controls(self, path):  # noqa: ANN001, ANN202
                self.reads += 1
                gate, self.reload_gate = self.reload_gate, None
                if gate is not None:
                    await gate.wait()
                if self.fail_reads:
                    raise ClientError("camera went away")
                return await super().get_camera_controls(path)

            async def set_camera_control(self, path, control_id, value):  # noqa: ANN001, ANN202
                if self.write_gate is not None:
                    await self.write_gate.wait()
                return await super().set_camera_control(path, control_id, value)

        client = Gated()
        window = self.open(client)
        tab = self.device_tab(window, CAMERA_PATH, "CAMERA")
        self.wait_for(lambda: tab.status_text == "Ready.")
        loop = window.ctx.runner._loop
        reload_gate = asyncio.run_coroutine_threadsafe(self._event(), loop).result()
        write_gate = asyncio.run_coroutine_threadsafe(self._event(), loop).result()
        client.reload_gate, client.write_gate = reload_gate, write_gate
        client.peripheral_errors["set_camera_control"] = "Razer Kiyo Pro: The camera is busy (in use by another application)."
        tab.reload()
        tab.findChild(ToggleSwitch, "camera:hdr").click()
        self.settle(0.05)
        loop.call_soon_threadsafe(reload_gate.set)
        self.settle(0.1)
        loop.call_soon_threadsafe(write_gate.set)
        self.wait_for(lambda: "not applied" in tab.status_text)
        self.settle(0.3)
        self.assertIn("The camera is busy", tab.status_text)
        self.assertNotEqual(tab.status_text, "Ready.")

        # A refresh that fails must not leave a stale pending reload behind for a later write.
        client.peripheral_errors.clear()
        client.write_gate = None
        second_gate = asyncio.run_coroutine_threadsafe(self._event(), loop).result()
        client.reload_gate = second_gate
        tab.reload()
        client.write_gate = asyncio.run_coroutine_threadsafe(self._event(), loop).result()
        tab.findChild(ToggleSwitch, "camera:auto_focus").click()
        self.settle(0.05)
        loop.call_soon_threadsafe(second_gate.set)
        self.settle(0.1)
        client.fail_reads = True
        loop.call_soon_threadsafe(client.write_gate.set)
        self.wait_for(lambda: "could not be refreshed" in tab.status_text)
        client.fail_reads = False
        client.write_gate = None
        client.peripheral_errors["set_camera_control"] = "Razer Kiyo Pro: Permission denied opening the camera."
        reads_before = client.reads
        tab.findChild(ToggleSwitch, "camera:hdr").click()
        self.wait_for(lambda: "not applied" in tab.status_text)
        self.settle(0.3)
        self.assertIn("Permission denied", tab.status_text)
        self.assertEqual(client.reads, reads_before)  # no stale deferred reload ran

    @staticmethod
    async def _event():  # noqa: ANN205
        import asyncio

        return asyncio.Event()

    def test_empty_state_refresh_button_forces_rediscovery(self) -> None:
        forced: list[int] = []

        class Empty(FakeClient):
            async def refresh_devices(self):  # noqa: ANN202
                forced.append(1)
                return await self.list_devices()

        client = Empty()
        client._devices.clear()
        window = self.open(client)
        message = window.devices._message
        refresh = next(b for b in message.findChildren(QPushButton) if b.text() == "REFRESH")
        refresh.click()
        self.wait_for(lambda: forced)


class RealDaemonPathGuiTests(_WindowTest):
    """The GUI against the real AppClient, hub and strict service validation."""

    def open_world(self, camera: FakeCamera | None = None) -> tuple[object, World]:
        world = World(FakeRazer(keyboard()), camera or FakeCamera(), LeviathanAudio(FakePactl()))
        window = self.open(world.client)
        return window, world

    def path_of(self, window: object, kind: str) -> str:
        return next(state.path for state, _raw in window.ctx.devices if state.kind == kind)

    def test_devices_and_tabs_come_through_the_strict_snapshot_validation(self) -> None:
        window, _world = self.open_world()
        window.devices.select_device(self.path_of(window, "webcam"))
        self.assertEqual(window.devices.detail.state.tabs, ("CAMERA", "INFO"))
        window.devices.select_device(self.path_of(window, "speaker"))
        self.assertEqual(window.devices.detail.state.tabs, ("AUDIO", "INFO"))

    def test_camera_write_goes_through_daemon_validation_to_the_backend(self) -> None:
        window, world = self.open_world()
        tab = self.device_tab(window, self.path_of(window, "webcam"), "CAMERA")
        self.wait_for(lambda: tab.status_text == "Ready.")
        brightness = tab.findChild(NeonSlider, "camera:brightness")
        _drag(brightness, 0.5, 0.25)
        self.wait_for(lambda: tab.status_text == "Brightness applied.")
        dragged = brightness.value()
        self.assertAlmostEqual(dragged, 0.25 * 255, delta=3)
        tab.findChild(ToggleSwitch, "camera:hdr").click()
        self.wait_for(lambda: tab.status_text == "Hdr applied.")
        fov = tab.findChild(QComboBox, "camera:fov")
        fov.setCurrentIndex(fov.findData("78"))
        fov.activated.emit(fov.currentIndex())
        self.wait_for(lambda: tab.status_text == "Fov applied.")
        self.assertEqual(
            world.camera.writes,
            [
                (CAMERA_BACKEND_PATH, "brightness", dragged),
                (CAMERA_BACKEND_PATH, "hdr", True),
                (CAMERA_BACKEND_PATH, "fov", "78"),
            ],
        )
        self.assertEqual(tab.row("hdr").source.text(), "Last applied")

    def test_busy_camera_shows_the_daemons_device_scoped_message(self) -> None:
        window, world = self.open_world()
        tab = self.device_tab(window, self.path_of(window, "webcam"), "CAMERA")
        self.wait_for(lambda: tab.status_text == "Ready.")
        world.camera.error = busy_error()
        tab.findChild(ToggleSwitch, "camera:hdr").click()
        self.wait_for(lambda: "not applied" in tab.status_text)
        self.assertIn("Razer Kiyo Pro: The camera is busy (in use by another application)", tab.status_text)
        self.assertFalse(tab.findChild(ToggleSwitch, "camera:hdr").isChecked())
        self.assertEqual(tab.row("hdr").source.text(), "Unknown until applied")

    def test_speaker_volume_and_mute_reach_only_the_leviathan_sink(self) -> None:
        window, world = self.open_world()
        tab = self.device_tab(window, self.path_of(window, "speaker"), "AUDIO")
        slider = tab.findChild(NeonSlider, "audioVolume")
        self.wait_for(lambda: slider.isEnabled())
        self.assertEqual(slider.value(), 45)
        _drag(slider, 0.45, 0.7, 0.3)
        self.wait_for(lambda: tab.status_text == "Applied.")
        tab.findChild(ToggleSwitch, "audioMute").click()
        self.wait_for(lambda: tab.findChild(ToggleSwitch, "audioMute").isEnabled() and tab.status_text == "Applied.")
        writes = world.audio._runner.writes
        self.assertEqual([call[0] for call in writes], ["set-sink-volume", "set-sink-mute"])
        self.assertEqual({call[1] for call in writes}, {LEV})
        self.assertEqual(writes[0][2], "30%")
        self.assertEqual(writes[1][2], "1")

    def test_missing_helper_leaves_other_cards_and_shows_why(self) -> None:
        camera = FakeCamera()
        camera.snapshots[0].update(available=False, detail="CameraCtrls helper is not installed; run scripts/install-user.sh")
        window, _world = self.open_world(camera)
        webcam = next(state for state, _raw in window.ctx.devices if state.kind == "webcam")
        self.assertEqual(webcam.tabs, ("INFO",))
        info = self.device_tab(window, webcam.path, "INFO")
        self.assertIn("scripts/install-user.sh", " ".join(label.text() for label in info.findChildren(QLabel)))
        self.assertEqual(len(window.ctx.devices), 3)


if __name__ == "__main__":
    unittest.main()
