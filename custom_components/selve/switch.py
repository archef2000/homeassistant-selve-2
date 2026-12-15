from __future__ import annotations

from functools import cached_property
from typing import cast, override

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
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


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SelveConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    api = coordinator.api

    entities: list[SwitchEntity] = []
    for dev in coordinator.data.values():
        if dev["type"] != "CM":
            continue
        if dev["deviceType"] != "00":
            continue
        entities.append(SelveAutomaticModeSwitch(api, coordinator, dev))

    async_add_entities(entities)


class SelveAutomaticModeSwitch(SwitchEntity):
    def __init__(
        self,
        api: SelveHomeServer,
        coordinator: DataUpdateCoordinator[SelveStates],
        dev: SelveCommeoState,
    ) -> None:
        self.api: SelveHomeServer = api
        self.coordinator: DataUpdateCoordinator[SelveStates] = coordinator
        self._sid: str = dev["sid"]
        self._attr_device_class: SwitchDeviceClass | None = SwitchDeviceClass.SWITCH
        self._attr_unique_id: str | None = f"{DOMAIN}_{self._sid}_automatic_mode"
        device_name = dev.get("name") or f"Receiver {self._sid}"
        self._attr_name: str | None = f"{device_name} Automatic Mode"
        self._attr_device_info: DeviceInfo | None = DeviceInfo(
            identifiers={(DOMAIN, self._sid)},
        )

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

    @cached_property
    @override
    def is_on(self) -> bool | None:
        dev = cast(SelveCommeoState | None, self.coordinator.data.get(self._sid))
        if dev is None:
            return None
        flags = dev["state"].get("parsed_flags")
        if not flags:
            return None
        if "automatic_mode" not in flags:
            return None
        return bool(flags["automatic_mode"])

    @override
    async def async_turn_on(self, **_kwargs: object) -> None:
        await self.hass.async_add_executor_job(
            self.api.send_command,
            self._sid,
            "auto",
        )

    @override
    async def async_turn_off(self, **_kwargs: object) -> None:
        await self.hass.async_add_executor_job(
            self.api.send_command,
            self._sid,
            "manu",
        )
