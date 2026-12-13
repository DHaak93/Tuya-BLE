"""The Tuya BLE integration."""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import logging
import re
import time
from homeassistant.const import CONF_ADDRESS, CONF_DEVICE_ID

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity import (
    DeviceInfo,
    EntityDescription,
)
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
)

from home_assistant_bluetooth import BluetoothServiceInfoBleak
from .tuya_ble import (
    AbstaractTuyaBLEDeviceManager,
    TuyaBLEDataPoint,
    TuyaBLEDevice,
    TuyaBLEDeviceCredentials,
)
from .tuya_ble.tuya_ble import POLL_RELEASE_IDLE_LINK_SECONDS

from .keyman import HASSTuyaBLEDeviceManager
from .const import (
    DEVICE_DEF_MANUFACTURER,
    DOMAIN,
    FINGERBOT_BUTTON_EVENT,
    LOCK_EVENT,
    SET_DISCONNECTED_DELAY,
)

_LOGGER = logging.getLogger(__name__)


@dataclass
class TuyaBLEFingerbotInfo:
    switch: int
    mode: int
    up_position: int
    down_position: int
    hold_time: int
    reverse_positions: int
    manual_control: int = 0
    program: int = 0


@dataclass
class TuyaBLEProductInfo:
    name: str
    manufacturer: str = DEVICE_DEF_MANUFACTURER
    fingerbot: TuyaBLEFingerbotInfo | None = None

class TuyaBLEEntity(CoordinatorEntity):
    """Tuya BLE base entity."""

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: TuyaBLECoordinator,
        device: TuyaBLEDevice,
        product: TuyaBLEProductInfo,
        description: EntityDescription,
    ) -> None:
        super().__init__(coordinator)
        self._hass = hass
        self._coordinator = coordinator
        self._device = device
        self._product = product
        if description.translation_key is None:
            self._attr_translation_key = description.key
        self.entity_description = description
        self._attr_has_entity_name = True
        self._attr_device_info = get_device_info(self._device)
        self._attr_unique_id = f"{self._device.device_id}-{description.key}"

    @property
    def available(self) -> bool:
        """Return if entity is available."""
        if self._device.is_on_demand:
            # On-demand devices (e.g. j3n6jw2y) are disconnected most of the
            # time by design. Keep their entities available and showing the
            # last value received instead of flipping to "unavailable" every
            # time the BLE link is closed.
            return True
        return self._coordinator.connected

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self.async_write_ha_state()
        
# Datapoints that the lock reports as event records, per product, and the
# unlock method each one stands for. The DP value is the user/slot number.
LOCK_EVENT_DPS: dict[str, dict[int, str]] = {
    # DP 12 unlock_fingerprint: value is the fingerprint slot (0, 1, ...).
    "ikphogdj": {12: "fingerprint"},
    "yjzyyfqc": {12: "fingerprint"},
    # Orion DL018HA / DL033HA: same record DPs as the DL026HA, plus password
    # (13) and card (15) unlocks and the doorbell button (24, value true).
    # From the cloud schema; only DP 12 has been seen over BLE so far.
    **dict.fromkeys(
        ("qo5lsfsn", "xgh903ia"),
        {12: "fingerprint", 13: "password", 15: "card", 24: "doorbell"},
    ),
}


# A record whose lock time is older than this when it arrives is marked
# "delayed": the lock sent it again on a new connection (for example the
# first one after a Home Assistant restart) or held it while out of range.
LOCK_EVENT_DELAYED_SECONDS = 120


def build_lock_event_data(
    device: TuyaBLEDevice,
    ha_device_id: str | None,
    method: str,
    record: TuyaBLEDataPoint,
) -> dict:
    """Event data for LOCK_EVENT."""
    return {
        "device_id": ha_device_id,
        "address": device.address,
        "tuya_device_id": device.device_id,
        "method": method,
        "slot": record.value,
        "dp_id": record.id,
        "timestamp": datetime.fromtimestamp(
            record.timestamp, timezone.utc
        ).isoformat(),
        "delayed": time.time() - record.timestamp > LOCK_EVENT_DELAYED_SECONDS,
    }


class TuyaBLECoordinator(DataUpdateCoordinator[None]):
    """Data coordinator for receiving Tuya BLE updates."""

    def __init__(
        self,
        hass: HomeAssistant,
        device: TuyaBLEDevice,
        update_interval: timedelta | None = None,
    ) -> None:
        """Initialise the coordinator.

        When ``update_interval`` is set, DataUpdateCoordinator calls
        ``_async_update_data`` on that cadence, which forces a status refresh
        (connect, read, disconnect for on-demand devices). Left unset the
        coordinator stays push-only, as before.
        """
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=update_interval,
        )
        self._device = device
        self._disconnected: bool = True
        self._unsub_disconnect: CALLBACK_TYPE | None = None
        device.register_connected_callback(self._async_handle_connect)
        device.register_callback(self._async_handle_update)
        device.register_disconnected_callback(self._async_handle_disconnect)
        device.register_record_callback(self._async_handle_record)

    @property
    def connected(self) -> bool:
        return not self._disconnected

    @callback
    def _async_handle_connect(self) -> None:
        if self._unsub_disconnect is not None:
            self._unsub_disconnect()
        if self._disconnected:
            self._disconnected = False
            self.async_update_listeners()

    @callback
    def _async_handle_update(self, updates: list[TuyaBLEDataPoint]) -> None:
        """Just trigger the callbacks."""
        self._async_handle_connect()
        self.async_set_updated_data(None)
        info = get_device_product_info(self._device)
        if info and info.fingerbot and info.fingerbot.manual_control != 0:
            for update in updates:
                if update.id == info.fingerbot.switch and update.changed_by_device:
                    self.hass.bus.fire(
                        FINGERBOT_BUTTON_EVENT,
                        {
                            CONF_ADDRESS: self._device.address,
                            CONF_DEVICE_ID: self._device.device_id,
                        },
                    )

    @callback
    def _async_handle_record(self, records: list[TuyaBLEDataPoint]) -> None:
        """Fire LOCK_EVENT for lock event records (e.g. fingerprint unlocks)."""
        methods = LOCK_EVENT_DPS.get(self._device.product_id)
        if not methods:
            return
        for record in records:
            method = methods.get(record.id)
            if method is None:
                continue
            self.hass.bus.async_fire(
                LOCK_EVENT,
                build_lock_event_data(
                    self._device, self._ha_device_id(), method, record
                ),
            )

    def _ha_device_id(self) -> str | None:
        """Home Assistant device registry id of this lock, if registered."""
        entry = dr.async_get(self.hass).async_get_device(
            identifiers={(DOMAIN, self._device.address)}
        )
        return entry.id if entry else None

    @callback
    def _set_disconnected(self, _: None) -> None:
        """Invoke the idle timeout callback, called when the alarm fires."""
        self._disconnected = True
        self._unsub_disconnect = None
        self.async_update_listeners()

    @callback
    def _async_handle_disconnect(self) -> None:
        """Trigger the callbacks for disconnected."""
        if self._unsub_disconnect is None:
            delay: float = SET_DISCONNECTED_DELAY
            self._unsub_disconnect = async_call_later(
                self.hass, delay, self._set_disconnected
            )

    async def _async_update_data(self):
        """Fetch data from API endpoint.

        No-op unless a poll interval is configured. With one set, force a
        status refresh so sleepy/on-demand devices (e.g. battery locks) report
        fresh data on a schedule. Failures are swallowed: a missed poll (device
        asleep / out of range) should not mark every entity unavailable - the
        next advertisement/poll recovers it.
        """
        if self.update_interval is None:
            return
        try:
            await self._device.update()
            self._device.release_idle_link_soon(POLL_RELEASE_IDLE_LINK_SECONDS)
        except Exception:  # noqa: BLE001 - best effort periodic refresh
            _LOGGER.debug(
                "%s: Scheduled poll failed", self._device.address, exc_info=True
            )


@dataclass
class TuyaBLEData:
    """Data for the Tuya BLE integration."""

    title: str
    device: TuyaBLEDevice
    product: TuyaBLEProductInfo
    manager: HASSTuyaBLEDeviceManager
    coordinator: TuyaBLECoordinator
    cancel_status_updates: CALLBACK_TYPE | None = None


@dataclass
class TuyaBLECategoryInfo:
    products: dict[str, TuyaBLEProductInfo]
    info: TuyaBLEProductInfo | None = None


devices_database: dict[str, TuyaBLECategoryInfo] = {
    "co2bj": TuyaBLECategoryInfo(
        products={
            "59s19z5m": TuyaBLEProductInfo(  # device product_id
                name="CO2 Detector",
            ),
        },
    ),
    "ldcg": TuyaBLECategoryInfo(
        products={
            "poaanotz": TuyaBLEProductInfo(  # device product_id
                name="RV CO And Propane Gas Alarm",
            ),
        },
    ),
    "ms": TuyaBLECategoryInfo(
        products={
            **dict.fromkeys(
                [
                    "ludzroix",
                    "isk2p555"
                ],
                    TuyaBLEProductInfo(  # device product_id
                    name="Smart Lock",
                ),
            ),
        },
    ),
    "jtmspro": TuyaBLECategoryInfo(
        products={
            "rlyxv7pe":  # Gimdow device product_id
            TuyaBLEProductInfo(
                name="A1 PRO MAX",
            ),
            "hc7n0urm":  # Raykube A1 Ultra / A1 Pro Max TuyaOS FD50 lock
            TuyaBLEProductInfo(
                name="Raykube A1 Ultra",
            ),
            "y2yaegze":  # CTL20H SmartLock - TuyaOS FD50
            TuyaBLEProductInfo(
                name="CTL20H SmartLock",
            ),
            "ikphogdj":  # HL Knob-2, TuyaOS FD50 transport
            TuyaBLEProductInfo(
                name="HL Knob-2",
            ),
            "yjzyyfqc":  # Orion DL026HA (Bunnings AU) - alias of ikphogdj HL Knob-2, DPs not independently verified
            TuyaBLEProductInfo(
                name="Orion DL026HA",
            ),
            "qo5lsfsn":  # Orion DL018HA fingerprint deadbolt (Bunnings AU)
            TuyaBLEProductInfo(
                name="Orion DL018HA",
            ),
            "xgh903ia":  # Orion DL033HA fingerprint lever (Bunnings AU)
            TuyaBLEProductInfo(
                name="Orion DL033HA",
            ),
            "j3n6jw2y":  # model e1n2uw7o
            TuyaBLEProductInfo(
                name="Smart Lock",
            ),
            "nglqaett":  # HTMCKM5 B5
            TuyaBLEProductInfo(
                name="B5 Lock",
            ),
            "n1qxwwic":  # Evanshow Bluetooth lever handle
            TuyaBLEProductInfo(
                name="Evanshow Smart Lock",
            ),
            "qymgyczo":  # Evanshow Bluetooth lever handle (FD50, sec_key)
            TuyaBLEProductInfo(
                name="Evanshow Smart Lock",
            ),
            "2ufqcqqi":  # K5 Smart Key Box (FD50, classic login)
            TuyaBLEProductInfo(
                name="K5 Smart Key Box",
            ),
        },
    ),
    "szjqr": TuyaBLECategoryInfo(
        products={
            "3yqdo5yt": TuyaBLEProductInfo(  # device product_id
                name="CUBETOUCH 1s",
                fingerbot=TuyaBLEFingerbotInfo(
                    switch=1,
                    mode=2,
                    up_position=5,
                    down_position=6,
                    hold_time=3,
                    reverse_positions=4,
                ),
            ),
            "xhf790if": TuyaBLEProductInfo(  # device product_id
                name="CubeTouch II",
                fingerbot=TuyaBLEFingerbotInfo(
                    switch=1,
                    mode=2,
                    up_position=5,
                    down_position=6,
                    hold_time=3,
                    reverse_positions=4,
                ),
            ),
            **dict.fromkeys(
                [
                    "blliqpsj",
                    "ndvkgsrm",
                    "yiihr7zh", 
                    "neq16kgd"
                ],  # device product_ids
                TuyaBLEProductInfo(
                    name="Fingerbot Plus",
                    fingerbot=TuyaBLEFingerbotInfo(
                        switch=2,
                        mode=8,
                        up_position=15,
                        down_position=9,
                        hold_time=10,
                        reverse_positions=11,
                        manual_control=17,
                        program=121,
                    ),
                ),
            ),
            **dict.fromkeys(
                [
                    "ltak7e1p",
                    "y6kttvd6",
                    "yrnk7mnn",
                    "nvr2rocq",
                    "bnt7wajf",
                    "rvdceqjh",
                    "5xhbk964",
                ],  # device product_ids
                TuyaBLEProductInfo(
                    name="Fingerbot",
                    fingerbot=TuyaBLEFingerbotInfo(
                        switch=2,
                        mode=8,
                        up_position=15,
                        down_position=9,
                        hold_time=10,
                        reverse_positions=11,
                        program=121,
                    ),
                ),
            ),
        },
    ),
    "wk": TuyaBLECategoryInfo(
        products={
            **dict.fromkeys(
            [
            "drlajpqc", 
            "nhj2j7su",
            ],  # device product_id
            TuyaBLEProductInfo(  
                name="Thermostatic Radiator Valve",
                ),
            ),
        },
    ),
    "wsdcg": TuyaBLECategoryInfo(
        products={
            "ojzlzzsw": TuyaBLEProductInfo(  # device product_id
                name="Soil moisture sensor",
            ),
            "jm6iasmb": TuyaBLEProductInfo(  # device product_id
                name="Temperature Humidity Sensor",
            ),
        },
    ),
    "znhsb": TuyaBLECategoryInfo(
        products={
            "cdlandip":  # device product_id
            TuyaBLEProductInfo(
                name="Smart water bottle",
            ),
        },
    ),
    "ggq": TuyaBLECategoryInfo(
        products={
            "6pahkcau":  # device product_id
            TuyaBLEProductInfo(
                name="Irrigation computer",
            ),
            "qycalacn":  # device product_id
            TuyaBLEProductInfo(
                name="Hoselink Dual-Outlet Tap Timer",
            ),
        },
    ),
}


def get_product_info_by_ids(
    category: str, product_id: str
) -> TuyaBLEProductInfo | None:
    category_info = devices_database.get(category)
    if category_info is not None:
        product_info = category_info.products.get(product_id)
        if product_info is not None:
            return product_info
        return category_info.info
    else:
        return None


def get_device_product_info(device: TuyaBLEDevice) -> TuyaBLEProductInfo | None:
    return get_product_info_by_ids(device.category, device.product_id)


def get_product_info_by_product_id(product_id: str) -> TuyaBLEProductInfo | None:
    """Find a product by product ID alone, searching every category.

    Discovery only sees the product ID in the advertisement, not the category.
    """
    if not product_id:
        return None
    for category_info in devices_database.values():
        product_info = category_info.products.get(product_id)
        if product_info is not None:
            return product_info
    return None


SERVICE_DATA_UUID_A201 = "0000a201-0000-1000-8000-00805f9b34fb"
SERVICE_DATA_UUID_FD50 = "0000fd50-0000-1000-8000-00805f9b34fb"

# Tuya product IDs are 8 characters of lower-case letters and digits.
_PRODUCT_ID_PATTERN = re.compile(rb"[a-z0-9]{8}")

# FD50 service data (Tuya BLE protocol v4, tuya_ble_adv_change() in the Tuya
# BLE SDK, sdk/src/tuya_ble_main.c):
#   [0]  frame control, low byte: 0x08 bound, 0x04 shared, 0x02 connect request
#   [1]  frame control, high byte
#   [2]  id type: 0 = product ID (pid), 1 = product key
#   [3]  id length: 8 for a pid
#   [4:] id: the plain-text pid while unbound; once bound, an encrypted
#        device ID that can't be read without the device keys.
FD50_FLAG_BOUND = 0x08
FD50_ID_TYPE_PRODUCT_ID = 0x00
FD50_PRODUCT_ID_LENGTH = 8

# Default local name of Tuya BLE firmware; tells nothing about the device.
_DEFAULT_LOCAL_NAMES = ("TY",)


def is_fd50_bound(discovery_info: BluetoothServiceInfoBleak) -> bool | None:
    """Return whether an FD50 device says it is bound (None if not FD50)."""
    data = _get_service_data(discovery_info, SERVICE_DATA_UUID_FD50)
    if not data:
        return None
    return bool(data[0] & FD50_FLAG_BOUND)


def _parse_fd50_product_id(data: bytes) -> str | None:
    if len(data) < 4:
        return None
    if data[0] & FD50_FLAG_BOUND:
        return None
    id_type, id_length = data[2], data[3]
    if id_type != FD50_ID_TYPE_PRODUCT_ID or id_length != FD50_PRODUCT_ID_LENGTH:
        return None
    raw = data[4 : 4 + id_length]
    if len(raw) != id_length or not _PRODUCT_ID_PATTERN.fullmatch(raw):
        return None
    return raw.decode("ascii")


def _get_service_data(
    discovery_info: BluetoothServiceInfoBleak, uuid: str
) -> bytes | None:
    service_data = getattr(discovery_info, "service_data", None) or {}
    data = service_data.get(uuid)
    if data is None:
        return None
    return bytes(data)


def get_advertised_product_id(
    discovery_info: BluetoothServiceInfoBleak,
) -> str | None:
    """Return the Tuya product ID from the advertisement, if it carries one."""
    data = _get_service_data(discovery_info, SERVICE_DATA_UUID_A201)
    if data and len(data) > 1 and data[0] == 0x00:
        # A201: type byte 0x00, then the product ID in ASCII.
        product_id = data[1:].decode("ascii", errors="ignore").strip("\x00 ")
        if product_id:
            return product_id

    data = _get_service_data(discovery_info, SERVICE_DATA_UUID_FD50)
    if data is not None:
        _LOGGER.debug(
            "%s: FD50 service data: %s", discovery_info.address, data.hex()
        )
        return _parse_fd50_product_id(data)
    return None


def _get_advertised_local_name(
    discovery_info: BluetoothServiceInfoBleak,
) -> str | None:
    """Return the advertised local name, ignoring empty and address-like names.

    HA's BluetoothServiceInfo.name falls back to the address, so read the
    advertisement and the BLEDevice directly.
    """
    candidates = []
    advertisement = getattr(discovery_info, "advertisement", None)
    if advertisement is not None:
        candidates.append(getattr(advertisement, "local_name", None))
    device = getattr(discovery_info, "device", None)
    if device is not None:
        candidates.append(getattr(device, "name", None))
    address = (discovery_info.address or "").replace("-", ":").upper()
    for name in candidates:
        if not name:
            continue
        name = str(name).strip()
        if not name or name == "None" or name in _DEFAULT_LOCAL_NAMES:
            continue
        if name.replace("-", ":").upper() == address:
            continue
        return name
    return None


def get_advertised_type(discovery_info: BluetoothServiceInfoBleak) -> str:
    """Describe a discovered device from its advertisement alone.

    Never returns "None".
    """
    product_id = get_advertised_product_id(discovery_info)
    if product_id:
        product_info = get_product_info_by_product_id(product_id)
        if product_info:
            return product_info.name
        return "Unknown Tuya BLE (pid %s)" % product_id
    local_name = _get_advertised_local_name(discovery_info)
    if local_name:
        return local_name
    bound = is_fd50_bound(discovery_info)
    if bound:
        # A bound FD50 device hides its pid; only devices.json can name it.
        return "Tuya BLE device (FD50, bound)"
    if _get_service_data(discovery_info, SERVICE_DATA_UUID_FD50) is not None:
        return "Tuya BLE device (FD50)"
    return "Tuya BLE device"


def get_short_address(address: str) -> str:
    results = address.replace("-", ":").upper().split(":")
    return f"{results[-3]}{results[-2]}{results[-1]}"[-6:]


def get_full_address(address: str) -> str:
    return address.replace("-", ":").upper()


async def get_device_readable_name(
    discovery_info: BluetoothServiceInfoBleak,
    manager: AbstaractTuyaBLEDeviceManager | None,
    full_address: bool = False,
) -> str:
    credentials: TuyaBLEDeviceCredentials | None = None
    product_info: TuyaBLEProductInfo | None = None
    if manager:
        credentials = await manager.get_device_credentials(discovery_info.address)
        if credentials:
            product_info = get_product_info_by_ids(
                credentials.category,
                credentials.product_id,
            )
    if full_address:
        address = get_full_address(discovery_info.address)
    else:
        address = get_short_address(discovery_info.address)
    if product_info:
        return "%s %s" % (product_info.name, address)
    if credentials and credentials.device_name:
        return "%s %s" % (credentials.device_name, address)
    return "%s %s" % (get_advertised_type(discovery_info), address)


def get_device_info(device: TuyaBLEDevice) -> DeviceInfo | None:
    product_info = None
    if device.category and device.product_id:
        product_info = get_product_info_by_ids(device.category, device.product_id)
    product_name: str
    if product_info:
        product_name = product_info.name
    else:
        product_name = device.name
    result = DeviceInfo(
        connections={(dr.CONNECTION_BLUETOOTH, device.address)},
        hw_version=device.hardware_version,
        identifiers={(DOMAIN, device.address)},
        manufacturer=(
            product_info.manufacturer if product_info else DEVICE_DEF_MANUFACTURER
        ),
        model=("%s (%s)")
        % (
            device.product_model or product_name,
            device.product_id,
        ),
        name=("%s %s")
        % (
            product_name,
            get_short_address(device.address),
        ),
        sw_version=("%s (protocol %s)")
        % (
            device.device_version,
            device.protocol_version,
        ),
    )
    return result
