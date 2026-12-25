"""Config flow for the Thermorossi integration."""
from __future__ import annotations

import json
import logging
from typing import Any

import aiohttp
import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST, UnitOfTime
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
)

from .const import (
    DOMAIN,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
    API_GET_REGISTERS,
    API_GET_STATUS,
    API_HEADERS,
    GET_PAYLOAD,
    REQUIRED_REGISTERS,
    DIALECT_PARAMS,
    PARAMS_GET_PAYLOAD,
    PARAMS_REQUIRED,
)
from .parsing import (
    build_base_url,
    check_register_layout,
    detect_dialect,
    is_valid_host,
    normalize_host,
    parse_registers,
    redact_body,
)

_LOGGER = logging.getLogger(__name__)

STEP_SCHEMA = vol.Schema({vol.Required(CONF_HOST): str})

OPTIONS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL): vol.All(
            NumberSelector(
                NumberSelectorConfig(
                    min=MIN_SCAN_INTERVAL,
                    max=MAX_SCAN_INTERVAL,
                    step=1,
                    mode=NumberSelectorMode.BOX,
                    unit_of_measurement=UnitOfTime.SECONDS,
                )
            ),
            vol.Coerce(int),
        )
    }
)


class ThermorossiConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the config flow for Thermorossi."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> ThermorossiOptionsFlow:
        return ThermorossiOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            host = normalize_host(user_input[CONF_HOST])

            if not is_valid_host(host):
                errors["base"] = "invalid_host"
            else:
                await self.async_set_unique_id(host)
                self._abort_if_unique_id_configured()

                error = await self._test_connection(host)
                if error is None:
                    return self.async_create_entry(
                        title=f"Thermorossi ({host})",
                        data={CONF_HOST: host},
                    )
                errors["base"] = error

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(STEP_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the stove address (e.g. after a DHCP lease change)."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            host = normalize_host(user_input[CONF_HOST])

            if not is_valid_host(host):
                errors["base"] = "invalid_host"
            else:
                if host != entry.unique_id:
                    await self.async_set_unique_id(host)
                    self._abort_if_unique_id_configured()

                error = await self._test_connection(host)
                if error is None:
                    self.hass.config_entries.async_update_entry(
                        entry,
                        unique_id=host,
                        title=f"Thermorossi ({host})",
                        data={**entry.data, CONF_HOST: host},
                    )
                    # A loaded entry is reloaded by its update listener; one whose
                    # setup failed (typically the old address) has none.
                    if not entry.update_listeners:
                        self.hass.config_entries.async_schedule_reload(entry.entry_id)
                    return self.async_abort(reason="reconfigure_successful")
                errors["base"] = error

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                STEP_SCHEMA, user_input or entry.data
            ),
            errors=errors,
        )

    async def _test_connection(self, host: str) -> str | None:
        """Try connecting to the stove. Returns an error key or None on success.

        Every failure is logged with the details needed to diagnose it.
        """
        url = f"{build_base_url(host)}{API_GET_REGISTERS}"
        error, payload, body = await self._read(url, GET_PAYLOAD)
        if error is not None:
            return error

        try:
            if detect_dialect(payload) == DIALECT_PARAMS:
                # Firmware 0.79 and others: the values come from another category.
                error, payload, body = await self._read(url, PARAMS_GET_PAYLOAD)
                if error is not None:
                    return error
                registers = parse_registers(payload, DIALECT_PARAMS)
                check_register_layout(registers, PARAMS_REQUIRED)
            else:
                check_register_layout(parse_registers(payload), REQUIRED_REGISTERS)
        except ValueError as err:
            _LOGGER.warning(
                # Full body: the only clue for supporting another firmware's format.
                # Users paste this line in public issues: no WiFi name in it.
                "Unexpected reply from %s (%s, WiNET firmware %s), body: %s",
                url, err, await self._firmware_version(host), redact_body(body),
            )
            return "unexpected_payload"
        return None

    async def _read(self, url: str, data: str) -> tuple[str | None, Any, str]:
        """POST data to url: return (error key or None, decoded JSON, raw body)."""
        try:
            session = async_get_clientsession(self.hass)
            async with session.post(
                url,
                data=data,
                headers=API_HEADERS,
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                body = await resp.text(errors="replace")
                status = resp.status
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.warning("Cannot connect to %s: %r", url, err)
            return "cannot_connect", None, ""

        if status >= 400:
            _LOGGER.warning(
                "%s answered HTTP %s (is this really a WiNET module?): %.300s",
                url, status, body,
            )
            return "http_error", None, body

        try:
            return None, json.loads(body), body
        except ValueError:
            _LOGGER.warning(
                "%s did not answer with JSON (is this really a WiNET module?): %.300s",
                url, body,
            )
            return "not_json", None, body

    async def _firmware_version(self, host: str) -> str:
        """Return the module firmware version, best effort (only used in logs)."""
        try:
            session = async_get_clientsession(self.hass)
            async with session.post(
                f"{build_base_url(host)}{API_GET_STATUS}",
                headers=API_HEADERS,
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                return str((await resp.json(content_type=None))["fwVer"])
        except (aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError):
            return "unknown"


class ThermorossiOptionsFlow(OptionsFlow):
    """Options of a configured stove: background polling interval."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                OPTIONS_SCHEMA, self.config_entry.options
            ),
        )
