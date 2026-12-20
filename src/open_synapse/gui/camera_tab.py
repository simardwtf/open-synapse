"""CAMERA tab: renders the controls reported by the daemon for a webcam."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QComboBox, QPushButton, QWidget

from ..client import CameraControlInfo
from . import theme
from .context import AppContext
from .state import DevicePageState
from .widgets import NeonSlider, ToggleSwitch, button, hbox, panel, vbox

_SOURCE_TEXT = {
    "live": "Live",
    "last_applied": "Last applied",
    "unknown": "Unknown until applied",
}
_NOT_SET = "— not set —"


class _GuardedSlider(NeonSlider):
    """Wheel notches only move the slider once it has focus; otherwise the page scrolls."""

    def wheelEvent(self, event: object) -> None:
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()  # type: ignore[attr-defined]


class _GuardedCombo(QComboBox):
    """Wheel notches only change the choice once the box has focus."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def wheelEvent(self, event: object) -> None:
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()  # type: ignore[attr-defined]


class _ControlRow(QWidget):
    """One control.  Emits ``commit`` once per user interaction, never per drag tick."""

    commit = Signal(str, object)

    def __init__(self, info: CameraControlInfo, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.info = info
        self._toggle: ToggleSwitch | None = None
        layout = hbox(self, spacing=16)
        caption = theme.label(info.label, "small", self)
        caption.setFixedWidth(230)
        caption.setWordWrap(True)
        caption.setToolTip(info.label)
        layout.addWidget(caption)
        self.editor = self._build_editor(info)
        layout.addWidget(self.editor, 1)
        self.source = theme.label("", "small", self, upper=False)
        self.source.setObjectName(f"cameraSource:{info.id}")
        self.source.setFixedWidth(170)
        layout.addWidget(self.source)
        self.apply(info)

    # -- construction ---------------------------------------------------------

    def _build_editor(self, info: CameraControlInfo) -> QWidget:
        name = f"camera:{info.id}"
        if info.type == "integer":
            assert info.min is not None and info.max is not None
            start = info.value if isinstance(info.value, int) else info.default
            slider = _GuardedSlider(
                info.min,
                info.max,
                info.min if not isinstance(start, int) else start,
                self,
                step=info.step or 1,
            )
            slider.setObjectName(name)
            slider.sliderReleased.connect(self._commit_slider)
            return slider
        if info.type == "boolean":
            toggle = self._toggle = ToggleSwitch(self)
            toggle.setObjectName(name)
            toggle.clicked.connect(lambda checked: self.commit.emit(self.info.id, bool(checked)))
            holder = QWidget(self)
            holder_layout = hbox(holder)
            holder_layout.addWidget(toggle)
            holder_layout.addStretch()
            return holder
        combo = _GuardedCombo(self)
        combo.setObjectName(name)
        combo.setAccessibleName(info.label)
        combo.addItem(_NOT_SET, None)
        for choice in info.choices:
            combo.addItem(choice, choice)
        combo.activated.connect(self._commit_choice)
        return combo

    # -- interaction -----------------------------------------------------------

    def _commit_slider(self) -> None:
        slider = self.editor
        assert isinstance(slider, NeonSlider)
        if slider.value() != self.info.value:
            self.commit.emit(self.info.id, slider.value())

    def _commit_choice(self, index: int) -> None:
        combo = self.editor
        assert isinstance(combo, QComboBox)
        value = combo.itemData(index)
        if value is None or value == self.info.value:
            self._sync_editor()
            return
        self.commit.emit(self.info.id, value)

    # -- state -------------------------------------------------------------------

    def apply(self, info: CameraControlInfo) -> None:
        """Show ``info`` (a daemon-confirmed state) and reset the editor to it."""

        self.info = info
        self._sync_editor()
        self.source.setText(_SOURCE_TEXT[info.value_source])
        if info.read_only:
            self.source.setText(f"{_SOURCE_TEXT[info.value_source]} · read-only")
        elif info.inactive:
            self.source.setText(f"{_SOURCE_TEXT[info.value_source]} · inactive")

    def _sync_editor(self) -> None:
        info = self.info
        if info.type == "integer":
            assert isinstance(self.editor, NeonSlider)
            if isinstance(info.value, int) and not isinstance(info.value, bool):
                self.editor.setValue(info.value)
        elif info.type == "boolean":
            self._toggle.setChecked(info.value is True)
        else:
            assert isinstance(self.editor, QComboBox)
            index = self.editor.findData(info.value) if info.value is not None else 0
            self.editor.setCurrentIndex(max(0, index))

    def set_writable(self, writable: bool) -> None:
        enabled = writable and not self.info.read_only and not self.info.inactive
        target = self._toggle if self.info.type == "boolean" else self.editor
        target.setEnabled(enabled)


class CameraTab(QWidget):
    def __init__(self, ctx: AppContext, state: DevicePageState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._state = state
        self._rows: dict[str, _ControlRow] = {}
        self._busy = False
        self._reload_pending = False
        layout = vbox(self, spacing=16)
        self._box = panel(self)
        self._box_layout = vbox(self._box, margins=(24, 20, 24, 24), spacing=14)
        header = hbox(spacing=12)
        header.addWidget(theme.label("Image", "section", self._box))
        header.addStretch()
        self._box_layout.addLayout(header)
        self._rows_layout = vbox(spacing=14)
        self._box_layout.addLayout(self._rows_layout)
        self._status = theme.label("Loading…", "muted", self._box, upper=False)
        self._status.setObjectName("cameraStatus")
        self._status.setWordWrap(True)
        self._box_layout.addWidget(self._status)
        self._reload = button("Reload", self._box, name="cameraReload", on_click=self.reload)
        self._box_layout.addWidget(self._reload)
        layout.addWidget(self._box)

        notes = panel(self)
        notes_layout = vbox(notes, margins=(24, 18, 24, 18), spacing=8)
        for text in (
            "Standard controls are read back from the camera after every change. HDR, field of view "
            "and similar vendor settings cannot be read from the camera: they show 'unknown' until "
            "you apply them, then 'last applied'.",
            "Changes are not saved to the camera itself and may reset when it is unplugged.",
        ):
            note = theme.label(text, "muted", notes, upper=False)
            note.setWordWrap(True)
            notes_layout.addWidget(note)
        layout.addWidget(notes)
        layout.addStretch()
        self.reload()

    # -- loading -------------------------------------------------------------

    def reload(self) -> None:
        if self._busy:
            return
        self._status.setText("Loading…")
        self._ctx.call(
            self._ctx.client.get_camera_controls(self._state.path),  # type: ignore[attr-defined]
            self._loaded,
            owner=self,
            on_error=self._load_failed,
        )

    def _loaded(self, result: object) -> None:
        if self._busy:
            self._reload_pending = True  # a write is in flight; its own refresh follows
            return
        controls = tuple(result)  # type: ignore[arg-type]
        while self._rows_layout.count():
            item = self._rows_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self._rows.clear()
        for info in controls:
            row = _ControlRow(info, self._box)
            row.commit.connect(self._write)
            self._rows[info.id] = row
            self._rows_layout.addWidget(row)
            row.set_writable(True)
        self._status.setText("Ready." if controls else "The camera reported no adjustable controls.")

    def _load_failed(self, error: Exception) -> None:
        if self._busy:
            self._reload_pending = True
            return
        self._status.setText(f"Camera controls are unavailable: {error}")

    # -- writes ----------------------------------------------------------------

    def _write(self, control_id: str, value: object) -> None:
        if self._busy:
            self._rows[control_id].apply(self._rows[control_id].info)
            return
        self._busy = True
        row = self._rows[control_id]
        for other in self._rows.values():
            other.set_writable(False)
        self._status.setText(f"Applying {row.info.label}…")
        self._ctx.call(
            self._ctx.client.set_camera_control(self._state.path, control_id, value),  # type: ignore[attr-defined]
            lambda result, key=control_id: self._applied(key, result),
            owner=self,
            on_error=lambda error, key=control_id: self._write_failed(key, error),
        )

    def _applied(self, control_id: str, result: object) -> None:
        assert isinstance(result, CameraControlInfo)
        self._rows[control_id].apply(result)
        # Writing one control can enable, disable or change others (auto focus ->
        # focus), so re-read the whole list and show the daemon's current state.
        label = result.label
        self._ctx.call(
            self._ctx.client.get_camera_controls(self._state.path),  # type: ignore[attr-defined]
            lambda controls: self._refreshed(label, controls),
            owner=self,
            on_error=lambda error: self._refresh_failed(label, error),
        )

    def _refreshed(self, label: str, result: object) -> None:
        controls = tuple(result)  # type: ignore[arg-type]
        self._busy = False
        self._reload_pending = False
        if [info.id for info in controls] == list(self._rows):
            for info in controls:
                self._rows[info.id].apply(info)
            self._unlock()
        else:
            self._loaded(controls)
        self._status.setText(f"{label} applied.")

    def _refresh_failed(self, label: str, error: Exception) -> None:
        self._busy = False
        self._reload_pending = False
        self._unlock()
        self._status.setText(f"{label} applied, but the other controls could not be refreshed: {error}")

    def _write_failed(self, control_id: str, error: Exception) -> None:
        self._busy = False
        row = self._rows[control_id]
        row.apply(row.info)
        message = f"{row.info.label} not applied: {error}"
        self._status.setText(message)
        self._unlock()
        if self._reload_pending:
            # A reload answered while the write was in flight: redo it, but keep the reason shown.
            self._reload_pending = False
            self._ctx.call(
                self._ctx.client.get_camera_controls(self._state.path),  # type: ignore[attr-defined]
                lambda result: (self._loaded(result), self._status.setText(message)),
                owner=self,
                on_error=lambda _error: self._status.setText(message),
            )

    def _unlock(self) -> None:
        for row in self._rows.values():
            row.set_writable(True)

    @property
    def status_text(self) -> str:
        return self._status.text()

    def row(self, control_id: str) -> _ControlRow:
        return self._rows[control_id]

    @property
    def reload_button(self) -> QPushButton:
        return self._reload


__all__ = ["CameraTab"]
