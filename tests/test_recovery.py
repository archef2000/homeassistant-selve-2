"""Simulate LAN changes without sending network traffic."""

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.selve import SelveCoordinator, recovery, server
from custom_components.selve.const import DOMAIN

MAC = "02:00:00:00:00:01"
OTHER = "02:00:00:00:00:02"
OLD = "192.168.10.11"
NEW = "192.168.10.21"
DATA = {"host": f"https://{OLD}:8443", "password": "simulated", "lan_mac": MAC}
INFO = {"mac": MAC, "mhv": "X", "mfv": "1.0", "name": "Test"}
DEVICE = {"sid": "01", "type": "IV", "name": "A", "state": "open"}
UID = "server_020000000001" if DOMAIN != "selve" else "server_" + DATA["host"]


def test_foreign_host_never_receives_password():
    with (
        patch.object(server, "HTTPSConnection") as factory,
        patch.object(server, "neighbors", return_value={OLD: {OTHER}}),
    ):
        api = server.SelveHomeServer(DATA["host"], DATA["password"])
        api.expected_mac = MAC
        client = factory.return_value
        client.sock.getpeername.return_value = (OLD, 8443)
        with pytest.raises(server.SelveError):
            api.get_states()
        client.request.assert_not_called()
        client.close.assert_called_once()


@pytest.mark.parametrize(
    "table",
    [
        {},
        {NEW: {OTHER}},
        {NEW: {MAC, OTHER}},
        {NEW: {MAC}, "192.168.10.22": {MAC}},
        {"8.8.8.8": {MAC}},
    ],
)
def test_no_guess(table):
    with (
        patch.object(recovery, "neighbors", return_value=table),
        patch.object(server, "HTTPSConnection") as client,
    ):
        assert recovery.find(DATA) is None
        client.assert_not_called()


@pytest.mark.parametrize("mac,states", [(OTHER, [DEVICE]), (MAC, [])])
async def test_invalid_candidate(hass, mac, states):
    entry = MockConfigEntry(domain=DOMAIN, data=DATA, unique_id=UID)
    entry.add_to_hass(hass)
    with (
        patch.object(recovery, "neighbors", return_value={NEW: {MAC}}),
        patch.object(
            server.SelveHomeServer, "get_server_info", return_value={**INFO, "mac": mac}
        ),
        patch.object(server.SelveHomeServer, "request_cmd", return_value=states),
    ):
        assert not await recovery.recover(hass, entry)
        assert entry.data["host"] == DATA["host"]


@pytest.mark.parametrize("mode", ["startup", "poll", "dhcp"])
async def test_relocation(hass, enable_custom_integrations, mode):
    entry = MockConfigEntry(
        domain=DOMAIN, data=DATA, unique_id=UID, version=1, minor_version=2
    )
    entry.add_to_hass(hass)
    moved = mode == "startup"

    def info(api):
        if moved and api.hostname == OLD:
            raise server.SelveError("Gone")
        return INFO

    def read(api, params):
        if moved and api.hostname == OLD:
            raise server.SelveError("Gone")
        return [DEVICE]

    with (
        patch.object(
            recovery, "neighbors", return_value={} if mode == "dhcp" else {NEW: {MAC}}
        ),
        patch.object(
            server.SelveHomeServer, "get_server_info", autospec=True, side_effect=info
        ),
        patch.object(
            server.SelveHomeServer, "request_cmd", autospec=True, side_effect=read
        ),
        patch.object(server.SelveHomeServer, "send_command") as send,
        patch.object(SelveCoordinator, "listen", new_callable=AsyncMock),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        moved = True
        if mode == "poll":
            await entry.runtime_data.async_refresh()
        elif mode == "dhcp":
            await hass.config_entries.flow.async_init(
                DOMAIN,
                context={"source": "dhcp"},
                data=DhcpServiceInfo(
                    ip=NEW, hostname="gateway", macaddress=MAC.replace(":", "")
                ),
            )
        await hass.async_block_till_done()
        assert entry.data["host"] == f"https://{NEW}:8443"
        assert entry.runtime_data.api.hostname == NEW
        assert entry.unique_id == (
            "server_" + entry.data["host"] if DOMAIN == "selve" else UID
        )
        send.assert_not_called()
        assert await hass.config_entries.async_unload(entry.entry_id)


def test_direct_learning():
    api = server.SelveHomeServer(DATA["host"], DATA["password"])
    with patch.object(recovery, "neighbors", return_value={OLD: {MAC}}):
        assert (
            recovery.pin_if_direct(api, {**INFO, "mac": MAC.replace(":", "-")}) == MAC
        )
        assert recovery.pin_if_direct(api, {**INFO, "mac": OTHER}) is None
        assert recovery.find(DATA, OLD) is None


def test_stale_lease():
    with (
        patch.object(recovery, "neighbors", return_value={OLD: {MAC}}),
        patch.object(server.SelveHomeServer, "get_server_info", return_value=INFO),
        patch.object(server.SelveHomeServer, "get_states") as read,
    ):
        assert recovery.find(DATA, NEW) is None
        read.assert_not_called()
