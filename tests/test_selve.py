import json
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.selve import SelveCoordinator, parse_update
from custom_components.selve.diagnostics import async_get_config_entry_diagnostics
from custom_components.selve.server import InvalidAuth, SelveError, SelveHomeServer

INFO = {"name": "Test", "mac": "00:00:00:00:00:01", "mhv": "X", "mfv": "1.0"}
DEVICE = {
    "sid": "01",
    "type": "CM",
    "deviceType": "00",
    "name": "Office",
    "adr": "01",
    "eType": "5",
    "state": {"position": 20, "flags": "0000", "timeout": 0, "run_state": 0},
}
DATA = {"host": "gateway.invalid", "password": "a!&b?# +ü"}
API = "custom_components.selve.server."


@pytest.fixture
def client():
    with patch(API + "HTTPConnection") as factory:
        yield factory.return_value


def respond(client, data, status=200):
    response = client.getresponse.return_value
    response.status = status
    response.read.return_value = json.dumps(data).encode()


def test_request(client):
    respond(client, {"XC_SUC": [DEVICE]})
    states = SelveHomeServer(**DATA).get_states()
    assert states["01"]["eType"] == 5
    url = client.request.call_args.args[1]
    assert "a!" in url
    assert parse_qs(urlsplit(url).query) == {
        "auth": [DATA["password"]],
        "config": ["1"],
        "XC_FNC": ["GetStates"],
    }
    client.close.assert_called_once()


@pytest.mark.parametrize(
    "status,payload,exc",
    [
        (200, {"XC_ERR": {"code": "000007", "msg": DATA["password"]}}, InvalidAuth),
        (401, {}, InvalidAuth),
        (302, {}, SelveError),
        (200, {"XC_SUC": {}}, SelveError),
        (200, [], SelveError),
    ],
)
def test_failure(client, status, payload, exc, caplog):
    respond(client, payload, status)
    with pytest.raises(exc) as err:
        SelveHomeServer(**DATA).get_server_info()
    assert DATA["password"] not in str(err.value) + caplog.text
    client.request.assert_called_once()
    client.close.assert_called_once()


@pytest.mark.parametrize(
    "packet",
    [
        b"STA:{",
        b"EVT:[]",
        b'EVT:{"sid":[]}',
        b'STA:{"sid":"01","state":{"flags":"fffff"}}',
        b'STA:{"sid":"01","state":{"position":130}}',
        b'STA:{"sid":"01","state":{"parsed_flags":{}}}',
    ],
)
def test_ignore(packet):
    assert parse_update(packet, {"01": DEVICE}) is None


async def test_flow(hass, enable_custom_integrations, client):
    respond(client, {"XC_ERR": {"code": "000007"}})
    flow = hass.config_entries.flow
    result = await flow.async_init("selve", context={"source": "user"}, data=DATA)
    assert result["errors"] == {"base": "invalid_auth"}
    respond(client, {"XC_SUC": INFO})
    result = await flow.async_configure(result["flow_id"], DATA)
    assert result["description_placeholders"] == {"model": "X", "firmware": "1.0"}
    with patch("custom_components.selve.async_setup_entry", return_value=True):
        result = await flow.async_configure(
            result["flow_id"], {"disable_polling": True}
        )
        await hass.async_block_till_done()
    assert result["options"]["disable_polling"]


@pytest.mark.parametrize("disabled", [True, False])
async def test_lifecycle(hass, enable_custom_integrations, disabled):
    entry = MockConfigEntry(
        domain="selve",
        data=DATA,
        options={"disable_polling": disabled},
        version=1,
        minor_version=2,
    )
    entry.add_to_hass(hass)
    with (
        patch.object(
            SelveHomeServer,
            "get_server_info",
            return_value={**INFO, "msv": "2.0", "hwv": "X2"},
        ),
        patch.object(SelveHomeServer, "request_cmd", return_value=[DEVICE]) as poll,
        patch.object(SelveCoordinator, "listen", new_callable=AsyncMock),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        poll.assert_called_once()
        coord = entry.runtime_data
        assert (coord.update_interval is None) == disabled
        server = dr.async_get(hass).async_get_device_by_identifier(
            ("selve", "server_" + INFO["mac"]), entry.entry_id
        )
        assert server.sw_version == "2.0"
        assert server.model == "Home Server 2 (X2)"
        coord.receive(b'STA:{"sid":"01","state":{"flags":"0002"}}')
        coord.receive(b'EVT:{"sid":"01","state":{"position":30}}')
        assert coord.data["01"]["state"]["parsed_flags"]["overload"]
        assert hass.states.async_all("cover")[0].attributes["current_position"] == 70
        if not disabled:
            await coord.async_refresh()
            assert coord.data["01"]["state"]["position"] == 30
            with patch("custom_components.selve.monotonic", return_value=float("inf")):
                await coord.async_refresh()
            assert coord.data["01"]["state"]["position"] == 20
        diag = await async_get_config_entry_diagnostics(hass, entry)
        assert set(diag) == {
            "polling",
            "last_update_success",
            "udp_listening",
            "device_count",
        }
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_udp_reconnect_and_cleanup():
    import asyncio
    from unittest.mock import Mock

    coordinator = Mock(api=SelveHomeServer(**DATA))
    loop = asyncio.get_running_loop()
    with (
        patch.object(
            loop, "getaddrinfo", return_value=[(0, 0, 0, 0, ("192.0.2.1", 0))]
        ),
        patch.object(
            loop,
            "sock_recvfrom",
            side_effect=[
                (b"foreign", ("192.0.2.2", 1)),
                OSError(),
                (b"accepted", ("192.0.2.1", 1)),
                asyncio.CancelledError(),
            ],
        ),
        patch("custom_components.selve.socket.socket") as sock,
        patch("custom_components.selve.asyncio.sleep") as sleep,
        pytest.raises(asyncio.CancelledError),
    ):
        await SelveCoordinator.listen(coordinator)
    coordinator.receive.assert_called_once_with(b"accepted")
    sleep.assert_awaited_once_with(1)
    assert sock.return_value.__exit__.call_count == 2
    assert not coordinator.listening


def test_timeout(client, caplog):
    client.request.side_effect = TimeoutError(DATA["password"])
    with pytest.raises(SelveError) as err:
        SelveHomeServer(**DATA).get_states()
    assert DATA["password"] not in str(err.value) + caplog.text
    client.close.assert_called_once()


def test_bad_device_does_not_hide_valid_devices(client):
    respond(
        client,
        {"XC_SUC": [{**DEVICE, "sid": "02", "state": {"position": "bad"}}, DEVICE]},
    )
    assert list(SelveHomeServer(**DATA).get_states()) == ["01"]


async def test_reauth(hass, enable_custom_integrations, client):
    entry = MockConfigEntry(domain="selve", data=DATA, version=1, minor_version=2)
    entry.add_to_hass(hass)
    flow = hass.config_entries.flow
    result = await flow.async_init(
        "selve", context={"source": "reauth", "entry_id": entry.entry_id}, data=DATA
    )
    assert result["step_id"] == "reauth_confirm"
    respond(client, {"XC_SUC": INFO})
    with patch.object(hass.config_entries, "async_reload", return_value=True):
        result = await flow.async_configure(
            result["flow_id"], {"password": "replacement"}
        )
        await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert entry.data == {**DATA, "password": "replacement"}


async def test_native_groups(hass, enable_custom_integrations):
    import base64

    group = {
        "type": "SGROUP",
        "sid": "08",
        "sys": "CM",
        "deviceType": "02",
        "name": base64.b64encode(b"Downstairs").decode(),
        "adr": "00000008",
    }
    receivers = [
        dict(DEVICE, group="0708"),
        dict(DEVICE, sid="02", group="08", name="Room"),
        dict(DEVICE, sid="03", group="1080", name="Other"),
    ]
    data = [
        *receivers,
        group,
        dict(group, sid="07", deviceType="01"),
        dict(group, sid="06", sys="IV"),
    ]
    entry = MockConfigEntry(domain="selve", data=DATA, version=1, minor_version=2)
    entry.add_to_hass(hass)
    with (
        patch.object(SelveHomeServer, "get_server_info", return_value=INFO),
        patch.object(SelveHomeServer, "request_cmd", return_value=data),
        patch.object(SelveHomeServer, "send_command") as send,
        patch.object(SelveCoordinator, "listen", new_callable=AsyncMock),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert len(hass.states.async_all("cover")) == 4
        entity = "cover.downstairs"

        def state():
            return hass.states.get(entity)

        assert state().state == "open"
        assert state().attributes["member_sids"] == ["01", "02"]
        for service, cmd in [
            ("close_cover", "moveDown"),
            ("stop_cover", "stop"),
            ("open_cover", "moveUp"),
        ]:
            await hass.services.async_call(
                "cover", service, {"entity_id": entity}, blocking=True
            )
            send.assert_called_once_with("08", cmd)
            send.reset_mock()
        coord = entry.runtime_data
        for sid in ("01", "02"):
            coord.receive(
                b"STA:" + json.dumps({"sid": sid, "state": {"position": 100}}).encode()
            )
        assert state().state == "closed"
        coord.receive(b'STA:{"sid":"02","state":{"timeout":1}}')
        assert state().state == "unknown"
        assert state().attributes["closed_count"] == 1
        del coord.data["02"]
        coord.async_update_listeners()
        assert state().state == "unknown"
        del coord.data["08"]
        coord.async_update_listeners()
        assert state().state == "unavailable"
        assert await hass.config_entries.async_unload(entry.entry_id)
