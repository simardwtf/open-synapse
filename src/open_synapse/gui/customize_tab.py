"""CUSTOMIZE tab: drawn device, layer switch and the key assignment panel."""

from __future__ import annotations

import shlex
from collections.abc import Mapping

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QLineEdit,
    QPushButton,
    QStackedWidget,
    QWidget,
)

from ..client import BACKEND_INPUT, BACKEND_PROFILES, InputDevice, ProfileState, backend_label
from . import theme
from .context import AppContext
from .layouts import (
    KeySpec,
    LAYER_MODES,
    MACRO_MODES,
    MOUSE_BUTTONS,
    chord_text,
    describe_action,
    key_name,
    keyboard_layout,
    keypad_layout,
    make_trigger,
    mouse_layout,
    short_action,
    split_extras,
    split_trigger,
)
from .state import KIND_KEYBOARD, KIND_KEYPAD, DevicePageState
from .views import MODE_CUSTOMIZE, KeyboardView, MouseView
from .widgets import (
    Chip,
    FlowLayout,
    IconButton,
    KeyCaptureField,
    Segmented,
    ToggleSwitch,
    UnavailableState,
    button,
    hbox,
    panel,
    transparent,
    vbox,
)

TYPE_DEFAULT = "default"
TYPE_KEY = "key"
TYPE_MOUSE = "mouse_button"
TYPE_MACRO = "macro"
TYPE_TEXT = "text"
TYPE_LAUNCH = "launch"
TYPE_DISABLE = "disable"
TYPE_HYPERSHIFT = "hypershift"
TYPE_LAYER = "layer"

ASSIGNMENT_TYPES: tuple[tuple[str, str], ...] = (
    (TYPE_DEFAULT, "DEFAULT"),
    (TYPE_KEY, "KEYBOARD FUNCTION"),
    (TYPE_MOUSE, "MOUSE FUNCTION"),
    (TYPE_MACRO, "MACRO"),
    (TYPE_TEXT, "TEXT FUNCTION"),
    (TYPE_LAUNCH, "LAUNCH PROGRAM"),
    (TYPE_DISABLE, "DISABLE"),
    (TYPE_HYPERSHIFT, "HYPERSHIFT"),
    (TYPE_LAYER, "SWITCH LAYER"),
)

HYPERSHIFT_LAYER = "hypershift"


def assignment_type(action: Mapping[str, object] | None) -> str:
    """Map a stored binding action to the assignment dropdown entry."""

    if action is None:
        return TYPE_DEFAULT
    kind = action.get("type")
    if kind == "layer" and action.get("layer_id") == HYPERSHIFT_LAYER and action.get("mode") == "hold":
        return TYPE_HYPERSHIFT
    return {
        "key": TYPE_KEY,
        "mouse_button": TYPE_MOUSE,
        "macro": TYPE_MACRO,
        "text": TYPE_TEXT,
        "launch": TYPE_LAUNCH,
        "disable": TYPE_DISABLE,
        "layer": TYPE_LAYER,
    }.get(str(kind), TYPE_DEFAULT)


class AssignmentPanel(QWidget):
    """Synapse-style right-hand panel editing one trigger on one layer."""

    closed = Signal()

    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._layer_id = ""
        self._trigger = ""
        self._loading = False
        self.setObjectName("assignmentPanel")
        self.setFixedWidth(320)
        frame = panel(self)
        outer = vbox(self)
        outer.addWidget(frame)
        layout = vbox(frame, margins=(20, 18, 20, 20), spacing=12)
        header = hbox(spacing=8)
        titles = vbox(spacing=2)
        self._title = theme.label("", "title", frame)
        self._title.setObjectName("assignmentTitle")
        self._subtitle = theme.label("", "small", frame, upper=False)
        self._subtitle.setWordWrap(True)
        titles.addWidget(self._title)
        titles.addWidget(self._subtitle)
        header.addLayout(titles, 1)
        close = IconButton("close", frame, size=28, tooltip="Close")
        close.clicked.connect(self.closed.emit)
        header.addWidget(close, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(header)
        layout.addWidget(theme.label("Assignment", "section", frame))
        self._type = QComboBox(frame)
        self._type.setObjectName("assignmentType")
        for key, text in ASSIGNMENT_TYPES:
            self._type.addItem(text, key)
        self._type.currentIndexChanged.connect(self._type_changed)
        layout.addWidget(self._type)

        self._pages = QStackedWidget(frame)
        self._page_index: dict[str, int] = {}
        self._build_pages()
        layout.addWidget(self._pages)
        layout.addStretch()
        self._summary = theme.label("", "muted", frame, upper=False)
        self._summary.setObjectName("assignmentSummary")
        self._summary.setWordWrap(True)
        layout.addWidget(self._summary)

    # -- pages --------------------------------------------------------------

    def _page(self, key: str) -> tuple[QWidget, object]:
        page = transparent(self._pages)
        layout = vbox(page, spacing=10)
        self._page_index[key] = self._pages.addWidget(page)
        return page, layout

    def _note(self, page: QWidget, layout: object, text: str) -> None:
        note = theme.label(text, "muted", page, upper=False)
        note.setWordWrap(True)
        layout.addWidget(note)  # type: ignore[attr-defined]

    def _build_pages(self) -> None:
        page, layout = self._page(TYPE_DEFAULT)
        self._note(page, layout, "This key performs its normal function.")

        page, layout = self._page(TYPE_KEY)
        layout.addWidget(theme.label("Key or combination", "small", page))  # type: ignore[attr-defined]
        self._capture = KeyCaptureField(page)
        self._capture.setObjectName("chordCapture")
        self._capture.chordCaptured.connect(lambda _keys: self.commit())
        layout.addWidget(self._capture)  # type: ignore[attr-defined]
        self._note(page, layout, "Click the field, then press a key or a key combination.")

        page, layout = self._page(TYPE_MOUSE)
        layout.addWidget(theme.label("Mouse button", "small", page))  # type: ignore[attr-defined]
        self._mouse = QComboBox(page)
        self._mouse.setObjectName("mouseButton")
        for key, text in MOUSE_BUTTONS:
            self._mouse.addItem(text, key)
        self._mouse.currentIndexChanged.connect(lambda _index: self.commit())
        layout.addWidget(self._mouse)  # type: ignore[attr-defined]

        page, layout = self._page(TYPE_MACRO)
        layout.addWidget(theme.label("Macro", "small", page))  # type: ignore[attr-defined]
        self._macro = QComboBox(page)
        self._macro.setObjectName("macroSelect")
        self._macro.currentIndexChanged.connect(lambda _index: self.commit())
        layout.addWidget(self._macro)  # type: ignore[attr-defined]
        layout.addWidget(theme.label("Playback", "small", page))  # type: ignore[attr-defined]
        self._macro_mode = QComboBox(page)
        self._macro_mode.setObjectName("macroMode")
        for key, text in MACRO_MODES:
            self._macro_mode.addItem(text, key)
        self._macro_mode.currentIndexChanged.connect(lambda _index: self.commit())
        layout.addWidget(self._macro_mode)  # type: ignore[attr-defined]
        self._no_macros = theme.label("No macros yet. Create one on the MACROS page.", "muted", page, upper=False)
        self._no_macros.setWordWrap(True)
        layout.addWidget(self._no_macros)  # type: ignore[attr-defined]

        page, layout = self._page(TYPE_TEXT)
        layout.addWidget(theme.label("Text to type", "small", page))  # type: ignore[attr-defined]
        self._text = QLineEdit(page)
        self._text.setObjectName("textValue")
        self._text.setMaxLength(500)
        self._text.setPlaceholderText("Type the text this key will enter")
        self._text.editingFinished.connect(self.commit)
        layout.addWidget(self._text)  # type: ignore[attr-defined]
        self._note(page, layout, "Saved when you press Enter or leave the field. Max 500 characters.")

        page, layout = self._page(TYPE_LAUNCH)
        layout.addWidget(theme.label("Program", "small", page))  # type: ignore[attr-defined]
        program_row = hbox(spacing=6)
        self._program = QLineEdit(page)
        self._program.setObjectName("launchProgram")
        self._program.setPlaceholderText("/usr/bin/firefox")
        self._program.editingFinished.connect(self.commit)
        program_row.addWidget(self._program, 1)
        browse = button("…", page, on_click=self._browse)
        browse.setFixedWidth(40)
        program_row.addWidget(browse)
        layout.addLayout(program_row)  # type: ignore[attr-defined]
        layout.addWidget(theme.label("Arguments", "small", page))  # type: ignore[attr-defined]
        self._arguments = QLineEdit(page)
        self._arguments.setObjectName("launchArgs")
        self._arguments.setPlaceholderText("--new-window https://example.org")
        self._arguments.editingFinished.connect(self.commit)
        layout.addWidget(self._arguments)  # type: ignore[attr-defined]
        self._note(page, layout, "Started directly, never through a shell.")

        page, layout = self._page(TYPE_DISABLE)
        self._note(page, layout, "This key does nothing while the profile is active.")

        page, layout = self._page(TYPE_HYPERSHIFT)
        self._note(page, layout, "Hold this key to temporarily switch to the HYPERSHIFT layer, a second set of assignments for every key.")

        page, layout = self._page(TYPE_LAYER)
        layout.addWidget(theme.label("Layer", "small", page))  # type: ignore[attr-defined]
        self._layer = QComboBox(page)
        self._layer.setObjectName("layerTarget")
        self._layer.currentIndexChanged.connect(lambda _index: self.commit())
        layout.addWidget(self._layer)  # type: ignore[attr-defined]
        layout.addWidget(theme.label("Activation", "small", page))  # type: ignore[attr-defined]
        self._layer_mode = QComboBox(page)
        self._layer_mode.setObjectName("layerMode")
        for key, text in LAYER_MODES:
            self._layer_mode.addItem(text, key)
        self._layer_mode.currentIndexChanged.connect(lambda _index: self.commit())
        layout.addWidget(self._layer_mode)  # type: ignore[attr-defined]

    def _browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Choose program", "/usr/bin")
        if path:
            self._program.setText(path)
            self.commit()

    # -- state ---------------------------------------------------------------

    @property
    def trigger(self) -> str:
        return self._trigger

    @property
    def layer_id(self) -> str:
        return self._layer_id

    def show_trigger(self, layer_id: str, trigger: str, state: ProfileState) -> None:
        self._layer_id = layer_id
        self._trigger = trigger
        usb_id, code = split_trigger(trigger)
        self._title.setText(key_name(code).upper())
        layer = next((item for item in state.layers if item.id == layer_id), None)
        layer_name = "Standard" if layer is None or layer.is_base else layer.name
        self._subtitle.setText(f"{layer_name.upper()} LAYER\n{usb_id} / {code}")
        self.refresh(state)

    def refresh(self, state: ProfileState) -> None:
        self._loading = True
        binding = state.binding(self._layer_id, self._trigger)
        action = binding.action if binding is not None else None
        hypershift = any(layer.id == HYPERSHIFT_LAYER for layer in state.layers)
        index = self._type.findData(TYPE_HYPERSHIFT)
        self._type.model().item(index).setEnabled(hypershift)  # type: ignore[attr-defined]
        self._macro.clear()
        for macro in state.macros:
            self._macro.addItem(f"{macro.name}  ({len(macro.events)} events)", macro.id)
        self._no_macros.setVisible(not state.macros)
        self._layer.clear()
        for layer in state.layers:
            self._layer.addItem(layer.name if not layer.is_base else "Standard", layer.id)
        kind = assignment_type(action)
        self._type.setCurrentIndex(self._type.findData(kind))
        self._pages.setCurrentIndex(self._page_index[kind])
        self._capture.setKeys([])
        if action is not None:
            if kind == TYPE_KEY:
                keys = action.get("keys")
                self._capture.setKeys([str(key) for key in keys] if isinstance(keys, list) else [])
            elif kind == TYPE_MOUSE:
                self._mouse.setCurrentIndex(max(0, self._mouse.findData(action.get("button"))))
            elif kind == TYPE_MACRO:
                self._macro.setCurrentIndex(max(0, self._macro.findData(action.get("macro_id"))))
                self._macro_mode.setCurrentIndex(max(0, self._macro_mode.findData(action.get("mode"))))
            elif kind == TYPE_TEXT:
                self._text.setText(str(action.get("text", "")))
            elif kind == TYPE_LAUNCH:
                argv = action.get("argv")
                argv = [str(item) for item in argv] if isinstance(argv, list) else []
                self._program.setText(argv[0] if argv else "")
                self._arguments.setText(shlex.join(argv[1:]))
            elif kind == TYPE_LAYER:
                self._layer.setCurrentIndex(max(0, self._layer.findData(action.get("layer_id"))))
                self._layer_mode.setCurrentIndex(max(0, self._layer_mode.findData(action.get("mode"))))
        macro_names = {macro.id: macro.name for macro in state.macros}
        layer_names = {layer.id: layer.name for layer in state.layers}
        self._summary.setText(
            "Current: " + (describe_action(action, macro_names, layer_names) if action is not None else "Default")
        )
        self._loading = False

    def _type_changed(self, _index: int) -> None:
        kind = self._type.currentData()
        self._pages.setCurrentIndex(self._page_index[kind])
        if kind == TYPE_KEY and not self._loading:
            self._capture.setFocus()
            self._capture.mousePressEvent(None)  # type: ignore[arg-type]
        self.commit()

    def action(self) -> dict[str, object] | None:
        """The action described by the panel, or ``None`` when incomplete/default."""

        kind = self._type.currentData()
        if kind == TYPE_KEY:
            keys = self._capture.keys()
            return {"type": "key", "keys": keys} if keys else None
        if kind == TYPE_MOUSE:
            return {"type": "mouse_button", "button": self._mouse.currentData()}
        if kind == TYPE_MACRO:
            macro_id = self._macro.currentData()
            return {"type": "macro", "macro_id": macro_id, "mode": self._macro_mode.currentData()} if macro_id else None
        if kind == TYPE_TEXT:
            text = self._text.text()
            return {"type": "text", "text": text} if text else None
        if kind == TYPE_LAUNCH:
            program = self._program.text().strip()
            if not program:
                return None
            try:
                arguments = shlex.split(self._arguments.text())
            except ValueError:
                return None
            return {"type": "launch", "argv": [program, *arguments][:32]}
        if kind == TYPE_DISABLE:
            return {"type": "disable"}
        if kind == TYPE_HYPERSHIFT:
            return {"type": "layer", "layer_id": HYPERSHIFT_LAYER, "mode": "hold"}
        if kind == TYPE_LAYER:
            layer_id = self._layer.currentData()
            return {"type": "layer", "layer_id": layer_id, "mode": self._layer_mode.currentData()} if layer_id else None
        return None

    def commit(self) -> None:
        if self._loading or not self._trigger:
            return
        kind = self._type.currentData()
        client = self._ctx.client
        name = key_name(split_trigger(self._trigger)[1])
        state = self._ctx.profile_state
        if kind == TYPE_DEFAULT:
            if state is not None and state.binding(self._layer_id, self._trigger) is None:
                return
            self._ctx.call(
                client.clear_binding(self._layer_id, self._trigger),  # type: ignore[attr-defined]
                owner=self,
                success=f"{name} restored to default.",
            )
            return
        action = self.action()
        if action is None:
            return
        if state is not None:
            existing = state.binding(self._layer_id, self._trigger)
            if existing is not None and dict(existing.action) == action:
                return
        self._ctx.call(
            client.set_binding(self._layer_id, self._trigger, action),  # type: ignore[attr-defined]
            owner=self,
            success=f"{name}: {describe_action(action, self._macro_names(), self._layer_names())}",
        )

    def _macro_names(self) -> dict[str, str]:
        state = self._ctx.profile_state
        return {macro.id: macro.name for macro in state.macros} if state else {}

    def _layer_names(self) -> dict[str, str]:
        state = self._ctx.profile_state
        return {layer.id: layer.name for layer in state.layers} if state else {}


class CustomizeTab(QWidget):
    def __init__(self, ctx: AppContext, state: DevicePageState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._state = state
        self._input: InputDevice | None = None
        self._layer_id = ""
        self._extra_buttons: dict[str, QPushButton] = {}
        self._built_for: tuple[str, ...] | None = None
        self._root = vbox(self, spacing=12)
        self._content: QWidget | None = None
        ctx.profileStateChanged.connect(self._refresh)
        ctx.inputChanged.connect(self._refresh)
        ctx.backendsChanged.connect(self._refresh)
        self._refresh()

    # -- structure -----------------------------------------------------------

    def _clear(self) -> None:
        while self._root.count():
            item = self._root.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self._content = None
        self._built_for = None

    def _refresh(self) -> None:
        missing = [backend for backend in (BACKEND_PROFILES, BACKEND_INPUT) if not self._ctx.has(backend)]
        if missing:
            key = ("unavailable", *missing)
            if self._built_for != key:
                self._clear()
                names = " and ".join(backend_label(backend) for backend in missing)
                self._root.addWidget(
                    UnavailableState(
                        f"{names} backend not available",
                        "Key remapping needs the open-synapse daemon's Profiles and Input services. "
                        "Update and restart open-synapse.service to customize keys and buttons.",
                        self,
                    )
                )
                self._built_for = key
            return
        state = self._ctx.profile_state
        candidates = self._ctx.input_devices_for(self._state)
        if state is None:
            if self._built_for != ("loading",):
                self._clear()
                self._root.addWidget(theme.label("Loading profile…", "muted", self))
                self._root.addStretch()
                self._built_for = ("loading",)
            return
        if not candidates:
            if self._built_for != ("noinput",):
                self._clear()
                self._root.addWidget(
                    UnavailableState(
                        "No input device found",
                        "The input engine does not see an input device for this product. "
                        "Make sure it is connected and that your user can read /dev/input (see README).",
                        self,
                    )
                )
                self._built_for = ("noinput",)
            return
        key = ("ready", *(device.usb_id for device in candidates))
        if self._built_for != key:
            self._clear()
            self._build(candidates, state)
            self._built_for = key
        self._update(state)

    def _build(self, candidates: tuple[InputDevice, ...], state: ProfileState) -> None:
        self._input = candidates[0]
        toolbar = hbox(spacing=12)
        layers = [(layer.id, "Standard" if layer.is_base else layer.name) for layer in state.layers]
        self._layers = Segmented(layers, self)
        self._layers.setObjectName("layerSwitch")
        self._layers.changed.connect(self.set_layer)
        base = state.base_layer
        self._layer_id = base.id if base is not None else (layers[0][0] if layers else "")
        self._layers.setCurrent(self._layer_id)
        toolbar.addWidget(self._layers)
        if len(candidates) > 1:
            self._source = QComboBox(self)
            self._source.setObjectName("inputSource")
            for device in candidates:
                self._source.addItem(f"{device.name} ({device.usb_id})", device.usb_id)
            self._source.currentIndexChanged.connect(self._source_changed)
            toolbar.addWidget(self._source)
        self._detect = button("Detect physical key", self, name="detectKey", on_click=self.detect_key)
        toolbar.addWidget(self._detect)
        toolbar.addStretch()
        self._engine_chip = Chip("Engine", self)
        self._engine_chip.setObjectName("engineChip")
        toolbar.addWidget(self._engine_chip)
        self._engine_switch = ToggleSwitch(self)
        self._engine_switch.setObjectName("engineSwitch")
        self._engine_switch.setToolTip("Enable or disable remapping")
        self._engine_switch.clicked.connect(self._toggle_engine)
        toolbar.addWidget(self._engine_switch)
        self._root.addLayout(toolbar)
        self._failsafe = theme.label("", "muted", self, upper=False)
        self._failsafe.setObjectName("failsafeText")
        self._root.addWidget(self._failsafe)

        body = hbox(spacing=16)
        left_host = transparent(self)
        left = vbox(left_host, spacing=12)
        device_panel = panel(left_host)
        device_layout = vbox(device_panel, margins=(16, 16, 16, 16), spacing=12)
        self._keypad_keys: tuple[KeySpec, ...] = ()
        if self._state.kind in (KIND_KEYBOARD, KIND_KEYPAD):
            self._view: KeyboardView | MouseView = KeyboardView(MODE_CUSTOMIZE, device_panel)
            if self._state.kind == KIND_KEYPAD:
                self._keypad_keys, _extras = keypad_layout(self._input.triggers)
                self._view.setKeys(self._keypad_keys)
                self._view.setMaximumWidth(520)
        else:
            self._view = MouseView(device_panel)
        self._view.setObjectName("customizeView")
        self._view.keyClicked.connect(self.select_code)
        if self._state.kind == KIND_KEYPAD and not self._keypad_keys:
            self._view.hide()
            note = theme.label("No remappable keys advertised", "muted", device_panel)
            note.setObjectName("noKeypadKeys")
            device_layout.addWidget(note)
        elif self._state.kind in (KIND_KEYBOARD, KIND_KEYPAD):
            device_layout.addWidget(self._view)
        else:
            device_layout.addWidget(self._view, 1)
        self._extras_host = transparent(device_panel)
        extras_layout = vbox(self._extras_host, spacing=8)
        extras_header = hbox(spacing=12)
        self._extras_title = theme.label("Extra keys", "section", self._extras_host)
        extras_header.addWidget(self._extras_title)
        extras_header.addStretch()
        self._other_keys = QComboBox(self._extras_host)
        self._other_keys.setObjectName("otherKeys")
        self._other_keys.setMinimumWidth(220)
        self._other_keys.activated.connect(self._other_key_chosen)
        extras_header.addWidget(self._other_keys)
        extras_layout.addLayout(extras_header)
        self._extras_flow_host = transparent(self._extras_host)
        self._extras_flow = FlowLayout(self._extras_flow_host, spacing=6)
        extras_layout.addWidget(self._extras_flow_host)
        device_layout.addWidget(self._extras_host)
        if self._state.kind in (KIND_KEYBOARD, KIND_KEYPAD):
            device_layout.addStretch()
        left.addWidget(device_panel, 1)
        body.addWidget(left_host, 1)
        self._panel = AssignmentPanel(self._ctx, self)
        self._panel.closed.connect(self.close_panel)
        self._panel.hide()
        body.addWidget(self._panel)
        self._root.addLayout(body, 1)
        self._rebuild_extras()

    def _rebuild_extras(self) -> None:
        while self._extras_flow.count():
            item = self._extras_flow.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self._extra_buttons = {}
        assert self._input is not None
        if self._state.kind == KIND_KEYBOARD:
            _keys, extras = keyboard_layout(self._input.triggers)
        elif self._state.kind == KIND_KEYPAD:
            _keys, extras = keypad_layout(self._input.triggers)
        else:
            _top, _grid, extras = mouse_layout(self._input.triggers)
        common, others = split_extras(extras, buttons_only=self._state.kind not in (KIND_KEYBOARD, KIND_KEYPAD))
        self._other_keys.clear()
        self._other_keys.addItem(f"OTHER KEY… ({len(others)})", "")
        for code in others:
            self._other_keys.addItem(f"{key_name(code)}  ·  {code}", code)
        self._other_keys.setVisible(bool(others))
        self._extras_title.setVisible(bool(common))
        for code in common:
            chip = QPushButton(key_name(code).upper(), self._extras_flow_host)
            chip.setProperty("chip", True)
            chip.setFont(theme.font(12, QFont.Weight.DemiBold, 1.0))
            chip.setCheckable(True)
            chip.setObjectName(f"extra_{code}")
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.clicked.connect(lambda _checked=False, value=code: self.select_code(value))
            self._extras_flow.addWidget(chip)
            self._extra_buttons[code] = chip
        self._extras_host.setVisible(bool(extras))

    def _other_key_chosen(self, index: int) -> None:
        code = self._other_keys.itemData(index)
        if code:
            self.select_code(code)

    def _source_changed(self, _index: int) -> None:
        usb_id = self._source.currentData()
        for device in self._ctx.input_devices_for(self._state):
            if device.usb_id == usb_id:
                self._input = device
        self.close_panel()
        self._rebuild_extras()
        if self._ctx.profile_state is not None:
            self._update(self._ctx.profile_state)

    # -- updates -------------------------------------------------------------

    def _update(self, state: ProfileState) -> None:
        assert self._input is not None
        layer_ids = {layer.id for layer in state.layers}
        if self._layer_id not in layer_ids:
            base = state.base_layer
            self._layer_id = base.id if base is not None else ""
            self._layers.setCurrent(self._layer_id)
        macro_names = {macro.id: macro.name for macro in state.macros}
        layer_names = {layer.id: layer.name for layer in state.layers}
        prefix = f"{self._input.usb_id}/"
        bindings: dict[str, tuple[str, str]] = {}
        for binding in state.bindings:
            if binding.layer_id == self._layer_id and binding.trigger.startswith(prefix):
                code = binding.trigger[len(prefix):]
                bindings[code] = (
                    short_action(binding.action, macro_names),
                    describe_action(binding.action, macro_names, layer_names),
                )
        self._view.bindings = bindings
        self._view.enabled_codes = frozenset(self._input.triggers)
        self._view.update()
        for code, chip in self._extra_buttons.items():
            bound = code in bindings
            chip.setText(key_name(code).upper() + ("  •" if bound else ""))
            chip.setToolTip(bindings[code][1] if bound else "Default")
        engine = self._ctx.engine
        if engine is None:
            self._engine_chip.setChip("Engine unknown", theme.MUTED)
            self._engine_switch.setEnabled(False)
            self._failsafe.setText("")
        else:
            if engine.error:
                self._engine_chip.setChip("Engine error", theme.DANGER)
                self._engine_chip.setToolTip(engine.error)
            elif engine.enabled:
                self._engine_chip.setChip("Engine on", theme.GREEN)
                self._engine_chip.setToolTip("Grabbed: " + (", ".join(engine.grabbed) or "nothing"))
            else:
                self._engine_chip.setChip("Engine off", theme.MUTED)
                self._engine_chip.setToolTip("Remapping is disabled; keys behave normally.")
            self._engine_switch.setEnabled(True)
            self._engine_switch.setChecked(engine.enabled)
            self._failsafe.setText(
                f"Failsafe: hold {chord_text(engine.failsafe_chord)} for {engine.failsafe_hold_seconds:g} s "
                "to release every device and disable remapping."
            )
        if self._panel.isVisible() and self._panel.trigger:
            self._panel.refresh(state)

    def set_layer(self, layer_id: str) -> None:
        self._layer_id = layer_id
        if self._ctx.profile_state is not None:
            if self._panel.isVisible() and self._panel.trigger:
                self._panel.show_trigger(layer_id, self._panel.trigger, self._ctx.profile_state)
            self._update(self._ctx.profile_state)

    def select_code(self, code: str) -> None:
        assert self._input is not None
        self.select_trigger(make_trigger(self._input.usb_id, code))

    def select_trigger(self, trigger: str) -> None:
        state = self._ctx.profile_state
        if state is None:
            return
        _usb_id, code = split_trigger(trigger)
        self._view.selected_code = code
        self._view.update()
        for extra, chip in self._extra_buttons.items():
            chip.setChecked(extra == code)
        self._panel.show_trigger(self._layer_id, trigger, state)
        self._panel.show()

    def close_panel(self) -> None:
        self._panel.hide()
        self._view.selected_code = None
        self._view.update()
        for chip in self._extra_buttons.values():
            chip.setChecked(False)

    @property
    def panel(self) -> AssignmentPanel:
        return self._panel

    @property
    def view(self) -> KeyboardView | MouseView:
        return self._view

    # -- engine / capture --------------------------------------------------

    def _toggle_engine(self) -> None:
        enabled = self._engine_switch.isChecked()
        self._ctx.call(
            self._ctx.client.set_engine_enabled(enabled),  # type: ignore[attr-defined]
            lambda _result: self._ctx.refresh_input(),
            owner=self,
            success="Remapping enabled." if enabled else "Remapping disabled.",
        )

    def detect_key(self) -> None:
        self._detect.setEnabled(False)
        self._detect.setText("PRESS A KEY…")

        def done(result: object) -> None:
            self._detect.setEnabled(True)
            self._detect.setText("DETECT PHYSICAL KEY")
            trigger = str(result or "")
            if not trigger:
                self._ctx.toast("No key was pressed within 5 seconds.", "info")
                return
            usb_id, _code = split_trigger(trigger)
            for device in self._ctx.input_devices_for(self._state):
                if device.usb_id == usb_id and self._input is not None and device.usb_id != self._input.usb_id:
                    self._source.setCurrentIndex(self._source.findData(usb_id))
            self.select_trigger(trigger)

        def failed(error: Exception) -> None:
            self._detect.setEnabled(True)
            self._detect.setText("DETECT PHYSICAL KEY")
            self._ctx.toast(str(error), "error")

        self._ctx.call(
            self._ctx.client.capture_next_trigger(5000),  # type: ignore[attr-defined]
            done,
            owner=self,
            on_error=failed,
        )


__all__ = ["ASSIGNMENT_TYPES", "AssignmentPanel", "CustomizeTab", "assignment_type"]
