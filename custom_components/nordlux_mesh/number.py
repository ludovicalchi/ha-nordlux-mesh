"""Réglage par ampoule des durées du réveil (« Wake-up ») et de l'endormissement (« Sleep »), pour les modèles qui les gèrent."""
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

# Modèles dont le firmware fait la montée et la descente progressives (D4 type 7), testés en réel.
WAKE_UP_MODELS = ("Candle DIM", "E27 SMD")
# effet -> (clé de traduction, durée d'un pas N en secondes) ; le firmware accepte N de 1 à 255.
FADES = {"Wake-up": ("wake_up_duration", 25), "Sleep": ("sleep_duration", 50)}


def wake_up_model(hass: HomeAssistant, entry: NordluxConfigEntry, unicast: int) -> bool:
    device = registry_device(hass, entry, unicast)
    codes = (light_meta(entry, unicast).get("beacon"), device.model_id if device else None)
    return any((m := model_info(c)) and m[0] in WAKE_UP_MODELS for c in codes)


async def async_setup_entry(hass: HomeAssistant, entry: NordluxConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    hub = entry.runtime_data
    async_add_entities(NordluxFadeDuration(hub, entry, name, unicast, effect)
                       for name, unicast in parse_devices(entry_value(entry, CONF_DEVICES, ""))
                       if wake_up_model(hass, entry, unicast) for effect in FADES)


class NordluxFadeDuration(RestoreNumber):
    """Durée de l'effet « Wake-up » ou « Sleep », en minutes (arrondie au pas du firmware, 25 ou 50 s)."""
    _attr_has_entity_name = True
    _attr_device_class = NumberDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_native_step = 0.5
    _attr_mode = NumberMode.BOX

    def __init__(self, hub, entry: NordluxConfigEntry, name: str, unicast: int, effect: str) -> None:
        self._hub = hub
        self._unicast = unicast
        self._effect = effect
        key, self._step_s = FADES[effect]
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry.entry_id}_{unicast:04x}_{key}"
        self._attr_device_info = light_device_info(entry, name, unicast)
        self._attr_native_min_value = self._attr_native_value = 0.5 if self._step_s < 30 else 1.0
        self._attr_native_max_value = 255 * self._step_s // 30 / 2  # 255 pas, arrondi à la demi-minute inférieure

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
        steps = round(self._attr_native_value * 60 / self._step_s)
        self._hub.fade_steps[(self._effect, self._unicast)] = max(1, min(255, steps))
