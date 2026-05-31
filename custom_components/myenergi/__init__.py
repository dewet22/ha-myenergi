"""
Custom integration to integrate myenergi with Home Assistant.

For more details about this integration, please refer to
https://github.com/cjne/myenergi
"""

import asyncio
import logging
from datetime import timedelta

import homeassistant.util.dt as dt_util
from homeassistant.config_entries import ConfigEntry
from homeassistant.core_config import Config
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.helpers.httpx_client import get_async_client
from pymyenergi.client import MyenergiClient
from pymyenergi.connection import Connection

from .const import CONF_APP_EMAIL
from .const import CONF_APP_PASSWORD
from .const import CONF_PASSWORD
from .const import CONF_SCAN_INTERVAL
from .const import CONF_USERNAME
from .const import DOMAIN
from .const import PLATFORMS
from .const import STARTUP_MESSAGE

SCAN_INTERVAL = timedelta(seconds=60)

_LOGGER: logging.Logger = logging.getLogger(__package__)


async def async_setup(hass: HomeAssistant, config: Config):
    """Set up this integration using YAML is not supported."""
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry):
    """Set up this integration using UI."""
    if hass.data.get(DOMAIN) is None:
        hass.data.setdefault(DOMAIN, {})
        _LOGGER.info(STARTUP_MESSAGE)

    username = entry.data.get(CONF_USERNAME)
    password = entry.data.get(CONF_PASSWORD)
    app_email = entry.data.get(CONF_APP_EMAIL)
    app_password = entry.data.get(CONF_APP_PASSWORD)

    async_client = get_async_client(hass)

    conn = await hass.async_add_executor_job(
        Connection, username, password, app_password, app_email, 20, async_client
    )
    if app_email and app_password:
        await conn.discoverLocations()

    client = MyenergiClient(conn)

    coordinator = MyenergiDataUpdateCoordinator(hass, client=client, entry=entry)
    await coordinator.async_config_entry_first_refresh()

    hass.data[DOMAIN][entry.entry_id] = coordinator

    for platform in PLATFORMS:
        if entry.options.get(platform, True):
            coordinator.platforms.append(platform)
            # await hass.config_entries.async_forward_entry_setups(entry, platform)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Reload the entry when its options change (e.g. scan_interval). Register the
    # listener through async_on_unload so the unsub handle is tracked and the
    # listener is removed on unload — otherwise every setup stacks another copy
    # and an options change fires the reload handler multiple times.
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))

    return True


class MyenergiDataUpdateCoordinator(DataUpdateCoordinator):
    """Class to manage fetching data from the API."""

    def __init__(self, hass: HomeAssistant, client: MyenergiClient, entry) -> None:
        """Initialize."""
        self.client = client
        self.platforms = []
        self._last_history_hour = None  # local-time hour of last history refresh

        scan_interval = timedelta(
            seconds=entry.options.get(
                CONF_SCAN_INTERVAL,
                entry.data.get(CONF_SCAN_INTERVAL, SCAN_INTERVAL.total_seconds()),
            )
        )

        super().__init__(hass, _LOGGER, name=DOMAIN, update_interval=scan_interval)

    async def _async_update_data(self):
        """Update data via library."""
        now = dt_util.now()
        utc_today = dt_util.as_utc(
            now.replace(hour=0, minute=0, second=0, microsecond=0)
        )
        try:
            await self.hass.async_add_executor_job(
                self.client._connection.checkAndUpdateToken
            )
            await self.client.refresh()
            # History (today's hourly kWh totals) only changes at hourly
            # granularity. Refresh it at most once per local-time hour rather
            # than on every poll, so a fast scan_interval doesn't hammer the
            # myenergi cloud relay with redundant 24-point history fetches.
            # The hour comparison also re-fetches at the midnight rollover
            # (23 -> 0), which picks up the new day's utc_today.
            if self._last_history_hour != now.hour:
                _LOGGER.debug(
                    "Refresh history local start of day in UTC %s %s",
                    utc_today,
                    utc_today.tzinfo,
                )
                await self.client.refresh_history(utc_today, 24, "hour")
                self._last_history_hour = now.hour
        except Exception as exception:
            # Preserve the failure message: upstream logged only at DEBUG and
            # raised a bare UpdateFailed(), making cloud-side throttling /
            # auth failures invisible in the HA log.
            raise UpdateFailed(f"myenergi update failed: {exception}") from exception


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Handle removal of an entry."""
    coordinator = hass.data[DOMAIN][entry.entry_id]
    unloaded = all(
        await asyncio.gather(
            *[
                hass.config_entries.async_forward_entry_unload(entry, platform)
                for platform in PLATFORMS
                if platform in coordinator.platforms
            ]
        )
    )
    if unloaded:
        hass.data[DOMAIN].pop(entry.entry_id)

    return unloaded


async def async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload config entry.

    Delegate to the config-entries manager rather than calling unload+setup
    directly. The manager serialises the unload/setup cycle and rebuilds the
    coordinator (and its refresh scheduler) cleanly; the previous hand-rolled
    approach could race on an options update and leave the entry loaded with a
    coordinator whose polling loop never restarted, stranding all entities as
    unavailable until a full Home Assistant restart.
    """
    await hass.config_entries.async_reload(entry.entry_id)
