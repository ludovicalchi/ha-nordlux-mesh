"""Entités light pour les ampoules Nordlux Smart (commandes de l'app : Light CTL Set détourné).

État :
  - après une commande, l'état affiché est mis à jour tout de suite (optimiste) ;
  - toutes les STATE_POLL_S secondes (et peu après le démarrage), l'état réel est relu : « present lightness »
    de Light CTL Status = luminosité en % (0 = éteinte). Les statuts Generic OnOff / Light Lightness, eux,
    ne reflètent pas la lumière. Sans réponse, le dernier état connu est conservé ; après
    UNRESPONSIVE_AFTER lectures sans réponse, une alerte apparaît dans Réparations, mais l'entité reste
    disponible pour que les commandes soient toujours envoyées ;
  - l'état est aussi restauré au redémarrage.
Teinte (ampoules à blanc réglable, d'après le modèle : plage de température de couleur) : l'ampoule la code
de 1 à 100 % (température 801 à 900), convertie ici linéairement en kelvins sur la plage du modèle. Une
luminosité seule garde la teinte (température 901), une teinte seule garde la luminosité (lightness 101),
comme l'app. Ampoule à teinte fixe ou modèle inconnu : luminosité seule.
Couleur (modèles « Colour » et STRIP) : message constructeur de l'app, suivi d'un Light CTL Set qui confirme l'envoi
(« allumer » si l'ampoule était éteinte : une Globe éteinte garde la couleur sans s'allumer). L'état lu ne dit
rien de la couleur ni des effets : ils restent ceux envoyés en dernier par Home Assistant.
`assumed_state` n'est pas utilisé, pour que Home Assistant affiche un interrupteur standard.
"""
from __future__ import annotations

import time
from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS, ATTR_COLOR_MODE, ATTR_COLOR_TEMP_KELVIN, ATTR_EFFECT, ATTR_RGB_COLOR, ATTR_TRANSITION, ATTR_WHITE,
    EFFECT_OFF, ColorMode, LightEntity, LightEntityFeature,
)
from homeassistant.const import STATE_ON
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import NordluxConfigEntry
from .const import CONF_DEVICES
from .entity import light_device_info, light_meta, registry_device
from .hub import NordluxMeshHub, entry_value, parse_devices
from .mesh import nx_effect_access, nx_rgb_access
from .nxadd import COLOUR_MODELS, FADE_STEPS, model_info

DEFAULT_TRANSITION_MS = 400  # valeur utilisée par l'app
# Effets des ampoules couleur : (type, valeur) du message d'effet de l'app. Seuls la bougie, l'arc-en-ciel et
# rouge-orange ont été vus en réel (par un autre utilisateur, sur une E27 Globe 95 Colour).
EFFECTS = {
    "Candle": (3, 1), "Rainbow": (4, 255), "Red-orange": (4, 192), "Orange-yellow": (4, 96),
    "Yellow-green": (4, 48), "Green-cyan": (4, 24), "Cyan-blue": (4, 12), "Blue-violet": (4, 6),
    "Violet-pink": (4, 3),
}
CANDLE_OFF = nx_effect_access(3, 0)
FADES = ("Wake-up", "Sleep")  # réveil et endormissement (D4 type 7), durée réglée dans number.py


def kelvin_to_tone(kelvin: float, low: int, high: int) -> int:
    """Température de couleur (K) -> teinte Nordlux 1–100 % (1 = la plus chaude de la plage)."""
    if high <= low:
        return 100
    return max(1, min(100, round(1 + (kelvin - low) * 99 / (high - low))))


def tone_to_kelvin(tone: int, low: int, high: int) -> int:
    """Teinte Nordlux 1–100 % -> température de couleur (K)."""
    return round(low + (max(1, min(100, tone)) - 1) * (high - low) / 99)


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
        self._entry = entry
        self._cct: tuple[int, int] | None = None  # plage (K) des ampoules à blanc réglable
        self._rgb = False  # ampoule couleur

    def _set_model(self, code: str | None) -> None:
        """Teinte, couleur et effets selon le modèle (code annoncé ou type nx…6222)."""
        if not (model := model_info(code)):
            return
        if model[0] in FADE_STEPS and model[0] not in COLOUR_MODELS and not self._attr_effect_list:
            # Effet bougie (D4 type 3) : traité par le firmware 27.3 des blanches, mais l'app ne le propose qu'aux
            # modèles couleur. Testé en réel sur la Candle DIM et l'E27 SMD seulement.
            self._attr_supported_features |= LightEntityFeature.EFFECT
            self._attr_effect_list = ["Candle", *FADES, EFFECT_OFF]  # « off » : sans lui, l'interface ne peut pas l'arrêter
            self._attr_effect = EFFECT_OFF
        if self._cct is None and model[2] < model[3]:
            self._cct = (model[2], model[3])
            self._attr_supported_color_modes = {ColorMode.COLOR_TEMP}
            self._attr_color_mode = ColorMode.COLOR_TEMP
            self._attr_min_color_temp_kelvin, self._attr_max_color_temp_kelvin = self._cct
        if model[0] in COLOUR_MODELS and not self._rgb:
            self._rgb = True
            # Blanc fixe (STRIP) : mode « blanc » de Home Assistant à la place de la teinte.
            white = ColorMode.COLOR_TEMP if self._cct else ColorMode.WHITE
            self._attr_supported_color_modes = {white, ColorMode.RGB}
            self._attr_color_mode = white
            self._attr_supported_features |= LightEntityFeature.EFFECT
            self._attr_effect_list = [*EFFECTS, *FADES]
            self._attr_effect = EFFECT_OFF
            self._attr_rgb_color = (255, 255, 255)

    @property
    def available(self) -> bool:
        # Toujours disponible : Home Assistant n'appelle pas turn_on / turn_off sur une entité indisponible,
        # les commandes seraient perdues sans message (issue #1). Une ampoule muette est signalée dans
        # Réparations (alerts.py) et par l'attribut « responding ».
        return True

    async def async_added_to_hass(self) -> None:
        # Modèle enregistré à l'ajout, sinon celui vu dans les annonces (fiche de l'appareil).
        self._set_model(light_meta(self._entry, self._unicast).get("beacon"))
        if (device := registry_device(self.hass, self._entry, self._unicast)) is not None:
            self._set_model(device.model_id)
        await super().async_added_to_hass()
        if (last := await self.async_get_last_state()) is not None:
            self._attr_is_on = last.state == STATE_ON
            if last.attributes.get(ATTR_BRIGHTNESS) is not None:
                self._attr_brightness = int(last.attributes[ATTR_BRIGHTNESS])
            if self._cct and last.attributes.get(ATTR_COLOR_TEMP_KELVIN) is not None:
                self._attr_color_temp_kelvin = int(last.attributes[ATTR_COLOR_TEMP_KELVIN])
            if self._attr_effect_list and last.attributes.get(ATTR_EFFECT) in self._attr_effect_list:
                self._attr_effect = last.attributes[ATTR_EFFECT]
            if self._rgb:
                if (rgb := last.attributes.get(ATTR_RGB_COLOR)) is not None and last.attributes.get(
                        ATTR_COLOR_MODE) == ColorMode.RGB:
                    self._attr_rgb_color, self._attr_color_mode = tuple(rgb), ColorMode.RGB

    @callback
    def _handle_coordinator_update(self) -> None:
        data = self.coordinator.data or {}
        if self._cct is None and (adv := (data.get("adv") or {}).get(self._unicast)):
            self._set_model(adv.get("code"))
        self._attr_extra_state_attributes = {
            "mesh_address": f"0x{self._unicast:04X}",
            "responding": self._unicast not in (data.get("unresponsive") or set()),
        }
        # Lecture échouée (anciennes données) ou commencée avant notre dernière commande : on l'ignore.
        if not self.coordinator.last_update_success or data.get("read_at", 0) < self._last_command:
            self.async_write_ha_state()
            return
        pct = data.get("lightness", {}).get(self._unicast)
        # L'extinction et la coupure de courant (ampoule muette) arrêtent l'effet bougie.
        if self._attr_effect_list and not self._rgb and (
                pct == 0 or not self._attr_extra_state_attributes["responding"]):
            self._attr_effect = EFFECT_OFF
        if pct is not None:
            self._attr_is_on = pct > 0
            if pct > 0:
                self._attr_brightness = max(1, min(255, round(min(pct, 100) * 255 / 100)))
        temperature = (data.get("temperature") or {}).get(self._unicast)
        if self._cct and temperature is not None and 801 <= temperature <= 900:
            self._attr_color_temp_kelvin = tone_to_kelvin(temperature - 800, *self._cct)
        self.async_write_ha_state()

    async def _command(self, builders: list, **state: Any) -> None:
        """État affiché tout de suite (optimiste), puis envoi ; l'état précédent revient si l'envoi échoue.

        `state` : attributs _attr_* à changer (is_on, brightness…), une valeur None les laisse tels quels."""
        self._last_command = time.monotonic()
        state = {k: v for k, v in state.items() if v is not None}
        previous = {k: getattr(self, f"_attr_{k}") for k in state}
        for k, v in state.items():
            setattr(self, f"_attr_{k}", v)
        self.async_write_ha_state()
        try:
            await self._hub.async_command(self._unicast, builders)
        except Exception:
            for k, v in previous.items():
                setattr(self, f"_attr_{k}", v)
            self.async_write_ha_state()
            raise
        finally:
            # Une lecture commencée avant la fin de l'envoi (regroupement, renvois) peut précéder la commande :
            # on ne tient compte que des lectures commencées après.
            self._last_command = time.monotonic()

    async def async_turn_on(self, **kwargs: Any) -> None:
        if (effect := kwargs.get(ATTR_EFFECT)) in FADES and self._attr_effect_list:
            # D4 type 7, durée N, action ponctuelle. Réveil (valeur 1) : montée, appliquée seulement à une ampoule
            # éteinte, donc sans allumage avant. Endormissement (valeur 0) : passage à 30 % puis extinction,
            # seulement sur une ampoule allumée.
            wake = effect == "Wake-up"
            builders = [] if wake or self._attr_is_on else [lambda link: link.nx_on_access()]
            access = nx_effect_access(7, int(wake)) + bytes([self._hub.fade_steps.get((effect, self._unicast), 1)])
            builders.append(lambda link: access)
            await self._command(builders, is_on=True, effect=EFFECT_OFF)
            return
        if self._rgb and (ATTR_RGB_COLOR in kwargs or ATTR_EFFECT in kwargs or ATTR_WHITE in kwargs):
            await self._turn_on_rgb(kwargs)
            return
        if ATTR_EFFECT in kwargs and self._attr_effect_list:
            candle = kwargs[ATTR_EFFECT] == "Candle"
            builders = [] if self._attr_is_on else [lambda link: link.nx_on_access()]
            builders.append(lambda link: nx_effect_access(3, 1 if candle else 0))
            await self._command(builders, is_on=True, effect="Candle" if candle else EFFECT_OFF)
            return
        brightness = kwargs.get(ATTR_BRIGHTNESS)
        kelvin = kwargs.get(ATTR_COLOR_TEMP_KELVIN) if self._cct else None
        tone = kelvin_to_tone(kelvin, *self._cct) if kelvin is not None and self._cct else None
        transition_ms = int(kwargs[ATTR_TRANSITION] * 1000) if ATTR_TRANSITION in kwargs else DEFAULT_TRANSITION_MS
        builders = []
        if self._rgb and tone is not None and self._attr_effect == "Candle":
            builders.append(lambda link: CANDLE_OFF)
        if (brightness is None and tone is None) or not self._attr_is_on:
            builders.append(lambda link: link.nx_on_access())
        if brightness is not None:
            pct = max(1, round(brightness * 100 / 255))
            builders.append(lambda link: link.nx_brightness_access(pct, tone, transition_ms=transition_ms))
        elif tone is not None:
            builders.append(lambda link: link.nx_tone_access(tone, transition_ms=transition_ms))
        white = tone is not None and self._rgb
        # Une commande de luminosité arrête l'effet bougie.
        dimmed = brightness is not None and bool(self._attr_effect_list) and not self._rgb
        await self._command(builders, is_on=True, brightness=brightness,
                            color_temp_kelvin=tone_to_kelvin(tone, *self._cct) if tone is not None and self._cct
                            else None, color_mode=ColorMode.COLOR_TEMP if white else None,
                            effect=EFFECT_OFF if white or dimmed else None)

    async def _turn_on_rgb(self, kwargs: dict[str, Any]) -> None:
        """Couleur ou effet. La couleur part avant « allumer » (une Globe éteinte la garde sans s'allumer) ou
        avant la luminosité seule, qui la garde : ce Light CTL Set final confirme l'envoi."""
        brightness = kwargs.get(ATTR_BRIGHTNESS, kwargs.get(ATTR_WHITE))
        pct = max(1, round((brightness or self._attr_brightness or 255) * 100 / 255))
        builders: list = []
        if (effect := kwargs.get(ATTR_EFFECT)) in EFFECTS:
            access = nx_effect_access(*EFFECTS[effect])
            if not self._attr_is_on:
                builders.append(lambda link: link.nx_on_access())
            builders.append(lambda link: access)
            await self._command(builders, is_on=True, effect=effect)
            return
        if self._attr_effect == "Candle":
            builders.append(lambda link: CANDLE_OFF)
        if ATTR_WHITE in kwargs or ATTR_RGB_COLOR not in kwargs and self._attr_color_mode != ColorMode.RGB:
            # Effet arrêté en blanc : la teinte en cours est renvoyée, ce qui arrête aussi un cycle. Blanc fixe
            # (STRIP) : teinte 100 %, comme le curseur de l'app à son maximum (non testé en réel).
            tone = kelvin_to_tone(self._attr_color_temp_kelvin or self._cct[1], *self._cct) if self._cct else 100
            if not self._attr_is_on:
                builders.append(lambda link: link.nx_on_access())
            builders.append(lambda link: link.nx_brightness_access(pct, tone))
            await self._command(builders, is_on=True, brightness=brightness, effect=EFFECT_OFF,
                                color_mode=None if self._cct else ColorMode.WHITE)
            return
        r, g, b = kwargs.get(ATTR_RGB_COLOR) or self._attr_rgb_color or (255, 255, 255)
        color = nx_rgb_access(r, g, b, pct)
        builders.append(lambda link: color)
        builders.append((lambda link: link.nx_brightness_access(pct)) if self._attr_is_on
                        else (lambda link: link.nx_on_access()))
        await self._command(builders, is_on=True, brightness=brightness, rgb_color=(r, g, b),
                            color_mode=ColorMode.RGB, effect=EFFECT_OFF)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._command([lambda link: link.nx_off_access()], is_on=False,
                            effect=EFFECT_OFF if self._attr_effect_list and not self._rgb else None)
