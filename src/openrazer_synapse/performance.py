"""Hardware-agnostic live performance settings and validation."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable


_MAX_DPI = 0xFFFF
_DPI_CAPABILITY = "dpi"
_POLLING_RATE_CAPABILITY = "polling_rate"
_UNAVAILABLE = object()


class PerformanceError(ValueError):
    """Raised when performance state or a requested change is invalid."""


@runtime_checkable
class PerformanceTransport(Protocol):
    """Asynchronous performance operations supplied by an outer transport."""

    async def get_dpi(self, object_path: str) -> object:
        """Return the current horizontal and vertical DPI values."""

    async def get_max_dpi(self, object_path: str) -> object:
        """Return the device's maximum DPI."""

    async def get_dpi_stages(self, object_path: str) -> object:
        """Return the active-stage index and published DPI stage pairs."""

    async def get_poll_rate(self, object_path: str) -> object:
        """Return the current polling rate."""

    async def get_supported_poll_rates(self, object_path: str) -> object:
        """Return the published supported polling rates."""

    async def set_dpi(self, object_path: str, dpi_x: int, dpi_y: int) -> None:
        """Set horizontal and vertical DPI in one upstream operation."""

    async def set_poll_rate(self, object_path: str, rate: int) -> None:
        """Set the polling rate in one upstream operation."""


@dataclass(frozen=True, slots=True)
class LivePerformance:
    """An immutable snapshot of available device performance state."""

    dpi_x: int | None = None
    dpi_y: int | None = None
    max_dpi: int | None = None
    dpi_stages: tuple[tuple[int, int], ...] | None = None
    poll_rate: int | None = None
    supported_poll_rates: tuple[int, ...] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "dpi_x", _optional_dpi(self.dpi_x, "dpi_x"))
        object.__setattr__(self, "dpi_y", _optional_dpi(self.dpi_y, "dpi_y"))
        object.__setattr__(self, "max_dpi", _optional_dpi(self.max_dpi, "max_dpi"))
        object.__setattr__(
            self,
            "dpi_stages",
            _optional_dpi_stages(self.dpi_stages, "dpi_stages"),
        )
        object.__setattr__(
            self,
            "poll_rate",
            _optional_rate(self.poll_rate, "poll_rate"),
        )
        object.__setattr__(
            self,
            "supported_poll_rates",
            _optional_rates(self.supported_poll_rates, "supported_poll_rates"),
        )


class PerformanceController:
    """Read and update live settings through an injected async transport."""

    def __init__(self, transport: PerformanceTransport) -> None:
        self._transport = transport

    async def snapshot(
        self,
        object_path: str,
        capabilities: Collection[str],
    ) -> LivePerformance:
        """Read only settings advertised by the supplied capability names."""

        capability_names = frozenset(
            capability
            for capability in capabilities
            if isinstance(capability, str)
        )

        dpi_x: int | None = None
        dpi_y: int | None = None
        max_dpi: int | None = None
        dpi_stages: tuple[tuple[int, int], ...] | None = None
        if _DPI_CAPABILITY in capability_names:
            dpi = _read_dpi_pair(
                await _optional_read(self._transport, "get_dpi", object_path)
            )
            if dpi is not None:
                dpi_x, dpi_y = dpi
            max_dpi = _read_dpi(
                await _optional_read(self._transport, "get_max_dpi", object_path)
            )
            dpi_stages = _read_dpi_stages(
                await _optional_read(self._transport, "get_dpi_stages", object_path)
            )

        poll_rate: int | None = None
        supported_poll_rates: tuple[int, ...] | None = None
        if _POLLING_RATE_CAPABILITY in capability_names:
            poll_rate = _read_rate(
                await _optional_read(self._transport, "get_poll_rate", object_path)
            )
            supported_poll_rates = _read_rates(
                await _optional_read(
                    self._transport,
                    "get_supported_poll_rates",
                    object_path,
                )
            )

        return LivePerformance(
            dpi_x=dpi_x,
            dpi_y=dpi_y,
            max_dpi=max_dpi,
            dpi_stages=dpi_stages,
            poll_rate=poll_rate,
            supported_poll_rates=supported_poll_rates,
        )

    async def set_dpi(
        self,
        object_path: str,
        dpi_x: int,
        dpi_y: int,
        current: LivePerformance,
    ) -> None:
        """Apply a DPI pair when the current snapshot provides a safe bound."""

        if not isinstance(current, LivePerformance):
            raise PerformanceError("current must be a LivePerformance snapshot")
        max_dpi = current.max_dpi
        if max_dpi is None:
            raise PerformanceError("DPI is unavailable or has no known maximum")
        x = _require_dpi(dpi_x, "dpi_x")
        y = _require_dpi(dpi_y, "dpi_y")
        if x > max_dpi or y > max_dpi:
            raise PerformanceError(f"DPI values must not exceed {max_dpi}")
        await self._transport.set_dpi(object_path, x, y)

    async def set_poll_rate(
        self,
        object_path: str,
        rate: int,
        current: LivePerformance,
    ) -> None:
        """Apply a polling rate only when it was explicitly advertised."""

        if not isinstance(current, LivePerformance):
            raise PerformanceError("current must be a LivePerformance snapshot")
        supported = current.supported_poll_rates
        if not supported:
            raise PerformanceError("supported polling rates are unavailable")
        normalized_rate = _require_rate(rate, "rate")
        if normalized_rate not in supported:
            raise PerformanceError("rate is not in the advertised supported rates")
        await self._transport.set_poll_rate(object_path, normalized_rate)


async def _optional_read(
    transport: object,
    method_name: str,
    object_path: str,
) -> object:
    try:
        method = getattr(transport, method_name)
        return await method(object_path)
    except Exception:
        return _UNAVAILABLE


def _read_dpi(value: object) -> int | None:
    if value is _UNAVAILABLE:
        return None
    try:
        return _require_dpi(value, "DPI")
    except PerformanceError:
        return None


def _read_rate(value: object) -> int | None:
    if value is _UNAVAILABLE:
        return None
    try:
        return _require_rate(value, "polling rate")
    except PerformanceError:
        return None


def _read_dpi_pair(value: object) -> tuple[int, int] | None:
    if value is _UNAVAILABLE:
        return None
    try:
        return _require_dpi_pair(value, "DPI")
    except PerformanceError:
        return None


def _read_dpi_stages(value: object) -> tuple[tuple[int, int], ...] | None:
    if value is _UNAVAILABLE:
        return None
    try:
        response = _require_sequence(value, "DPI stages response")
        if len(response) != 2:
            raise PerformanceError(
                "DPI stages response must contain the active stage and stages"
            )
        active_stage = _require_rate(response[0], "active DPI stage")
        stages = _require_dpi_stages(response[1], "DPI stages")
        if active_stage > len(stages):
            raise PerformanceError("active DPI stage is outside the published stages")
        return stages
    except PerformanceError:
        return None


def _read_rates(value: object) -> tuple[int, ...] | None:
    if value is _UNAVAILABLE:
        return None
    try:
        return _require_rates(value, "supported polling rates")
    except PerformanceError:
        return None


def _optional_dpi(value: object, field: str) -> int | None:
    if value is None:
        return None
    return _require_dpi(value, field)


def _optional_rate(value: object, field: str) -> int | None:
    if value is None:
        return None
    return _require_rate(value, field)


def _optional_dpi_stages(
    value: object,
    field: str,
) -> tuple[tuple[int, int], ...] | None:
    if value is None:
        return None
    return _require_dpi_stages(value, field)


def _optional_rates(value: object, field: str) -> tuple[int, ...] | None:
    if value is None:
        return None
    return _require_rates(value, field)


def _require_dpi(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PerformanceError(f"{field} must be an integer")
    if not 1 <= value <= _MAX_DPI:
        raise PerformanceError(f"{field} must be from 1 through {_MAX_DPI}")
    return value


def _require_rate(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PerformanceError(f"{field} must be an integer")
    if value <= 0:
        raise PerformanceError(f"{field} must be positive")
    return value


def _require_dpi_pair(value: object, field: str) -> tuple[int, int]:
    sequence = _require_sequence(value, field)
    if len(sequence) != 2:
        raise PerformanceError(f"{field} must contain exactly two values")
    return (
        _require_dpi(sequence[0], f"{field}[0]"),
        _require_dpi(sequence[1], f"{field}[1]"),
    )


def _require_dpi_stages(
    value: object,
    field: str,
) -> tuple[tuple[int, int], ...]:
    sequence = _require_sequence(value, field)
    return tuple(
        _require_dpi_pair(stage, f"{field}[{index}]")
        for index, stage in enumerate(sequence)
    )


def _require_rates(value: object, field: str) -> tuple[int, ...]:
    sequence = _require_sequence(value, field)
    return tuple(
        _require_rate(rate, f"{field}[{index}]")
        for index, rate in enumerate(sequence)
    )


def _require_sequence(value: object, field: str) -> Sequence[object]:
    if not isinstance(value, Sequence) or isinstance(
        value,
        (str, bytes, bytearray),
    ):
        raise PerformanceError(f"{field} must be a sequence")
    return value