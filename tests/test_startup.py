"""Startup behavior when a BLE device is slow or unavailable."""

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from custom_components import tuya_local_ble as integration


class StartupTests(unittest.IsolatedAsyncioTestCase):
    async def test_slow_initial_update_does_not_hold_entry_setup(self):
        started = asyncio.Event()
        release = asyncio.Event()
        background_tasks = []

        async def slow_update():
            started.set()
            await release.wait()

        device = MagicMock()
        device.product_id = "qycalacn"
        device.is_advertisement_gated = False
        device.initialize = AsyncMock()
        device.update = AsyncMock(side_effect=slow_update)
        hass = SimpleNamespace(
            data={},
            config_entries=SimpleNamespace(async_forward_entry_setups=AsyncMock()),
            bus=MagicMock(),
            services=MagicMock(),
        )
        entry = MagicMock(
            entry_id="test-entry",
            title="Timer",
            data={"address": "test-address"},
            options={},
        )

        def background(hass, coroutine, name):
            task = asyncio.create_task(coroutine)
            background_tasks.append(task)
            return task

        entry.async_create_background_task.side_effect = background
        advertisement = SimpleNamespace(device=object(), advertisement=object())
        with (
            patch.object(
                integration.bluetooth,
                "async_last_service_info",
                return_value=advertisement,
            ),
            patch.object(integration.bluetooth, "async_register_callback"),
            patch.object(integration, "HASSTuyaBLEDeviceManager"),
            patch.object(integration, "TuyaBLEDevice", return_value=device),
            patch.object(integration, "TuyaBLECoordinator"),
            patch.object(integration, "get_device_product_info"),
        ):
            setup = asyncio.create_task(integration.async_setup_entry(hass, entry))
            try:
                await asyncio.wait_for(started.wait(), 1)
                # These yields are a heartbeat: they still run while BLE waits.
                for _ in range(10):
                    await asyncio.sleep(0)
                self.assertTrue(
                    setup.done(),
                    "Integration setup is still waiting for the Bluetooth status request",
                )
                self.assertEqual(
                    hass.config_entries.async_forward_entry_setups.await_count, 1
                )
            finally:
                release.set()
                await setup
                if background_tasks:
                    await asyncio.gather(*background_tasks)

    async def test_unload_cancels_refresh_before_waiting_for_disconnect(self):
        cancelled = asyncio.Event()

        async def stop():
            self.assertTrue(
                cancelled.is_set(),
                "Unload must cancel the refresh before waiting for its connection lock",
            )

        data = SimpleNamespace(
            device=SimpleNamespace(stop=AsyncMock(side_effect=stop)),
            cancel_status_updates=cancelled.set,
        )
        hass = SimpleNamespace(
            data={integration.DOMAIN: {"test-entry": data}},
            config_entries=SimpleNamespace(
                async_unload_platforms=AsyncMock(return_value=True)
            ),
        )
        entry = SimpleNamespace(entry_id="test-entry")
        self.assertTrue(await integration.async_unload_entry(hass, entry))


class KnobAdvertisementRefreshTests(unittest.IsolatedAsyncioTestCase):
    """Knob locks read their status when their advertisement changes, so a
    change made at the door (thumb turn, key) reaches Home Assistant."""

    async def _setup(self):
        device = MagicMock()
        device.product_id = "qo5lsfsn"
        device.is_advertisement_gated = False
        device.is_connected = False
        device.initialize = AsyncMock()
        device.update = AsyncMock()
        hass = SimpleNamespace(
            data={},
            config_entries=SimpleNamespace(async_forward_entry_setups=AsyncMock()),
            bus=MagicMock(),
            services=MagicMock(),
        )
        entry = MagicMock(
            entry_id="test-entry",
            title="Front door",
            data={"address": "test-address"},
            options={},
        )
        tasks = []

        def background(hass, coroutine, name):
            task = asyncio.create_task(coroutine)
            tasks.append(task)
            return task

        entry.async_create_background_task.side_effect = background
        register = MagicMock()
        with (
            patch.object(
                integration.bluetooth,
                "async_last_service_info",
                return_value=SimpleNamespace(
                    device=object(), advertisement=object()
                ),
            ),
            patch.object(integration.bluetooth, "async_register_callback", register),
            patch.object(integration, "HASSTuyaBLEDeviceManager"),
            patch.object(integration, "TuyaBLEDevice", return_value=device),
            patch.object(integration, "TuyaBLECoordinator"),
            patch.object(integration, "get_device_product_info"),
        ):
            await integration.async_setup_entry(hass, entry)
        await asyncio.gather(*tasks)
        device.update.reset_mock()
        tasks.clear()
        on_advert = register.call_args.args[1]

        async def advert(flag):
            on_advert(
                SimpleNamespace(
                    device=object(),
                    advertisement=SimpleNamespace(
                        service_data={"fd50": bytes([flag])},
                        manufacturer_data={},
                    ),
                ),
                None,
            )
            await asyncio.gather(*tasks)

        return device, advert

    async def test_changed_advertisement_reads_status(self):
        device, advert = await self._setup()
        await advert(1)
        device.update.assert_not_awaited()  # first one seen: nothing to compare
        await advert(1)
        device.update.assert_not_awaited()  # unchanged
        await advert(2)
        device.update.assert_awaited_once()

    async def test_refresh_is_rate_limited_and_skipped_while_connected(self):
        device, advert = await self._setup()
        await advert(1)
        await advert(2)
        await advert(1)
        self.assertEqual(device.update.await_count, 1)
        with patch.object(integration, "KNOB_ADVERT_REFRESH_SECONDS", 0):
            device.is_connected = True
            await advert(2)
            self.assertEqual(device.update.await_count, 1)
            device.is_connected = False
            await advert(1)
            self.assertEqual(device.update.await_count, 2)


if __name__ == "__main__":
    unittest.main()
