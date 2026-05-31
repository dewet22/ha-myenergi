"""Test that history is refreshed at most once per local-time hour.

Regression test for the change that gates ``refresh_history`` on a change of
local-time hour, so a fast ``scan_interval`` does not hammer the myenergi
cloud relay with redundant 24-point history fetches on every poll.
"""

from datetime import datetime
from datetime import timezone
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest
from homeassistant.helpers.update_coordinator import UpdateFailed
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.myenergi import MyenergiDataUpdateCoordinator
from custom_components.myenergi.const import DOMAIN

from .const import MOCK_CONFIG


def _make_coordinator(hass):
    """Build a coordinator with a fully mocked client.

    ``refresh`` and ``refresh_history`` are AsyncMocks so we can count calls;
    ``checkAndUpdateToken`` is a sync MagicMock (it runs in the executor).
    """
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG, entry_id="test")
    client = MagicMock()
    client.refresh = AsyncMock()
    client.refresh_history = AsyncMock()
    client._connection.checkAndUpdateToken = MagicMock()
    return MyenergiDataUpdateCoordinator(hass, client=client, entry=config_entry)


def _at(hour, minute=0):
    """A fixed-date aware datetime at the given local hour:minute."""
    return datetime(2026, 5, 31, hour, minute, tzinfo=timezone.utc)


async def test_refresh_runs_every_tick_history_once_per_hour(hass):
    """refresh() every tick; refresh_history() at most once per local hour."""
    coordinator = _make_coordinator(hass)
    client = coordinator.client

    # Six ticks inside the 16:00 hour, then one tick after the rollover to 17:00.
    times = [
        _at(16, 0),
        _at(16, 10),
        _at(16, 20),
        _at(16, 40),
        _at(16, 59),
        _at(17, 0),
        _at(17, 15),
    ]
    with patch("custom_components.myenergi.dt_util.now", side_effect=times):
        for _ in times:
            await coordinator._async_update_data()

    # Live data fetched on every tick.
    assert client.refresh.await_count == len(times)
    # History fetched once for the 16:00 hour and once for the 17:00 hour.
    assert client.refresh_history.await_count == 2


async def test_history_refetched_at_midnight_rollover(hass):
    """The hour comparison also fires across the 23 -> 0 midnight boundary."""
    coordinator = _make_coordinator(hass)
    client = coordinator.client

    times = [_at(23, 30), _at(23, 59), _at(0, 0), _at(0, 30)]
    with patch("custom_components.myenergi.dt_util.now", side_effect=times):
        for _ in times:
            await coordinator._async_update_data()

    assert client.refresh.await_count == 4
    # Once for hour 23, once for hour 0 — and the new day's start-of-day is
    # passed to refresh_history (date rolled forward).
    assert client.refresh_history.await_count == 2
    last_from_date = client.refresh_history.await_args_list[-1].args[0]
    assert last_from_date.date() == datetime(2026, 5, 31, tzinfo=timezone.utc).date()


async def test_update_failed_carries_message(hass):
    """A client failure surfaces as UpdateFailed with the original message."""
    coordinator = _make_coordinator(hass)
    coordinator.client.refresh.side_effect = RuntimeError("boom")

    with patch("custom_components.myenergi.dt_util.now", side_effect=[_at(16, 0)]):
        with pytest.raises(UpdateFailed, match="boom"):
            await coordinator._async_update_data()
