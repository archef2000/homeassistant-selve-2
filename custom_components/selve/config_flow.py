"""Configure a local Selve gateway."""

from typing import override

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.const import CONF_HOST, CONF_PASSWORD
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import CONF_DISABLE_POLLING, CONF_NAME, DOMAIN
from .recovery import LAN_MAC, normalize, recover, verify
from .server import InvalidAuth, SelveError, SelveHomeServer

PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


class SelveConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1
    MINOR_VERSION = 2

    async def async_step_dhcp(self, discovery_info):
        mac = normalize(discovery_info.macaddress)
        for entry in self._async_current_entries():
            if mac and entry.data.get(LAN_MAC) == mac and not entry.disabled_by:
                if await recover(self.hass, entry, discovery_info.ip):
                    self.hass.config_entries.async_schedule_reload(entry.entry_id)
                break
        return self.async_abort(reason="already_configured")

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            try:
                api = SelveHomeServer(host, user_input[CONF_PASSWORD])
                self.info = await self.hass.async_add_executor_job(api.get_server_info)
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except SelveError:
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(f"server_{host}")
                self._abort_if_unique_id_configured()
                self.connection = {**user_input, CONF_HOST: host}
                return await self.async_step_name()
        return self.async_show_form(
            step_id="user",
            errors=errors,
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_HOST, default=(user_input or {}).get(CONF_HOST, "")
                    ): str,
                    vol.Required(CONF_PASSWORD): PASSWORD,
                }
            ),
        )

    async def async_step_name(self, user_input=None):
        name = self.info["name"] or "Selve Home Server"
        if user_input is not None:
            name = user_input.get(CONF_NAME, "").strip() or name
            return self.async_create_entry(
                title=name,
                data={**self.connection, CONF_NAME: name},
                options={
                    CONF_DISABLE_POLLING: user_input.get(CONF_DISABLE_POLLING, False)
                },
            )
        return self.async_show_form(
            step_id="name",
            description_placeholders={
                "model": self.info.get("hwv") or self.info["mhv"],
                "firmware": self.info.get("msv") or self.info["mfv"],
            },
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_NAME, default=name): str,
                    vol.Optional(CONF_DISABLE_POLLING, default=False): bool,
                }
            ),
        )

    async def async_step_reauth(self, entry_data):
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None):
        entry = self._get_reauth_entry()
        errors = {}
        if user_input is not None:
            try:
                api = SelveHomeServer(entry.data[CONF_HOST], user_input[CONF_PASSWORD])
                api.expected_mac = entry.data.get(LAN_MAC)
                await self.hass.async_add_executor_job(verify, api)
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except SelveError:
                errors["base"] = "cannot_connect"
            else:
                return self.async_update_reload_and_abort(
                    entry, data_updates=user_input
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            errors=errors,
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): PASSWORD}),
        )

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry):
        return SelveOptionsFlowHandler()


class SelveOptionsFlowHandler(config_entries.OptionsFlowWithReload):
    async def async_step_init(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_DISABLE_POLLING,
                        default=self.config_entry.options.get(
                            CONF_DISABLE_POLLING, False
                        ),
                    ): bool
                }
            ),
        )
