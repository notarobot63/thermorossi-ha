"""Select entity (ducted fan 2) for the Thermorossi integration."""
from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import PARAM_DUCT_FAN_2
from .coordinator import ThermorossiConfigEntry
from .entity import ThermorossiEntity

# Raw value of each option: levels 1-5, then 6 = automatic
DUCT_FAN_OPTIONS = {"1": 1, "2": 2, "3": 3, "4": 4, "5": 5, "auto": 6}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ThermorossiConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    if coordinator.has_duct_fan:
        async_add_entities([ThermorossiDuctFanSelect(coordinator, entry, "duct_fan_2")])


class ThermorossiDuctFanSelect(ThermorossiEntity, SelectEntity):
    """Ducted fan 2 (param 94, "params" dialect, category 6)."""

    _attr_translation_key = "duct_fan_2"
    _attr_options = list(DUCT_FAN_OPTIONS)

    @property
    def available(self) -> bool:
        return super().available and not self.in_error

    @property
    def current_option(self) -> str | None:
        raw = self.coordinator.get(PARAM_DUCT_FAN_2)
        return next((k for k, v in DUCT_FAN_OPTIONS.items() if v == raw), None)

    async def async_select_option(self, option: str) -> None:
        if not await self.coordinator.async_set_register(
            PARAM_DUCT_FAN_2, DUCT_FAN_OPTIONS[option]
        ):
            raise HomeAssistantError("Failed to set ducted fan 2 on the stove")
