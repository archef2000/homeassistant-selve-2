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
                return_value={"mac": "test", "mhv": "X", "mfv": "1", "name": "Test"},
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
            patch.object(SelveCoordinator, "listen"),
        ):
            form = await flow.async_init(
                "selve",
                context={"source": "user"},
                data={"host": "example.invalid", "password": "dummy"},
            )
            assert form["step_id"] == "name"
            result = await flow.async_configure(form["flow_id"], {})
            await hass.async_block_till_done()
            entry = result["result"]
            assert entry.state == config_entries.ConfigEntryState.LOADED, entry.state
            assert (
                hass.states.async_all("cover")[0].attributes["current_position"] == 90
            )
            assert await hass.config_entries.async_unload(entry.entry_id)
            print("PASS")
        await hass.async_stop(force=True)


asyncio.run(run())
