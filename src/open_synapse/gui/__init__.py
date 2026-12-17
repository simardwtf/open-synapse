"""Synapse-style Qt desktop application for open-synapse.

Importing this package does not import PySide6; the pure page-state helpers
stay usable without the optional GUI dependency.  Qt is loaded when a window
is created or :func:`main` runs.
"""

from __future__ import annotations

from collections.abc import Sequence

from ..client import DeviceProvider
from .state import (
    BatteryState,
    CapabilitySection,
    Detail,
    DevicePageState,
    DpiState,
    GuiDependencyError,
    PerformanceState,
    PollingRateState,
    _ImportSourcesState,
    device_kind,
    device_page_state,
)


def _require_qt() -> None:
    try:
        import PySide6.QtWidgets  # noqa: F401
    except ModuleNotFoundError as error:
        if error.name == "PySide6" or (error.name or "").startswith("PySide6."):
            raise GuiDependencyError(
                "open-synapse GUI requires PySide6. Install it with 'pip install PySide6'."
            ) from error
        raise


class OpenRazerWindow:
    """Lazy public Qt window factory.

    ``OpenRazerWindow(provider)`` shows device controls only (no daemon bus
    connection); pass ``client=`` (an ``AppClient`` or ``FakeClient``) for the
    full application.  A ``QApplication`` must already exist.
    """

    def __new__(cls, provider: DeviceProvider | None = None, client: object | None = None) -> object:
        _require_qt()
        from .window import create_window

        return create_window(provider, client)


def main(
    argv: Sequence[str] | None = None,
    provider: DeviceProvider | None = None,
    client: object | None = None,
    demo: bool = False,
) -> int:
    """Launch the application.

    ``demo=True``, a ``--demo`` argument or ``OPEN_SYNAPSE_DEMO=1`` uses the
    in-memory :class:`open_synapse.client.FakeClient` instead of the daemon.
    """

    try:
        _require_qt()
    except GuiDependencyError as error:
        raise SystemExit(str(error)) from error
    from .window import run

    return run(argv, provider, client, demo)


__all__ = [
    "BatteryState",
    "CapabilitySection",
    "Detail",
    "DevicePageState",
    "DeviceProvider",
    "DpiState",
    "GuiDependencyError",
    "OpenRazerWindow",
    "PerformanceState",
    "PollingRateState",
    "_ImportSourcesState",
    "device_kind",
    "device_page_state",
    "main",
]
