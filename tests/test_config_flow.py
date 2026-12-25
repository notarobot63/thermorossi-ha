"""Tests for the Thermorossi config flow."""
from __future__ import annotations

from unittest.mock import patch

import aiohttp
import pytest
from homeassistant import config_entries
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMockResponse

from custom_components.thermorossi.const import (
    CONF_SCAN_INTERVAL,
    DOMAIN,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
)

from .conftest import GET_URL, HOST, STATUS_URL, make_params, make_registers


async def _start(hass: HomeAssistant, host: str) -> dict:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: host}
    )


async def test_user_flow_success(hass: HomeAssistant, aioclient_mock) -> None:
    aioclient_mock.post(GET_URL, json=make_registers())
    result = await _start(hass, f"  {HOST} ")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_HOST: HOST}
    assert result["result"].unique_id == HOST


@pytest.mark.parametrize(
    ("mock_kwargs", "error"),
    [
        ({"exc": aiohttp.ClientConnectionError()}, "cannot_connect"),
        ({"exc": TimeoutError()}, "cannot_connect"),
        ({"status": 404, "text": "<html>Not found</html>"}, "http_error"),
        ({"text": "<html>router login</html>"}, "not_json"),
        ({"json": {"other": 1}}, "unexpected_payload"),
        ({"json": {"registers": [[0, "x"]]}}, "unexpected_payload"),
        ({"json": {"registers": [[0, 1], [1, 2]]}}, "unexpected_payload"),
    ],
)
async def test_user_flow_errors(
    hass: HomeAssistant, aioclient_mock, mock_kwargs, error, caplog
) -> None:
    aioclient_mock.post(GET_URL, **mock_kwargs)
    aioclient_mock.post(STATUS_URL, json={"fwVer": "0.73"})
    result = await _start(hass, HOST)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    # Every failure must leave something in the logs to diagnose it
    assert GET_URL in caplog.text


async def test_user_flow_unknown_firmware_is_logged(
    hass: HomeAssistant, aioclient_mock, caplog
) -> None:
    """Firmware 0.79 answers with 'params': the log must give all it takes to support it."""
    body = {"key": "020", "params": [[0, 39], [50, 21], [61, 86]], "cat": 1, "numPower": 5}
    aioclient_mock.post(GET_URL, json=body)
    aioclient_mock.post(STATUS_URL, json={"fwVer": "0.79", "rssi": -60})
    result = await _start(hass, HOST)
    assert result["errors"] == {"base": "unexpected_payload"}
    assert "WiNET firmware 0.79" in caplog.text
    assert '"numPower":5' in caplog.text


async def test_user_flow_params_firmware(hass: HomeAssistant, aioclient_mock) -> None:
    """Firmware 0.79 ("params" dialect) is accepted once category 2 holds the values."""

    async def side_effect(method, url, data):
        if "category=1" in str(data):
            return AiohttpClientMockResponse(method, url, json={"params": [], "cat": 1})
        return AiohttpClientMockResponse(method, url, json=make_params())

    aioclient_mock.post(GET_URL, side_effect=side_effect)
    result = await _start(hass, HOST)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_invalid_host(hass: HomeAssistant) -> None:
    result = await _start(hass, "not a host!")
    assert result["errors"] == {"base": "invalid_host"}


async def test_user_flow_ipv6(hass: HomeAssistant, aioclient_mock) -> None:
    aioclient_mock.post("http://[fd00::10]/ajax/get-registers", json=make_registers())
    result = await _start(hass, "[FD00::10]")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_HOST: "fd00::10"}


async def test_user_flow_already_configured(
    hass: HomeAssistant, config_entry
) -> None:
    config_entry.add_to_hass(hass)
    result = await _start(hass, HOST)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reconfigure(hass: HomeAssistant, aioclient_mock, config_entry) -> None:
    aioclient_mock.post(GET_URL, json=make_registers())
    aioclient_mock.post("http://192.168.1.200/ajax/get-registers", json=make_registers())
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await config_entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "192.168.1.200"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data[CONF_HOST] == "192.168.1.200"
    assert config_entry.unique_id == "192.168.1.200"
    assert config_entry.title == "Thermorossi (192.168.1.200)"


async def test_options_flow_sets_scan_interval(
    hass: HomeAssistant, aioclient_mock, config_entry
) -> None:
    aioclient_mock.post(GET_URL, json=make_registers())
    aioclient_mock.post(STATUS_URL, json={"fwVer": "0.73"})
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_SCAN_INTERVAL: 10}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {CONF_SCAN_INTERVAL: 10}

    # The entry is reloaded with the new interval
    await hass.async_block_till_done()
    assert config_entry.runtime_data.update_interval.total_seconds() == 10


@pytest.mark.parametrize("value", [MIN_SCAN_INTERVAL - 1, MAX_SCAN_INTERVAL + 1])
async def test_options_flow_rejects_out_of_range(
    hass: HomeAssistant, aioclient_mock, config_entry, value
) -> None:
    aioclient_mock.post(GET_URL, json=make_registers())
    aioclient_mock.post(STATUS_URL, json={"fwVer": "0.73"})
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_SCAN_INTERVAL: value}
        )
    assert config_entry.options == {}


@pytest.mark.parametrize("stove_reachable", [True, False])
async def test_reconfigure_reloads_once(
    hass: HomeAssistant, aioclient_mock, config_entry, caplog, stove_reachable
) -> None:
    """Loaded entry or failed setup (old address): exactly one reload."""
    aioclient_mock.post(GET_URL, json=make_registers(), status=200 if stove_reachable else 500)
    aioclient_mock.post("http://192.168.1.200/ajax/get-registers", json=make_registers())
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as reload:
        result = await config_entry.start_reconfigure_flow(hass)
        await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.168.1.200"}
        )
        await hass.async_block_till_done()

    assert reload.call_count == 1
    assert config_entry.state is config_entries.ConfigEntryState.LOADED
    assert config_entry.runtime_data.host == "192.168.1.200"
    assert "update listener" not in caplog.text


async def test_unexpected_reply_log_hides_wifi_name(
    hass: HomeAssistant, aioclient_mock, caplog
) -> None:
    """Users are asked to paste this log line in public issues."""
    body = make_params()
    body["params"] = [[0, 46]]
    aioclient_mock.post(GET_URL, json=body)
    aioclient_mock.post(STATUS_URL, json={"fwVer": "0.99"})
    result = await _start(hass, HOST)
    assert result["errors"] == {"base": "unexpected_payload"}
    line = next(r.getMessage() for r in caplog.records if "Unexpected reply" in r.getMessage())
    assert "MonReseau" not in line
    assert "[0,46]" in line.replace(" ", "")
