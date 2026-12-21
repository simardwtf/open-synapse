"""Kiyo Pro discovery and validated camera controls.

Only the Razer Kiyo Pro (USB ``1532:0e05``) is handled. A camera is matched by
its exact USB identity *and* by its video-capture capability as reported by
udev, never by ``/dev/videoN`` numbering: the Kiyo exposes a second, metadata
only V4L node that must not produce a second camera.

Control listing and writes go through one pinned CameraCtrls helper
(``cameractrls.py`` from github.com/soyersoyer/cameractrls, release v0.6.10,
LGPL-3.0-or-later). The helper is not vendored and never downloaded by the
app; it is located at a configurable path and refused unless its SHA-256
matches :data:`HELPER_SHA256`. It is run with an argument list (no shell), a
hard timeout, bounded output and an allowlist of control identifiers.

The helper logs failed ioctls and still exits 0, so a write only counts as
successful when the process exits 0 *and* produced no output at all.
Standard V4L2 controls are verified by a hardware readback after the write;
the Kiyo vendor controls cannot be read back, so their value is reported as
``last_applied`` after a successful command and ``unknown`` otherwise.
Nothing here streams video, saves to camera NVRAM or changes a default.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import stat
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

LOG = logging.getLogger(__name__)

KIYO_VENDOR_ID = "1532"
KIYO_PRODUCT_ID = "0e05"

HELPER_VERSION = "v0.6.10"
# SHA-256 of cameractrls.py at the v0.6.10 tag (commit d2770572513ed38b52e9eb72c8d0466aa53045a3).
HELPER_SHA256 = "5c0b899b4fe32229c9e6e58fe1132cce8b84660aed073a6fb1728e1675da68b6"
HELPER_SCRIPT = "cameractrls.py"
_HELPER_MAX_BYTES = 4 * 1024 * 1024

LIST_TIMEOUT = 10.0
SET_TIMEOUT = 10.0
UDEV_TIMEOUT = 5.0
MAX_OUTPUT_BYTES = 256 * 1024

SOURCE_LIVE = "live"
SOURCE_LAST_APPLIED = "last_applied"
SOURCE_UNKNOWN = "unknown"

TYPE_INTEGER = "integer"
TYPE_BOOLEAN = "boolean"
TYPE_MENU = "menu"

ERR_UNKNOWN_DEVICE = "unknown_device"
ERR_UNKNOWN_CONTROL = "unknown_control"
ERR_INVALID_VALUE = "invalid_value"
ERR_READ_ONLY = "read_only"
ERR_INACTIVE = "inactive"
ERR_HELPER_MISSING = "helper_missing"
ERR_BUSY = "busy"
ERR_PERMISSION = "permission_denied"
ERR_DISCONNECTED = "disconnected"
ERR_TIMEOUT = "timeout"
ERR_FAILED = "failed"

_SAFE_TOKEN = re.compile(r"^[A-Za-z0-9_.+-]{1,64}$")
_DEVNAME = re.compile(r"^/dev/video[0-9]+$")
_BY_ID = re.compile(r"^/dev/v4l/by-id/[A-Za-z0-9_.:+-]+$")
_SYSFS_NODE = re.compile(r"^video[0-9]+$")


class CameraError(Exception):
    """Camera-scoped failure; ``code`` is one of the ``ERR_*`` constants."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class CameraValidationError(CameraError, ValueError):
    """The request was rejected before any command ran."""


@dataclass(frozen=True, slots=True)
class CameraControl:
    id: str
    label: str
    type: str
    value: int | bool | str | None = None
    default: int | bool | str | None = None
    min: int | None = None
    max: int | None = None
    step: int | None = None
    choices: tuple[str, ...] = ()
    read_only: bool = False
    inactive: bool = False
    value_source: str = SOURCE_UNKNOWN


@dataclass(frozen=True, slots=True)
class VideoNode:
    """One V4L video node as reported by udev."""

    sys_name: str
    dev_name: str
    links: tuple[str, ...]
    vendor_id: str
    product_id: str
    capabilities: frozenset[str]
    product_name: str
    generation: str = ""
    """Changes when the device is re-enumerated (udev ``USEC_INITIALIZED``)."""


@dataclass(frozen=True, slots=True)
class HelperResult:
    returncode: int
    stdout: str
    stderr: str


class RunnerTimeout(Exception):
    pass


class RunnerOverflow(Exception):
    pass


Runner = Callable[[Sequence[str], float], Awaitable[HelperResult]]
"""Runs an argument list with a hard timeout; raises Runner* or OSError."""


class VideoSystem(Protocol):
    async def list_nodes(self) -> Sequence[VideoNode]: ...


# ---------------------------------------------------------------------------
# Subprocess runner


async def _read_bounded(
    stream: asyncio.StreamReader, limit: int, on_overflow: Callable[[], None]
) -> bytes:
    """Collect up to ``limit`` bytes; keep draining (discarding) so the pipe closes."""
    data = bytearray()
    overflowed = False
    while True:
        chunk = await stream.read(65536)
        if not chunk:
            break
        if overflowed:
            continue
        data += chunk
        if len(data) > limit:
            overflowed = True
            data.clear()
            on_overflow()
    if overflowed:
        raise RunnerOverflow(f"output exceeded {limit} bytes")
    return bytes(data)


async def run_subprocess(argv: Sequence[str], timeout: float) -> HelperResult:
    """Run ``argv`` without a shell, with a hard deadline and bounded output."""
    env = {
        "PATH": "/usr/bin:/bin",
        "LC_ALL": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    assert proc.stdout is not None and proc.stderr is not None

    async def collect() -> tuple[bytes, bytes, int]:
        out, err = await asyncio.gather(
            _read_bounded(proc.stdout, MAX_OUTPUT_BYTES, lambda: _kill(proc)),
            _read_bounded(proc.stderr, MAX_OUTPUT_BYTES, lambda: _kill(proc)),
        )
        return out, err, await proc.wait()

    try:
        out, err, code = await asyncio.wait_for(collect(), timeout)
    except asyncio.TimeoutError as exc:
        _kill(proc)
        await proc.wait()
        raise RunnerTimeout(f"timed out after {timeout:g}s") from exc
    except RunnerOverflow:
        await proc.wait()
        raise
    except BaseException:
        _kill(proc)
        await proc.wait()
        raise
    return HelperResult(
        code, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")
    )


def _kill(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass


# ---------------------------------------------------------------------------
# udev / sysfs discovery (read-only)


def parse_udev_properties(text: str) -> dict[str, str]:
    props: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            props[key] = value
    return props


def node_from_properties(sys_name: str, props: Mapping[str, str]) -> VideoNode | None:
    dev_name = props.get("DEVNAME", "")
    if not _DEVNAME.match(dev_name):
        return None
    caps = frozenset(c for c in props.get("ID_V4L_CAPABILITIES", "").split(":") if c)
    return VideoNode(
        sys_name=sys_name,
        dev_name=dev_name,
        links=tuple(props.get("DEVLINKS", "").split()),
        vendor_id=props.get("ID_VENDOR_ID", "").lower(),
        product_id=props.get("ID_MODEL_ID", "").lower(),
        capabilities=caps,
        product_name=props.get("ID_V4L_PRODUCT", ""),
        generation=props.get("USEC_INITIALIZED", ""),
    )


class UdevVideoSystem:
    """Lists V4L nodes from sysfs and ``udevadm info``; opens no device."""

    def __init__(
        self,
        runner: Runner = run_subprocess,
        sysfs_root: str | os.PathLike[str] = "/sys/class/video4linux",
        udevadm: str = "/usr/bin/udevadm",
    ) -> None:
        self._runner = runner
        self._sysfs_root = Path(sysfs_root)
        self._udevadm = udevadm

    async def list_nodes(self) -> Sequence[VideoNode]:
        try:
            names = sorted(
                n for n in os.listdir(self._sysfs_root) if _SYSFS_NODE.match(n)
            )
        except OSError:
            return ()
        results = await asyncio.gather(*(self._query(n) for n in names))
        return tuple(n for n in results if n is not None)

    async def _query(self, name: str) -> VideoNode | None:
        argv = (
            self._udevadm,
            "info",
            "--query=property",
            f"--path=/sys/class/video4linux/{name}",
        )
        try:
            result = await self._runner(argv, UDEV_TIMEOUT)
        except (RunnerTimeout, RunnerOverflow, OSError) as exc:
            LOG.warning("udev query for %s failed: %s", name, exc)
            return None
        if result.returncode != 0:
            return None
        return node_from_properties(name, parse_udev_properties(result.stdout))


# ---------------------------------------------------------------------------
# Helper output parsing

_LINE = re.compile(
    r"^ (?P<id>[a-z0-9_]+)(?: = (?P<value>[^\t]*))?\t+\( (?P<body>.*) \)"
    r"(?P<flags>(?: \| [a-z]+)*)$"
)
_INT = r"(-?[0-9]+)"

# Standard V4L2 controls that may be shown and written. Capture-format
# controls (pixelformat/resolution/fps), presets and NVRAM saves are excluded.
STANDARD_CONTROL_IDS = frozenset(
    {
        "brightness",
        "contrast",
        "saturation",
        "hue",
        "gamma",
        "gain",
        "sharpness",
        "backlight_compensation",
        "white_balance_automatic",
        "white_balance_temperature",
        "power_line_frequency",
        "auto_exposure",
        "exposure_time_absolute",
        "exposure_dynamic_framerate",
        "focus_automatic_continuous",
        "focus_absolute",
        "zoom_absolute",
        "pan_absolute",
        "tilt_absolute",
    }
)


@dataclass(frozen=True, slots=True)
class _VendorSpec:
    label: str
    type: str
    choices: tuple[str, ...]


VENDOR_CONTROLS: Mapping[str, _VendorSpec] = {
    "kiyo_pro_hdr": _VendorSpec("HDR", TYPE_BOOLEAN, ("off", "on")),
    "kiyo_pro_hdr_mode": _VendorSpec("HDR mode", TYPE_MENU, ("bright", "dark")),
    "kiyo_pro_fov": _VendorSpec("Field of view", TYPE_MENU, ("narrow", "medium", "wide")),
    "kiyo_pro_af_mode": _VendorSpec("AF mode", TYPE_MENU, ("passive", "responsive")),
}


@dataclass(frozen=True, slots=True)
class _Listed:
    id: str
    type: str
    value: int | str | None
    default: int | str | None
    min: int | None
    max: int | None
    step: int | None
    choices: tuple[str, ...]
    read_only: bool
    inactive: bool


def _label(control_id: str) -> str:
    return control_id.replace("_", " ").capitalize()


def parse_control_list(text: str) -> dict[str, _Listed]:
    """Parse ``cameractrls.py --list`` output; unparseable lines are skipped."""
    listed: dict[str, _Listed] = {}
    for line in text.splitlines():
        m = _LINE.match(line)
        if m is None:
            continue
        cid = m["id"]
        if cid not in STANDARD_CONTROL_IDS and cid not in VENDOR_CONTROLS:
            continue
        flags = {f.strip() for f in m["flags"].split("|") if f.strip()}
        body = m["body"]
        raw_value = (m["value"] or "").strip()
        try:
            if "values:" in body:
                head, _, tail = body.partition("values:")
                choices = tuple(c.strip() for c in tail.split(",") if c.strip())
                if not choices or not all(_SAFE_TOKEN.match(c) for c in choices):
                    continue
                dm = re.search(r"default: (\S+)", head)
                listed[cid] = _Listed(
                    cid, TYPE_MENU,
                    raw_value if raw_value in choices else None,
                    dm[1] if dm and dm[1] in choices else None,
                    None, None, None, choices,
                    "readonly" in flags, "inactive" in flags,
                )
                continue
            mm = re.fullmatch(
                rf"default: {_INT} min: {_INT} max: {_INT}(?: step: {_INT})?", body
            )
            if mm is None:
                continue
            default, lo, hi = int(mm[1]), int(mm[2]), int(mm[3])
            step = int(mm[4]) if mm[4] else 1
            if step < 1 or lo > hi:
                continue
            value = int(raw_value)
        except ValueError:
            continue
        ctype = TYPE_BOOLEAN if (lo, hi, step) == (0, 1, 1) else TYPE_INTEGER
        listed[cid] = _Listed(
            cid, ctype, value, default, lo, hi, step, (),
            "readonly" in flags, "inactive" in flags,
        )
    return listed


def classify_failure(text: str) -> tuple[str, str]:
    """Map helper/ioctl output to a camera-scoped error code and message."""
    low = text.lower()
    first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    detail = f": {first[:200]}" if first else ""
    if "permission denied" in low or "errno 13" in low or "errno 1]" in low:
        return ERR_PERMISSION, f"Permission denied opening the camera{detail}"
    if "busy" in low or "errno 16" in low:
        return ERR_BUSY, f"The camera is busy (in use by another application){detail}"
    if any(s in low for s in ("no such device", "no such file", "errno 19", "errno 2]", "errno 5]", "errno 71")):
        return ERR_DISCONNECTED, f"The camera was disconnected{detail}"
    return ERR_FAILED, f"The camera helper reported an error{detail}"


# ---------------------------------------------------------------------------
# Controller


@dataclass(slots=True)
class _DeviceState:
    generation: tuple[str, str]
    applied: dict[str, int | bool | str] = field(default_factory=dict)


def default_helper_path() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "share"
    )
    return Path(base) / "open-synapse" / "cameractrls" / HELPER_SCRIPT


def _vendor_wire_value(spec: _VendorSpec, value: object) -> str:
    if spec.type == TYPE_BOOLEAN:
        if isinstance(value, bool) or (isinstance(value, int) and value in (0, 1)):
            return "on" if value else "off"
        raise CameraValidationError(ERR_INVALID_VALUE, "Expected true or false.")
    if not isinstance(value, str) or value not in spec.choices:
        raise CameraValidationError(
            ERR_INVALID_VALUE, f"Value must be one of {', '.join(spec.choices)}."
        )
    return value


class CameraController:
    def __init__(
        self,
        *,
        system: VideoSystem | None = None,
        runner: Runner = run_subprocess,
        helper_path: str | os.PathLike[str] | None = None,
    ) -> None:
        self._runner = runner
        self._system: VideoSystem = system or UdevVideoSystem(runner)
        self._helper = Path(helper_path) if helper_path else default_helper_path()
        self._state: dict[str, _DeviceState] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    # -- public API -------------------------------------------------------

    async def discover(self) -> Sequence[Mapping[str, object]]:
        """Return one snapshot per Kiyo Pro capture node; never raises."""
        try:
            cameras = await self._scan()
        except Exception:  # noqa: BLE001 - camera discovery must not affect others
            LOG.exception("camera discovery failed")
            return ()
        helper_problem = self._helper_problem()
        return tuple(
            {
                "id": f"camera:{node.sys_name if path == node.dev_name else Path(path).name}",
                "kind": "camera",
                "name": node.product_name or "Razer Kiyo Pro",
                "vendor_id": node.vendor_id,
                "product_id": node.product_id,
                "path": path,
                "available": helper_problem is None,
                "detail": helper_problem,
            }
            for path, node in cameras.items()
        )

    async def get_controls(self, path: str) -> tuple[CameraControl, ...]:
        async with await self._lock(path):
            await self._require(path)
            state = self._state[path]
            return tuple((await self._read(path, state)).values())

    async def set_control(
        self, path: str, control_id: str, value: int | bool | str
    ) -> CameraControl:
        async with await self._lock(path):
            await self._require(path)
            state = self._state[path]
            controls = await self._read(path, state)
            control = controls.get(control_id)
            if control is None:
                raise CameraValidationError(
                    ERR_UNKNOWN_CONTROL, f"The camera has no control {control_id!r}."
                )
            if control.read_only:
                raise CameraValidationError(ERR_READ_ONLY, f"{control.label} is read-only.")
            if control.inactive:
                raise CameraValidationError(
                    ERR_INACTIVE, f"{control.label} is inactive in the current camera mode."
                )
            wire = self._validate(control, value)

            try:
                await self._run_write(path, control_id, wire)
            except BaseException as exc:
                # Includes cancellation, which kills the helper mid-write. If the
                # helper ran, the camera may be half-written (FoV is two
                # extension writes), so the old value is not trustworthy.
                if getattr(exc, "code", None) != ERR_HELPER_MISSING:
                    state.applied.pop(control_id, None)
                raise
            if self._state.get(path) is not state:
                raise CameraError(
                    ERR_DISCONNECTED, "The camera was disconnected while writing."
                )

            spec = VENDOR_CONTROLS.get(control_id)
            if spec is not None:
                applied: int | bool | str = (
                    wire == "on" if spec.type == TYPE_BOOLEAN else wire
                )
                state.applied[control_id] = applied
                return _replace_value(control, applied, SOURCE_LAST_APPLIED)

            after = (await self._read(path, state)).get(control_id)
            if after is None:
                raise CameraError(
                    ERR_FAILED, f"{control.label} could not be read back after writing."
                )
            return after

    # -- internals --------------------------------------------------------

    async def _scan(self) -> dict[str, VideoNode]:
        nodes = await self._system.list_nodes()
        found: dict[str, VideoNode] = {}
        for node in nodes:
            if (
                node.vendor_id == KIYO_VENDOR_ID
                and node.product_id == KIYO_PRODUCT_ID
                and "capture" in node.capabilities
            ):
                found.setdefault(_snapshot_path(node), node)
        for path in [p for p in self._state if p not in found]:
            del self._state[path]  # unplugged: vendor last-applied values are stale
        for path, node in found.items():
            generation = (node.dev_name, node.generation)
            state = self._state.get(path)
            if state is None or state.generation != generation:
                self._state[path] = _DeviceState(generation)
        return found

    async def _lock(self, path: str) -> asyncio.Lock:
        if not isinstance(path, str) or path not in await self._scan():
            raise CameraValidationError(
                ERR_UNKNOWN_DEVICE, "That is not a connected Kiyo Pro camera."
            )
        return self._locks.setdefault(path, asyncio.Lock())

    async def _require(self, path: str) -> VideoNode:
        node = (await self._scan()).get(path)
        if node is None:
            raise CameraError(ERR_DISCONNECTED, "The camera was disconnected.")
        return node

    def _helper_problem(self) -> str | None:
        try:
            self._checked_helper()
        except CameraError as exc:
            return exc.message
        return None

    def _checked_helper(self) -> str:
        try:
            fd = os.open(self._helper, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        except OSError as exc:
            raise CameraError(
                ERR_HELPER_MISSING,
                f"The CameraCtrls helper is not installed at {self._helper} ({exc.strerror}).",
            ) from exc
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise CameraError(ERR_HELPER_MISSING, "The CameraCtrls helper is not a regular file.")
            with os.fdopen(fd, "rb", closefd=False) as fh:
                data = fh.read(_HELPER_MAX_BYTES + 1)
        finally:
            os.close(fd)
        if len(data) > _HELPER_MAX_BYTES or hashlib.sha256(data).hexdigest() != HELPER_SHA256:
            raise CameraError(
                ERR_HELPER_MISSING,
                f"The CameraCtrls helper at {self._helper} does not match the pinned "
                f"{HELPER_VERSION} release; refusing to run it.",
            )
        return str(self._helper)

    def _argv(self, helper: str, path: str, *extra: str) -> list[str]:
        return [sys.executable, "-I", "-W", "ignore", helper, "-d", path, *extra]

    async def _run(self, argv: Sequence[str], timeout: float) -> HelperResult:
        try:
            return await self._runner(argv, timeout)
        except RunnerTimeout as exc:
            raise CameraError(ERR_TIMEOUT, f"The camera helper {exc}.") from exc
        except RunnerOverflow as exc:
            raise CameraError(ERR_FAILED, f"The camera helper misbehaved: {exc}.") from exc
        except OSError as exc:
            raise CameraError(
                ERR_HELPER_MISSING, f"The camera helper could not be started ({exc.strerror})."
            ) from exc

    async def _read(self, path: str, state: _DeviceState) -> dict[str, CameraControl]:
        helper = self._checked_helper()
        result = await self._run(self._argv(helper, path, "--list"), LIST_TIMEOUT)
        # The helper logs failed ioctls to stderr yet still prints the control
        # (value 0) and exits 0, so any stderr output means the list is untrusted.
        if result.returncode != 0 or result.stderr.strip():
            code, message = classify_failure(result.stderr or result.stdout)
            raise CameraError(code, message)
        listed = parse_control_list(result.stdout)
        applied = state.applied
        controls: dict[str, CameraControl] = {}
        for cid, item in listed.items():
            spec = VENDOR_CONTROLS.get(cid)
            if spec is not None:
                if cid in applied:
                    value, source = applied[cid], SOURCE_LAST_APPLIED
                else:
                    value, source = None, SOURCE_UNKNOWN
                controls[cid] = CameraControl(
                    id=cid, label=spec.label, type=spec.type, value=value,
                    choices=spec.choices if spec.type == TYPE_MENU else (),
                    value_source=source,
                )
                continue
            value = item.value
            default = item.default
            if item.type == TYPE_BOOLEAN:
                value = None if value is None else bool(value)
                default = None if default is None else bool(default)
            controls[cid] = CameraControl(
                id=cid, label=_label(cid), type=item.type, value=value, default=default,
                min=item.min, max=item.max, step=item.step, choices=item.choices,
                read_only=item.read_only, inactive=item.inactive,
                value_source=SOURCE_LIVE if value is not None else SOURCE_UNKNOWN,
            )
        return controls

    @staticmethod
    def _validate(control: CameraControl, value: object) -> str:
        spec = VENDOR_CONTROLS.get(control.id)
        if spec is not None:
            return _vendor_wire_value(spec, value)
        if control.type == TYPE_BOOLEAN:
            if isinstance(value, bool) or (isinstance(value, int) and value in (0, 1)):
                return "1" if value else "0"
            raise CameraValidationError(ERR_INVALID_VALUE, f"{control.label} expects true or false.")
        if control.type == TYPE_MENU:
            if not isinstance(value, str) or value not in control.choices:
                raise CameraValidationError(
                    ERR_INVALID_VALUE,
                    f"{control.label} must be one of {', '.join(control.choices)}.",
                )
            return value
        if isinstance(value, bool) or not isinstance(value, int):
            raise CameraValidationError(ERR_INVALID_VALUE, f"{control.label} expects an integer.")
        assert control.min is not None and control.max is not None and control.step
        if not control.min <= value <= control.max:
            raise CameraValidationError(
                ERR_INVALID_VALUE,
                f"{control.label} must be between {control.min} and {control.max}.",
            )
        if (value - control.min) % control.step:
            raise CameraValidationError(
                ERR_INVALID_VALUE,
                f"{control.label} must be {control.min} plus a multiple of {control.step}.",
            )
        return str(value)

    async def _run_write(self, path: str, control_id: str, wire: str) -> None:
        helper = self._checked_helper()
        argv = self._argv(helper, path, "-c", f"{control_id}={wire}")
        result = await self._run(argv, SET_TIMEOUT)
        output = "\n".join(s for s in (result.stderr.strip(), result.stdout.strip()) if s)
        if result.returncode != 0 or output:
            code, message = classify_failure(output)
            raise CameraError(code, message)


def _snapshot_path(node: VideoNode) -> str:
    for link in node.links:
        if _BY_ID.match(link):
            return link
    return node.dev_name


def _replace_value(control: CameraControl, value: int | bool | str, source: str) -> CameraControl:
    return CameraControl(
        id=control.id, label=control.label, type=control.type, value=value,
        default=control.default, min=control.min, max=control.max, step=control.step,
        choices=control.choices, read_only=control.read_only, inactive=control.inactive,
        value_source=source,
    )
