"""Selve Home Server 2."""

import asyncio
import json
import logging
import socket
from datetime import timedelta
from time import monotonic

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_DISABLE_POLLING,
    CONF_NAME,
    DEFAULT_UPDATE_INTERVAL,
    DOMAIN,
    MULTICAST_GROUP,
    MULTICAST_PORT,
    PLATFORMS,
)
from .feedback import Feedback, is_motor
from .recovery import LAN_MAC, pin_if_direct, recover, verify
from .server import (
    InvalidAuth,
    SelveError,
    SelveHomeServer,
    SelveStates,
    ServerInfo,
    label_for_e_type,
    parseCommeoRawFlags,
)

_LOGGER = logging.getLogger(__name__)


def parse_update(packet: bytes, states: SelveStates):
    """Validate a partial receiver update before changing any state."""
    if not packet.startswith((b"STA:", b"EVT:")):
        return None
    try:
        msg = json.loads(packet[4:])
        sid = msg["sid"]
        dev = states[sid]
        patch = msg["state"]
        if dev["type"] != "CM" or not isinstance(patch, dict):
            return None
        values = {
            k: v
            for k, v in patch.items()
            if k in ("flags", "position", "run_state", "current", "target", "timeout")
        }
        if not values:
            return None
        for key, value in values.items():
            if key == "flags":
                continue
            if key in ("position", "run_state", "timeout") and value == "-":
                continue
            if type(value) is not int or (key == "position" and not 0 <= value <= 100):
                return None
        # Some gateways send a spurious all-fields reset while idle.
        if (
            dev["state"].get("run_state") == 0
            and isinstance(msg.get("changed"), list)
            and set(msg["changed"])
            == {
                "overload",
                "obstacle",
                "alarm",
                "position",
                "current",
                "target",
                "running_state",
            }
            and all(
                values.get(k) == v
                for k, v in {
                    "run_state": 0,
                    "position": 0,
                    "current": 100,
                    "target": 100,
                    "timeout": 0,
                }.items()
            )
        ):
            return None
        if "flags" in values:
            values["parsed_flags"] = parseCommeoRawFlags(values)
        return sid, values
    except (ValueError, TypeError, KeyError, RecursionError):
        return None


class SelveCoordinator(DataUpdateCoordinator[SelveStates]):
    def __init__(self, hass, entry, api: SelveHomeServer, info: ServerInfo):
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=entry,
            update_interval=None
            if entry.options.get(CONF_DISABLE_POLLING)
            else timedelta(seconds=DEFAULT_UPDATE_INTERVAL),
        )
        self.entry = entry
        self.api = api
        self.info = info
        self.feedback = Feedback()
        self.recent = {}
        self.listening = False

    async def send_command(self, sid, command, *args):
        if sid not in self.data or (not self.last_update_success and command != "stop"):
            raise HomeAssistantError("Receiver unavailable")
        if command in ("moveDown", "moveUp", "moveTo", "stop"):
            self.feedback.command_started(self.data, sid)
        try:
            await self.hass.async_add_executor_job(
                self.api.send_command, sid, command, *args
            )
        except SelveError:
            raise HomeAssistantError("Gateway did not confirm the command") from None

    async def _async_update_data(self):
        try:
            states = await self.hass.async_add_executor_job(self.api.get_states)
        except InvalidAuth:
            self._connection_lost()
            raise ConfigEntryAuthFailed("Access denied") from None
        except SelveError as err:
            self._connection_lost()
            if await recover(self.hass, self.entry):
                self.hass.config_entries.async_schedule_reload(self.entry.entry_id)
            raise UpdateFailed(str(err)) from None
        conflicts = set()
        now = monotonic()
        for (sid, key), (ts, value) in list(self.recent.items()):
            dev = states.get(sid)
            if now - ts > 20 or not dev or dev["type"] != "CM":
                del self.recent[sid, key]
            else:
                state = dev["state"]
                if key == "position" and state.get(key) != value:
                    conflicts.add(sid)
                # Never mask a timeout, missing position or moving motor.
                if state.get(key) != "-" and value != "-":
                    state[key] = value
        self.feedback.poll(states, conflicts)
        return states

    def _connection_lost(self):
        self.recent.clear()
        for sid in self.feedback.last:
            self.feedback.lost(sid)

    def receive(self, packet):
        if not (update := parse_update(packet, self.data)):
            return
        sid, values = update
        if self.update_interval:
            if values.get("run_state") in (1, 2):
                self.recent.pop((sid, "position"), None)
            if "position" in values:
                self.recent[sid, "position"] = (monotonic(), values["position"])
        dev = self.data[sid]
        dev["state"].update(values)
        if is_motor(dev):
            self.feedback.observe(
                sid, dev["state"], fresh_position="position" in values, partial=True
            )
        # Push traffic must not postpone scheduled polls for other devices.
        self.async_update_listeners()

    async def listen(self):
        loop = asyncio.get_running_loop()
        delay = 1
        while True:
            try:
                addresses = await loop.getaddrinfo(
                    self.api.hostname,
                    None,
                    family=socket.AF_INET,
                    type=socket.SOCK_DGRAM,
                )
                sources = {addr[4][0] for addr in addresses}
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    sock.bind(("", MULTICAST_PORT))
                    sock.setsockopt(
                        socket.IPPROTO_IP,
                        socket.IP_ADD_MEMBERSHIP,
                        socket.inet_aton(MULTICAST_GROUP) + socket.inet_aton("0.0.0.0"),
                    )
                    sock.setblocking(False)
                    self.listening = True
                    while True:
                        packet, addr = await loop.sock_recvfrom(sock, 65535)
                        if addr[0] in sources:
                            delay = 1
                            self.receive(packet)
            except OSError:
                _LOGGER.warning("Selve UDP unavailable, retrying in %s seconds", delay)
            finally:
                self.listening = False
            await asyncio.sleep(delay)
            delay = min(60, delay * 2)


type SelveConfigEntry = ConfigEntry[SelveCoordinator]


async def async_setup_entry(hass: HomeAssistant, entry: SelveConfigEntry) -> bool:
    host = entry.data[CONF_HOST]
    try:
        api = SelveHomeServer(host, entry.data[CONF_PASSWORD])
        api.expected_mac = entry.data.get(LAN_MAC)
        try:
            info = await hass.async_add_executor_job(verify, api)
        except InvalidAuth:
            raise
        except SelveError:
            if not await recover(hass, entry):
                raise
            api = SelveHomeServer(entry.data[CONF_HOST], entry.data[CONF_PASSWORD])
            api.expected_mac = entry.data[LAN_MAC]
            info = await hass.async_add_executor_job(verify, api)
    except InvalidAuth:
        raise ConfigEntryAuthFailed("Access denied") from None
    except SelveError as err:
        raise ConfigEntryNotReady(str(err)) from None
    if not api.expected_mac and (
        mac := await hass.async_add_executor_job(pin_if_direct, api, info)
    ):
        api.expected_mac = mac
        hass.config_entries.async_update_entry(entry, data={**entry.data, LAN_MAC: mac})
    coordinator = SelveCoordinator(hass, entry, api, info)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    registry = dr.async_get(hass)
    parent = (DOMAIN, f"server_{info['mac']}")
    server = registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={parent},
        connections={(dr.CONNECTION_NETWORK_MAC, api.expected_mac)}
        if api.expected_mac
        else set(),
        manufacturer="Selve",
        name=entry.data.get(CONF_NAME) or entry.title,
        model=f"Home Server 2 ({info.get('hwv') or info['mhv']})",
        sw_version=info.get("msv") or info["mfv"],
    )
    for sid, device in coordinator.data.items():
        model = "Iveo Receiver" if device["type"] == "IV" else "Device Group"
        if device["type"] == "CM":
            model = (
                f"Commeo {label_for_e_type(device['eType'])}"
                if device["deviceType"] == "00"
                else "Commeo Sensor"
            )
        registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, sid)},
            manufacturer="Selve",
            name=device.get("name") or f"Device {sid}",
            model=model,
            via_device_id=server.id,
        )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_create_background_task(hass, coordinator.listen(), "Selve UDP")
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SelveConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
