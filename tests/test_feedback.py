"""Simulated receivers only. No requests to network devices."""

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.selve import SelveCoordinator
from custom_components.selve.const import DOMAIN
from custom_components.selve.feedback import position
from custom_components.selve.server import (
    SelveError,
    SelveHomeServer,
    parseCommeoRawState,
)

MAC = "00:00:00:00:00:01"
INFO = {"mac": MAC, "mhv": "X", "mfv": "1.0", "name": "Server"}
GATEWAY = {"host": "test.invalid", "password": "simulation"}
STATE = {"position": 100, "run_state": 0, "flags": "0000", "timeout": 0}
A = {
    "sid": "01",
    "type": "CM",
    "deviceType": "00",
    "name": "A",
    "group": "09",
    "state": STATE,
    "eType": "5",
}
B = {**A, "sid": "02", "name": "B", "state": {**STATE, "position": 0}}
GROUP = {
    "sid": "09",
    "type": "SGROUP",
    "sys": "CM",
    "deviceType": "02",
    "name": "VGVzdA==",
}


@pytest.mark.parametrize(
    "props",
    [
        {"timeout": 1},
        {"flags": "0001"},
        {"flags": "0080"},
        {"flags": "-"},
        {"position": "-"},
        {"run_state": 1},
        {"run_state": 2},
        {"run_state": "-"},
    ],
)
def test_bad_feedback(props):
    assert (
        position(parseCommeoRawState({**A, "state": {**STATE, **props}})["state"])
        is None
    )


def mock_entry(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=GATEWAY,
        unique_id="server_test.invalid",
        version=1,
        minor_version=2,
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
def gateway():
    with (
        patch.object(SelveHomeServer, "get_server_info", return_value=INFO) as info,
        patch.object(SelveHomeServer, "request_cmd", return_value=[A, GROUP]) as poll,
        patch.object(SelveHomeServer, "send_command") as send,
        patch.object(SelveCoordinator, "listen", new_callable=AsyncMock),
    ):
        yield info, poll, send


async def start(hass, entry):
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry.runtime_data


async def test_status_and_membership(hass, enable_custom_integrations, gateway):
    _, poll, send = gateway
    entry = mock_entry(hass)
    coord = await start(hass, entry)

    def states():
        return [hass.states.get(x).state for x in ("cover.a", "cover.test")]

    assert states() == ["closed", "closed"]
    poll.return_value = [A, B, GROUP]
    await coord.async_refresh()
    assert states() == ["closed", "open"]
    poll.return_value = [A, GROUP]
    await coord.async_refresh()
    assert states() == ["closed", "unknown"]
    coord.receive(b'STA:{"sid":"01","state":{"timeout":1}}')
    assert states() == ["unknown", "unknown"]
    assert hass.states.get("cover.a").attributes.get("current_position") is None
    send.assert_not_called()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_stale_poll_after_outage(hass, enable_custom_integrations, gateway):
    _, poll, send = gateway
    entry = mock_entry(hass)
    coord = await start(hass, entry)
    poll.side_effect = SelveError("Unavailable")
    await coord.async_refresh()
    assert hass.states.get("cover.a").state == "unavailable"
    poll.side_effect = None
    poll.return_value = [
        {**A, "state": {**STATE, "position": 0, "current": 100, "target": 100}},
        GROUP,
    ]
    for _ in range(3):
        await coord.async_refresh()
        assert hass.states.get("cover.a").state == "unknown"
        assert hass.states.get("cover.test").state == "unknown"
    coord.receive(b'STA:{"sid":"01","state":{"flags":"0000"}}')
    assert hass.states.get("cover.a").state == "unknown"
    coord.receive(b'STA:{"sid":"01","state":{"position":0,"run_state":0}}')
    assert hass.states.get("cover.a").state == "open"
    assert hass.states.get("cover.test").state == "open"
    send.assert_not_called()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_disagreeing_reports(hass, enable_custom_integrations, gateway):
    _, _, send = gateway
    entry = mock_entry(hass)
    coord = await start(hass, entry)
    coord.receive(b'STA:{"sid":"01","state":{"position":40}}')
    await coord.async_refresh()
    assert (
        hass.states.get("cover.a").attributes["position_issue"] == "conflicting_reports"
    )
    assert hass.states.get("cover.test").state == "unknown"
    send.assert_not_called()
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("outage", [True, False])
async def test_partial_stop_requires_new_position(
    hass, enable_custom_integrations, gateway, outage
):
    _, poll, send = gateway
    entry = mock_entry(hass)
    coord = await start(hass, entry)
    if outage:
        poll.side_effect = SelveError("Unavailable")
        await coord.async_refresh()
        poll.side_effect = None
        poll.return_value = [{**A, "state": {**STATE, "position": 0}}, GROUP]
        await coord.async_refresh()
    coord.receive(b'STA:{"sid":"01","state":{"run_state":1}}')
    coord.receive(b'STA:{"sid":"01","state":{"run_state":0}}')
    coord.receive(b'STA:{"sid":"01","state":{"flags":"0000"}}')
    assert hass.states.get("cover.a").state == "unknown"
    assert hass.states.get("cover.test").state == "unknown"
    assert (
        hass.states.get("cover.a").attributes["position_issue"]
        == "awaiting_confirmation"
    )
    await coord.async_refresh()
    assert hass.states.get("cover.test").state == ("open" if outage else "closed")
    send.assert_not_called()
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("payload", ["null", "[]", "123", '"gggg"'])
async def test_invalid_flags_reject_entire_patch(
    hass, enable_custom_integrations, gateway, payload
):
    entry = mock_entry(hass)
    coord = await start(hass, entry)
    coord.receive(
        ('STA:{"sid":"01","state":{"position":0,"flags":' + payload + "}}").encode()
    )
    assert hass.states.get("cover.a").state == "closed"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_timeout_clear_requires_position(
    hass, enable_custom_integrations, gateway
):
    _, _, send = gateway
    entry = mock_entry(hass)
    coord = await start(hass, entry)
    coord.receive(b'STA:{"sid":"01","state":{"timeout":1}}')
    coord.receive(b'STA:{"sid":"01","state":{"timeout":0}}')
    assert hass.states.get("cover.a").state == "unknown"
    assert hass.states.get("cover.test").state == "unknown"
    coord.receive(b'STA:{"sid":"01","state":{"position":100}}')
    assert hass.states.get("cover.a").state == "closed"
    assert hass.states.get("cover.test").state == "closed"
    send.assert_not_called()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def interrupt_gateway(coord, poll):
    poll.side_effect = SelveError("Unavailable")
    await coord.async_refresh()
    poll.side_effect = None


async def test_open_before_outage_recovers_on_second_poll(
    hass, enable_custom_integrations, gateway
):
    _, poll, send = gateway
    poll.return_value = [A, B, GROUP]
    entry = mock_entry(hass)
    coord = await start(hass, entry)
    item, group = "cover.b", "cover.test"
    assert hass.states.get(item).state == "open"
    await interrupt_gateway(coord, poll)
    assert hass.states.get(item).state == "unavailable"
    await coord.async_refresh()
    assert hass.states.get(item).state == "unknown"
    assert hass.states.get(group).attributes["unknown_count"] == 1
    coord.receive(b'STA:{"sid":"02","state":{"flags":"0000"}}')
    assert hass.states.get(item).state == "unknown"
    await coord.async_refresh()
    assert hass.states.get(item).state == "open"
    assert hass.states.get(item).attributes["current_position"] == 100
    assert hass.states.get(item).attributes.get("position_issue") is None
    assert hass.states.get(group).state == "open"
    assert hass.states.get(group).attributes["unknown_count"] == 0
    send.assert_not_called()
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("gap", ["connection", "timeout", "missing"])
async def test_open_recovery_requires_consecutive_polls(
    hass, enable_custom_integrations, gateway, gap
):
    _, poll, send = gateway
    opened = {**B, "state": {**B["state"], "current": 100, "target": 100}}
    poll.return_value = [opened, GROUP]
    entry = mock_entry(hass)
    coord = await start(hass, entry)
    await interrupt_gateway(coord, poll)
    await coord.async_refresh()
    if gap == "connection":
        await interrupt_gateway(coord, poll)
    else:
        poll.return_value = (
            [GROUP]
            if gap == "missing"
            else [{**opened, "state": {**opened["state"], "timeout": 1}}, GROUP]
        )
        await coord.async_refresh()
    poll.return_value = [opened, GROUP]
    await coord.async_refresh()
    assert hass.states.get("cover.b").state == "unknown"
    await coord.async_refresh()
    assert hass.states.get("cover.b").state == "open"
    send.assert_not_called()
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    "cause", ["individual", "group", "moving", "conflict", "target", "partial_target"]
)
async def test_no_open_recovery_after_interrupted_motion_or_contradiction(
    hass, enable_custom_integrations, gateway, cause
):
    _, poll, send = gateway
    poll.return_value = [B, GROUP]
    entry = mock_entry(hass)
    coord = await start(hass, entry)
    if cause in ("individual", "group"):
        sid = "02" if cause == "individual" else "09"
        await coord.send_command(sid, "moveDown")
        send.assert_called_once_with(sid, "moveDown")
        send.reset_mock()
        await coord.async_refresh()  # a cached open value while command is outstanding
    if cause == "moving":
        coord.receive(b'STA:{"sid":"02","state":{"run_state":1}}')
    await interrupt_gateway(coord, poll)
    if cause == "partial_target":
        await coord.async_refresh()
        coord.receive(b'STA:{"sid":"02","state":{"target":0}}')
    if cause in ("conflict", "target"):
        change = (
            {"position": 60} if cause == "conflict" else {"target": 0, "current": 100}
        )
        poll.return_value = [{**B, "state": {**B["state"], **change}}, GROUP]
        await coord.async_refresh()
        poll.return_value = [B, GROUP]
    for _ in range(3):
        await coord.async_refresh()
        assert hass.states.get("cover.b").state == "unknown"
        assert hass.states.get("cover.test").state == "unknown"
    coord.receive(b'STA:{"sid":"02","state":{"position":100,"run_state":0}}')
    assert hass.states.get("cover.b").state == "closed"
    send.assert_not_called()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_existing_registry_ids(hass, enable_custom_integrations, gateway):
    entry = mock_entry(hass)
    await start(hass, entry)
    registry = er.async_get(hass)
    for name, uid, sid in (
        ("cover.a", "selve_01", "01"),
        ("cover.test", "selve_group_09", "09"),
    ):
        entity = registry.async_get(name)
        assert entity.unique_id == uid
        device = dr.async_get(hass).async_get(entity.device_id)
        assert (DOMAIN, sid) in device.identifiers
    assert await hass.config_entries.async_unload(entry.entry_id)
