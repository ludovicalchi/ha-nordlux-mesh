"""Réglage par ampoule de la durée du réveil (« Wake-up »), pour les modèles qui le gèrent."""
from __future__ import annotations

from homeassistant.components.number import NumberDeviceClass, NumberMode, RestoreNumber
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import NordluxConfigEntry
from .const import CONF_DEVICES
from .entity import light_device_info, light_meta, registry_device
from .hub import entry_value, parse_devices
from .nxadd import model_info

# Modèles dont le firmware fait la montée progressive (D4 type 7), testés en réel.
WAKE_UP_MODELS = ("Candle DIM", "E27 SMD")
WAKE_UP_STEP_S = 25  # le firmware monte en N x 25 s, N de 1 à 255


def wake_up_model(hass: HomeAssistant, entry: NordluxConfigEntry, unicast: int) -> bool:
    device = registry_device(hass, entry, unicast)
    codes = (light_meta(entry, unicast).get("beacon"), device.model_id if device else None)
    return any((m := model_info(c)) and m[0] in WAKE_UP_MODELS for c in codes)


async def async_setup_entry(hass: HomeAssistant, entry: NordluxConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    hub = entry.runtime_data
    async_add_entities(NordluxWakeUpDuration(hub, entry, name, unicast)
                       for name, unicast in parse_devices(entry_value(entry, CONF_DEVICES, ""))
                       if wake_up_model(hass, entry, unicast))


class NordluxWakeUpDuration(RestoreNumber):
    """Durée de la montée de l'effet « Wake-up », en minutes (arrondie par le firmware à un multiple de 25 s)."""
    _attr_has_entity_name = True
    _attr_translation_key = "wake_up_duration"
    _attr_device_class = NumberDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_native_min_value = 0.5
    _attr_native_max_value = 106.0  # 255 x 25 s
    _attr_native_step = 0.5
    _attr_mode = NumberMode.BOX

    def __init__(self, hub, entry: NordluxConfigEntry, name: str, unicast: int) -> None:
        self._hub = hub
        self._unicast = unicast
        self._attr_unique_id = f"{entry.entry_id}_{unicast:04x}_wake_up_duration"
        self._attr_device_info = light_device_info(entry, name, unicast)
        self._attr_native_value = 0.5

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (last := await self.async_get_last_number_data()) is not None and last.native_value is not None:
            self._attr_native_value = last.native_value
        self._publish()

    async def async_set_native_value(self, value: float) -> None:
        self._attr_native_value = value
        self._publish()
        self.async_write_ha_state()

    def _publish(self) -> None:
        steps = round(self._attr_native_value * 60 / WAKE_UP_STEP_S)
        self._hub.wake_up_steps[self._unicast] = max(1, min(255, steps))
