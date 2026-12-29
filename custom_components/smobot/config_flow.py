"""Config flow for the Smobot integration."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.const import CONF_HOST
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from pysmobot import SmobotClient, SmobotConnectionError, SmobotResponseError

from .const import (
    CONF_OFFLINE_WINDOW,
    CONF_POLL_INTERVAL,
    DEFAULT_OFFLINE_WINDOW,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
    MAX_POLL_INTERVAL,
    MIN_POLL_INTERVAL,
)

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

STEP_USER_DATA_SCHEMA = vol.Schema({vol.Required(CONF_HOST): str})

_OFFLINE_WINDOW_MIN = 30
_OFFLINE_WINDOW_MAX = 600


class SmobotConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """
    Handle a config flow for Smobot.

    The local API exposes no serial number or MAC address, so the host (IP or
    hostname) is the unique ID. Users should reserve the Smobot's address in their
    router's DHCP settings; if it ever changes anyway, the reconfigure flow below
    handles that without re-adding the device and losing its entity history.
    """

    VERSION = 1

    async def _async_validate_host(self, host: str) -> None:
        """Raise SmobotConnectionError/SmobotResponseError if host isn't a Smobot."""
        client = SmobotClient(host, session=async_get_clientsession(self.hass))
        await client.get_status()

    async def async_step_user(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> config_entries.ConfigFlowResult:
        """Handle the initial step, and a reconfigure of the host."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST]
            try:
                await self._async_validate_host(host)
            except SmobotConnectionError:
                errors["base"] = "cannot_connect"
            except SmobotResponseError:
                errors["base"] = "invalid_response"
            else:
                # The host *is* the unique ID, and reconfigure exists precisely so it
                # can change - so unlike a reconfigure flow guarding a stable ID (e.g.
                # an account number), we don't abort on a unique ID mismatch here.
                # `_abort_if_unique_id_configured` already excludes the entry currently
                # being reconfigured, so it still catches "that host is some *other*
                # Smobot you've already added."
                await self.async_set_unique_id(host)
                self._abort_if_unique_id_configured()
                if self.source == config_entries.SOURCE_RECONFIGURE:
                    return self.async_update_reload_and_abort(
                        self._get_reconfigure_entry(),
                        data=user_input,
                    )
                return self.async_create_entry(title=host, data=user_input)
        elif self.source == config_entries.SOURCE_RECONFIGURE:
            user_input = dict(self._get_reconfigure_entry().data)

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA,
                user_input or {},
            ),
            errors=errors,
        )

    async def async_step_reconfigure(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> config_entries.ConfigFlowResult:
        """Handle a reconfigure of the host, e.g. after a DHCP lease change."""
        return await self.async_step_user(user_input)

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: ConfigEntry,  # noqa: ARG004 - required by the base class signature
    ) -> SmobotOptionsFlow:
        """Create the options flow."""
        return SmobotOptionsFlow()


class SmobotOptionsFlow(config_entries.OptionsFlow):
    """Options for poll interval and the offline grace window."""

    async def async_step_init(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> config_entries.ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)

        options = self.config_entry.options
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_POLL_INTERVAL,
                    default=options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=MIN_POLL_INTERVAL,
                        max=MAX_POLL_INTERVAL,
                        unit_of_measurement="s",
                        mode=selector.NumberSelectorMode.BOX,
                    ),
                ),
                vol.Required(
                    CONF_OFFLINE_WINDOW,
                    default=options.get(CONF_OFFLINE_WINDOW, DEFAULT_OFFLINE_WINDOW),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=_OFFLINE_WINDOW_MIN,
                        max=_OFFLINE_WINDOW_MAX,
                        unit_of_measurement="s",
                        mode=selector.NumberSelectorMode.BOX,
                    ),
                ),
            },
        )
        return self.async_show_form(step_id="init", data_schema=schema)
