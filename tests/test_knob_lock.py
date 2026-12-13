"""HL Knob-2 (ikphogdj) / Orion DL026HA (yjzyyfqc) lock: fingerprint event
records and remote commands."""

import base64
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from custom_components.tuya_local_ble.config_flow import normalize_ble_unlock_check
from custom_components.tuya_local_ble.const import LOCK_EVENT
from custom_components.tuya_local_ble import devices
from custom_components.tuya_local_ble.devices import (
    LOCK_EVENT_DPS,
    TuyaBLECoordinator,
)
from custom_components.tuya_local_ble.tuya_ble import tuya_ble as transport
from custom_components.tuya_local_ble.tuya_ble.const import (
    TuyaBLECode,
    TuyaBLEDataPointType,
)
from custom_components.tuya_local_ble.tuya_ble.exceptions import TuyaBLEDeviceError
from custom_components.tuya_local_ble.tuya_ble.manager import (
    AbstaractTuyaBLEDeviceManager,
)

# Captured from a real Orion DL026HA on 9 Dec 2026 (FUN_RECEIVE_TIME_DP_V4).
LEFT_THUMB = bytes.fromhex("000000000c0000016b185edc0c02000400000000")
RIGHT_THUMB = bytes.fromhex("000000000c0000016b185eef0c02000400000001")
LEFT_THUMB_TIME = 0x6B185EDC  # 2026-12-08 19:47:40 UTC
RIGHT_THUMB_TIME = 0x6B185EEF  # 19 s later
# The same finger 5 s after that: a new event with the same value.
RIGHT_THUMB_AGAIN = bytes.fromhex("000000000c0000016b185ef40c02000400000001")
RIGHT_THUMB_AGAIN_TIME = 0x6B185EF4

# Synthetic ble_unlock_check in the documented layout:
# 00 01 ff ff <8 ASCII digits> 01 <4 bytes> 00 00
UNLOCK_CHECK = base64.b64encode(
    bytes.fromhex("0001ffff") + b"12345678" + bytes.fromhex("01aabbccdd0000")
).decode()


def make_device(product_id="yjzyyfqc", ble_unlock_check=""):
    device = transport.TuyaBLEDevice(
        None, SimpleNamespace(address="29:11:5F:A6:86:9C", name="TY")
    )
    device._device_info = (
        AbstaractTuyaBLEDeviceManager.check_and_create_device_credentials(
            "uuid0000", "abcdefghijklmnop", "bf7162t1m6rvpnme", "jtmspro",
            product_id, None, None, None, ble_unlock_check,
        )
    )
    return device


class TimeReportSplitTests(unittest.TestCase):
    def test_left_thumb(self):
        timestamp, records = transport.TuyaBLEDevice._split_knob_time_report_v4(
            LEFT_THUMB
        )
        self.assertEqual(timestamp, LEFT_THUMB_TIME)
        self.assertEqual(
            records, [(12, TuyaBLEDataPointType.DT_VALUE, b"\x00\x00\x00\x00")]
        )

    def test_right_thumb(self):
        timestamp, records = transport.TuyaBLEDevice._split_knob_time_report_v4(
            RIGHT_THUMB
        )
        self.assertEqual(timestamp, RIGHT_THUMB_TIME)
        self.assertEqual(
            records, [(12, TuyaBLEDataPointType.DT_VALUE, b"\x00\x00\x00\x01")]
        )

    def test_several_records(self):
        payload = LEFT_THUMB + bytes.fromhex("2f01000101")  # + DP47 bool True
        _, records = transport.TuyaBLEDevice._split_knob_time_report_v4(payload)
        self.assertEqual([r[0] for r in records], [12, 47])

    def test_rejects_malformed(self):
        split = transport.TuyaBLEDevice._split_knob_time_report_v4
        self.assertIsNone(split(LEFT_THUMB[:-1]))  # truncated value
        self.assertIsNone(split(LEFT_THUMB[:12]))  # no DP records
        self.assertIsNone(split(LEFT_THUMB[:5] + b"\x01" + LEFT_THUMB[6:]))  # bad padding
        self.assertIsNotNone(split(b"\x01" + LEFT_THUMB[1:]))  # any sn (DL018HA)
        self.assertIsNone(split(LEFT_THUMB[:7] + b"\x07" + LEFT_THUMB[8:]))
        # Command-style ikphogdj report must not be mistaken for one.
        self.assertIsNone(split(bytes.fromhex("0000000001800008020004000000 64")))


class TimeReportDeviceTests(unittest.IsolatedAsyncioTestCase):
    async def _receive(self, device, payload, seq=33):
        device._handle_command_or_response(
            seq, 0, TuyaBLECode.FUN_RECEIVE_TIME_DP_V4, payload
        )

    async def test_fingerprint_unlocks_update_dp12_and_fire_records(self):
        device = make_device()
        updates, records = [], []
        device.register_callback(lambda dps: updates.append([(d.id, d.value) for d in dps]))
        device.register_record_callback(
            lambda dps: records.append([(d.id, d.value, d.timestamp) for d in dps])
        )
        with (
            patch.object(transport.time, "time", return_value=LEFT_THUMB_TIME + 2),
            patch.object(device, "_send_response", new=AsyncMock()) as respond,
        ):
            await self._receive(device, LEFT_THUMB, 33)
            await self._receive(device, RIGHT_THUMB, 34)
            # Same finger again: the value repeats but it is a new event.
            await self._receive(device, RIGHT_THUMB_AGAIN, 35)

        self.assertEqual(device.datapoints[12].value, 1)
        self.assertEqual(device.datapoints[12].type, TuyaBLEDataPointType.DT_VALUE)
        self.assertEqual(updates, [[(12, 0)], [(12, 1)], [(12, 1)]])
        self.assertEqual(
            records,
            [
                [(12, 0, LEFT_THUMB_TIME)],
                [(12, 1, RIGHT_THUMB_TIME)],
                [(12, 1, RIGHT_THUMB_AGAIN_TIME)],
            ],
        )
        # Each report is acknowledged to the lock (response scheduled as a task).
        self.assertEqual(
            [c.args for c in respond.call_args_list],
            [
                (TuyaBLECode.FUN_RECEIVE_TIME_DP_V4, b"", 33),
                (TuyaBLECode.FUN_RECEIVE_TIME_DP_V4, b"", 34),
                (TuyaBLECode.FUN_RECEIVE_TIME_DP_V4, b"", 35),
            ],
        )

    async def test_wrong_lock_clock_uses_receive_time(self):
        device = make_device()
        now = LEFT_THUMB_TIME + 10 * 86400
        with (
            patch.object(transport.time, "time", return_value=now),
            patch.object(device, "_send_response", new=AsyncMock()),
        ):
            await self._receive(device, LEFT_THUMB)
        self.assertEqual(device.datapoints[12].timestamp, now)

    async def test_ikphogdj_uses_same_parser(self):
        device = make_device("ikphogdj")
        with patch.object(device, "_send_response", new=AsyncMock()):
            await self._receive(device, RIGHT_THUMB)
        self.assertEqual(device.datapoints[12].value, 1)

    async def test_other_products_keep_generic_v4_parser(self):
        device = make_device("hc7n0urm")
        with (
            patch.object(device, "_parse_datapoints_v4") as generic,
            patch.object(device, "_parse_knob_time_datapoints_v4") as knob,
            patch.object(device, "_send_response", new=AsyncMock()),
        ):
            await self._receive(device, LEFT_THUMB)
        generic.assert_called_once_with(LEFT_THUMB)
        knob.assert_not_called()

    async def test_unrecognized_time_payload_falls_back(self):
        device = make_device()
        odd = bytes.fromhex("0000000001800008020004000000" + "64")
        with (
            patch.object(device, "_parse_datapoints_v4") as generic,
            patch.object(device, "_send_response", new=AsyncMock()),
        ):
            await self._receive(device, odd)
        generic.assert_called_once_with(odd)


class LockEventTests(unittest.TestCase):
    def test_fingerprint_event(self):
        device = make_device()
        device._datapoints._update_from_device(
            12, LEFT_THUMB_TIME, 0, TuyaBLEDataPointType.DT_VALUE, 0
        )
        fired = []
        coordinator = SimpleNamespace(
            _device=device,
            hass=SimpleNamespace(
                bus=SimpleNamespace(async_fire=lambda *a: fired.append(a))
            ),
            _ha_device_id=lambda: "ha-device-1",
        )
        with patch.object(devices.time, "time", return_value=LEFT_THUMB_TIME + 2):
            TuyaBLECoordinator._async_handle_record(
                coordinator, [device.datapoints[12]]
            )
        self.assertEqual(
            fired,
            [
                (
                    LOCK_EVENT,
                    {
                        "device_id": "ha-device-1",
                        "address": "29:11:5F:A6:86:9C",
                        "tuya_device_id": "bf7162t1m6rvpnme",
                        "method": "fingerprint",
                        "slot": 0,
                        "dp_id": 12,
                        "timestamp": "2026-12-08T19:47:40+00:00",
                        "delayed": False,
                    },
                )
            ],
        )

    def test_no_event_for_other_dps_or_products(self):
        fired = []
        for product in ("yjzyyfqc", "hc7n0urm"):
            device = make_device(product)
            device._datapoints._update_from_device(
                47, LEFT_THUMB_TIME, 0, TuyaBLEDataPointType.DT_BOOL, True
            )
            device._datapoints._update_from_device(
                12, LEFT_THUMB_TIME, 0, TuyaBLEDataPointType.DT_VALUE, 0
            )
            coordinator = SimpleNamespace(
                _device=device,
                hass=SimpleNamespace(
                    bus=SimpleNamespace(async_fire=lambda *a: fired.append(a))
                ),
                _ha_device_id=lambda: None,
            )
            dps = [device.datapoints[47]]
            if product == "hc7n0urm":
                dps.append(device.datapoints[12])
            TuyaBLECoordinator._async_handle_record(coordinator, dps)
        self.assertEqual(fired, [])
        self.assertNotIn("hc7n0urm", LOCK_EVENT_DPS)


class KnobCommandTests(unittest.IsolatedAsyncioTestCase):
    async def _unlock(self, device):
        dp = device.datapoints.get_or_create(6, TuyaBLEDataPointType.DT_BOOL, False)
        await dp.set_value(True)

    async def test_unlock_without_unlock_check_fails_before_connecting(self):
        device = make_device()
        device._ensure_connected = AsyncMock()
        with self.assertRaisesRegex(TuyaBLEDeviceError, "ble_unlock_check"):
            await self._unlock(device)
        device._ensure_connected.assert_not_awaited()

    async def test_unlock_is_sent_as_dp71_v4_write(self):
        device = make_device(ble_unlock_check=UNLOCK_CHECK)
        device._ensure_connected = AsyncMock()
        device._send_packet = AsyncMock(return_value=True)
        await self._unlock(device)
        device._ensure_connected.assert_awaited_once()
        code, data, wait = device._send_packet.await_args.args
        self.assertEqual(code, TuyaBLECode.FUN_SENDER_DPS_V4)
        self.assertTrue(wait)
        self.assertEqual(
            data.hex(),
            "000000000147000013ffff0001"
            + b"12345678".hex()
            + "01aabbccdd0001",
        )

    async def test_no_ack_reconnects_and_retries_once(self):
        device = make_device(ble_unlock_check=UNLOCK_CHECK)
        device._ensure_connected = AsyncMock()
        device.soft_disconnect = AsyncMock()
        device._send_packet = AsyncMock(side_effect=[False, True])
        with patch.object(transport._LOGGER, "disabled", True):
            await self._unlock(device)
        self.assertEqual(device._send_packet.await_count, 2)
        self.assertEqual(device._ensure_connected.await_count, 2)
        device.soft_disconnect.assert_awaited_once()

    async def test_connect_failure_retries_then_clear_error(self):
        device = make_device(ble_unlock_check=UNLOCK_CHECK)
        device._ensure_connected = AsyncMock(
            side_effect=transport.BleakNotFoundError()
        )
        device.soft_disconnect = AsyncMock()
        device._send_packet = AsyncMock()
        with self.assertRaisesRegex(TuyaBLEDeviceError, "asleep or out of range"):
            await self._unlock(device)
        self.assertEqual(device._ensure_connected.await_count, 2)
        device._send_packet.assert_not_awaited()

    async def test_lock_command_does_not_need_unlock_check(self):
        device = make_device()
        device._ensure_connected = AsyncMock()
        device._send_packet = AsyncMock(return_value=True)
        dp = device.datapoints.get_or_create(46, TuyaBLEDataPointType.DT_BOOL, False)
        await dp.set_value(True)
        self.assertEqual(
            device._send_packet.await_args.args[1].hex(), "00000000012e00000101"
        )


class UnlockCheckOptionTests(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(normalize_ble_unlock_check(None), "")
        self.assertEqual(normalize_ble_unlock_check("  "), "")
        self.assertEqual(normalize_ble_unlock_check(UNLOCK_CHECK), UNLOCK_CHECK)
        self.assertEqual(
            normalize_ble_unlock_check(f' "{UNLOCK_CHECK[:10]} {UNLOCK_CHECK[10:]}" '),
            UNLOCK_CHECK,
        )
        self.assertIsNone(normalize_ble_unlock_check("not base64!"))
        self.assertIsNone(
            normalize_ble_unlock_check(base64.b64encode(b"short").decode())
        )


if __name__ == "__main__":
    unittest.main()
