"""AUDIO tab: volume and mute for a speaker, following the desktop sound settings."""

from __future__ import annotations

from PySide6.QtWidgets import QPushButton, QWidget

from ..client import AudioInfo
from . import theme
from .context import AppContext
from .state import DevicePageState
from .widgets import NeonSlider, ToggleSwitch, button, hbox, panel, vbox


class AudioTab(QWidget):
    """Volume slider and mute switch.

    The slider commits one write when it is released (or after one key press);
    the switch commits one write per click.  Only the daemon's reply is shown
    as applied; a failed write restores the last confirmed state and shows the
    backend's message.
    """

    def __init__(self, ctx: AppContext, state: DevicePageState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._state = state
        self._confirmed: AudioInfo | None = None
        self._busy = False
        self._shown = False
        layout = vbox(self, spacing=16)
        box = panel(self)
        box_layout = vbox(box, margins=(24, 20, 24, 24), spacing=14)
        header = hbox(spacing=12)
        header.addWidget(theme.label("Volume", "section", box))
        header.addStretch()
        self._current = theme.label("Loading…", "muted", box, upper=False)
        self._current.setObjectName("audioCurrent")
        header.addWidget(self._current)
        box_layout.addLayout(header)

        self._volume = NeonSlider(0, 100, 0, box, suffix="%")
        self._volume.setObjectName("audioVolume")
        self._volume.sliderReleased.connect(self._commit_volume)
        box_layout.addWidget(self._volume)

        mute_row = hbox(spacing=12)
        self._mute = ToggleSwitch(box)
        self._mute.setObjectName("audioMute")
        self._mute.clicked.connect(self._commit_mute)
        mute_row.addWidget(self._mute)
        mute_row.addWidget(theme.label("Mute", "label", box, upper=True))
        mute_row.addStretch()
        box_layout.addLayout(mute_row)

        self._status = theme.label("Loading…", "muted", box, upper=False)
        self._status.setObjectName("audioStatus")
        self._status.setWordWrap(True)
        box_layout.addWidget(self._status)
        self._reload = button("Reload", box, name="audioReload", on_click=self.reload)
        box_layout.addWidget(self._reload)
        layout.addWidget(box)

        notes = panel(self)
        notes_layout = vbox(notes, margins=(24, 18, 24, 18), spacing=8)
        for text in (
            "Volume and mute follow your desktop sound settings; open-synapse only changes this "
            "speaker's output and never changes the default output device.",
            "This speaker has no hardware equaliser, so there are no EQ controls.",
        ):
            note = theme.label(text, "muted", notes, upper=False)
            note.setWordWrap(True)
            notes_layout.addWidget(note)
        if state.status != "Connected":
            extra = theme.label(state.status, "muted", notes, upper=False)
            extra.setObjectName("audioDeviceStatus")
            extra.setWordWrap(True)
            notes_layout.addWidget(extra)
        layout.addWidget(notes)
        layout.addStretch()

        self._set_enabled(False)
        ctx.devicesChanged.connect(self._devices_changed)
        self.reload()

    # -- loading -------------------------------------------------------------

    def showEvent(self, event: object) -> None:
        super().showEvent(event)  # type: ignore[arg-type]
        if self._shown:
            self.reload()  # the desktop may have changed volume or mute meanwhile
        self._shown = True

    def _devices_changed(self) -> None:
        if self.isVisible():
            self.reload()

    def reload(self) -> None:
        if self._busy:
            return
        if self._confirmed is None:
            self._status.setText("Loading…")
        self._ctx.call(
            self._ctx.client.get_audio(self._state.path),  # type: ignore[attr-defined]
            self._loaded,
            owner=self,
            on_error=self._load_failed,
        )

    def _loaded(self, result: object) -> None:
        assert isinstance(result, AudioInfo)
        if self._busy:
            return  # a write is in flight; its reply is newer
        self._show(result)
        self._status.setText("Ready.")
        self._set_enabled(True)

    def _load_failed(self, error: Exception) -> None:
        self._current.setText("Unavailable")
        if self._busy:
            return
        self._confirmed = None
        self._status.setText(f"Sound controls are unavailable: {error}")
        self._set_enabled(False)

    # -- writes ----------------------------------------------------------------

    def _commit_volume(self) -> None:
        percent = self._volume.value()
        self._write(self._ctx.client.set_audio_volume(self._state.path, percent), f"Setting volume to {percent}%…")  # type: ignore[attr-defined]

    def _commit_mute(self, muted: bool) -> None:
        self._write(self._ctx.client.set_audio_muted(self._state.path, muted), "Muting…" if muted else "Unmuting…")  # type: ignore[attr-defined]

    def _write(self, coroutine: object, progress: str) -> None:
        if self._busy:
            coroutine.close()  # type: ignore[attr-defined]
            return
        self._busy = True
        self._set_enabled(False)
        self._status.setText(progress)
        self._ctx.call(coroutine, self._applied, owner=self, on_error=self._write_failed)  # type: ignore[arg-type]

    def _applied(self, result: object) -> None:
        assert isinstance(result, AudioInfo)
        self._busy = False
        self._show(result)
        self._status.setText("Applied.")
        self._set_enabled(True)

    def _write_failed(self, error: Exception) -> None:
        self._busy = False
        if self._confirmed is not None:
            self._show(self._confirmed)
        self._status.setText(f"Not applied: {error}")
        self._set_enabled(self._confirmed is not None)

    # -- display -----------------------------------------------------------------

    def _show(self, info: AudioInfo) -> None:
        self._confirmed = info
        self._volume.setValue(min(info.percent, 100))
        self._mute.setChecked(info.muted)
        self._current.setText(f"Current  {info.percent}%" + (" · Muted" if info.muted else ""))

    def _set_enabled(self, enabled: bool) -> None:
        self._volume.setEnabled(enabled)
        self._mute.setEnabled(enabled)

    @property
    def status_text(self) -> str:
        return self._status.text()

    @property
    def reload_button(self) -> QPushButton:
        return self._reload


__all__ = ["AudioTab"]
