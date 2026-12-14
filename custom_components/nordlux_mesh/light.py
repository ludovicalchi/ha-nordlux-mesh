"""Entités light pour les ampoules Nordlux Smart (commandes de l'app : Light CTL Set détourné).

État :
  - après une commande, l'état affiché est mis à jour tout de suite (optimiste) ;
  - toutes les STATE_POLL_S secondes (et peu après le démarrage), l'état réel est relu : « present lightness »
    de Light CTL Status = luminosité en % (0 = éteinte). Les statuts Generic OnOff / Light Lightness, eux,
    ne reflètent pas la lumière. Sans réponse, le dernier état connu est conservé ; après
    UNRESPONSIVE_AFTER lectures sans réponse, une alerte apparaît dans Réparations, mais l'entité reste
    disponible pour que les commandes soient toujours envoyées ;
  - l'état est aussi restauré au redémarrage.
`assumed_state` n'est pas utilisé, pour que Home Assistant affiche un interrupteur standard.
"""
from __future__ import annotations

import time
from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS, ATTR_TRANSITION, ColorMode, LightEntity, LightEntityFeature,
)
from homeassistant.const import STATE_ON
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import NordluxConfigEntry
from .const import CONF_DEVICES
from .entity import light_device_info
from .hub import NordluxMeshHub, entry_value, parse_devices

DEFAULT_TRANSITION_MS = 400  # valeur utilisée par l'app


async def async_setup_entry(hass: HomeAssistant, entry: NordluxConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    hub = entry.runtime_data
    async_add_entities(NordluxLight(hub, entry, name, unicast)
                       for name, unicast in parse_devices(entry_value(entry, CONF_DEVICES, "")))


class NordluxLight(CoordinatorEntity, RestoreEntity, LightEntity):
    _attr_has_entity_name = True
    _attr_name = None
    _attr_color_mode = ColorMode.BRIGHTNESS
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}
    _attr_supported_features = LightEntityFeature.TRANSITION

    def __init__(self, hub: NordluxMeshHub, entry: NordluxConfigEntry, name: str, unicast: int) -> None:
        super().__init__(hub.coordinator)
        self._hub = hub
        self._unicast = unicast
        self._attr_unique_id = f"{entry.entry_id}_{unicast:04x}"
        self._attr_is_on = None
        self._attr_brightness = 255
        self._last_command = 0.0  # time.monotonic() de la dernière commande envoyée
        self._attr_extra_state_attributes = {"mesh_address": f"0x{unicast:04X}"}
        self._attr_device_info = light_device_info(entry, name, unicast)

    @property
    def available(self) -> bool:
        # Toujours disponible : Home Assistant n'appelle pas turn_on / turn_off sur une entité indisponible,
        # les commandes seraient perdues sans message (issue #1). Une ampoule muette est signalée dans
        # Réparations (alerts.py) et par l'attribut « responding ».
        return True

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (last := await self.async_get_last_state()) is not None:
            self._attr_is_on = last.state == STATE_ON
            if last.attributes.get(ATTR_BRIGHTNESS) is not None:
                self._attr_brightness = int(last.attributes[ATTR_BRIGHTNESS])

    @callback
    def _handle_coordinator_update(self) -> None:
        data = self.coordinator.data or {}
        self._attr_extra_state_attributes = {
            "mesh_address": f"0x{self._unicast:04X}",
            "responding": self._unicast not in (data.get("unresponsive") or set()),
        }
        # Lecture échouée (anciennes données) ou commencée avant notre dernière commande : on l'ignore.
        if not self.coordinator.last_update_success or data.get("read_at", 0) < self._last_command:
            self.async_write_ha_state()
            return
        pct = data.get("lightness", {}).get(self._unicast)
        if pct is not None:
            self._attr_is_on = pct > 0
            if pct > 0:
                self._attr_brightness = max(1, min(255, round(min(pct, 100) * 255 / 100)))
        self.async_write_ha_state()

    async def _command(self, builders: list, is_on: bool, brightness: int | None) -> None:
        """État affiché tout de suite (optimiste), puis envoi ; l'état précédent revient si l'envoi échoue."""
        self._last_command = time.monotonic()
        previous = (self._attr_is_on, self._attr_brightness)
        self._attr_is_on = is_on
        if brightness is not None:
            self._attr_brightness = brightness
        self.async_write_ha_state()
        try:
            await self._hub.async_command(self._unicast, builders)
        except Exception:
            self._attr_is_on, self._attr_brightness = previous
            self.async_write_ha_state()
            raise
        finally:
            # Une lecture commencée avant la fin de l'envoi (regroupement, renvois) peut précéder la commande :
            # on ne tient compte que des lectures commencées après.
            self._last_command = time.monotonic()

    async def async_turn_on(self, **kwargs: Any) -> None:
        brightness = kwargs.get(ATTR_BRIGHTNESS)
        transition_ms = int(kwargs[ATTR_TRANSITION] * 1000) if ATTR_TRANSITION in kwargs else DEFAULT_TRANSITION_MS
        builders = []
        if brightness is None or not self._attr_is_on:
            builders.append(lambda link: link.nx_on_access())
        if brightness is not None:
            pct = max(1, round(brightness * 100 / 255))
            builders.append(lambda link: link.nx_brightness_access(pct, transition_ms=transition_ms))
        await self._command(builders, True, brightness)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._command([lambda link: link.nx_off_access()], False, None)
