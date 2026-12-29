"""Shared fixtures for the Smobot integration tests."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
from pysmobot import SmobotStatus
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.smobot.const import DOMAIN

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

TEST_HOST = "192.168.1.130"

_BASE_PAYLOAD = {
    "time": "00:00:00",
    "grl": 200,
    "fd1": 999,
    "fd2": 999,
    "err": 0,
    "p": 0,
    "i": 0,
    "d": 0,
    "dpr": 50,
    "ld": 1,
    "set": 225,
    "ds": 1,
    "sot": 0,
    "kp": 110,
    "ki": 50,
    "kd": 100,
    "flg": 66,
}


def make_status(**overrides: object) -> SmobotStatus:
    """Build a SmobotStatus from the base payload with the given fields overridden."""
    payload = {**_BASE_PAYLOAD, **overrides}
    return SmobotStatus.from_json(payload)


@pytest.fixture(autouse=True)
def _us_customary_units(hass: HomeAssistant) -> None:
    """
    Match a real Smobot owner's locale - everything here is °F already.

    Without this, HA's default metric test config converts number-entity values
    (device_class=temperature) between the hass unit system and our native °F,
    which has nothing to do with what we're testing here.
    """
    hass.config.units = US_CUSTOMARY_SYSTEM


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """A config entry pointed at the test host."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=TEST_HOST,
        data={"host": TEST_HOST},
        unique_id=TEST_HOST,
    )


@pytest.fixture
def mock_smobot_client():
    """
    Patch every place SmobotClient is constructed to return one shared mock client.

    The mock's `get_status` returns a healthy idle status by default; tests override
    `side_effect` or `return_value` on it directly.
    """
    client = AsyncMock()
    client.get_status.return_value = make_status()
    client.set_setpoint.return_value = None

    with (
        patch(
            "custom_components.smobot.SmobotClient",
            return_value=client,
        ),
        patch(
            "custom_components.smobot.config_flow.SmobotClient",
            return_value=client,
        ),
    ):
        yield client
