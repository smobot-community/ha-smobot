"""Tests for the Smobot config flow."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType
from pysmobot import SmobotConnectionError, SmobotResponseError

from custom_components.smobot.const import DOMAIN

from .conftest import TEST_HOST

if TYPE_CHECKING:
    from unittest.mock import AsyncMock

    from homeassistant.core import HomeAssistant
    from pytest_homeassistant_custom_component.common import MockConfigEntry


async def test_user_flow_success(
    hass: HomeAssistant,
    mock_smobot_client: AsyncMock,
) -> None:
    """A valid host creates an entry, using the host as the unique ID."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": TEST_HOST}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TEST_HOST
    assert result["data"] == {"host": TEST_HOST}
    # At least the config flow's own validation call; the newly created entry is
    # also set up immediately, which polls again via the coordinator's first refresh.
    mock_smobot_client.get_status.assert_awaited()


async def test_user_flow_cannot_connect(
    hass: HomeAssistant,
    mock_smobot_client: AsyncMock,
) -> None:
    """A connection error is shown as a form error, not an exception."""
    mock_smobot_client.get_status.side_effect = SmobotConnectionError("unreachable")

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": TEST_HOST}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


async def test_user_flow_invalid_response(
    hass: HomeAssistant,
    mock_smobot_client: AsyncMock,
) -> None:
    """A host that answers but not like a Smobot is a distinct error."""
    mock_smobot_client.get_status.side_effect = SmobotResponseError("not a Smobot")

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": TEST_HOST}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_response"}


async def test_user_flow_already_configured(
    hass: HomeAssistant,
    mock_smobot_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The same host can't be added twice."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": TEST_HOST}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reconfigure_flow_updates_host(
    hass: HomeAssistant,
    mock_smobot_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Reconfigure replaces the host without creating a second entry."""
    mock_config_entry.add_to_hass(hass)
    new_host = "192.168.1.200"

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_RECONFIGURE,
            "entry_id": mock_config_entry.entry_id,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": new_host}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data["host"] == new_host


@pytest.mark.parametrize(
    ("exception", "error_key"),
    [
        (SmobotConnectionError("unreachable"), "cannot_connect"),
        (SmobotResponseError("not a Smobot"), "invalid_response"),
    ],
)
async def test_reconfigure_flow_validates_new_host(
    hass: HomeAssistant,
    mock_smobot_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    exception: Exception,
    error_key: str,
) -> None:
    """A bad new host during reconfigure is an error, not silently accepted."""
    mock_config_entry.add_to_hass(hass)
    mock_smobot_client.get_status.side_effect = exception

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_RECONFIGURE,
            "entry_id": mock_config_entry.entry_id,
        },
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": "192.168.1.201"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error_key}
    assert mock_config_entry.data["host"] == TEST_HOST
