"""PERFORMANCE tab: DPI sensitivity with stages and polling rate."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QButtonGroup, QPushButton, QSpinBox, QWidget

from . import theme
from .context import AppContext
from .state import DevicePageState, DpiState, PollingRateState, _format_dpi_pair
from .widgets import NeonSlider, ToggleSwitch, button, hbox, panel, vbox


class PerformanceTab(QWidget):
    def __init__(self, ctx: AppContext, state: DevicePageState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._state = state
        self._busy = False
        self._apply_buttons: list[QPushButton] = []
        layout = vbox(self, spacing=16)
        performance = state.performance
        assert performance is not None
        if performance.dpi is not None:
            layout.addWidget(self._dpi_panel(performance.dpi))
        if performance.polling_rate is not None:
            layout.addWidget(self._polling_panel(performance.polling_rate))
        layout.addStretch()

    # -- DPI ----------------------------------------------------------------

    def _dpi_panel(self, dpi: DpiState) -> QWidget:
        box = panel(self)
        layout = vbox(box, margins=(24, 20, 24, 24), spacing=14)
        header = hbox(spacing=12)
        header.addWidget(theme.label("Sensitivity", "section", box))
        header.addStretch()
        current = theme.label(f"Current  {_format_dpi_pair(dpi.dpi_x, dpi.dpi_y)}", "muted", box, upper=False)
        current.setObjectName("currentDpi")
        header.addWidget(current)
        layout.addLayout(header)

        if not getattr(self._ctx.client, "can_set_dpi", False):
            message = theme.label("DPI changes are unavailable from the daemon.", "muted", box)
            message.setWordWrap(True)
            layout.addWidget(message)
            return box
        if not dpi.can_apply:
            message = theme.label(
                "DPI controls are unavailable until the device reports its current value and maximum DPI.",
                "muted",
                box,
            )
            message.setWordWrap(True)
            layout.addWidget(message)
            if dpi.stages:
                layout.addWidget(
                    theme.label(
                        "Advertised stages: " + ", ".join(_format_dpi_pair(x, y) for x, y in dpi.stages),
                        "muted",
                        box,
                    )
                )
            return box

        maximum = dpi.max_dpi
        assert maximum is not None and dpi.dpi_x is not None and dpi.dpi_y is not None
        minimum = min(100, maximum)
        step = 50 if maximum >= 1000 else 1

        toggle_row = hbox(spacing=12)
        self._xy = ToggleSwitch(box, checked=dpi.dpi_x != dpi.dpi_y)
        self._xy.setObjectName("dpiIndependent")
        toggle_row.addWidget(self._xy)
        toggle_row.addWidget(theme.label("Enable X-Y sensitivity", "label", box, upper=True))
        toggle_row.addStretch()
        layout.addLayout(toggle_row)

        def axis_row(title: str, value: int, name: str) -> tuple[QWidget, NeonSlider, QSpinBox]:
            row = QWidget(box)
            row_layout = hbox(row, spacing=16)
            caption = theme.label(title, "small", row)
            caption.setFixedWidth(64)
            slider = NeonSlider(minimum, maximum, value, row, step=step)
            slider.setObjectName(f"{name}Slider")
            entry = QSpinBox(row)
            entry.setObjectName(name)
            entry.setRange(1, maximum)
            entry.setSingleStep(step)
            entry.setValue(value)
            entry.setFixedWidth(96)
            entry.setAlignment(Qt.AlignmentFlag.AlignCenter)
            entry.setAccessibleName(f"{title} DPI")
            slider.valueChanged.connect(lambda number, target=entry: target.setValue(number) if target.value() != number else None)
            entry.valueChanged.connect(lambda number, target=slider: target.setValue(number) if target.value() != number else None)
            row_layout.addWidget(caption)
            row_layout.addWidget(slider, 1)
            row_layout.addWidget(entry)
            return row, slider, entry

        self._linked_row, self._linked_slider, self._linked = axis_row("DPI", dpi.dpi_x, "dpiValue")
        self._x_row, self._x_slider, self._x = axis_row("X-AXIS", dpi.dpi_x, "dpiX")
        self._y_row, self._y_slider, self._y = axis_row("Y-AXIS", dpi.dpi_y, "dpiY")
        for row in (self._linked_row, self._x_row, self._y_row):
            layout.addWidget(row)
        self._linked.valueChanged.connect(self._sync_linked)
        self._xy.toggled.connect(self._toggle_axes)
        self._toggle_axes(self._xy.isChecked())

        if dpi.stages:
            layout.addSpacing(4)
            layout.addWidget(theme.label("Sensitivity stages", "section", box))
            stages_row = hbox(spacing=8)
            group = QButtonGroup(box)
            group.setExclusive(True)
            for index, (stage_x, stage_y) in enumerate(dpi.stages):
                text = f"{index + 1}   {stage_x:,}" if stage_x == stage_y else f"{index + 1}   {stage_x:,} / {stage_y:,}"
                chip = QPushButton(text, box)
                chip.setCheckable(True)
                chip.setProperty("chip", True)
                chip.setFont(theme.font(13, QFont.Weight.DemiBold, 1.0))
                chip.setObjectName(f"dpiStage{index}")
                chip.setCursor(Qt.CursorShape.PointingHandCursor)
                chip.setChecked((stage_x, stage_y) == (dpi.dpi_x, dpi.dpi_y))
                chip.clicked.connect(lambda _checked=False, values=(stage_x, stage_y): self.select_stage(*values))
                group.addButton(chip)
                stages_row.addWidget(chip)
            stages_row.addStretch()
            layout.addLayout(stages_row)

        footer = hbox(spacing=12)
        footer.addWidget(theme.label(f"Range 1 – {maximum:,} DPI", "muted", box, upper=False))
        footer.addStretch()
        apply = button("Apply", box, accent=True, name="applyDpi", on_click=self.apply_dpi)
        apply.setMinimumWidth(120)
        self._apply_buttons.append(apply)
        footer.addWidget(apply)
        layout.addLayout(footer)
        return box

    def _sync_linked(self, value: int) -> None:
        if not self._xy.isChecked():
            self._x.setValue(value)
            self._y.setValue(value)

    def _toggle_axes(self, independent: bool) -> None:
        self._linked_row.setVisible(not independent)
        self._x_row.setVisible(independent)
        self._y_row.setVisible(independent)
        if not independent:
            self._linked.setValue(self._x.value())
            self._y.setValue(self._x.value())

    def select_stage(self, stage_x: int, stage_y: int) -> None:
        if stage_x != stage_y:
            self._xy.setChecked(True)
        self._linked.setValue(stage_x)
        self._x.setValue(stage_x)
        self._y.setValue(stage_y)

    def target_dpi(self) -> tuple[int, int]:
        if self._xy.isChecked():
            return self._x.value(), self._y.value()
        return self._linked.value(), self._linked.value()

    def apply_dpi(self) -> None:
        dpi_x, dpi_y = self.target_dpi()
        self._run(
            self._ctx.client.set_dpi(self._state.path, dpi_x, dpi_y),  # type: ignore[attr-defined]
            f"DPI set to {_format_dpi_pair(dpi_x, dpi_y)}.",
        )

    # -- polling ------------------------------------------------------------

    def _polling_panel(self, polling: PollingRateState) -> QWidget:
        box = panel(self)
        layout = vbox(box, margins=(24, 20, 24, 24), spacing=14)
        header = hbox(spacing=12)
        header.addWidget(theme.label("Polling rate", "section", box))
        header.addStretch()
        current = "Unavailable" if polling.poll_rate is None else f"{polling.poll_rate:,} Hz"
        header.addWidget(theme.label(f"Current  {current}", "muted", box, upper=False))
        layout.addLayout(header)
        if not getattr(self._ctx.client, "can_set_poll_rate", False):
            layout.addWidget(theme.label("Polling-rate changes are unavailable from the daemon.", "muted", box))
            return box
        if not polling.can_apply:
            layout.addWidget(theme.label("Supported polling rates are unavailable from this device.", "muted", box))
            return box
        row = hbox(spacing=8)
        group = QButtonGroup(box)
        group.setExclusive(True)
        for rate in polling.supported_rates:
            chip = QPushButton(f"{rate:,} HZ", box)
            chip.setCheckable(True)
            chip.setProperty("chip", True)
            chip.setFont(theme.font(13, QFont.Weight.DemiBold, 1.0))
            chip.setObjectName(f"pollRate{rate}")
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setMinimumWidth(84)
            chip.setChecked(rate == polling.poll_rate)
            chip.clicked.connect(lambda _checked=False, value=rate: self.apply_poll_rate(value))
            group.addButton(chip)
            row.addWidget(chip)
            self._apply_buttons.append(chip)
        row.addStretch()
        layout.addLayout(row)
        hint = theme.label(
            "Higher rates report movement more often and use more CPU and battery.", "muted", box, upper=False
        )
        layout.addWidget(hint)
        return box

    def apply_poll_rate(self, rate: int) -> None:
        self._run(
            self._ctx.client.set_poll_rate(self._state.path, rate),  # type: ignore[attr-defined]
            f"Polling rate set to {rate:,} Hz.",
        )

    # -- shared -------------------------------------------------------------

    def _run(self, coroutine: object, success: str) -> None:
        if self._busy:
            coroutine.close()  # type: ignore[attr-defined]
            return
        self._set_busy(True)

        def done(_result: object) -> None:
            self._set_busy(False)
            self._ctx.refresh_devices()

        def failed(error: Exception) -> None:
            self._set_busy(False)
            self._ctx.toast(f"Could not apply setting: {error}", "error")
            self._ctx.refresh_devices()

        self._ctx.call(coroutine, done, owner=self, success=success, on_error=failed)  # type: ignore[arg-type]

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        for control in self._apply_buttons:
            control.setEnabled(not busy)


__all__ = ["PerformanceTab"]
