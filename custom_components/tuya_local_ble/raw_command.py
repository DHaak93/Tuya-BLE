"""Admin-only service for trying a raw V4 datapoint write on a device.

Working out a lock's command framing otherwise takes a code change and a
Home Assistant restart for every guess. This sends one FUN_SENDER_DPS_V4
payload as given, over the integration's own connection, and returns
whether the device acknowledged it and which datapoints it reported in the
next few seconds.
"""
from __future__ import annotations

import asyncio
import logging
import re

import voluptuous as vol

from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr

from .const import DOMAIN
from .tuya_ble.const import TuyaBLECode, TuyaBLEDataPointType
from .tuya_ble.tuya_ble import KNOB_CONNECT_TIMEOUT_SECONDS

_LOGGER = logging.getLogger(__name__)

SERVICE_SEND_RAW_COMMAND = "send_raw_command"
# Raw datapoints whose value is a secret (DP 71 echoes ble_unlock_check):
# report their length only.
SECRET_RAW_DPS = frozenset({71})

_HEX = re.compile(r"^[0-9a-fA-F]+$")


def _payload(value: str) -> bytes:
    text = re.sub(r"[\s:]", "", str(value))
    if not text or len(text) % 2 or not _HEX.match(text):
        raise vol.Invalid("payload must be an even number of hex digits")
    data = bytes.fromhex(text)
    if len(data) > 200:
        raise vol.Invalid("payload is too long")
    return data


SCHEMA = vol.Schema(
    {
        vol.Required("device_id"): cv.string,
        vol.Required("payload"): _payload,
        vol.Optional("listen_seconds", default=5): vol.All(
            vol.Coerce(float), vol.Range(min=0, max=30)
        ),
    }
)


def describe_datapoint(dp) -> dict:
    """Describe a reported datapoint for the service response."""
    value = dp.value
    if dp.type in (TuyaBLEDataPointType.DT_RAW, TuyaBLEDataPointType.DT_BITMAP):
        if dp.id in SECRET_RAW_DPS:
            value = f"<{len(value)} bytes, hidden>"
        else:
            value = bytes(value).hex()
    return {"dp_id": dp.id, "type": dp.type.name, "value": value}


def _find_device(hass: HomeAssistant, device_id: str):
    entry = dr.async_get(hass).async_get(device_id)
    loaded = hass.data.get(DOMAIN, {})
    if entry is not None:
        for entry_id in entry.config_entries:
            if entry_id in loaded:
                return loaded[entry_id].device
    raise HomeAssistantError(
        f"No loaded {DOMAIN} device with device_id {device_id}"
    )


async def async_send_raw_command(
    hass: HomeAssistant, call: ServiceCall
) -> ServiceResponse:
    """Send one raw V4 datapoint write and collect what the device reports."""
    if call.context.user_id is not None:
        user = await hass.auth.async_get_user(call.context.user_id)
        if user is None or not user.is_admin:
            raise Unauthorized(context=call.context)

    device = _find_device(hass, call.data["device_id"])
    payload: bytes = call.data["payload"]
    listen = call.data["listen_seconds"]

    reports: list[dict] = []
    unregister = device.register_callback(
        lambda dps: reports.extend(describe_datapoint(dp) for dp in dps)
    )
    try:
        try:
            async with asyncio.timeout(KNOB_CONNECT_TIMEOUT_SECONDS):
                await device._ensure_connected()
        except TimeoutError as exc:
            raise HomeAssistantError(
                "Could not connect to the device over Bluetooth"
            ) from exc
        # Reports from the connect-time snapshot are not answers.
        reports.clear()
        _LOGGER.info(
            "%s: raw V4 write requested: %s", device.address, payload.hex()
        )
        result = await device._send_packet(
            TuyaBLECode.FUN_SENDER_DPS_V4, payload, True
        )
        if listen:
            await asyncio.sleep(listen)
    finally:
        unregister()

    acknowledged = result is not False
    _LOGGER.info(
        "%s: raw V4 write %s: acknowledged=%s, reports=%s",
        device.address,
        payload.hex(),
        acknowledged,
        reports,
    )
    return {"acknowledged": acknowledged, "reports": reports}


def async_register(hass: HomeAssistant) -> None:
    """Register the service once."""
    if hass.services.has_service(DOMAIN, SERVICE_SEND_RAW_COMMAND):
        return

    async def _handle(call: ServiceCall) -> ServiceResponse:
        return await async_send_raw_command(hass, call)

    hass.services.async_register(
        DOMAIN,
        SERVICE_SEND_RAW_COMMAND,
        _handle,
        schema=SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
