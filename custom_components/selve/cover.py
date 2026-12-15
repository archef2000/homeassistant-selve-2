from functools import cached_property
from typing import Any, cast, override

from homeassistant.components.cover import (
    CoverDeviceClass,
    CoverEntity,
    CoverEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
)

from . import SelveConfigEntry
from .const import DOMAIN
from .server import (
    SelveCommeoState,
    SelveHomeServer,
    SelveIveoState,
    SelveStates,
)

# Motor related eTypes (0..7 plus ROLLER_SHUTTER etc.)
MOTOR_ETYPES = {0, 1, 2, 3, 4, 5, 6, 7}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SelveConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
):
    coordinator = entry.runtime_data
    api = coordinator.api
    states = coordinator.data

    entities: list[CoverEntity] = []
    for dev in states.values():
        if dev["type"] == "CM" and dev["deviceType"] == "00":
            eTypeCode = dev["eType"]
            if eTypeCode in MOTOR_ETYPES:
                entities.append(SelveCover(api, coordinator, entry.entry_id, dev))
        elif dev["type"] == "IV":
            entities.append(SelveCover(api, coordinator, entry.entry_id, dev))
        elif is_motor_group(dev):
            entities.append(SelveGroupCover(coordinator, dev))
    async_add_entities(entities)


class SelveCover(CoverEntity):
    """Cover entity for Commeo motor receivers (with position)."""

    def __init__(
        self,
        api: SelveHomeServer,
        coordinator: DataUpdateCoordinator[SelveStates],
        entry_id: str,
        dev: SelveCommeoState | SelveIveoState,
    ):
        self.coordinator: DataUpdateCoordinator[SelveStates] = coordinator
        self.api: SelveHomeServer = api
        self._sid = dev["sid"]
        self._dev: SelveCommeoState | SelveIveoState = dev
        self._attr_unique_id: str | None = f"{DOMAIN}_{dev['sid']}"
        self._attr_name: str | None = dev.get("name") or f"Receiver {dev['sid']}"
        self._attr_device_info: DeviceInfo | None = {
            "identifiers": {(DOMAIN, dev["sid"])},
        }
        if dev["type"] == "CM":
            if dev["eType"] == 5:
                self._attr_device_class = CoverDeviceClass.SHUTTER
            self._attr_supported_features: CoverEntityFeature | None = (  # pyright: ignore[reportRedeclaration]
                CoverEntityFeature.OPEN
                | CoverEntityFeature.CLOSE
                | CoverEntityFeature.STOP
                | CoverEntityFeature.SET_POSITION
            )
        elif dev["type"] == "IV":
            self._attr_supported_features: CoverEntityFeature | None = (
                CoverEntityFeature.OPEN
                | CoverEntityFeature.CLOSE
                | CoverEntityFeature.STOP
            )

    @cached_property
    def current_cover_position(self) -> int | None:
        if self._dev["type"] != "CM":
            return None
        if self._dev["state"].get("position", "-") == "-":
            return None
        return 100 - int(self._dev["state"]["position"])

    @cached_property
    def is_closed(self) -> bool | None:
        if self._dev["type"] == "IV":
            state = self._dev["state"]
            return state == "closed"
        pos = self.current_cover_position
        if pos is None:
            return None
        # Assume 0 = fully closed
        return pos == 0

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
        updated = self.coordinator.data.get(self._dev["sid"])
        if updated is not None:
            self._dev = cast(SelveCommeoState | SelveIveoState, updated)
        self.__dict__.pop("current_cover_position", None)
        self.__dict__.pop("is_closed", None)
        self.__dict__.pop("extra_state_attributes", None)
        self.async_write_ha_state()

    @override
    async def async_open_cover(self, **kwargs: Any) -> None:  # pyright: ignore[reportAny, reportExplicitAny]
        _ = await self.hass.async_add_executor_job(
            self.api.send_command, self._dev["sid"], "moveUp"
        )

    @override
    async def async_close_cover(self, **kwargs: Any) -> None:  # pyright: ignore[reportAny, reportExplicitAny]
        _ = await self.hass.async_add_executor_job(
            self.api.send_command, self._dev["sid"], "moveDown"
        )

    @override
    async def async_stop_cover(self, **kwargs: Any) -> None:  # pyright: ignore[reportExplicitAny, reportAny]
        _ = await self.hass.async_add_executor_job(
            self.api.send_command, self._dev["sid"], "stop"
        )

    @override
    async def async_set_cover_position(self, **kwargs: Any) -> None:  # pyright: ignore[reportExplicitAny, reportAny]
        raw_position = cast(int, kwargs.get("position", 0))
        pos = 100 - raw_position
        _ = await self.hass.async_add_executor_job(
            self.api.send_command, self._dev["sid"], "moveTo", pos
        )

    @cached_property
    @override
    def extra_state_attributes(self) -> dict[str, Any] | None:  # pyright: ignore[reportExplicitAny]
        attributes: dict[str, Any] = {}  # pyright: ignore[reportExplicitAny]
        attributes["sid"] = self._dev["sid"]
        attributes["adr"] = self._dev.get("adr")
        if self._dev["type"] == "CM":
            attrs = self._dev["state"]
            attributes["timeout"] = bool(attrs.get("timeout"))
            attributes["flags"] = attrs.get("flags")
        return attributes


def is_motor_group(dev):
    return (
        dev.get("type") == "SGROUP"
        and dev.get("sys") == "CM"
        and str(dev.get("deviceType")) in ("02", "2")
    )


def members_of(states, sid):
    """The gateway concatenates two-digit group IDs, including overlaps."""
    for dev in states.values():
        groups = dev.get("group")
        if (
            dev["type"] == "CM"
            and dev["deviceType"] == "00"
            and dev["eType"] in MOTOR_ETYPES
            and isinstance(groups, str)
            and len(groups) % 2 == 0
            and sid in (groups[i : i + 2] for i in range(0, len(groups), 2))
        ):
            yield dev


class SelveGroupCover(CoordinatorEntity, CoverEntity):
    """A native Commeo motor group. Group state comes only from receivers."""

    _attr_supported_features = (
        CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE | CoverEntityFeature.STOP
    )

    def __init__(self, coordinator, dev):
        super().__init__(coordinator)
        self._sid = dev["sid"]
        self._attr_unique_id = f"{DOMAIN}_group_{self._sid}"
        self._attr_name = dev.get("name") or f"Group {self._sid}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, self._sid)})
        self._members = {d["sid"] for d in members_of(coordinator.data, self._sid)}

    @property
    def available(self):
        return super().available and is_motor_group(
            self.coordinator.data.get(self._sid, {})
        )

    @property
    def extra_state_attributes(self):
        members = list(members_of(self.coordinator.data, self._sid))
        # Never infer complete closure when a previously seen receiver drops out.
        ids = {d["sid"] for d in members} | self._members
        known = [
            d["state"]["position"]
            for d in members
            if isinstance(d["state"].get("position"), int)
            and not d["state"].get("timeout")
            and not d["state"].get("run_state")
            and not (d["state"].get("parsed_flags") or {}).get("timeout")
        ]
        return {
            "sid": self._sid,
            "member_sids": sorted(ids),
            "member_count": len(ids),
            "closed_count": known.count(100),
            "unknown_count": len(ids) - len(known),
        }

    @property
    def is_closed(self):
        a = self.extra_state_attributes
        if a["closed_count"] + a["unknown_count"] < a["member_count"]:
            return False
        if not a["member_count"] or a["unknown_count"]:
            return None
        return True

    async def _send(self, command):
        await self.hass.async_add_executor_job(
            self.coordinator.api.send_command, self._sid, command
        )

    async def async_open_cover(self, **kwargs):
        await self._send("moveUp")

    async def async_close_cover(self, **kwargs):
        await self._send("moveDown")

    async def async_stop_cover(self, **kwargs):
        await self._send("stop")
