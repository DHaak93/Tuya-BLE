"""Admin test service: send one raw V4 write and report the answers."""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import voluptuous as vol
from homeassistant.exceptions import Unauthorized

from custom_components.tuya_local_ble import raw_command
from custom_components.tuya_local_ble.tuya_ble.const import (
    TuyaBLECode,
    TuyaBLEDataPointType,
)

from tests.test_knob_lock import make_device


def _hass(device, is_admin=True):
    return SimpleNamespace(
        data={"tuya_local_ble": {"entry-1": SimpleNamespace(device=device)}},
        auth=SimpleNamespace(
            async_get_user=AsyncMock(
                return_value=SimpleNamespace(is_admin=is_admin)
            )
        ),
    )


def _call(payload="00000000012e01000101", user_id="u1", listen=0):
    data = raw_command.SCHEMA(
        {"device_id": "dev-1", "payload": payload, "listen_seconds": listen}
    )
    return SimpleNamespace(data=data, context=SimpleNamespace(user_id=user_id))


class RawCommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        registry = MagicMock()
        registry.async_get.return_value = SimpleNamespace(
            config_entries={"entry-1"}
        )
        patcher = patch.object(raw_command.dr, "async_get", return_value=registry)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_payload_validation(self):
        self.assertEqual(
            raw_command._payload("00 00 00 00 01 2e"), bytes.fromhex("00000000012e")
        )
        for bad in ("", "abc", "zz", "00" * 201):
            with self.assertRaises(vol.Invalid):
                raw_command._payload(bad)

    async def test_sends_payload_and_returns_reports_after_the_ack(self):
        device = make_device("qo5lsfsn")

        async def connect():
            # Connect-time snapshot: not an answer to the command.
            device._datapoints._update_from_device(
                47, 0, 0, TuyaBLEDataPointType.DT_BOOL, True
            )
            device._fire_callbacks([device.datapoints[47]])

        async def send(code, data, wait):
            device._datapoints._update_from_device(
                47, 0, 0, TuyaBLEDataPointType.DT_BOOL, False
            )
            device._datapoints._update_from_device(
                71, 0, 0, TuyaBLEDataPointType.DT_RAW, b"secret-check-bytes"
            )
            device._fire_callbacks(
                [device.datapoints[47], device.datapoints[71]]
            )
            return True

        device._ensure_connected = AsyncMock(side_effect=connect)
        device._send_packet = AsyncMock(side_effect=send)
        result = await raw_command.async_send_raw_command(_hass(device), _call())
        code, data, wait = device._send_packet.await_args.args
        self.assertEqual(code, TuyaBLECode.FUN_SENDER_DPS_V4)
        self.assertEqual(data.hex(), "00000000012e01000101")
        self.assertTrue(result["acknowledged"])
        self.assertEqual(
            result["reports"],
            [
                {"dp_id": 47, "type": "DT_BOOL", "value": False},
                {"dp_id": 71, "type": "DT_RAW", "value": "<18 bytes, hidden>"},
            ],
        )
        self.assertNotIn("secret", str(result))
        self.assertEqual(device._callbacks, [])

    async def test_no_ack_is_reported(self):
        device = make_device("qo5lsfsn")
        device._ensure_connected = AsyncMock()
        device._send_packet = AsyncMock(return_value=False)
        result = await raw_command.async_send_raw_command(_hass(device), _call())
        self.assertFalse(result["acknowledged"])

    async def test_non_admin_is_refused(self):
        device = make_device("qo5lsfsn")
        device._send_packet = AsyncMock()
        with self.assertRaises(Unauthorized):
            await raw_command.async_send_raw_command(
                _hass(device, is_admin=False), _call()
            )
        device._send_packet.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
