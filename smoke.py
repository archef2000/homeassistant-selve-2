import asyncio
import tempfile
from pathlib import Path
from unittest.mock import patch

from homeassistant import bootstrap, config_entries, loader
from homeassistant.core import HomeAssistant

from custom_components.selve import SelveCoordinator, SelveHomeServer


async def run():
    with tempfile.TemporaryDirectory() as folder:
        Path(folder, "custom_components").symlink_to(
            Path("custom_components").resolve()
        )
        hass = HomeAssistant(folder)
        hass.config.skip_pip = True
        hass.config.skip_pip_packages = []
        loader.async_setup(hass)
        hass.config_entries = config_entries.ConfigEntries(hass, {})
        await bootstrap.async_load_base_functionality(hass)
        flow = hass.config_entries.flow
        with (
            patch.object(
                SelveHomeServer,
                "get_server_info",
                return_value={
                    "mac": "00:00:00:00:00:01",
                    "mhv": "X",
                    "mfv": "1",
                    "name": "Test",
                },
            ),
            patch.object(
                SelveHomeServer,
                "request_cmd",
                return_value=[
                    {
                        "sid": "01",
                        "type": "CM",
                        "deviceType": "00",
                        "name": "Test",
                        "adr": "00",
                        "eType": "5",
                        "state": {
                            "position": 10,
                            "flags": "0000",
                            "timeout": 0,
                            "run_state": 0,
                        },
                    }
                ],
            ),
            patch(
                "custom_components.selve.recovery.neighbors",
                return_value={"192.168.10.11": {"00:00:00:00:00:01"}},
            ),
            patch.object(SelveCoordinator, "listen"),
        ):
            form = await flow.async_init(
                "selve",
                context={"source": "user"},
                data={"host": "192.168.10.11", "password": "dummy"},
            )
            assert form["step_id"] == "name"
            result = await flow.async_configure(form["flow_id"], {})
            await hass.async_block_till_done()
            entry = result["result"]
            assert entry.state == config_entries.ConfigEntryState.LOADED, entry.state
            assert (
                hass.states.async_all("cover")[0].attributes["current_position"] == 90
            )
            from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

            assert entry.data["lan_mac"] == "00:00:00:00:00:01"
            with patch("custom_components.selve.recovery.neighbors", return_value={}):
                await flow.async_init(
                    entry.domain,
                    context={"source": "dhcp"},
                    data=DhcpServiceInfo(
                        ip="192.168.10.21",
                        hostname="gateway",
                        macaddress="000000000001",
                    ),
                )
                await hass.async_block_till_done()
                assert entry.runtime_data.api.hostname == "192.168.10.21"
            assert await hass.config_entries.async_unload(entry.entry_id)
            print("PASS")
        await hass.async_stop(force=True)


asyncio.run(run())
