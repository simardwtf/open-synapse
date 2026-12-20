"""Main window: custom top bar, page stack, toasts and frameless chrome."""

from __future__ import annotations

import os
import sys
from collections.abc import Sequence

from PySide6.QtCore import QEvent, QPoint, QRectF, Qt
from PySide6.QtGui import QAction, QColor, QFont, QMouseEvent, QPainter, QPaintEvent, QPalette
from PySide6.QtWidgets import QApplication, QComboBox, QMainWindow, QMenu, QStackedWidget, QWidget

from ..client import ALL_BACKENDS, BACKEND_INPUT, BACKEND_LIGHTING, BACKEND_PROFILES, AppClient, FakeClient, backend_label
from . import art, theme
from .context import AppContext
from .dashboard_page import DashboardPage
from .devices_page import DevicesPage
from .import_dialog import ImportSourcesDialog
from .macros_page import MacrosPage
from .profiles_page import ProfilesPage
from .widgets import IconButton, StatusLed, TabStrip, ToastHost, hbox, vbox

MAIN_TABS = ("DEVICES", "PROFILES", "MACROS", "DASHBOARD")
_EDGE = 6


class Wordmark(QWidget):
    """Drawn mark plus the OPEN SYNAPSE wordmark."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(212, 40)

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        mark = QRectF(2, 4, 32, 32)
        art.glow(painter, mark.center(), 22, QColor(theme.GREEN), 60)
        art.draw_mark(painter, mark, theme.GREEN)
        painter.setFont(theme.font(17, QFont.Weight.Bold, 3.0))
        painter.setPen(QColor(theme.GREEN))
        painter.drawText(QRectF(44, 0, 170, 40), Qt.AlignmentFlag.AlignVCenter, "OPEN SYNAPSE")


class TopBar(QWidget):
    def __init__(self, window: SynapseWindow, frameless: bool) -> None:
        super().__init__(window)
        self._window = window
        self.setObjectName("topBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(60)
        layout = hbox(self, margins=(20, 0, 8 if frameless else 20, 0), spacing=16)
        layout.addWidget(Wordmark(self))
        divider = QWidget(self)
        divider.setFixedSize(1, 24)
        divider.setStyleSheet(f"background: {theme.BORDER_STRONG};")
        layout.addWidget(divider)
        layout.addSpacing(8)
        self.tabs = TabStrip(self, size=14, spacing=44, height=60, separators=True)
        self.tabs.setObjectName("mainTabs")
        self.tabs.setTabs(MAIN_TABS)
        layout.addWidget(self.tabs)
        layout.addStretch()
        layout.addWidget(theme.label("Profile", "small", self))
        self.profiles = QComboBox(self)
        self.profiles.setObjectName("profileSelector")
        self.profiles.setMinimumWidth(190)
        self.profiles.setCursor(Qt.CursorShape.PointingHandCursor)
        layout.addWidget(self.profiles)
        self.status = StatusLed(self)
        self.status.setObjectName("daemonStatus")
        layout.addWidget(self.status)
        self.gear = IconButton("gear", self, size=36, tooltip="Settings")
        self.gear.setObjectName("settingsButton")
        layout.addWidget(self.gear)
        if frameless:
            controls = hbox(spacing=0)
            for icon, tooltip, action, danger in (
                ("minimize", "Minimize", window.showMinimized, False),
                ("maximize", "Maximize", window.toggle_maximized, False),
                ("close", "Close", window.close, True),
            ):
                control = IconButton(icon, self, size=40, tooltip=tooltip, danger_hover=danger)
                control.clicked.connect(action)
                controls.addWidget(control)
            layout.addLayout(controls)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._window.frameless:
            handle = self._window.windowHandle()
            if handle is not None:
                handle.startSystemMove()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._window.frameless:
            self._window.toggle_maximized()


class SynapseWindow(QMainWindow):
    def __init__(self, client: object, *, frameless: bool | None = None) -> None:
        super().__init__()
        if frameless is None:
            frameless = os.environ.get("OPEN_SYNAPSE_NATIVE_FRAME") != "1" and QApplication.platformName() not in ("offscreen", "minimal")
        self.frameless = frameless
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.ctx = AppContext(client, self)
        self.setWindowTitle("open-synapse")
        self.setMinimumSize(1100, 720)
        self.resize(1280, 800)
        self.setStyleSheet(theme.style_sheet())
        if frameless:
            self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
            self.setMouseTracking(True)
        root = QWidget(self)
        root.setObjectName("windowRoot")
        root.setMouseTracking(True)
        layout = vbox(root, margins=(1, 1, 1, 1) if frameless else (0, 0, 0, 0), spacing=0)
        if frameless:
            root.setStyleSheet(f"QWidget#windowRoot {{ border: 1px solid {theme.BORDER_STRONG}; }}")
        self.top = TopBar(self, frameless)
        layout.addWidget(self.top)
        self.pages = QStackedWidget(root)
        self.devices = DevicesPage(self.ctx, self.show_import_sources, self.pages)
        self.profiles = ProfilesPage(self.ctx, self.pages)
        self.macros = MacrosPage(self.ctx, self.pages)
        self.dashboard = DashboardPage(self.ctx, self.open_device, self.pages)
        for page in (self.devices, self.profiles, self.macros, self.dashboard):
            self.pages.addWidget(page)
        layout.addWidget(self.pages, 1)
        self.setCentralWidget(root)
        self.ctx.toasts = ToastHost(root)
        self.top.tabs.currentChanged.connect(self.pages.setCurrentIndex)
        self.top.profiles.activated.connect(self._profile_selected)
        self.top.gear.clicked.connect(self._show_settings)
        self.ctx.profileStateChanged.connect(self._update_profiles)
        self.ctx.backendsChanged.connect(self._update_status)
        self.ctx.devicesChanged.connect(self._update_status)
        self.ctx.devicesFailed.connect(lambda _message: self._update_status())
        self._update_profiles()
        self._update_status()
        self.ctx.start()

    # -- navigation ---------------------------------------------------------

    def show_page(self, name: str) -> QWidget:
        index = MAIN_TABS.index(name.upper())
        self.top.tabs.setCurrentIndex(index)
        self.pages.setCurrentIndex(index)
        return self.pages.widget(index)

    def open_device(self, path: str) -> None:
        self.show_page("DEVICES")
        self.devices.select_device(path)

    def show_import_sources(self) -> None:
        ImportSourcesDialog(self).exec()

    def toggle_maximized(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    # -- top bar state ------------------------------------------------------

    def _update_profiles(self) -> None:
        combo = self.top.profiles
        combo.blockSignals(True)
        combo.clear()
        state = self.ctx.profile_state
        if state is None:
            combo.addItem("Profiles unavailable" if self.ctx.connected and not self.ctx.has(BACKEND_PROFILES) else "—")
            combo.setEnabled(False)
        else:
            for profile in state.profiles:
                combo.addItem(profile.name, profile.id)
            combo.setCurrentIndex(max(0, combo.findData(state.active_profile_id)))
            combo.setEnabled(True)
        combo.blockSignals(False)

    def _profile_selected(self, index: int) -> None:
        profile_id = self.top.profiles.itemData(index)
        state = self.ctx.profile_state
        if not profile_id or state is None or profile_id == state.active_profile_id:
            return
        self.ctx.call(
            self.ctx.client.activate_profile(profile_id),  # type: ignore[attr-defined]
            success=f"'{self.top.profiles.itemText(index)}' is now active.",
        )

    def _update_status(self) -> None:
        ctx = self.ctx
        available = ctx.available
        if not ctx.connected:
            self.top.status.setState(theme.FAINT, "Connecting", "Connecting to the open-synapse daemon…")
            return
        lines = [
            f"{backend_label(name)}: {'available' if name in available else 'not available'}"
            for name in sorted(ALL_BACKENDS)
        ]
        if ctx.devices_error:
            lines.insert(0, ctx.devices_error)
        if ctx.connection_error:
            lines.insert(0, ctx.connection_error)
        tooltip = "\n".join(lines)
        if ctx.devices_error:
            self.top.status.setState(theme.DANGER, "Offline", tooltip)
        elif available == ALL_BACKENDS:
            self.top.status.setState(theme.GREEN, "Connected", tooltip)
        else:
            self.top.status.setState(theme.WARNING, "Partial", tooltip)

    def _show_settings(self) -> None:
        menu = QMenu(self)
        menu.addAction("Refresh devices", lambda *_: self.ctx.refresh_devices(force=True))
        menu.addAction("Reconnect to daemon", self.ctx.reconnect)
        reapply = menu.addAction(
            "Re-apply lighting",
            lambda: self.ctx.call(self.ctx.client.apply_all(), success="Lighting re-applied to every device."),  # type: ignore[attr-defined]
        )
        reapply.setEnabled(self.ctx.has(BACKEND_LIGHTING))
        menu.addSeparator()
        engine = self.ctx.engine
        toggle = QAction("Enable key remapping", menu)
        toggle.setCheckable(True)
        toggle.setChecked(bool(engine and engine.enabled))
        toggle.setEnabled(self.ctx.has(BACKEND_INPUT) and engine is not None)
        toggle.triggered.connect(self._toggle_engine)
        menu.addAction(toggle)
        menu.addAction("Import Synapse settings…", self.show_import_sources)
        menu.addSeparator()
        about = menu.addAction("open-synapse — Linux configuration for Razer devices")
        about.setEnabled(False)
        menu.exec(self.top.gear.mapToGlobal(QPoint(0, self.top.gear.height() + 4)))

    def _toggle_engine(self, enabled: bool) -> None:
        self.ctx.call(
            self.ctx.client.set_engine_enabled(enabled),  # type: ignore[attr-defined]
            lambda _result: self.ctx.refresh_input(),
            success="Remapping enabled." if enabled else "Remapping disabled.",
        )

    # -- frameless resize -----------------------------------------------------

    def _edges(self, position: QPoint) -> Qt.Edge:
        edges = Qt.Edge(0)
        if self.isMaximized():
            return edges
        if position.x() <= _EDGE:
            edges |= Qt.Edge.LeftEdge
        if position.x() >= self.width() - _EDGE:
            edges |= Qt.Edge.RightEdge
        if position.y() <= _EDGE:
            edges |= Qt.Edge.TopEdge
        if position.y() >= self.height() - _EDGE:
            edges |= Qt.Edge.BottomEdge
        return edges

    def event(self, event: QEvent) -> bool:
        if self.frameless and event.type() in (QEvent.Type.HoverMove, QEvent.Type.MouseMove):
            position = event.position().toPoint() if hasattr(event, "position") else QPoint()  # type: ignore[attr-defined]
            edges = self._edges(position)
            horizontal = bool(edges & (Qt.Edge.LeftEdge | Qt.Edge.RightEdge))
            vertical = bool(edges & (Qt.Edge.TopEdge | Qt.Edge.BottomEdge))
            if horizontal and vertical:
                diagonal = (edges & Qt.Edge.LeftEdge and edges & Qt.Edge.TopEdge) or (edges & Qt.Edge.RightEdge and edges & Qt.Edge.BottomEdge)
                self.setCursor(Qt.CursorShape.SizeFDiagCursor if diagonal else Qt.CursorShape.SizeBDiagCursor)
            elif horizontal:
                self.setCursor(Qt.CursorShape.SizeHorCursor)
            elif vertical:
                self.setCursor(Qt.CursorShape.SizeVerCursor)
            else:
                self.unsetCursor()
        return super().event(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self.frameless and event.button() == Qt.MouseButton.LeftButton:
            edges = self._edges(event.position().toPoint())
            handle = self.windowHandle()
            if edges and handle is not None:
                handle.startSystemResize(edges)
                return
        super().mousePressEvent(event)

    def resizeEvent(self, event: object) -> None:
        super().resizeEvent(event)  # type: ignore[arg-type]
        if self.ctx.toasts is not None:
            self.ctx.toasts.reposition()

    def closeEvent(self, event: object) -> None:
        if self.devices.detail is not None:
            self.devices.detail.flush()
        self.ctx.shutdown()
        super().closeEvent(event)  # type: ignore[arg-type]


def apply_application_style(app: QApplication) -> None:
    app.setStyle("Fusion")
    palette = QPalette()
    for role, color in (
        (QPalette.ColorRole.Window, theme.BG),
        (QPalette.ColorRole.WindowText, theme.TEXT),
        (QPalette.ColorRole.Base, "#121212"),
        (QPalette.ColorRole.AlternateBase, theme.PANEL),
        (QPalette.ColorRole.Text, theme.TEXT),
        (QPalette.ColorRole.Button, theme.RAISED),
        (QPalette.ColorRole.ButtonText, theme.TEXT),
        (QPalette.ColorRole.Highlight, theme.GREEN_DIM),
        (QPalette.ColorRole.HighlightedText, "#ffffff"),
        (QPalette.ColorRole.ToolTipBase, theme.RAISED),
        (QPalette.ColorRole.ToolTipText, theme.TEXT),
        (QPalette.ColorRole.PlaceholderText, theme.FAINT),
    ):
        palette.setColor(role, QColor(color))
    app.setPalette(palette)
    app.setFont(theme.font(14))


def create_window(provider: object | None = None, client: object | None = None, *, frameless: bool | None = None) -> SynapseWindow:
    if client is None:
        client = AppClient(provider, use_bus=False)  # type: ignore[arg-type]
    app = QApplication.instance()
    if isinstance(app, QApplication):
        apply_application_style(app)
    return SynapseWindow(client, frameless=frameless)


def run(argv: Sequence[str] | None, provider: object | None, client: object | None, demo: bool) -> int:
    arguments = list(sys.argv if argv is None else argv)
    if "--demo" in arguments:
        arguments.remove("--demo")
        demo = True
    demo = demo or os.environ.get("OPEN_SYNAPSE_DEMO") == "1"
    app = QApplication.instance() or QApplication(arguments)
    app.setApplicationName("open-synapse")
    app.setApplicationDisplayName("open-synapse")
    app.setDesktopFileName("open-synapse")
    if client is None:
        if demo:
            client = FakeClient()
        else:
            if provider is None:
                from ..cli import ApplicationDBusDeviceProvider

                provider = ApplicationDBusDeviceProvider()
            client = AppClient(provider)  # type: ignore[arg-type]
    apply_application_style(app)  # type: ignore[arg-type]
    window = SynapseWindow(client)
    if demo:
        window.setWindowTitle("open-synapse (demo)")
    window.show()
    return app.exec()


__all__ = ["MAIN_TABS", "SynapseWindow", "TopBar", "apply_application_style", "create_window", "run"]
