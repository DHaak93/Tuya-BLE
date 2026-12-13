"""Knob-family locks connect only while in use (battery, hand-turn reads)."""

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from custom_components.tuya_local_ble import devices
from custom_components.tuya_local_ble.tuya_ble import tuya_ble as transport

from tests.test_knob_lock import make_device

KNOB_LOCKS = ("ikphogdj", "yjzyyfqc", "qo5lsfsn", "xgh903ia")


def _connected(device):
    client = MagicMock()
    client.is_connected = True
    device._client = client
    device.soft_disconnect = AsyncMock(
        side_effect=lambda: setattr(device, "_client", None)
    )
    return client


class OnDemandFlagTests(unittest.TestCase):
    def test_knob_locks_are_on_demand(self):
        for pid in KNOB_LOCKS:
            device = make_device(pid)
            self.assertTrue(device.is_on_demand, pid)
            self.assertTrue(device.releases_idle_link, pid)

    def test_other_devices_are_not(self):
        device = make_device("hc7n0urm")
        self.assertFalse(device.is_on_demand)
        self.assertFalse(device.releases_idle_link)

    def test_entities_stay_available_while_disconnected(self):
        device = make_device("qo5lsfsn")
        entity = SimpleNamespace(
            _device=device, _coordinator=SimpleNamespace(connected=False)
        )
        self.assertTrue(devices.TuyaBLEEntity.available.fget(entity))

    def test_no_reconnect_when_the_lock_hangs_up(self):
        device = make_device("yjzyyfqc")
        device._is_paired = True
        with patch.object(transport.asyncio, "create_task") as create_task:
            device._disconnected(MagicMock())
        create_task.assert_not_called()


class PollTests(unittest.IsolatedAsyncioTestCase):
    async def test_scheduled_poll_releases_the_link(self):
        device = make_device("qo5lsfsn")
        device.update = AsyncMock()
        device.release_idle_link_soon = MagicMock()
        coordinator = SimpleNamespace(
            update_interval=object(), _device=device
        )
        await devices.TuyaBLECoordinator._async_update_data(coordinator)
        device.update.assert_awaited_once()
        device.release_idle_link_soon.assert_called_once_with(
            transport.POLL_RELEASE_IDLE_LINK_SECONDS
        )


class LingerTests(unittest.IsolatedAsyncioTestCase):
    async def test_knob_lock_link_is_dropped_after_a_quiet_spell(self):
        device = make_device("qo5lsfsn")
        _connected(device)
        await device.linger_connected(0.05, ping_interval=0.01)
        device.soft_disconnect.assert_awaited_once()

    async def test_traffic_extends_the_linger(self):
        device = make_device("qo5lsfsn")
        _connected(device)
        linger = asyncio.ensure_future(
            device.linger_connected(0.2, ping_interval=0.02)
        )
        for _ in range(4):
            await asyncio.sleep(0.1)
            device._last_rx_time = transport.time.monotonic()
        self.assertFalse(linger.done())
        await linger
        device.soft_disconnect.assert_awaited_once()

    async def test_a_later_linger_takes_over(self):
        device = make_device("qo5lsfsn")
        _connected(device)
        first = asyncio.ensure_future(
            device.linger_connected(0.05, ping_interval=0.01)
        )
        await asyncio.sleep(0.02)
        second = asyncio.ensure_future(
            device.linger_connected(0.15, ping_interval=0.01)
        )
        await first
        device.soft_disconnect.assert_not_awaited()
        await second
        device.soft_disconnect.assert_awaited_once()

    async def test_always_connected_devices_are_left_alone(self):
        device = make_device("hc7n0urm")
        _connected(device)
        await device.linger_connected(0.03, ping_interval=0.01)
        device.soft_disconnect.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()


class PollOptionTests(unittest.IsolatedAsyncioTestCase):
    async def _submit(self, user_input, stored):
        from unittest.mock import PropertyMock

        from custom_components.tuya_local_ble import config_flow

        flow = object.__new__(config_flow.TuyaBLEOptionsFlow)
        entry = SimpleNamespace(options=stored)
        with (
            patch.object(
                config_flow.TuyaBLEOptionsFlow,
                "config_entry",
                new_callable=PropertyMock,
                return_value=entry,
            ),
            patch.object(
                flow, "async_create_entry", side_effect=lambda title, data: data,
                create=True,
            ),
        ):
            return await flow.async_step_connection_options(user_input)

    async def test_setting_only_the_poll_keeps_the_unlock_check(self):
        check = "AAEAAAAAAAAAAAAAAAAAAAAAAAA="  # 20 zero-ish bytes, not a real key
        saved = await self._submit(
            {"poll_interval": 2}, {"ble_unlock_check": check, "poll_interval": 0}
        )
        self.assertEqual(saved["poll_interval"], 2)
        self.assertEqual(saved["ble_unlock_check"], check)
