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
