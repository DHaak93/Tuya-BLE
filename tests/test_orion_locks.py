"""Orion DL018HA (qo5lsfsn) and DL033HA (xgh903ia): same knob-lock transport
and entities as the DL026HA (yjzyyfqc), with their own volume options."""

import asyncio
import enum
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import homeassistant.const as ha_const

if not hasattr(ha_const, "UnitOfRatio"):
    # Older Home Assistant test installs (Python 3.12) predate UnitOfRatio,
    # which sensor.py imports. Only the mapping tables are needed here.
    class UnitOfRatio(enum.StrEnum):
        PARTS_PER_MILLION = "ppm"

    ha_const.UnitOfRatio = UnitOfRatio

from custom_components.tuya_local_ble import devices, lock, select, sensor, switch
from custom_components.tuya_local_ble.const import LOCK_EVENT
from custom_components.tuya_local_ble.devices import (
    LOCK_EVENT_DPS,
    TuyaBLECoordinator,
    devices_database,
)
from custom_components.tuya_local_ble.tuya_ble import tuya_ble as transport
from custom_components.tuya_local_ble.tuya_ble.const import (
    TuyaBLECode,
    TuyaBLEDataPointType,
)

from tests.test_knob_lock import (
    LEFT_THUMB,
    LEFT_THUMB_TIME,
    UNLOCK_CHECK,
    make_device,
)

DL018HA = "qo5lsfsn"
DL033HA = "xgh903ia"
NEW_LOCKS = (DL018HA, DL033HA)


def products(module):
    return module.mapping["jtmspro"].products


class ProductTests(unittest.TestCase):
    def test_names(self):
        jtmspro = devices_database["jtmspro"].products
        self.assertEqual(jtmspro[DL018HA].name, "Orion DL018HA")
        self.assertEqual(jtmspro[DL033HA].name, "Orion DL033HA")

    def test_use_knob_lock_paths(self):
        for pid in NEW_LOCKS:
            self.assertIn(pid, transport.KNOB_LOCK_PRODUCTS)
            self.assertIn(pid, transport.KNOB_COMMAND_PRODUCTS)
            self.assertIn(pid, lock.OPTIMISTIC_PRODUCTS)
        self.assertIn("c6hfl8bt", transport.KNOB_COMMAND_PRODUCTS)
        self.assertNotIn("c6hfl8bt", transport.KNOB_LOCK_PRODUCTS)


class EntityMappingTests(unittest.TestCase):
    def test_lock_matches_dl026ha(self):
        dl026 = products(lock)["yjzyyfqc"][0]
        for pid in NEW_LOCKS:
            (m,) = products(lock)[pid]
            self.assertEqual(
                (m.dp_id_unlock, m.dp_id_lock, m.dp_id, m.value_means_locked),
                (dl026.dp_id_unlock, dl026.dp_id_lock, 47, False),
            )
            self.assertFalse(m.keep_connect)

    def test_auto_lock_switch(self):
        for pid in NEW_LOCKS:
            (m,) = products(switch)[pid]
            self.assertEqual((m.dp_id, m.description.key), (33, "automatic_lock"))

    def test_sensors(self):
        for pid in NEW_LOCKS:
            dps = {m.dp_id: m for m in products(sensor)[pid]}
            self.assertEqual(sorted(dps), [8, 12, 21])
            # Cloud schema order of alarm_lock (DP 21).
            self.assertEqual(dps[21].description.options[0], "wrong_finger")
            self.assertEqual(dps[21].description.options[10], "low_battery")
            self.assertEqual(dps[21].description.options[14], "wrong_unlock")
            self.assertEqual(len(dps[21].description.options), 15)

    def test_volume_options_follow_each_cloud_schema(self):
        def options(pid):
            (m,) = products(select)[pid]
            self.assertEqual(m.dp_id, 31)
            return m.description.options

        self.assertEqual(options("yjzyyfqc"), ["mute", "normal"])
        self.assertEqual(options(DL018HA), ["off", "on"])
        self.assertEqual(options(DL033HA), ["mute", "low", "normal", "high"])


class LockEventTests(unittest.TestCase):
    def _fire(self, pid, dp_id, dp_type, value):
        device = make_device(pid)
        device._datapoints._update_from_device(
            dp_id, LEFT_THUMB_TIME, 0, dp_type, value
        )
        fired = []
        coordinator = SimpleNamespace(
            _device=device,
            hass=SimpleNamespace(
                bus=SimpleNamespace(async_fire=lambda *a: fired.append(a))
            ),
            _ha_device_id=lambda: "ha-device-1",
        )
        TuyaBLECoordinator._async_handle_record(
            coordinator, [device.datapoints[dp_id]]
        )
        return fired

    def test_unlock_methods_and_doorbell(self):
        cases = [
            (12, TuyaBLEDataPointType.DT_VALUE, 3, "fingerprint"),
            (13, TuyaBLEDataPointType.DT_VALUE, 1, "password"),
            (15, TuyaBLEDataPointType.DT_VALUE, 2, "card"),
            (24, TuyaBLEDataPointType.DT_BOOL, True, "doorbell"),
        ]
        for pid in NEW_LOCKS:
            for dp_id, dp_type, value, method in cases:
                (event,) = self._fire(pid, dp_id, dp_type, value)
                self.assertEqual(event[0], LOCK_EVENT)
                self.assertEqual(
                    (event[1]["method"], event[1]["slot"], event[1]["dp_id"]),
                    (method, value, dp_id),
                )

    def test_dl026ha_events_unchanged(self):
        self.assertEqual(LOCK_EVENT_DPS["yjzyyfqc"], {12: "fingerprint"})
        self.assertEqual(
            self._fire("yjzyyfqc", 13, TuyaBLEDataPointType.DT_VALUE, 1), []
        )


class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_fingerprint_record_report_is_parsed(self):
        for pid in NEW_LOCKS:
            device = make_device(pid)
            records = []
            device.register_record_callback(
                lambda dps: records.append([(d.id, d.value) for d in dps])
            )
            with (
                patch.object(
                    transport.time, "time", return_value=LEFT_THUMB_TIME + 2
                ),
                patch.object(device, "_send_response", new=AsyncMock()),
            ):
                device._handle_command_or_response(
                    40, 0, TuyaBLECode.FUN_RECEIVE_TIME_DP_V4, LEFT_THUMB
                )
            self.assertEqual(records, [[(12, 0)]])

    async def test_dl018ha_record_with_sequence_number_is_parsed(self):
        # Real DL018HA fingerprint unlock (slot 2), 13 Dec 2026 04:12:13 UTC:
        # sn and flags are filled in, unlike the DL026HA's zero header.
        report = bytes.fromhex("000f1006e80000016b1eb5cd0c02000400000002")
        device = make_device(DL018HA)
        records = []
        device.register_record_callback(
            lambda dps: records.append([(d.id, d.value, d.timestamp) for d in dps])
        )
        with (
            patch.object(transport.time, "time", return_value=0x6B1EB5CD + 2),
            patch.object(device, "_send_response", new=AsyncMock()),
        ):
            device._handle_command_or_response(
                25, 0, TuyaBLECode.FUN_RECEIVE_TIME_DP_V4, report
            )
        self.assertEqual(records, [[(12, 2, float(0x6B1EB5CD))]])
        self.assertEqual(device.datapoints[12].value, 2)

    async def test_repeated_record_is_handled_once(self):
        # The DL018HA re-sent this record on reconnecting 19 minutes later.
        report = bytes.fromhex("000f1006e80000016b1eb5cd0c02000400000002")
        device = make_device(DL018HA)
        records = []
        device.register_record_callback(
            lambda dps: records.append([(d.id, d.value) for d in dps])
        )
        with (
            patch.object(transport.time, "time", return_value=0x6B1EB5CD + 2),
            patch.object(device, "_send_response", new=AsyncMock()) as ack,
        ):
            for seq in (25, 4):
                device._handle_command_or_response(
                    seq, 0, TuyaBLECode.FUN_RECEIVE_TIME_DP_V4, report
                )
            # A new record (another sn) still counts.
            device._handle_command_or_response(
                9, 0, TuyaBLECode.FUN_RECEIVE_TIME_DP_V4,
                bytes.fromhex("000f1007e80000016b1eb6000c02000400000001"),
            )
        self.assertEqual(records, [[(12, 2)], [(12, 1)]])
        self.assertEqual(ack.call_count, 3)

    def test_lock_event_marks_late_records_delayed(self):
        device = make_device(DL018HA)
        record = SimpleNamespace(id=12, value=2, timestamp=1000.0)
        with patch.object(devices.time, "time", return_value=1000.0 + 30):
            self.assertFalse(
                devices.build_lock_event_data(device, "d", "fingerprint", record)["delayed"]
            )
        with patch.object(devices.time, "time", return_value=1000.0 + 1140):
            self.assertTrue(
                devices.build_lock_event_data(device, "d", "fingerprint", record)["delayed"]
            )

    async def test_unlock_lock_and_volume_use_knob_v4_writes(self):
        for pid in NEW_LOCKS:
            device = make_device(pid, ble_unlock_check=UNLOCK_CHECK)
            device._ensure_connected = AsyncMock()
            device._send_packet = AsyncMock(return_value=True)

            unlock = device.datapoints.get_or_create(
                6, TuyaBLEDataPointType.DT_BOOL, False
            )
            await unlock.set_value(True)
            self.assertTrue(
                device._send_packet.await_args.args[1].hex().startswith(
                    "000000000147"
                )
            )

            manual_lock = device.datapoints.get_or_create(
                46, TuyaBLEDataPointType.DT_BOOL, False
            )
            await manual_lock.set_value(True)
            expected_lock = (
                DL018HA_LOCK if pid == DL018HA else "00000000012e00000101"
            )
            self.assertEqual(
                device._send_packet.await_args.args[1].hex(), expected_lock
            )

            volume = device.datapoints.get_or_create(
                31, TuyaBLEDataPointType.DT_ENUM, 0
            )
            await volume.set_value(1)
            self.assertEqual(
                device._send_packet.await_args.args[1].hex(),
                "00000000011f0400" + "0101",
            )
            for call in device._send_packet.await_args_list:
                self.assertEqual(call.args[0], TuyaBLECode.FUN_SENDER_DPS_V4)


class DL018HALockCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_lock_is_typed_dp46(self):
        device = make_device(DL018HA, ble_unlock_check=UNLOCK_CHECK)
        device._ensure_connected = AsyncMock()
        device._send_packet = AsyncMock(return_value=True)
        dp = device.datapoints.get_or_create(46, TuyaBLEDataPointType.DT_BOOL, False)
        await dp.set_value(True)
        code, data, wait = device._send_packet.await_args.args
        self.assertEqual(code, TuyaBLECode.FUN_SENDER_DPS_V4)
        self.assertTrue(wait)
        self.assertEqual(data.hex(), DL018HA_LOCK)

    async def test_lock_does_not_need_unlock_check(self):
        device = make_device(DL018HA)
        device._ensure_connected = AsyncMock()
        device._send_packet = AsyncMock(return_value=True)
        dp = device.datapoints.get_or_create(46, TuyaBLEDataPointType.DT_BOOL, False)
        await dp.set_value(True)
        self.assertEqual(device._send_packet.await_args.args[1].hex(), DL018HA_LOCK)

    async def test_dl026ha_lock_unchanged(self):
        device = make_device("yjzyyfqc", ble_unlock_check=UNLOCK_CHECK)
        device._ensure_connected = AsyncMock()
        device._send_packet = AsyncMock(return_value=True)
        dp = device.datapoints.get_or_create(46, TuyaBLEDataPointType.DT_BOOL, False)
        await dp.set_value(True)
        self.assertEqual(
            device._send_packet.await_args.args[1].hex(), "00000000012e00000101"
        )

    async def test_wait_for_dp_report(self):
        device = make_device(DL018HA)
        since = transport.time.monotonic()
        self.assertFalse(await device.wait_for_dp_report(47, since, 0.05))
        device._datapoints._update_from_device(
            47, 0, 0, TuyaBLEDataPointType.DT_BOOL, False
        )
        device._fire_callbacks([device.datapoints[47]])
        self.assertTrue(await device.wait_for_dp_report(47, since, 0.05))
        self.assertFalse(await device.wait_for_dp_report(8, since, 0.05))


class ConfirmedLockStateTests(unittest.IsolatedAsyncioTestCase):
    """The DL018HA entity shows what the lock reports, not what was asked."""

    def _entity(self, device):
        (mapping,) = products(lock)[DL018HA]
        entity = object.__new__(lock.TuyaBLELock)
        entity._device = device
        entity._mapping = mapping
        entity._current_state = lock.LockState.UNLOCKED
        entity._target_state = None
        entity._commanded = False
        entity._commanded_timer = None
        entity._isjammed = False
        entity._attr_changed_by = None
        tasks = []
        entity._hass = SimpleNamespace(create_task=tasks.append)
        entity.async_write_ha_state = lambda: None
        entity._update_attrs = lambda: None
        return entity, tasks

    def _report(self, entity, bolt_out):
        device = entity._device
        device._datapoints._update_from_device(
            47, 0, 0, TuyaBLEDataPointType.DT_BOOL, not bolt_out
        )
        device._fire_callbacks([device.datapoints[47]])
        entity.update_device_state()

    async def test_lock_waits_for_the_bolt_report(self):
        device = make_device(DL018HA, ble_unlock_check=UNLOCK_CHECK)
        device._ensure_connected = AsyncMock()
        device._send_packet = AsyncMock(return_value=True)
        device.update = AsyncMock()
        device.soft_disconnect = AsyncMock()
        entity, tasks = self._entity(device)

        await entity._set_lock_state(lock.LockState.LOCKED)
        self.assertEqual(entity._current_state, lock.LockState.UNLOCKED)
        self.assertTrue(entity.is_locking)

        confirm = asyncio.ensure_future(tasks[0])
        await asyncio.sleep(0.05)
        self._report(entity, bolt_out=True)
        await confirm
        self.assertEqual(entity._current_state, lock.LockState.LOCKED)
        self.assertFalse(entity.is_locking)
        device.update.assert_not_awaited()

    async def test_no_report_reads_a_fresh_snapshot(self):
        device = make_device(DL018HA, ble_unlock_check=UNLOCK_CHECK)
        device._ensure_connected = AsyncMock()
        device._send_packet = AsyncMock(return_value=True)
        device.soft_disconnect = AsyncMock()
        entity, tasks = self._entity(device)

        async def snapshot():
            # The bolt was already out: only the fresh-connection snapshot
            # tells Home Assistant.
            self._report(entity, bolt_out=True)

        device.update = AsyncMock(side_effect=snapshot)
        with patch.object(lock, "CONFIRM_REPORT_SECONDS", 0.05):
            await entity._set_lock_state(lock.LockState.LOCKED)
            await tasks[0]
        device.soft_disconnect.assert_awaited()
        device.update.assert_awaited_once()
        self.assertEqual(entity._current_state, lock.LockState.LOCKED)

    async def test_snapshot_before_the_command_is_not_the_answer(self):
        # Connecting first brings a status snapshot (bolt in) before the
        # command goes out. It must not count as the lock's answer.
        device = make_device(DL018HA, ble_unlock_check=UNLOCK_CHECK)
        entity, tasks = self._entity(device)

        async def connect():
            self._report(entity, bolt_out=False)

        device._ensure_connected = AsyncMock(side_effect=connect)
        device._send_packet = AsyncMock(return_value=True)
        device.soft_disconnect = AsyncMock()
        device.update = AsyncMock()
        with (
            patch.object(lock, "CONFIRM_REPORT_SECONDS", 0.2),
            patch.object(lock._LOGGER, "disabled", True),
        ):
            await entity._set_lock_state(lock.LockState.LOCKED)
            confirm = asyncio.ensure_future(tasks[0])
            await asyncio.sleep(0.05)
            self.assertFalse(confirm.done())
            self._report(entity, bolt_out=True)
            await confirm
        device.update.assert_not_awaited()
        self.assertEqual(entity._current_state, lock.LockState.LOCKED)

    async def test_ignored_command_is_not_a_jam(self):
        device = make_device(DL018HA, ble_unlock_check=UNLOCK_CHECK)
        device._ensure_connected = AsyncMock()
        device._send_packet = AsyncMock(return_value=True)
        device.soft_disconnect = AsyncMock()
        entity, tasks = self._entity(device)

        async def late_snapshot():
            # The old jam rule fired once a mismatching report came in
            # more than 12 s after the command.
            entity._commanded_timer -= lock.timedelta(seconds=30)
            self._report(entity, bolt_out=False)

        device.update = AsyncMock(side_effect=late_snapshot)
        with (
            patch.object(lock, "CONFIRM_REPORT_SECONDS", 0.05),
            patch.object(lock._LOGGER, "disabled", True),
        ):
            await entity._set_lock_state(lock.LockState.LOCKED)
            await tasks[0]
        self.assertFalse(entity._isjammed)
        self.assertEqual(entity._current_state, lock.LockState.UNLOCKED)

    async def test_ignored_command_keeps_the_reported_state(self):
        device = make_device(DL018HA, ble_unlock_check=UNLOCK_CHECK)
        device._ensure_connected = AsyncMock()
        device._send_packet = AsyncMock(return_value=True)
        device.soft_disconnect = AsyncMock()
        entity, tasks = self._entity(device)
        device.update = AsyncMock(
            side_effect=lambda: self._report(entity, bolt_out=False)
        )
        with (
            patch.object(lock, "CONFIRM_REPORT_SECONDS", 0.05),
            patch.object(lock._LOGGER, "disabled", True),
        ):
            await entity._set_lock_state(lock.LockState.LOCKED)
            await tasks[0]
        self.assertEqual(entity._current_state, lock.LockState.UNLOCKED)
        self.assertFalse(entity.is_locking)


if __name__ == "__main__":
    unittest.main()


# Status reports from a real DL018HA right after connecting (12 Dec 2026).
# The first word is 00 f0 00 00, not zero as on the HL Knob-2 / DL026HA.
# DP46 manual_lock = true with the bool type byte (01). The DL026HA write
# has type 00 there, which the DL018HA acknowledges but ignores.
DL018HA_LOCK = "00000000012e01000101"

DL018HA_STATUS = {
    "00f000000080000802000400000037": (8, 55),  # battery %
    "00f000000080002001000100": (32, False),  # reverse_lock
    "00f00000008000240200040000003c": (36, 60),  # auto_lock_time
    "00f000000080002101000100": (33, False),  # automatic_lock
    "00f000000080001f04000101": (31, 1),  # beep_volume: on
    "00f000000080002f01000100": (47, False),  # lock_motor_state: locked
}


class DL018HAReportTests(unittest.TestCase):
    def test_status_reports_with_non_zero_first_word(self):
        device = make_device(DL018HA)
        for frame, (dp_id, value) in DL018HA_STATUS.items():
            device._parse_ikphogdj_datapoints_v4(bytes.fromhex(frame))
            self.assertEqual(device.datapoints[dp_id].value, value, frame)

    def test_non_zero_first_word_needs_exact_length(self):
        device = make_device(DL018HA)
        with patch.object(transport._LOGGER, "disabled", True):
            device._parse_ikphogdj_datapoints_v4(
                bytes.fromhex("00f000000080000802000400000037" + "00")
            )
            device._parse_ikphogdj_datapoints_v4(
                bytes.fromhex("00f0000000800008020004000000")
            )
        self.assertIsNone(device.datapoints[8])

    def test_zero_first_word_unchanged(self):
        device = make_device("yjzyyfqc")
        device._parse_ikphogdj_datapoints_v4(
            bytes.fromhex("000000000180000802000400000064")
        )
        self.assertEqual(device.datapoints[8].value, 100)
