# Orion DL026HA support (fork patch)

The Orion DL026HA fingerprint knob lock is sold at Bunnings Australia. It is a Tuya
Bluetooth-only sub-device:

| Field        | Value      |
|--------------|------------|
| Category     | `jtmspro`  |
| Product ID   | `yjzyyfqc` |
| Model        | `DL026HA`  |

Upstream does not know `yjzyyfqc`, so it creates no entities for the lock. This fork
treats `yjzyyfqc` as an **alias of the HL Knob-2 (`ikphogdj`)**. Every mapping and
code path keyed on `ikphogdj` has an identical `yjzyyfqc` entry. The `ikphogdj` entries
are unchanged.

## What was aliased

All paths are under `custom_components/tuya_local_ble/`.

| File | Change |
|------|--------|
| `devices.py` | New product `yjzyyfqc`, name "Orion DL026HA" |
| `lock.py` | Copy of the lock mapping (unlock DP 6, lock DP 46, state DP 47 with `value_means_locked=False`, no-op DP 52, `keep_connect=False`); added to `OPTIMISTIC_PRODUCTS` |
| `sensor.py` | Copy of the sensors: battery % (DP 8), battery_state (DP 9), last fingerprint unlock slot (DP 12) |
| `switch.py` | Copy of the auto-lock switch (DP 33), plus the 30 s linger after toggling it |
| `select.py` | Copy of the beep volume select (DP 31), plus the "sticky option" behaviour |
| `tuya_ble/tuya_ble.py` | FD50 device-info handshake (`\x00\xf3` payload, protocol v2 header), standard 20-byte MTU chunking for DEVICE_INFO, and the `_parse_ikphogdj_datapoints_v4` report parser |

`binary_sensor.py` and `number.py` have no `ikphogdj` entries, so they were not
changed. `manifest.json` version: `0.1` → `0.1.1-dh1`.

## Unverified: check these on a real DL026HA

The HL Knob-2 values were confirmed by HCI captures of *that* lock. None of them have
been checked on a DL026HA.

1. **Lock state polarity (DP 47).** HL Knob-2: `1` = unlocked, `0` = locked. If the
   DL026HA is inverted, HA will show the opposite state. The fix is
   `value_means_locked=True`.
2. **Unlock / lock commands (DP 6 / DP 46).** The V4 remote-unlock frame needs the
   device's `ble_unlock_check` value from Tuya Cloud in `devices.json`. Without it,
   remote unlock fails with a configuration error.
3. **Unlock method / user ID.** The HL Knob-2 mapping has **no** unlock-method or
   user-ID sensor. It only has DP 12, the fingerprint slot index of the last
   fingerprint unlock. Password, card or app unlocks (usually DPs 13/15/19 etc. in
   jtmspro) are not mapped. If the DL026HA reports them on other DPs, nothing shows up
   for them.
4. **Auto-lock (DP 33) and beep volume (DP 31).** Assumed from the HL Knob-2 cloud
   schema. Check that the DL026HA's Tuya cloud DP list has both. The select's options
   `mute/low/normal/high` must match the enum order.
5. **Battery state (DP 9).** Never seen over BLE even on the HL Knob-2.
6. **Transport quirks.** The handshake payload, protocol-v2 header, 20-byte DEVICE_INFO
   chunking and V4 report framing are firmware-specific. If the DL026HA uses a
   different TuyaOS build, the connection or state parsing may fail. Symptoms: the
   device never goes past "device info" in debug logs, or state never updates.

Compare against the DL026HA's DP list from Tuya IoT Platform → Device Debugging, or
with debug logging for `custom_components.tuya_local_ble`.

## Verified on a real DL026HA (Dec 2026, `0.1.1-dh3`)

Lock state (DP 47), battery (DP 8) and auto-lock work. The following was fixed
after debug logs from a real lock:

- **Fingerprint unlocks.** The lock reports them as `FUN_RECEIVE_TIME_DP_V4`
  records, e.g. `000000000c0000016b185edc 0c02000400000000`: a 12-byte header
  (`sn:4`, `flags:1`, `00 00`, `time_type=01`, 4-byte Unix time in seconds),
  then normal V4 DP records (`dp_id:1 type:1 len:2 value`). DP 12 holds the
  fingerprint slot (0 = first enrolled finger). These are now parsed for
  `ikphogdj`/`yjzyyfqc` only. The DPs update the **Last Fingerprint Slot**
  sensor, and every record fires a `tuya_local_ble_lock_event` event:

  ```yaml
  event_type: tuya_local_ble_lock_event
  data:
    device_id: <Home Assistant device id>
    address: 29:11:5F:A6:86:9C
    tuya_device_id: <Tuya device id>
    method: fingerprint
    slot: 0
    dp_id: 12
    timestamp: "2026-12-08T19:47:40+00:00"   # from the lock's clock
  ```

  The event fires on every unlock, even when the same finger is used twice in
  a row; the sensor state only changes when the slot changes.
- **Remote unlock/lock raised "BLE device returned error code 0".** The
  `yjzyyfqc` alias was missing from the command path, so commands fell through
  to a generic "protocol 3 only" branch and failed without sending anything.
  Commands now connect first (30 s per attempt). If the connect fails or the lock
  does not acknowledge, the integration reconnects and retries once, then
  reports a clear "asleep or out of range" error.
- **Remote unlock needs `ble_unlock_check`.** Enter it under
  *Settings > Devices & services > Tuya Local BLE > (the lock) > Configure*.
  No need to re-add the device. Get it from the Tuya IoT Platform API Explorer:
  `GET /v1.0/devices/{device_id}/status` (Smart Home Basic Service) or
  `GET /v1.0/iot-03/devices/{device_id}/status` (IoT Core), status code
  `ble_unlock_check`. Copy the whole base64 value.
- **Battery state (DP 9)** is not sent over BLE by this lock, so the sensor was
  removed for `yjzyyfqc`. It always showed "Unknown" next to the real battery %.
  Delete the leftover entity in Home Assistant if it stays as "unavailable".

## Orion DL018HA and DL033HA (`0.1.1-dh4`)

Two more Bunnings Orion Grid Connect Bluetooth locks, added from their Tuya
cloud data models (`GET /v2.0/cloud/thing/{device_id}/model`, 12 Dec 2026):

| Model | Lock | Category | Product ID |
|-------|------|----------|------------|
| DL018HA | Fingerprint deadbolt | `jtmspro` | `qo5lsfsn` |
| DL033HA | Fingerprint lever | `jtmspro` | `xgh903ia` |

Both use the same jtmspro DPs as the DL026HA for everything this integration
maps (8, 12, 21, 31, 33, 46, 47, 71), so they join the HL Knob-2 / DL026HA
transport (`KNOB_LOCK_PRODUCTS` in `tuya_ble/tuya_ble.py`): FD50 handshake,
on-demand connect, time-stamped record reports and V4 command writes.

Entities: lock (unlock via DP 71 `ble_unlock_check`, lock DP 46, state DP 47),
battery % (DP 8), last fingerprint slot (DP 12), last alarm (DP 21,
`alarm_lock` enum), auto-lock switch (DP 33) and lock volume (DP 31).

Differences from the DL026HA, all taken from the cloud schemas:

- **Volume (DP 31).** DL018HA: `off`, `on`. DL033HA: `mute`, `low`, `normal`,
  `high`. The select writes the option's position, so the list must match each
  product's enum order.
- **More lock events.** Besides fingerprint (DP 12), password (DP 13), card
  (DP 15) unlocks and the doorbell button (DP 24, DL018HA and DL033HA) fire
  `tuya_local_ble_lock_event` with `method` `password`, `card` or `doorbell`
  when the lock sends them as records. Only DP 12 has been seen over BLE so far.
- **Not mapped yet:** auto-lock delay (DP 36; DL018HA 0-60, DL033HA 1-1800 s).
  The knob command path has no verified framing for integer writes, so it is
  left out rather than guessed.

Remote unlock needs each lock's `ble_unlock_check`, as for the DL026HA.

**Still to check on real locks:** lock-state polarity (DP 47), that DP 21/24
arrive over BLE, and the volume write on each model.

### DL026HA volume fix

The DL026HA's cloud schema has only `mute` and `normal` for DP 31, but the
select offered `mute/low/normal/high`. Choosing "normal" sent 2, a value the
lock does not have, and the lock's real "normal" (1) showed as "low". The
options are now `mute`, `normal`.

### DL018HA status reports (`0.1.1-dh5`)

A real DL018HA connected and paired on the first try, but every status report
was dropped as "unrecognized ikphogdj V4 payload". Its reports start with
`00 f0 00 00` where the HL Knob-2 / DL026HA send `00 00 00 00`; the rest of the
frame (`<counter> 80 <kind> <dp_id> <type> <len:2> <value>`) is the same. The
parser now also accepts a non-zero first word when the one DP record fills the
frame exactly. Frames seen: battery 55 % (DP 8), auto-lock off (DP 33),
auto-lock delay 60 (DP 36), volume on (DP 31), locked (DP 47 = 0).

### DL018HA lock command and lock state (`0.1.1-dh6`)

Tested on the real front door, 13 Dec 2026:

- **Unlock works** (DP 71 built from `ble_unlock_check`). When the bolt moves,
  the lock pushes DP 47 = 1. The DP 47 polarity matches the DL026HA.
- **The DP 46 lock write is acknowledged (result 0) but ignored.** The lock
  sends no DP back and the bolt stays out. Home Assistant still showed
  "locked", because the knob path sets the state as soon as a command is
  acknowledged.
- **A full status snapshot (with DP 47) comes only on a fresh connection.** A
  status request on a link that is already open gets no DPs back.
- **Locking by hand is not reported** unless Home Assistant happens to be
  connected.

Changes:

- **Lock = DP 71 with the open/close flag set to close.** This was the
  `0.1.1-dh6` attempt. On the lock it was acknowledged and DP 71 was echoed
  back, but the bolt did not move. It was replaced in `0.1.1-dh7` (below).
- **The DL018HA lock entity shows what the lock reports**
  (`CONFIRMED_STATE_PRODUCTS` in `lock.py`). After a command it shows
  locking/unlocking and waits up to 10 s for DP 47. If none comes, it drops the
  link and reads a fresh-connection snapshot. If the lock reports a different
  state from the one asked for, that state is shown and a warning is logged.
- **Knob locks re-read their status when their advertisement changes.** This
  covers the DL026HA, DL018HA and DL033HA. A change in the advertisement's
  service or manufacturer data triggers a status read on a fresh connection. It
  happens at most every 120 s, and only when no link is open. It is not yet
  known whether these locks change their advertisement on a manual lock. The
  change is logged at debug level ("Advertisement changed").

### DL018HA lock as a typed DP 46 write (`0.1.1-dh7`)

The DP 46 write copied from the DL026HA capture, `2e 00 0001 01`, has type
byte `00`. The DL018HA's own bool reports all use type `01`, for example
`2f 01 0001 00` for DP 47. For `qo5lsfsn` (`TYPED_LOCK_PRODUCTS`), lock now
sends `2e 01 0001 01`. That is the same framing as the auto-lock (DP 33)
write. Not yet confirmed on the lock.

Two fixes from the `0.1.1-dh6` test:

- **Timing.** The confirm wait counted a DP 47 that arrived in the
  connect-time status snapshot, before the command was sent, as the lock's
  answer. Only reports after the command is acknowledged count now.
- **No false "jammed".** The old jam rule flagged a lock that ignored the
  command as jammed once a mismatching report came in more than 12 s later.
  The DL018HA entity now just shows the reported state.

The advertisement-change refresh did fire on the DL018HA, at 14:56:58 on
13 Dec.

### Raw command test service (`0.1.1-dh7`)

`tuya_local_ble.send_raw_command` is an admin-only test service for trying
command framings without a code change or a restart. It takes three fields:
`device_id`, `payload` (hex) and `listen_seconds` (default 5).

It sends one `FUN_SENDER_DPS_V4` write over the integration's own
connection, then returns two things:

- `acknowledged`: whether the device acknowledged the write.
- `reports`: the datapoints the device reported afterwards. Reports from the
  connect-time snapshot are left out. DP 71 is shown by length only, because
  it echoes `ble_unlock_check`.

Example: the DL018HA typed lock write is
`{"device_id": "...", "payload": "00000000012e01000101"}`.

### DL018HA unlock records and hand turns (`0.1.1-dh8`)

The DL018HA sends fingerprint unlocks as the same time-stamped records as the
DL026HA, but fills in the `sn` and `flags` bytes. For example, fingerprint 2
on 13 Dec 2026 was sent as `000f1006 e8 0000 01 6b1eb5cd 0c02000400000002`.
The parser no longer requires a zero `sn`, so these records now update the
**Last Fingerprint Slot** sensor and fire `tuya_local_ble_lock_event`.

Turning the knob by hand sends nothing, even while HA is connected. Only
fingerprint, app and HA commands report the bolt (DP 47), so the lock state
can be wrong after a hand turn until the next electronic operation.

### Repeated records and the `delayed` flag (`0.1.1-dh9`)

On a fresh connection, the DL018HA sends its last record report again. For
example, the 3:12pm fingerprint unlock was re-sent at 3:31pm on 13 Dec 2026.

- **Repeats are skipped.** The device remembers the last 32 record reports
  and skips an exact repeat. Repeats are still acknowledged to the lock. A
  real second unlock carries a different lock time, so it still counts.
- **Late records are flagged.** That memory is lost on an HA restart, so the
  first connection after one can bring the last record back once. Each
  `tuya_local_ble_lock_event` now has `delayed: true` when the record's lock
  time is more than 120 s old on arrival. Notifications meant to be live
  should use the condition `{{ not trigger.event.data.delayed }}`.

A fresh connection also gives the real bolt position (DP 47). After the front
door was locked by hand, reconnecting at 3:31pm read "locked". This works
even though the lock doesn't report a hand turn while connected.

### Knob locks connect only while in use (`0.1.1-dh10`)

Up to `0.1.1-dh9`, HA held a BLE link to each knob-family lock
(`KNOB_LOCK_PRODUCTS`) and reconnected whenever the lock hung up. The DL018HA
kept one link open for 20+ minutes. Two things followed:

- An open link doesn't report hand turns of the deadbolt.
- The DL026HA went from 100 % on 9 Dec to 83 % on 13 Dec, about 4 % a day.

These locks are now on demand (`is_on_demand`):

- **Release after use.** After a command or a status read (startup,
  advertisement change), HA lingers until the link has been quiet for
  15-30 s, then disconnects. A later linger takes over from an earlier one,
  and a linger never holds a link for more than 300 s.
- **No reconnect.** HA does not reconnect when the lock hangs up.
- **Entities stay available.** Battery, fingerprint slot and the other
  entities stay available, showing the last value, while disconnected.

The trade-off: fingerprint unlocks, passage mode and other lock-side
changes are no longer pushed live. HA learns about them when the lock's
advertisement changes (which triggers a status read) or at the next
connection. Unlock records then arrive with their lock time and
`delayed: true`.

The optional scheduled status poll (the integration's poll interval option,
off by default) now also releases the link after each read (`0.1.1-dh11`).
For on-demand locks, the poll is a cheap backstop for state changes that the
advertisement refresh misses: one short connection per interval.

`0.1.1-dh12`:

- **Shorter wait after polls.** After a scheduled poll, the link is released
  once it has been quiet for 5 s instead of 15 s. The status snapshot
  arrives within about a second. At a 2-minute poll, each lock is connected
  for roughly 10 s every 2 minutes.
- **Unlock check kept.** The options form keeps the stored
  `ble_unlock_check` when a submit leaves the field out. Before this,
  setting only the poll interval through the API cleared it. The flip side:
  blanking the field in the form no longer clears it.
