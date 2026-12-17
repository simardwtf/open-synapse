"""MACROS page: macro library, recorder and event editor."""

from __future__ import annotations

import time
from collections.abc import Mapping

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHeaderView,
    QInputDialog,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from ..client import BACKEND_INPUT, BACKEND_PROFILES, Macro
from . import theme
from .context import AppContext
from .layouts import MOUSE_BUTTONS, describe_event
from .widgets import Chip, KeyCaptureField, UnavailableState, button, hbox, panel, transparent, vbox

EVENT_TYPES: tuple[tuple[str, str], ...] = (
    ("key_down", "Key Press"),
    ("key_up", "Key Release"),
    ("mouse_down", "Mouse Press"),
    ("mouse_up", "Mouse Release"),
    ("delay", "Delay"),
)
RECORD_LIMIT_SECONDS = 120


class ConfirmButton(QPushButton):
    """Destructive button that asks for a second click instead of a modal dialog."""

    def __init__(self, text: str, action: object, parent: QWidget | None = None) -> None:
        super().__init__(text.upper(), parent)
        self._text = text.upper()
        self._action = action
        self._armed = False
        self.setProperty("danger", True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFont(theme.font(13, theme.QFont.Weight.DemiBold, 1.2))
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(3000)
        self._timer.timeout.connect(self._disarm)
        self.clicked.connect(self._clicked)

    def _clicked(self) -> None:
        if self._armed:
            self._disarm()
            self._action()  # type: ignore[operator]
            return
        self._armed = True
        self.setText("CONFIRM?")
        self._timer.start()

    def _disarm(self) -> None:
        self._armed = False
        self.setText(self._text)


class MacrosPage(QWidget):
    countdown_seconds = 3

    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._macro_id = ""
        self._name = ""
        self._events: list[dict[str, object]] = []
        self._dirty = False
        self._recording = False
        self._record_started = 0.0
        self._countdown = 0
        self._loading_editor = False
        self._built_state: str | None = None
        self._root = vbox(self, margins=(32, 24, 32, 24), spacing=16)
        self._countdown_timer = QTimer(self)
        self._countdown_timer.setInterval(1000)
        self._countdown_timer.timeout.connect(self._countdown_tick)
        self._clock = QTimer(self)
        self._clock.setInterval(250)
        self._clock.timeout.connect(self._clock_tick)
        ctx.profileStateChanged.connect(self._refresh)
        ctx.backendsChanged.connect(self._refresh)
        ctx.recordingProgress.connect(self._progress)
        self._refresh()

    # -- structure -------------------------------------------------------------

    def _clear(self) -> None:
        while self._root.count():
            item = self._root.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()

    def _refresh(self) -> None:
        if not self._ctx.has(BACKEND_PROFILES):
            if self._built_state != "unavailable":
                self._clear()
                self._root.addWidget(
                    UnavailableState(
                        "Profiles backend not available",
                        "Macros are stored by the open-synapse daemon's Profiles service. "
                        "Update and restart open-synapse.service to create and edit macros.",
                        self,
                    )
                )
                self._built_state = "unavailable"
            return
        if self._built_state != "ready":
            self._clear()
            self._build()
            self._built_state = "ready"
        self._populate()

    def _build(self) -> None:
        heading = hbox(spacing=12)
        heading.addWidget(theme.label("Macros", "title", self))
        heading.addStretch()
        self._root.addLayout(heading)
        body = hbox(spacing=16)

        library = panel(self)
        library.setFixedWidth(300)
        library_layout = vbox(library, margins=(0, 16, 0, 12), spacing=10)
        title_row = hbox(margins=(16, 0, 16, 0))
        title_row.addWidget(theme.label("Library", "section", library))
        title_row.addStretch()
        self._count = theme.label("", "small", library)
        title_row.addWidget(self._count)
        library_layout.addLayout(title_row)
        self._list = QListWidget(library)
        self._list.setObjectName("macroList")
        self._list.currentItemChanged.connect(self._list_changed)
        library_layout.addWidget(self._list, 1)
        actions = hbox(margins=(12, 0, 12, 0), spacing=6)
        actions.addWidget(button("New", library, accent=True, name="newMacro", on_click=self.new_macro))
        actions.addWidget(button("Copy", library, name="duplicateMacro", on_click=self.duplicate_macro))
        actions.addWidget(button("Rename", library, name="renameMacro", on_click=self.rename_macro))
        library_layout.addLayout(actions)
        delete_row = hbox(margins=(12, 0, 12, 0))
        self._delete = ConfirmButton("Delete", self.delete_macro, library)
        self._delete.setObjectName("deleteMacro")
        delete_row.addWidget(self._delete)
        library_layout.addLayout(delete_row)
        body.addWidget(library)

        self._editor_stack = QStackedWidget(self)
        empty = UnavailableState("No macro selected", "Create a macro with NEW, or select one from the library.", self._editor_stack)
        self._editor_stack.addWidget(empty)
        self._editor_stack.addWidget(self._build_editor())
        body.addWidget(self._editor_stack, 1)
        self._root.addLayout(body, 1)

    def _build_editor(self) -> QWidget:
        editor = panel(self)
        layout = vbox(editor, margins=(24, 20, 24, 20), spacing=14)
        top = hbox(spacing=12)
        self._name_edit = QLineEdit(editor)
        self._name_edit.setObjectName("macroName")
        self._name_edit.setMaxLength(64)
        self._name_edit.setFont(theme.font(18, theme.QFont.Weight.DemiBold, 0.5))
        self._name_edit.setMinimumHeight(40)
        self._name_edit.textEdited.connect(self._name_edited)
        top.addWidget(self._name_edit, 1)
        self._dirty_chip = Chip("Unsaved", editor, color=theme.WARNING)
        top.addWidget(self._dirty_chip)
        self._save = button("Save", editor, accent=True, name="saveMacro", on_click=self.save_macro)
        top.addWidget(self._save)
        layout.addLayout(top)

        recorder = hbox(spacing=10)
        self._record = button("● Record", editor, name="recordMacro", on_click=self.start_recording)
        self._record.setStyleSheet(f"QPushButton#recordMacro {{ color: {theme.DANGER}; }}")
        recorder.addWidget(self._record)
        self._stop_record = button("■ Stop recording", editor, name="stopRecording", on_click=self.stop_recording)
        recorder.addWidget(self._stop_record)
        self._record_status = theme.label("", "accent", editor, upper=False)
        self._record_status.setObjectName("recordStatus")
        recorder.addWidget(self._record_status)
        recorder.addStretch()
        self._play = button("▶ Play", editor, name="playMacro", on_click=self.play_macro)
        recorder.addWidget(self._play)
        self._stop_play = button("Stop", editor, name="stopMacros", on_click=self.stop_playback)
        recorder.addWidget(self._stop_play)
        layout.addLayout(recorder)
        if not self._ctx.has(BACKEND_INPUT):
            for control in (self._record, self._play, self._stop_play):
                control.setEnabled(False)
                control.setToolTip("Input backend not available in the running daemon.")

        self._table = QTableWidget(0, 3, editor)
        self._table.setObjectName("macroEvents")
        self._table.setHorizontalHeaderLabels(["#", "ACTION", "VALUE"])
        self._table.verticalHeader().setVisible(False)
        self._table.setShowGrid(False)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        header = self._table.horizontalHeader()
        header.setFont(theme.font(11, theme.QFont.Weight.DemiBold, 1.5))
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self._table.setColumnWidth(0, 56)
        self._table.setColumnWidth(1, 180)
        self._table.verticalHeader().setDefaultSectionSize(34)
        self._table.itemSelectionChanged.connect(self._row_selected)
        body = hbox(spacing=16)
        body.addWidget(self._table, 1)

        properties = transparent(editor)
        properties.setFixedWidth(240)
        props = vbox(properties, spacing=8)
        props.addWidget(theme.label("Event", "section", properties))
        self._event_note = theme.label("Select an event in the list to edit it.", "muted", properties, upper=False)
        self._event_note.setWordWrap(True)
        props.addWidget(self._event_note)
        self._event_type = QComboBox(properties)
        self._event_type.setObjectName("eventType")
        for key, text in EVENT_TYPES:
            self._event_type.addItem(text, key)
        self._event_type.currentIndexChanged.connect(self._event_edited)
        props.addWidget(self._event_type)
        self._event_key_label = theme.label("Key", "small", properties)
        props.addWidget(self._event_key_label)
        self._event_key = KeyCaptureField(properties)
        self._event_key.setObjectName("eventKey")
        self._event_key.chordCaptured.connect(lambda _keys: self._event_edited())
        props.addWidget(self._event_key)
        self._event_button_label = theme.label("Button", "small", properties)
        props.addWidget(self._event_button_label)
        self._event_button = QComboBox(properties)
        self._event_button.setObjectName("eventButton")
        for key, text in MOUSE_BUTTONS:
            self._event_button.addItem(text, key)
        self._event_button.currentIndexChanged.connect(self._event_edited)
        props.addWidget(self._event_button)
        self._event_delay_label = theme.label("Delay (ms)", "small", properties)
        props.addWidget(self._event_delay_label)
        self._event_delay = QSpinBox(properties)
        self._event_delay.setObjectName("eventDelay")
        self._event_delay.setRange(0, 600_000)
        self._event_delay.setSingleStep(10)
        self._event_delay.setSuffix(" ms")
        self._event_delay.valueChanged.connect(self._event_edited)
        props.addWidget(self._event_delay)
        props.addSpacing(8)
        props.addWidget(theme.label("Insert", "section", properties))
        props.addWidget(button("Insert keystroke", properties, name="insertKey", on_click=self.insert_keystroke))
        props.addWidget(button("Insert delay", properties, name="insertDelay", on_click=lambda: self.insert_events([{"type": "delay", "milliseconds": 50}])))
        props.addWidget(button("Insert mouse click", properties, name="insertMouse", on_click=lambda: self.insert_events([{"type": "mouse_down", "button": "left"}, {"type": "mouse_up", "button": "left"}])))
        order = hbox(spacing=6)
        order.addWidget(button("▲", properties, name="moveEventUp", on_click=lambda: self.move_event(-1)))
        order.addWidget(button("▼", properties, name="moveEventDown", on_click=lambda: self.move_event(1)))
        order.addWidget(button("Delete", properties, danger=True, name="deleteEvent", on_click=self.delete_event))
        props.addLayout(order)
        props.addStretch()
        body.addWidget(properties)
        layout.addLayout(body, 1)
        self._set_recording_ui(False)
        return editor

    # -- library -------------------------------------------------------------------

    def _state_macros(self) -> tuple[Macro, ...]:
        state = self._ctx.profile_state
        return state.macros if state is not None else ()

    def _populate(self) -> None:
        macros = self._state_macros()
        self._count.setText(str(len(macros)))
        self._list.blockSignals(True)
        self._list.clear()
        selected_row = -1
        for row, macro in enumerate(macros):
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, macro.id)
            item.setSizeHint(QSize(0, 58))
            item.setToolTip(macro.name)
            self._list.addItem(item)
            self._list.setItemWidget(item, self._macro_row(macro))
            if macro.id == self._macro_id:
                selected_row = row
        if selected_row >= 0:
            self._list.setCurrentRow(selected_row)
        self._list.blockSignals(False)
        if self._macro_id and not self._dirty:
            macro = next((item for item in macros if item.id == self._macro_id), None)
            if macro is None:
                self._macro_id = ""
                self._editor_stack.setCurrentIndex(0)
            else:
                self._load_macro(macro)
        elif not self._macro_id and not self._dirty and macros:
            self._list.setCurrentRow(0)

    def _macro_row(self, macro: Macro) -> QWidget:
        row = transparent()
        row.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout = vbox(row, margins=(14, 8, 12, 8), spacing=2)
        layout.addWidget(theme.label(macro.name, "label", row, upper=False))
        layout.addWidget(theme.label(f"{len(macro.events)} events", "small", row))
        return row

    def _list_changed(self, current: QListWidgetItem | None, _previous: object) -> None:
        if current is None or self._recording:
            return
        macro_id = current.data(Qt.ItemDataRole.UserRole)
        macro = next((item for item in self._state_macros() if item.id == macro_id), None)
        if macro is not None:
            if self._dirty:
                self._ctx.toast(f"Discarded unsaved changes to '{self._name}'.", "info")
            self._load_macro(macro)

    def _load_macro(self, macro: Macro) -> None:
        self._macro_id = macro.id
        self._name = macro.name
        self._events = [dict(event) for event in macro.events]
        self._set_dirty(False)
        self._name_edit.setText(macro.name)
        self._render_events()
        self._editor_stack.setCurrentIndex(1)

    def new_macro(self) -> None:
        self._macro_id = ""
        existing = {macro.name for macro in self._state_macros()}
        number = 1
        while f"Macro {number}" in existing:
            number += 1
        self._name = f"Macro {number}"
        self._events = []
        self._name_edit.setText(self._name)
        self._list.clearSelection()
        self._render_events()
        self._set_dirty(True)
        self._editor_stack.setCurrentIndex(1)
        self._name_edit.setFocus()

    def duplicate_macro(self) -> None:
        if not self._macro_id:
            return
        payload = {"id": "", "name": f"{self._name} copy", "events": self._events}
        self._ctx.call(
            self._ctx.client.save_macro(payload),  # type: ignore[attr-defined]
            self._saved,
            owner=self,
            success=f"Duplicated '{self._name}'.",
        )

    def rename_macro(self) -> None:
        if not self._macro_id:
            self._name_edit.setFocus()
            return
        name, accepted = QInputDialog.getText(self, "Rename macro", "Name", text=self._name)
        if accepted and name.strip():
            self._name = name.strip()
            self._name_edit.setText(self._name)
            self.save_macro()

    def delete_macro(self) -> None:
        if not self._macro_id:
            self._set_dirty(False)
            self._editor_stack.setCurrentIndex(0)
            return
        macro_id = self._macro_id

        def done(_result: object) -> None:
            if self._macro_id == macro_id:
                self._macro_id = ""
                self._set_dirty(False)
                self._editor_stack.setCurrentIndex(0)

        self._ctx.call(
            self._ctx.client.delete_macro(macro_id),  # type: ignore[attr-defined]
            done,
            owner=self,
            success=f"Deleted '{self._name}'.",
        )

    def save_macro(self) -> None:
        name = self._name_edit.text().strip() or self._name
        payload = {"id": self._macro_id, "name": name, "events": [dict(event) for event in self._events]}
        self._ctx.call(
            self._ctx.client.save_macro(payload),  # type: ignore[attr-defined]
            self._saved,
            owner=self,
            success=f"Saved '{name}'.",
        )

    def _saved(self, result: object) -> None:
        self._macro_id = str(result)
        self._set_dirty(False)
        self._ctx.refresh_profiles()

    def _name_edited(self, text: str) -> None:
        self._name = text
        self._set_dirty(True)

    def _set_dirty(self, dirty: bool) -> None:
        self._dirty = dirty
        self._dirty_chip.setVisible(dirty)

    # -- events ----------------------------------------------------------------------

    def events(self) -> list[dict[str, object]]:
        return [dict(event) for event in self._events]

    def _render_events(self, select: int | None = None) -> None:
        self._table.blockSignals(True)
        self._table.setRowCount(len(self._events))
        for row, event in enumerate(self._events):
            action, value = describe_event(event)
            index_item = QTableWidgetItem(f"{row + 1:02d}")
            index_item.setForeground(theme.qcolor(theme.MUTED))
            action_item = QTableWidgetItem(action.upper())
            action_item.setFont(theme.font(12, theme.QFont.Weight.DemiBold, 1.2))
            color = theme.GREEN if event.get("type") == "delay" else (theme.TEXT if str(event.get("type", "")).endswith("down") else theme.MUTED)
            action_item.setForeground(theme.qcolor(color))
            self._table.setItem(row, 0, index_item)
            self._table.setItem(row, 1, action_item)
            self._table.setItem(row, 2, QTableWidgetItem(value))
        self._table.blockSignals(False)
        if select is not None and 0 <= select < len(self._events):
            self._table.selectRow(select)
        self._row_selected()

    def _selected_row(self) -> int:
        rows = self._table.selectionModel().selectedRows() if self._table.selectionModel() else []
        return rows[0].row() if rows else -1

    def _row_selected(self) -> None:
        row = self._selected_row()
        event = self._events[row] if 0 <= row < len(self._events) else None
        self._loading_editor = True
        enabled = event is not None and not self._recording
        for widget in (self._event_type, self._event_key, self._event_button, self._event_delay):
            widget.setEnabled(enabled)
        kind = str(event.get("type")) if event else "delay"
        self._event_type.setCurrentIndex(max(0, self._event_type.findData(kind)))
        is_key = kind in ("key_down", "key_up")
        is_mouse = kind in ("mouse_down", "mouse_up")
        self._event_note.setVisible(event is None)
        self._event_type.setVisible(event is not None)
        for widget in (self._event_key_label, self._event_key):
            widget.setVisible(event is not None and is_key)
        for widget in (self._event_button_label, self._event_button):
            widget.setVisible(event is not None and is_mouse)
        for widget in (self._event_delay_label, self._event_delay):
            widget.setVisible(event is not None and kind == "delay")
        if event is not None:
            if is_key:
                self._event_key.setKeys([str(event.get("key", ""))])
            elif is_mouse:
                self._event_button.setCurrentIndex(max(0, self._event_button.findData(event.get("button"))))
            else:
                delay = event.get("milliseconds", 0)
                self._event_delay.setValue(delay if isinstance(delay, int) else 0)
        self._loading_editor = False

    def _event_edited(self, *_args: object) -> None:
        if self._loading_editor:
            return
        row = self._selected_row()
        if not 0 <= row < len(self._events):
            return
        kind = self._event_type.currentData()
        previous = self._events[row]
        if kind in ("key_down", "key_up"):
            keys = self._event_key.keys()
            key = keys[0] if keys else str(previous.get("key", "KEY_A"))
            event: dict[str, object] = {"type": kind, "key": key}
        elif kind in ("mouse_down", "mouse_up"):
            event = {"type": kind, "button": self._event_button.currentData()}
        else:
            event = {"type": "delay", "milliseconds": self._event_delay.value()}
        if event != previous:
            self._events[row] = event
            self._set_dirty(True)
            self._render_events(select=row)

    def insert_events(self, events: list[dict[str, object]]) -> None:
        row = self._selected_row()
        position = row + 1 if row >= 0 else len(self._events)
        self._events[position:position] = [dict(event) for event in events]
        self._set_dirty(True)
        self._render_events(select=position)

    def insert_keystroke(self) -> None:
        self.insert_events([{"type": "key_down", "key": "KEY_A"}, {"type": "key_up", "key": "KEY_A"}])
        self._event_key.setFocus()
        self._event_key.mousePressEvent(None)  # type: ignore[arg-type]

    def move_event(self, offset: int) -> None:
        row = self._selected_row()
        target = row + offset
        if not (0 <= row < len(self._events) and 0 <= target < len(self._events)):
            return
        self._events[row], self._events[target] = self._events[target], self._events[row]
        self._set_dirty(True)
        self._render_events(select=target)

    def delete_event(self) -> None:
        row = self._selected_row()
        if 0 <= row < len(self._events):
            del self._events[row]
            self._set_dirty(True)
            self._render_events(select=min(row, len(self._events) - 1))

    # -- recording / playback ---------------------------------------------------------------

    def _set_recording_ui(self, recording: bool) -> None:
        self._recording = recording
        self._record.setVisible(not recording)
        self._stop_record.setVisible(recording)
        self._play.setEnabled(not recording and self._ctx.has(BACKEND_INPUT))
        self._save.setEnabled(not recording)
        self._table.setEnabled(True)

    def start_recording(self) -> None:
        if self._recording or self._countdown_timer.isActive():
            return
        if self._editor_stack.currentIndex() == 0:
            self.new_macro()
        self._countdown = self.countdown_seconds
        if self._countdown <= 0:
            self._begin_recording()
            return
        self._record_status.setText(f"Recording starts in {self._countdown}…")
        self._record.setEnabled(False)
        self._countdown_timer.start()

    def _countdown_tick(self) -> None:
        self._countdown -= 1
        if self._countdown > 0:
            self._record_status.setText(f"Recording starts in {self._countdown}…")
            return
        self._countdown_timer.stop()
        self._record.setEnabled(True)
        self._begin_recording()

    def _begin_recording(self) -> None:
        def started(_result: object) -> None:
            self._set_recording_ui(True)
            self._record_started = time.monotonic()
            self._events = []
            self._render_events()
            self._clock.start()
            self._clock_tick()

        def failed(error: Exception) -> None:
            self._record_status.setText("")
            self._ctx.toast(f"Could not start recording: {error}", "error")

        self._ctx.call(self._ctx.client.start_recording(), started, owner=self, on_error=failed)  # type: ignore[attr-defined]

    def _clock_tick(self) -> None:
        elapsed = time.monotonic() - self._record_started
        if elapsed >= RECORD_LIMIT_SECONDS + 1:
            self.stop_recording()
            return
        remaining = max(0, RECORD_LIMIT_SECONDS - int(elapsed))
        self._record_status.setText(
            f"● REC  {int(elapsed) // 60}:{int(elapsed) % 60:02d}   ·   {len(self._events)} events   ·   "
            f"auto-stop in {remaining} s — press STOP RECORDING when done"
        )

    def _progress(self, events: object) -> None:
        if not self._recording or not isinstance(events, (list, tuple)):
            return
        self._events = [dict(event) for event in events if isinstance(event, Mapping)]
        self._render_events(select=len(self._events) - 1)

    def stop_recording(self) -> None:
        if not self._recording:
            return
        self._clock.stop()

        def stopped(result: object) -> None:
            self._set_recording_ui(False)
            self._events = [dict(event) for event in result]  # type: ignore[union-attr]
            self._record_status.setText(f"Recorded {len(self._events)} events.")
            self._set_dirty(True)
            self._render_events()

        def failed(error: Exception) -> None:
            self._set_recording_ui(False)
            self._record_status.setText("")
            self._set_dirty(bool(self._events))
            self._ctx.toast(f"Recording stopped: {error}", "error")

        self._ctx.call(self._ctx.client.stop_recording(), stopped, owner=self, on_error=failed)  # type: ignore[attr-defined]

    def play_macro(self) -> None:
        if not self._macro_id or self._dirty:
            self._ctx.toast("Save the macro before playing it.", "info")
            return
        self._ctx.call(
            self._ctx.client.play_macro(self._macro_id),  # type: ignore[attr-defined]
            owner=self,
            success=f"Playing '{self._name}'.",
        )

    def stop_playback(self) -> None:
        self._ctx.call(self._ctx.client.stop_macros(), owner=self)  # type: ignore[attr-defined]

    @property
    def is_dirty(self) -> bool:
        return self._dirty

    @property
    def macro_id(self) -> str:
        return self._macro_id


__all__ = ["MacrosPage"]
