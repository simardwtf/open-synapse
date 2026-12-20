"""Shared application context: async worker loop, client state and signals."""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import Awaitable, Callable, Mapping
from concurrent.futures import Future
from threading import Thread

import shiboken6
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QWidget

from ..client import (
    BACKEND_INPUT,
    BACKEND_PROFILES,
    EVENT_LIGHTING_CHANGED,
    EVENT_PROFILE_CHANGED,
    EVENT_RECORDING_PROGRESS,
    EngineStatus,
    InputDevice,
    ProfileState,
)
from .state import DevicePageState, _error_text, device_page_state
from .widgets import ToastHost


class AsyncRunner(QObject):
    """Runs client coroutines on one background event loop.

    Results are marshalled back to the Qt thread through a queued signal and
    delivered to callbacks only while their owner widget is still alive.
    """

    _finished = Signal(int, object, object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._loop = asyncio.new_event_loop()
        self._thread = Thread(target=self._run, name="open-synapse-client", daemon=True)
        self._thread.start()
        self._closed = False
        self._tokens = itertools.count()
        self._pending: dict[int, tuple[QObject | None, Callable[[object], None] | None, Callable[[Exception], None] | None]] = {}
        self._finished.connect(self._dispatch)

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    @property
    def busy(self) -> bool:
        return bool(self._pending)

    def submit(
        self,
        coroutine: Awaitable[object],
        on_ok: Callable[[object], None] | None = None,
        on_error: Callable[[Exception], None] | None = None,
        owner: QObject | None = None,
    ) -> None:
        if self._closed:
            close = getattr(coroutine, "close", None)
            if callable(close):
                close()
            return
        token = next(self._tokens)
        self._pending[token] = (owner, on_ok, on_error)
        future = asyncio.run_coroutine_threadsafe(coroutine, self._loop)  # type: ignore[arg-type]
        future.add_done_callback(lambda done, key=token: self._complete(key, done))

    def _complete(self, token: int, future: Future[object]) -> None:
        if future.cancelled():
            self._finished.emit(token, None, asyncio.CancelledError())
            return
        error = future.exception()
        self._finished.emit(token, None if error is not None else future.result(), error)

    def _dispatch(self, token: int, result: object, error: object) -> None:
        owner, on_ok, on_error = self._pending.pop(token, (None, None, None))
        if owner is not None and not shiboken6.isValid(owner):
            return
        if isinstance(error, BaseException):
            if isinstance(error, Exception) and on_error is not None:
                on_error(error)
            return
        if on_ok is not None:
            on_ok(result)

    def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True

        async def drain() -> None:
            current = asyncio.current_task()
            tasks = [task for task in asyncio.all_tasks() if task is not current]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        if self._loop.is_running():
            future = asyncio.run_coroutine_threadsafe(drain(), self._loop)
            try:
                future.result(timeout=2)
            except TimeoutError:
                future.cancel()
            self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=2)
        if not self._loop.is_running():
            self._loop.close()


class AppContext(QObject):
    """Single source of truth shared by every page of the window."""

    devicesChanged = Signal()
    devicesFailed = Signal(str)
    profileStateChanged = Signal()
    inputChanged = Signal()
    backendsChanged = Signal()
    lightingChanged = Signal(str)
    recordingProgress = Signal(object)
    _remoteProfileChanged = Signal()
    _remoteLightingChanged = Signal(str)
    _remoteRecordingProgress = Signal(object)

    def __init__(self, client: object, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.client = client
        self.runner = AsyncRunner(self)
        self.toasts: ToastHost | None = None
        self.connected = False
        self.devices: tuple[tuple[DevicePageState, Mapping[str, object]], ...] = ()
        self.devices_error: str | None = None
        self.devices_loaded = False
        self.profile_state: ProfileState | None = None
        self.input_devices: tuple[InputDevice, ...] = ()
        self.engine: EngineStatus | None = None
        self._refreshing_devices = False
        self._force_queued = False
        self._device_refresh_queued = False
        subscribe = getattr(client, "subscribe")
        # Client callbacks fire on the worker loop thread; hop to the Qt thread
        # through queued signals bound to this QObject before anything else.
        self._remoteLightingChanged.connect(self._relay_lighting)
        self._remoteRecordingProgress.connect(self._relay_recording)
        subscribe(EVENT_LIGHTING_CHANGED, lambda path: self._remoteLightingChanged.emit(str(path)))
        self._remoteProfileChanged.connect(self.refresh_profiles)
        subscribe(EVENT_PROFILE_CHANGED, lambda: self._remoteProfileChanged.emit())
        subscribe(EVENT_RECORDING_PROGRESS, lambda events: self._remoteRecordingProgress.emit(events))

    def _relay_lighting(self, path: str) -> None:
        self.lightingChanged.emit(path)

    def _relay_recording(self, events: object) -> None:
        self.recordingProgress.emit(events)

    # -- convenience ------------------------------------------------------

    @property
    def available(self) -> frozenset[str]:
        return frozenset(getattr(self.client, "available", frozenset()))

    @property
    def connection_error(self) -> str | None:
        return getattr(self.client, "connection_error", None)

    def has(self, backend: str) -> bool:
        return backend in self.available

    def toast(self, text: str, kind: str = "success") -> None:
        if self.toasts is not None:
            self.toasts.show(text, kind)

    def call(
        self,
        coroutine: Awaitable[object],
        on_ok: Callable[[object], None] | None = None,
        *,
        owner: QWidget | None = None,
        success: str | None = None,
        on_error: Callable[[Exception], None] | None = None,
    ) -> None:
        """Run ``coroutine`` on the client loop; errors become toasts by default."""

        def done(result: object) -> None:
            if success:
                self.toast(success, "success")
            if on_ok is not None:
                on_ok(result)

        def failed(error: Exception) -> None:
            if on_error is not None:
                on_error(error)
            else:
                self.toast(_error_text(error), "error")

        self.runner.submit(coroutine, done, failed, owner)

    # -- loading --------------------------------------------------------------

    def start(self) -> None:
        def connected(_result: object) -> None:
            self.connected = True
            self.backendsChanged.emit()
            self.refresh_devices()
            self.refresh_profiles()
            self.refresh_input()

        self.call(self.client.connect(), connected)  # type: ignore[attr-defined]

    def reconnect(self) -> None:
        self.start()

    def refresh_devices(self, force: bool = False) -> None:
        """Reload the device list; ``force`` also asks the daemon to rediscover camera and audio."""

        if self._refreshing_devices:
            self._device_refresh_queued = True
            self._force_queued = self._force_queued or force
            return
        self._refreshing_devices = True

        def loaded(result: object) -> None:
            devices = tuple(item for item in result if isinstance(item, Mapping))  # type: ignore[union-attr]
            self.devices = tuple((device_page_state(item), item) for item in devices)
            self.devices_error = None
            self.devices_loaded = True
            self._finish_device_refresh()
            self.devicesChanged.emit()

        def failed(error: Exception) -> None:
            self.devices_error = (
                f"Unable to refresh devices: {_error_text(error)}. Check that the open-synapse daemon is available."
            )
            self.devices_loaded = True
            self._finish_device_refresh()
            self.devicesFailed.emit(self.devices_error)

        fetch = getattr(self.client, "refresh_devices", None) if force else None
        if not callable(fetch):
            fetch = self.client.list_devices  # type: ignore[attr-defined]
        self.call(fetch(), loaded, on_error=failed)

    def _finish_device_refresh(self) -> None:
        self._refreshing_devices = False
        if self._device_refresh_queued:
            self._device_refresh_queued = False
            force, self._force_queued = self._force_queued, False
            self.refresh_devices(force)

    def refresh_profiles(self) -> None:
        if not self.has(BACKEND_PROFILES):
            self.profile_state = None
            self.profileStateChanged.emit()
            return

        def loaded(result: object) -> None:
            self.profile_state = result  # type: ignore[assignment]
            self.profileStateChanged.emit()

        self.call(self.client.get_state(), loaded)  # type: ignore[attr-defined]

    def refresh_input(self) -> None:
        if not self.has(BACKEND_INPUT):
            self.input_devices = ()
            self.engine = None
            self.inputChanged.emit()
            return

        def devices_loaded(result: object) -> None:
            self.input_devices = tuple(result)  # type: ignore[arg-type]
            self.inputChanged.emit()

        def engine_loaded(result: object) -> None:
            self.engine = result  # type: ignore[assignment]
            self.inputChanged.emit()

        self.call(self.client.list_input_devices(), devices_loaded)  # type: ignore[attr-defined]
        self.call(self.client.get_engine_status(), engine_loaded)  # type: ignore[attr-defined]

    def device(self, path: str) -> tuple[DevicePageState, Mapping[str, object]] | None:
        for state, raw in self.devices:
            if state.path == path:
                return state, raw
        return None

    def input_devices_for(self, state: DevicePageState) -> tuple[InputDevice, ...]:
        """Input devices belonging to an OpenRazer device (path, then USB id, then kind)."""

        by_path = tuple(device for device in self.input_devices if device.device_path and device.device_path == state.path)
        if by_path:
            return by_path
        if state.usb_id is not None:
            by_id = tuple(device for device in self.input_devices if device.usb_id == state.usb_id)
            if by_id:
                return by_id
        by_kind = tuple(device for device in self.input_devices if device.kind == state.kind and not device.device_path)
        return by_kind

    def shutdown(self) -> None:
        if self.runner._closed:
            return
        close = getattr(self.client, "close", None)
        if callable(close):
            future = asyncio.run_coroutine_threadsafe(close(), self.runner._loop)
            try:
                future.result(timeout=2)
            except TimeoutError:
                future.cancel()
        self.runner.shutdown()


__all__ = ["AppContext", "AsyncRunner"]
