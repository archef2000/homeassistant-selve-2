from functools import cached_property
from typing import cast, override

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from . import SelveConfigEntry
from .const import DOMAIN
from .server import (
    SelveCommeoState,
    SelveHomeServer,
    SelveStates,
)

FLAG_TO_DEVICE_CLASS: dict[str, BinarySensorDeviceClass | None] = {
    "timeout": BinarySensorDeviceClass.PROBLEM,
    "overload": BinarySensorDeviceClass.PROBLEM,
    "obstacle": BinarySensorDeviceClass.PROBLEM,
    "emergency_alarm": BinarySensorDeviceClass.SAFETY,
    "sensor_learned": None,
    "sensor_connected": BinarySensorDeviceClass.CONNECTIVITY,
    "cc_timeout": None,
    "wind_alarm": BinarySensorDeviceClass.SAFETY,
    "rain_alarm": BinarySensorDeviceClass.SAFETY,
    "frost_alarm": BinarySensorDeviceClass.COLD,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SelveConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
):
    coordinator = entry.runtime_data
    api = coordinator.api

    entities: list[BinarySensorEntity] = []
    for sid, dev in coordinator.data.items():
        if dev["type"] != "CM":
            continue
        for flag_name, device_class in FLAG_TO_DEVICE_CLASS.items():
            entities.append(
                SelveFlagBinarySensor(
                    api,
                    coordinator,
                    sid,
                    flag_name,
                    device_class=device_class,
                    device_name=dev["name"] or f"Receiver {sid}",
                )
            )

    async_add_entities(entities)


class SelveFlagBinarySensor(BinarySensorEntity):
    def __init__(
        self,
        api: SelveHomeServer,
        coordinator: DataUpdateCoordinator[SelveStates],
        sid: str,
        flag: str,
        device_class: BinarySensorDeviceClass | None,
        device_name: str,
    ) -> None:
        self.coordinator: DataUpdateCoordinator[SelveStates] = coordinator
        self.api: SelveHomeServer = api
        self._sid: str = sid
        self._flag: str = flag
        self._attr_unique_id: str | None = f"{DOMAIN}_{sid}_flag_{flag}"
        self._attr_name: str | None = f"{device_name} {flag.replace('_', ' ').title()}"
        self._attr_device_class: BinarySensorDeviceClass | None = device_class
        self._attr_device_info: DeviceInfo | None = {
            "identifiers": {(DOMAIN, sid)},
        }

    @cached_property
    @override
    def is_on(self) -> bool | None:
        dev = cast(SelveCommeoState | None, self.coordinator.data.get(self._sid))
        if dev is None or dev.get("type") != "CM":
            return None
        flags = dev["state"].get("parsed_flags")
        if not flags:
            return None
        val = flags.get(self._flag)
        if val is None:
            return None
        return cast(bool, val)

    @override
    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            self.coordinator.async_add_listener(self._handle_coordinator_update)
        )

    @property
    def available(self) -> bool:
        return (
            self.coordinator.last_update_success and self._sid in self.coordinator.data
        )

    def _handle_coordinator_update(self) -> None:
        self.__dict__.pop("is_on", None)
        self.async_write_ha_state()
