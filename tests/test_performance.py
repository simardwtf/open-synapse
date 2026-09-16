"""Focused fake-transport coverage for live performance settings."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
import unittest

from openrazer_synapse.performance import (
    LivePerformance,
    PerformanceController,
    PerformanceError,
)


_MISSING = object()


class _FakeTransport:
    def __init__(self, values: dict[str, object] | None = None) -> None:
        self.values = values if values is not None else {}
        self.reads: list[tuple[str, str]] = []
        self.writes: list[tuple[object, ...]] = []

    async def get_dpi(self, object_path: str) -> object:
        return self._read("get_dpi", object_path)

    async def get_max_dpi(self, object_path: str) -> object:
        return self._read("get_max_dpi", object_path)

    async def get_dpi_stages(self, object_path: str) -> object:
        return self._read("get_dpi_stages", object_path)

    async def get_poll_rate(self, object_path: str) -> object:
        return self._read("get_poll_rate", object_path)

    async def get_supported_poll_rates(self, object_path: str) -> object:
        return self._read("get_supported_poll_rates", object_path)

    async def set_dpi(self, object_path: str, dpi_x: int, dpi_y: int) -> None:
        self.writes.append(("set_dpi", object_path, dpi_x, dpi_y))

    async def set_poll_rate(self, object_path: str, rate: int) -> None:
        self.writes.append(("set_poll_rate", object_path, rate))

    def _read(self, method: str, object_path: str) -> object:
        self.reads.append((method, object_path))
        value = self.values.get(method, _MISSING)
        if value is _MISSING:
            raise AttributeError(method)
        if isinstance(value, BaseException):
            raise value
        return value


class LivePerformanceTests(unittest.TestCase):
    def test_normalizes_sequences_and_is_immutable(self) -> None:
        state = LivePerformance(
            dpi_x=1_600,
            dpi_y=1_800,
            max_dpi=30_000,
            dpi_stages=[[400, 500], [1_600, 1_800]],  # type: ignore[arg-type]
            poll_rate=1_000,
            supported_poll_rates=[1_000, 125, 500],  # type: ignore[arg-type]
        )

        self.assertEqual(state.dpi_stages, ((400, 500), (1_600, 1_800)))
        self.assertEqual(state.supported_poll_rates, (1_000, 125, 500))
        self.assertFalse(hasattr(state, "__dict__"))
        with self.assertRaises(FrozenInstanceError):
            state.poll_rate = 500

    def test_rejects_boolean_or_out_of_range_values(self) -> None:
        with self.assertRaises(PerformanceError):
            LivePerformance(dpi_x=True)
        with self.assertRaises(PerformanceError):
            LivePerformance(max_dpi=65_536)
        with self.assertRaises(PerformanceError):
            LivePerformance(supported_poll_rates=(125, False))


class PerformanceControllerTests(unittest.IsolatedAsyncioTestCase):
    async def test_reads_complete_naga_snapshot_in_published_order(self) -> None:
        path = "/org/razer/device/naga"
        transport = _FakeTransport(
            {
                "get_dpi": [1_600, 1_800],
                "get_max_dpi": 30_000,
                "get_dpi_stages": [
                    2,
                    [
                        [400, 500],
                        [1_600, 1_800],
                        [3_200, 3_400],
                    ],
                ],
                "get_poll_rate": 1_000,
                "get_supported_poll_rates": [1_000, 125, 500],
            }
        )

        state = await PerformanceController(transport).snapshot(
            path,
            {"dpi", "polling_rate"},
        )

        self.assertEqual(
            state,
            LivePerformance(
                dpi_x=1_600,
                dpi_y=1_800,
                max_dpi=30_000,
                dpi_stages=((400, 500), (1_600, 1_800), (3_200, 3_400)),
                poll_rate=1_000,
                supported_poll_rates=(1_000, 125, 500),
            ),
        )
        self.assertEqual(
            transport.reads,
            [
                ("get_dpi", path),
                ("get_max_dpi", path),
                ("get_dpi_stages", path),
                ("get_poll_rate", path),
                ("get_supported_poll_rates", path),
            ],
        )

    async def test_unadvertised_and_unavailable_reads_degrade_without_guessing(
        self,
    ) -> None:
        path = "/org/razer/device/naga"
        transport = _FakeTransport(
            {
                "get_dpi": RuntimeError("disconnected"),
                "get_max_dpi": True,
                "get_dpi_stages": [2, [[400, 400], [800, False]]],
                "get_poll_rate": False,
                "get_supported_poll_rates": [125, "500"],
            }
        )
        controller = PerformanceController(transport)

        self.assertEqual(
            await controller.snapshot(path, {"dpi", "polling_rate"}),
            LivePerformance(),
        )
        reads_after_supported_snapshot = list(transport.reads)
        self.assertEqual(
            await controller.snapshot(path, {"battery"}),
            LivePerformance(),
        )
        self.assertEqual(transport.reads, reads_after_supported_snapshot)

        absent_transport = object()
        self.assertEqual(
            await PerformanceController(absent_transport).snapshot(  # type: ignore[arg-type]
                path,
                {"dpi", "polling_rate"},
            ),
            LivePerformance(),
        )

    async def test_invalid_changes_fail_before_any_transport_write(self) -> None:
        transport = _FakeTransport()
        controller = PerformanceController(transport)
        current = LivePerformance(
            max_dpi=30_000,
            supported_poll_rates=(125, 500, 1_000),
        )

        for dpi_x, dpi_y in ((0, 800), (True, 800), (30_001, 800)):
            with self.subTest(dpi=(dpi_x, dpi_y)):
                with self.assertRaises(PerformanceError):
                    await controller.set_dpi("/device", dpi_x, dpi_y, current)
        with self.assertRaises(PerformanceError):
            await controller.set_dpi("/device", 800, 800, LivePerformance())

        for rate in (False, 250):
            with self.subTest(rate=rate):
                with self.assertRaises(PerformanceError):
                    await controller.set_poll_rate("/device", rate, current)
        with self.assertRaises(PerformanceError):
            await controller.set_poll_rate(
                "/device",
                500,
                LivePerformance(supported_poll_rates=()),
            )

        self.assertEqual(transport.writes, [])

    async def test_accepted_changes_invoke_only_corresponding_upstream_method(
        self,
    ) -> None:
        transport = _FakeTransport()
        controller = PerformanceController(transport)
        current = LivePerformance(
            max_dpi=30_000,
            supported_poll_rates=(1_000, 125, 500),
        )

        await controller.set_dpi("/device", 1_600, 1_800, current)
        self.assertEqual(
            transport.writes,
            [("set_dpi", "/device", 1_600, 1_800)],
        )

        transport.writes.clear()
        await controller.set_poll_rate("/device", 500, current)
        self.assertEqual(
            transport.writes,
            [("set_poll_rate", "/device", 500)],
        )