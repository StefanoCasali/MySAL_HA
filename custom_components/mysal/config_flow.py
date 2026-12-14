"""Configurazione dell'integrazione MySAL dall'interfaccia."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType

from .api import History, MySalAuthError, MySalClient, MySalError
from .const import CONF_INCLUDE_ESTIMATED, DEFAULT_INCLUDE_ESTIMATED, DOMAIN

_LOGGER = logging.getLogger(__name__)

SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
    }
)


class MySalOptionsFlow(OptionsFlow):
    """Opzioni modificabili dopo la configurazione."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        current = self.config_entry.options.get(CONF_INCLUDE_ESTIMATED, DEFAULT_INCLUDE_ESTIMATED)
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({vol.Required(CONF_INCLUDE_ESTIMATED, default=current): bool}),
        )


class MySalConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> MySalOptionsFlow:
        return MySalOptionsFlow()

    async def _validate(self, username: str, password: str) -> tuple[History | None, dict[str, str]]:
        session = async_create_clientsession(self.hass)
        try:
            history = await MySalClient(session, username, password).fetch_history(6, bills=False)
        except MySalAuthError:
            return None, {"base": "invalid_auth"}
        except MySalError:
            _LOGGER.exception("Errore nel dialogo col portale MySAL")
            return None, {"base": "cannot_connect"}
        finally:
            # Le sessioni create da Home Assistant non si chiudono: si staccano.
            session.detach()
        return history, {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            history, errors = await self._validate(user_input[CONF_USERNAME], user_input[CONF_PASSWORD])
            if history:
                await self.async_set_unique_id(history.contract)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=f"SAL {history.contract}", data=user_input)
        return self.async_show_form(
            step_id="user", data_schema=self.add_suggested_values_to_schema(SCHEMA, user_input), errors=errors
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()
        if user_input is not None:
            history, errors = await self._validate(user_input[CONF_USERNAME], user_input[CONF_PASSWORD])
            if history:
                await self.async_set_unique_id(history.contract)
                self._abort_if_unique_id_mismatch(reason="wrong_account")
                return self.async_update_reload_and_abort(entry, data_updates=user_input)
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=self.add_suggested_values_to_schema(
                SCHEMA, {CONF_USERNAME: entry.data.get(CONF_USERNAME)}
            ),
            errors=errors,
        )
