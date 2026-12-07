"""Readable names for discovered devices that are not in devices.json."""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from custom_components.tuya_local_ble.config_flow import TuyaBLEConfigFlow
from custom_components.tuya_local_ble.devices import (
    SERVICE_DATA_UUID_A201,
    SERVICE_DATA_UUID_FD50,
    get_advertised_product_id,
    get_advertised_type,
    get_device_readable_name,
    get_product_info_by_product_id,
)

ADDRESS = "aa:bb:cc:a6:86:9c"
FULL_ADDRESS = "AA:BB:CC:A6:86:9C"


def _discovery(service_data=None, local_name=None, device_name=None):
    return SimpleNamespace(
        address=ADDRESS,
        service_data=service_data or {},
        advertisement=SimpleNamespace(local_name=local_name),
        device=SimpleNamespace(name=device_name),
    )


def _manager(credentials=None):
    manager = MagicMock()
    manager.get_device_credentials = AsyncMock(return_value=credentials)
    return manager


class AdvertisedTypeTests(unittest.TestCase):
    def test_product_lookup_searches_all_categories(self):
        self.assertEqual(get_product_info_by_product_id("yjzyyfqc").name, "Orion DL026HA")
        self.assertEqual(
            get_product_info_by_product_id("qycalacn").name,
            "Hoselink Dual-Outlet Tap Timer",
        )
        self.assertIsNone(get_product_info_by_product_id("zzzzzzzz"))
        self.assertIsNone(get_product_info_by_product_id(""))

    def test_a201_known_product_id(self):
        info = _discovery({SERVICE_DATA_UUID_A201: b"\x00yjzyyfqc"})
        self.assertEqual(get_advertised_product_id(info), "yjzyyfqc")
        self.assertEqual(get_advertised_type(info), "Orion DL026HA")

    def test_a201_non_product_id_type_is_ignored(self):
        info = _discovery({SERVICE_DATA_UUID_A201: b"\x01yjzyyfqc"})
        self.assertIsNone(get_advertised_product_id(info))

    def test_unknown_product_id(self):
        info = _discovery({SERVICE_DATA_UUID_A201: b"\x00abcd1234"})
        self.assertEqual(get_advertised_type(info), "Unknown Tuya BLE (pid abcd1234)")

    def test_fd50_without_product_id(self):
        info = _discovery({SERVICE_DATA_UUID_FD50: bytes.fromhex("0041000c1a2b3c4d5e6f")})
        self.assertIsNone(get_advertised_product_id(info))
        self.assertEqual(get_advertised_type(info), "Tuya BLE device (FD50)")

    def test_fd50_unbound_known_product_id(self):
        # Frame control 0x41 0x00, id type 0 (pid), length 8, pid in ASCII.
        info = _discovery({SERVICE_DATA_UUID_FD50: b"\x41\x00\x00\x08yjzyyfqc"})
        self.assertEqual(get_advertised_product_id(info), "yjzyyfqc")
        self.assertEqual(get_advertised_type(info), "Orion DL026HA")

    def test_fd50_unbound_unknown_product_id(self):
        info = _discovery({SERVICE_DATA_UUID_FD50: b"\x41\x00\x00\x08abcd1234"})
        self.assertEqual(get_advertised_type(info), "Unknown Tuya BLE (pid abcd1234)")

    def test_fd50_bound_hides_product_id(self):
        # Bound (0x08): the id field is an encrypted device id, even if it
        # happens to look like text.
        for payload in (
            bytes.fromhex("490000080c9c105bc01d9f87"),
            b"\x49\x00\x00\x08yjzyyfqc",
        ):
            info = _discovery({SERVICE_DATA_UUID_FD50: payload})
            self.assertIsNone(get_advertised_product_id(info))
            self.assertEqual(get_advertised_type(info), "Tuya BLE device (FD50, bound)")

    def test_fd50_product_key_is_not_a_pid(self):
        info = _discovery({SERVICE_DATA_UUID_FD50: b"\x41\x00\x01\x08abcd1234"})
        self.assertIsNone(get_advertised_product_id(info))

    def test_local_name_used_when_no_product_id(self):
        info = _discovery({SERVICE_DATA_UUID_FD50: b"\x41\x00"}, local_name="Laundry lock")
        self.assertEqual(get_advertised_type(info), "Laundry lock")

    def test_default_ty_local_name_is_ignored(self):
        info = _discovery({SERVICE_DATA_UUID_FD50: b"\x41\x00"}, local_name="TY")
        self.assertEqual(get_advertised_type(info), "Tuya BLE device (FD50)")

    def test_no_name_at_all(self):
        info = _discovery()
        self.assertEqual(get_advertised_type(info), "Tuya BLE device")
        info = _discovery(device_name="None")
        self.assertEqual(get_advertised_type(info), "Tuya BLE device")
        info = _discovery(device_name=ADDRESS.upper())
        self.assertEqual(get_advertised_type(info), "Tuya BLE device")


class ReadableNameTests(unittest.IsolatedAsyncioTestCase):
    async def test_known_a201_pid_with_full_address(self):
        info = _discovery({SERVICE_DATA_UUID_A201: b"\x00yjzyyfqc"})
        name = await get_device_readable_name(info, _manager(), full_address=True)
        self.assertEqual(name, f"Orion DL026HA {FULL_ADDRESS}")

    async def test_default_is_short_address(self):
        info = _discovery({SERVICE_DATA_UUID_A201: b"\x00yjzyyfqc"})
        self.assertEqual(
            await get_device_readable_name(info, _manager()), "Orion DL026HA A6869C"
        )

    async def test_no_name_never_shows_none(self):
        for manager in (None, _manager()):
            name = await get_device_readable_name(_discovery(), manager, full_address=True)
            self.assertNotIn("None", name)
            self.assertEqual(name, f"Tuya BLE device {FULL_ADDRESS}")

    async def test_empty_credentials_device_name_is_skipped(self):
        credentials = SimpleNamespace(
            category="xxx", product_id="unknown1", device_name=""
        )
        info = _discovery({SERVICE_DATA_UUID_FD50: b"\x41\x00"})
        name = await get_device_readable_name(info, _manager(credentials))
        self.assertEqual(name, "Tuya BLE device (FD50) A6869C")

    async def test_credentials_product_wins(self):
        credentials = SimpleNamespace(
            category="jtmspro", product_id="yjzyyfqc", device_name="Front door"
        )
        name = await get_device_readable_name(_discovery(), _manager(credentials))
        self.assertEqual(name, "Orion DL026HA A6869C")


class EntryTitleTests(unittest.IsolatedAsyncioTestCase):
    async def test_entry_title_uses_short_address(self):
        credentials = SimpleNamespace(
            category="jtmspro", product_id="yjzyyfqc", device_name="Front door"
        )
        flow = TuyaBLEConfigFlow()
        flow._manager = _manager(credentials)
        info = _discovery({SERVICE_DATA_UUID_A201: b"\x00yjzyyfqc"})
        flow._discovered_devices[ADDRESS] = info
        with (
            patch.object(flow, "async_set_unique_id", AsyncMock()),
            patch.object(flow, "_abort_if_unique_id_configured"),
            patch.object(flow, "async_create_entry") as create_entry,
        ):
            await flow.async_step_device({"address": ADDRESS})
        self.assertEqual(create_entry.call_args.kwargs["title"], "Orion DL026HA A6869C")


if __name__ == "__main__":
    unittest.main()
