"""Razer Leviathan V2 X lighting through a local OpenRGB server.

:class:`OpenRgbSpeakerSource` watches the OpenRGB server and the USB bus and
exposes the one allowlisted speaker as a :class:`DiscoveredDevice` (and as a
hub snapshot). :class:`OpenRgbLightingBackend` writes lighting through it.

OpenRGB cannot read the speaker's lighting back and update packets get no
reply, so a failed write is invisible. Recovery therefore follows USB presence:
a power cycle gives the speaker a new USB device number, which forces a rescan
(see :class:`OpenRgbSpeakerSource`).
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import logging
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path

from .lighting import (
    EFFECT_TYPE_HARDWARE,
    EFFECTS,
    LightingCapabilities,
    LightingError,
    LightingTransportError,
)
from .openrazer import CAPABILITY_BRIGHTNESS, CAPABILITY_HARDWARE_LIGHTING, DiscoveredDevice
from .openrgb import (
    MODE_FLAG_BRIGHTNESS,
    MODE_FLAG_DIRECTION_LR,
    MODE_FLAG_MODE_SPECIFIC_COLOR,
    MODE_FLAG_RANDOM_COLOR,
    OpenRgbClient,
    OpenRgbError,
    OpenRgbListUnstableError,
    OrgbController,
    OrgbMode,
)

LOG = logging.getLogger(__name__)

OPENRGB_PATH_PREFIX = "/net/it247/OpenSynapse/openrgb/"
SPEAKER_NAME = "Razer Leviathan V2 X"
SPEAKER_VID = 0x1532
SPEAKER_PID = 0x054A

STATUS_OPENRGB_SERVER_DOWN = "The OpenRGB service is not running, so the speaker lighting is unavailable."
STATUS_OPENRGB_SPEAKER_NOT_DETECTED = "OpenRGB does not see the speaker yet; lighting is unavailable."
STATUS_OPENRGB_AMBIGUOUS = (
    "OpenRGB reports more than one Leviathan V2 X, so the speaker lighting is disabled."
)

_COLOR_MODE_MODE_SPECIFIC = 2
_COLOR_MODE_RANDOM = 3
_HID_LOCATION = re.compile(r"^HID: /dev/(hidraw[0-9]+)$")
_HID_ID = re.compile(r"^HID_ID=([0-9A-Fa-f]+):([0-9A-Fa-f]+):([0-9A-Fa-f]+)$", re.MULTILINE)
_USB_BUS = 3
_UNSET = object()


def hidraw_usb_ids(location: str, sysfs_root: Path = Path("/sys")) -> tuple[int, int] | None:
    """Return ``(vid, pid)`` of the USB device behind an OpenRGB ``HID: /dev/hidrawN`` location."""

    match = _HID_LOCATION.match(location)
    if match is None:
        return None
    try:
        text = (sysfs_root / "class" / "hidraw" / match.group(1) / "device" / "uevent").read_text()
    except (OSError, UnicodeError):
        return None
    found = _HID_ID.search(text)
    if found is None:
        return None
    bus, vid, pid = (int(group, 16) for group in found.groups())
    return (vid, pid) if bus == _USB_BUS else None


def find_usb_device(
    vid: int, pid: int, sysfs_root: Path = Path("/sys")
) -> tuple[int, int] | None:
    """Return ``(bus number, device number)`` of the first USB device with this id."""

    devices = sysfs_root / "bus" / "usb" / "devices"
    try:
        names = sorted(entry.name for entry in devices.iterdir() if ":" not in entry.name)
    except OSError:
        return None
    for name in names:
        directory = devices / name
        try:
            if (
                int((directory / "idVendor").read_text().strip(), 16) == vid
                and int((directory / "idProduct").read_text().strip(), 16) == pid
            ):
                return (
                    int((directory / "busnum").read_text().strip()),
                    int((directory / "devnum").read_text().strip()),
                )
        except (OSError, ValueError):
            continue
    return None


def scale_brightness(percent: int, low: int, high: int) -> int:
    """Map 0..100 onto ``low..high``, rounding halves up."""

    return low + (percent * (high - low) * 2 + 100) // 200


def brightness_percent(value: int, low: int, high: int) -> int | None:
    """Inverse of :func:`scale_brightness`: ``low..high`` onto 0..100, halves rounding up.

    ``None`` when the range is a single value (nothing to scale against).
    """

    span = high - low
    if span <= 0:
        return None
    return max(0, min(100, ((value - low) * 200 + span) // (span * 2)))


def _brightness_writable(mode: OrgbMode) -> bool:
    return bool(mode.flags & MODE_FLAG_BRIGHTNESS) and mode.brightness_max > mode.brightness_min


def _mode_for_effect(controller: OrgbController, effect_id: str) -> OrgbMode | None:
    """The advertised mode that implements ``effect_id``, if its flags allow it."""

    by_name = {mode.name.lower(): mode for mode in controller.modes}

    def colored(name: str, count: int) -> OrgbMode | None:
        mode = by_name.get(name)
        if (
            mode is not None
            and mode.flags & MODE_FLAG_MODE_SPECIFIC_COLOR
            and mode.colors_min <= count <= mode.colors_max
        ):
            return mode
        return None

    if effect_id == "static":
        return colored("static", 1)
    if effect_id == "breathing_single":
        return colored("breathing", 1)
    if effect_id == "breathing_dual":
        return colored("breathing", 2)
    if effect_id == "breathing_random":
        mode = by_name.get("breathing")
        return mode if mode is not None and mode.flags & MODE_FLAG_RANDOM_COLOR else None
    if effect_id == "spectrum":
        return by_name.get("spectrum cycle")
    if effect_id == "wave":
        mode = by_name.get("wave")
        return mode if mode is not None and mode.flags & MODE_FLAG_DIRECTION_LR else None
    if effect_id == "none":
        return by_name.get("off")
    return None


def _rgb(color: object) -> tuple[int, int, int]:
    assert isinstance(color, Mapping)
    return (int(color["red"]), int(color["green"]), int(color["blue"]))


def _build_mode(
    mode: OrgbMode, effect: Mapping[str, object], brightness: int | None
) -> OrgbMode:
    """The mode packet payload for a validated hardware effect."""

    effect_id = effect["effect"]
    changes: dict[str, object] = {}
    if effect_id in ("static", "breathing_single"):
        changes = {"colors": (_rgb(effect["color"]),), "color_mode": _COLOR_MODE_MODE_SPECIFIC}
    elif effect_id == "breathing_dual":
        changes = {
            "colors": (_rgb(effect["color"]), _rgb(effect["secondary_color"])),
            "color_mode": _COLOR_MODE_MODE_SPECIFIC,
        }
    elif effect_id == "breathing_random":
        changes = {"color_mode": _COLOR_MODE_RANDOM}
    elif effect_id == "wave":
        changes = {"direction": 1 if effect["direction"] == "right" else 0}
    return _with_brightness(dataclasses.replace(mode, **changes), brightness)


def _with_brightness(mode: OrgbMode, brightness: int | None) -> OrgbMode:
    if brightness is None or not _brightness_writable(mode):
        return mode
    return dataclasses.replace(
        mode, brightness=scale_brightness(brightness, mode.brightness_min, mode.brightness_max)
    )


class OpenRgbSpeakerSource:
    """Tracks the allowlisted speaker on the OpenRGB server and recovers from power cycles.

    A background task polls every ``poll_interval`` seconds: it lists the
    controllers (exposing only the one that resolves through sysfs to USB
    1532:054A) and watches USB presence keyed on (bus, device number). A USB
    state change seen on two consecutive polls requests a rescan, even while
    OpenRGB's list still shows the old entry; USB present while the list stays
    without the speaker for ``settle`` seconds requests one repair rescan. A
    rescan is never requested while the previous one is still awaiting its
    ``DEVICE_LIST_UPDATED`` (or ``settle`` seconds), nor within ``rescan_gap``
    seconds of the previous one. A rescan empties :attr:`current_devices`, so
    the speaker re-enters as a new device and saved lighting is re-applied.

    An empty list or a list that keeps changing is retried on later polls, never
    taken for "speaker absent" on a single occurrence.
    """

    def __init__(
        self,
        client: OpenRgbClient,
        *,
        usb_state: Callable[[], tuple[int, int] | None],
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        poll_interval: float = 5.0,
        rescan_gap: float = 10.0,
        settle: float = 15.0,
        sysfs_root: Path = Path("/sys"),
    ) -> None:
        self._client = client
        self._usb_state = usb_state
        self._clock = clock
        self._sleep = sleep
        self._poll_interval = poll_interval
        self._rescan_gap = rescan_gap
        self._settle = settle
        self._sysfs_root = sysfs_root
        self._exposed: tuple[tuple[DiscoveredDevice, OrgbController], ...] = ()
        self._status: str | None = STATUS_OPENRGB_SPEAKER_NOT_DETECTED
        self._down = False
        self._empty_streak = 0
        self._stale = False  # the last list answer was empty or churning: indices are untrustworthy
        self._repair_tried = False
        self._baseline: object = _UNSET  # the USB state the server's list corresponds to
        self._pending: tuple[int, int] | None = None
        self._pending_count = 0
        self._last_rescan: float | None = None
        self._awaiting_since: float | None = None  # a rescan is in flight
        self._stable_since: float | None = None
        self._task: asyncio.Task[None] | None = None
        self._closed = False
        client.add_list_changed_listener(self._list_changed)

    @property
    def current_devices(self) -> tuple[DiscoveredDevice, ...]:
        return tuple(device for device, _ in self._exposed)

    @property
    def status(self) -> str | None:
        """Why the speaker is unavailable, or ``None`` when it is available."""

        return self._status

    def snapshots(self) -> Sequence[Mapping[str, object]]:
        return [
            {
                "path": device.object_path,
                "name": device.name,
                "vid": device.usb_vid,
                "pid": device.usb_pid,
                "serial": device.serial,
                "firmware": device.firmware,
                "capabilities": sorted(device.capabilities),
            }
            for device in self.current_devices
        ]

    def controller_for(self, object_path: str) -> OrgbController | None:
        if self._stale:
            return None
        for device, controller in self._exposed:
            if device.object_path == object_path:
                return controller
        return None

    async def start(self) -> None:
        if self._task is None and not self._closed:
            self._task = asyncio.ensure_future(self._run())

    async def close(self) -> None:
        self._closed = True
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await self._client.close()

    async def _run(self) -> None:
        while True:
            try:
                await self.poll()
            except asyncio.CancelledError:
                raise
            except Exception:  # the watcher must outlive any single bad poll
                LOG.exception("OpenRGB speaker poll failed")
            await self._sleep(self._poll_interval)

    def _list_changed(self) -> None:
        # Every controller index is void after a list update: the speaker leaves
        # and is exposed again, with its current index, by the next poll.
        self._awaiting_since = None
        if self._down:
            return
        self._exposed = ()
        self._status = STATUS_OPENRGB_SPEAKER_NOT_DETECTED
        self._stable_since = self._clock()

    async def poll(self) -> None:
        """One watcher step: refresh the controller list, then decide on a rescan."""

        now = self._clock()
        usb = self._usb_state()
        if self._stable_since is None:
            self._stable_since = now
        if self._baseline is _UNSET:
            self._baseline = usb
        awaiting = self._awaiting_since is not None
        if awaiting and now - self._awaiting_since >= self._settle:  # type: ignore[operator]
            self._awaiting_since = None
            awaiting = False
        if not awaiting:
            await self._refresh(now, usb)
        if self._down:
            return
        confirmed = self._observe_usb(usb)
        if confirmed and usb is None:
            self._set_baseline(None)  # power-off: nothing to rescan until it returns
            self._pending, self._pending_count = None, 0
            return
        if self._awaiting_since is not None or not self._gap_elapsed(now):
            return
        if confirmed:
            await self._rescan(now, usb)
        elif (
            usb is not None
            and not self._exposed
            and self._status == STATUS_OPENRGB_SPEAKER_NOT_DETECTED
            and not self._repair_tried
            and now - self._stable_since >= self._settle
        ):
            self._repair_tried = True
            LOG.info("speaker is on USB but OpenRGB does not list it; rescanning")
            await self._rescan(now, usb)

    def _gap_elapsed(self, now: float) -> bool:
        return self._last_rescan is None or now - self._last_rescan >= self._rescan_gap

    def _observe_usb(self, usb: tuple[int, int] | None) -> bool:
        if usb == self._baseline:
            self._pending, self._pending_count = None, 0
            return False
        if usb == self._pending and self._pending_count:
            self._pending_count += 1
        else:
            self._pending, self._pending_count = usb, 1
        return self._pending_count >= 2

    async def _rescan(self, now: float, usb: tuple[int, int] | None) -> None:
        self._last_rescan = now
        self._awaiting_since = now
        self._set_baseline(usb)
        self._pending, self._pending_count = None, 0
        self._stable_since = now
        self._exposed = ()
        self._status = STATUS_OPENRGB_SPEAKER_NOT_DETECTED
        try:
            await self._client.rescan()
        except OpenRgbError as error:
            LOG.warning("OpenRGB rescan failed: %s", error)
            self._awaiting_since = None
            self._set_down()

    def _set_baseline(self, usb: tuple[int, int] | None) -> None:
        if usb != self._baseline:
            self._repair_tried = False
        self._baseline = usb

    def _set_down(self) -> None:
        self._down = True
        self._exposed = ()
        self._status = STATUS_OPENRGB_SERVER_DOWN

    async def _refresh(self, now: float, usb: tuple[int, int] | None) -> None:
        try:
            controllers = await self._client.list_controllers()
        except OpenRgbListUnstableError:
            self._stale = True  # detection is still churning: retry on the next poll
            return
        except OpenRgbError as error:
            if not self._down:
                LOG.warning("OpenRGB server unavailable: %s", error)
            self._set_down()
            return
        if self._down:
            self._down = False
            self._set_baseline(usb)
            self._repair_tried = False
            self._stable_since = now
        if not controllers:
            self._empty_streak += 1
            if self._exposed and self._empty_streak < 2:
                self._stale = True
                return  # one empty answer may just be detection running late
        else:
            self._empty_streak = 0
        self._stale = False
        matches = [
            controller
            for controller in controllers
            if hidraw_usb_ids(controller.location, self._sysfs_root) == (SPEAKER_VID, SPEAKER_PID)
        ]
        before = self.current_devices
        if len(matches) == 1:
            self._exposed = ((_speaker_device(matches[0]), matches[0]),)
            self._status = None
            self._repair_tried = False
        else:
            self._exposed = ()
            self._status = STATUS_OPENRGB_AMBIGUOUS if matches else STATUS_OPENRGB_SPEAKER_NOT_DETECTED
        if self.current_devices != before:
            self._stable_since = now


def _speaker_device(controller: OrgbController) -> DiscoveredDevice:
    digest = hashlib.sha256((controller.serial or "leviathan").encode()).hexdigest()[:16]
    return DiscoveredDevice(
        object_path=OPENRGB_PATH_PREFIX + digest,
        name=SPEAKER_NAME,
        usb_vid=SPEAKER_VID,
        usb_pid=SPEAKER_PID,
        serial=controller.serial.strip() or "Not reported",
        firmware=controller.version.strip() or "Not reported",
        device_type="speaker",
        capabilities=frozenset({CAPABILITY_HARDWARE_LIGHTING, CAPABILITY_BRIGHTNESS}),
    )


class OpenRgbLightingBackend:
    """Lighting for the speaker through OpenRGB.

    OpenRGB cannot read the speaker's lighting back, so :meth:`read_effect` returns the last effect this backend applied (``None`` before the first write, and again after :meth:`forget`). :meth:`read_brightness` returns the last brightness applied and, before that, the brightness OpenRGB reports for the controller's active mode (else its first mode with a brightness range) as a percent: OpenRGB's reported state, not a hardware read-back.
    Brightness travels inside every mode packet, so each write carries the remembered brightness.
    """

    def __init__(self, client: OpenRgbClient, source: OpenRgbSpeakerSource) -> None:
        self._client = client
        self._source = source
        self._effects: dict[str, dict[str, object]] = {}
        self._brightness: dict[str, int] = {}
        self._modes: dict[str, OrgbMode] = {}

    def owns(self, device: DiscoveredDevice) -> bool:
        return device.object_path.startswith(OPENRGB_PATH_PREFIX)

    def forget(self, object_path: str) -> None:
        self._effects.pop(object_path, None)
        self._brightness.pop(object_path, None)
        self._modes.pop(object_path, None)

    async def capabilities(self, device: DiscoveredDevice) -> LightingCapabilities:
        controller = self._controller(device)
        effects = tuple(
            spec.id for spec in EFFECTS if _mode_for_effect(controller, spec.id) is not None
        )
        brightness = any(_brightness_writable(mode) for mode in controller.modes)
        return LightingCapabilities(effects=effects, brightness=brightness)

    async def prepare_write(self) -> None:
        return None

    async def apply_effect(
        self,
        device: DiscoveredDevice,
        capabilities: LightingCapabilities,
        effect: dict[str, object],
    ) -> None:
        path = device.object_path
        controller = self._controller(device)
        if effect.get("type") != EFFECT_TYPE_HARDWARE:
            raise LightingError(f"{path} supports hardware effects only")
        mode = _mode_for_effect(controller, str(effect["effect"]))
        if mode is None:
            raise LightingError(f"{path} does not support effect {effect['effect']!r}")
        payload = _build_mode(mode, effect, self._brightness.get(path))
        await self._send(controller, payload)
        self._modes[path] = payload
        self._effects[path] = dict(effect)

    async def apply_brightness(
        self, device: DiscoveredDevice, capabilities: LightingCapabilities, brightness: int
    ) -> None:
        path = device.object_path
        controller = self._controller(device)
        # Until an effect was sent in this process only remember the brightness: OpenRGB's
        # active mode (Direct on the real controller) is not one the app offers and may be dark.
        base = self._modes.get(path)
        if base is None or not _brightness_writable(base):
            self._brightness[path] = brightness
            return
        payload = _with_brightness(base, brightness)
        await self._send(controller, payload)
        self._brightness[path] = brightness
        self._modes[path] = payload

    async def read_effect(
        self, device: DiscoveredDevice, capabilities: LightingCapabilities
    ) -> dict[str, object] | None:
        effect = self._effects.get(device.object_path)
        return dict(effect) if effect is not None else None

    async def read_brightness(
        self, device: DiscoveredDevice, capabilities: LightingCapabilities
    ) -> int | None:
        remembered = self._brightness.get(device.object_path)
        if remembered is not None:
            return remembered
        controller = self._source.controller_for(device.object_path)
        if controller is None:
            return None
        mode = (
            controller.modes[controller.active_mode]
            if 0 <= controller.active_mode < len(controller.modes)
            else None
        )
        if mode is None or not mode.flags & MODE_FLAG_BRIGHTNESS:
            mode = next((m for m in controller.modes if m.flags & MODE_FLAG_BRIGHTNESS), None)
        if mode is None:
            return None
        return brightness_percent(mode.brightness, mode.brightness_min, mode.brightness_max)

    def _controller(self, device: DiscoveredDevice) -> OrgbController:
        controller = self._source.controller_for(device.object_path)
        if controller is None:
            raise LightingError(f"{device.object_path} is not available through OpenRGB")
        return controller

    async def _send(self, controller: OrgbController, mode: OrgbMode) -> None:
        try:
            await self._client.update_mode(controller.index, mode)
        except OpenRgbError as error:
            raise LightingTransportError(f"OpenRGB write failed: {error}") from error
