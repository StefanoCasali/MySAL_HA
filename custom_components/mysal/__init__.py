"""Integrazione MySAL: consumi d'acqua dal portale della Società Acqua Lodigiana."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .api import MySalClient
from .coordinator import MySalCoordinator

PLATFORMS = [Platform.SENSOR]

type MySalConfigEntry = ConfigEntry[MySalCoordinator]


async def async_setup_entry(hass: HomeAssistant, entry: MySalConfigEntry) -> bool:
    # Sessione propria: il login lascia cookie che non devono finire nella sessione condivisa.
    session = async_create_clientsession(hass)
    client = MySalClient(session, entry.data[CONF_USERNAME], entry.data[CONF_PASSWORD])
    coordinator = MySalCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: MySalConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
