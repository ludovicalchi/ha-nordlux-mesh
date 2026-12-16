"""Nordlux Smart (Bluetooth Mesh local) : pilotage des ampoules Nordlux PHY6222 sans le cloud."""
from __future__ import annotations

import logging
import time
from datetime import timedelta

import voluptuous as vol

from homeassistant.components import bluetooth, persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from homeassistant.util import dt as dt_util

from .alerts import ResponseTracker, async_clear_issues, async_update_bootloader_issues
from .const import (
    CONF_DEVICES, DOMAIN, FIRMWARE_CHECK_HOURS, FIRST_FIRMWARE_CHECK_S, FIRST_POLL_DELAY_S, STATE_POLL_S,
)
from .fwmanager import FirmwareManager, bootloader_unicasts
from .hub import NordluxMeshHub, adv_info, async_remove_light, entry_value, known_macs, parse_devices
from .entity import light_meta, newest_version
from .nxadd import model_info

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.LIGHT, Platform.SENSOR, Platform.UPDATE]

type NordluxConfigEntry = ConfigEntry[NordluxMeshHub]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
SNIFF_SCHEMA = vol.Schema({
    vol.Optional("duration", default=30): vol.All(vol.Coerce(float), vol.Range(min=1, max=120)),
})


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Action de diagnostic nordlux_mesh.sniff (reprise du fork ljndk/nordlux-mesh)."""

    async def _sniff(call: ServiceCall) -> ServiceResponse:
        entries = hass.config_entries.async_loaded_entries(DOMAIN)
        if not entries:
            raise HomeAssistantError("Intégration Nordlux non configurée")
        duration = call.data["duration"]
        hub: NordluxMeshHub = entries[0].runtime_data
        messages = await hub.run(lambda link: link.sniff(duration), needed=4)
        _LOGGER.info("Écoute du trafic mesh (%d messages) : %s", len(messages), messages)
        return {"count": len(messages), "messages": messages}

    hass.services.async_register(DOMAIN, "sniff", _sniff, schema=SNIFF_SCHEMA,
                                 supports_response=SupportsResponse.ONLY)
    return True


def _configured_ids(entry: ConfigEntry) -> set[str]:
    """Identifiants d'appareil des ampoules actuellement dans la liste (cf. light.py : entry_id_unicast)."""
    try:
        devices = parse_devices(entry_value(entry, CONF_DEVICES, ""))
    except ValueError:
        return set()
    return {f"{entry.entry_id}_{unicast:04x}" for _, unicast in devices}


def _is_stale(entry: ConfigEntry, device: dr.DeviceEntry) -> bool:
    ids = {ident for domain, ident in device.identifiers if domain == DOMAIN}
    return bool(ids) and not ids & _configured_ids(entry)


def _async_update_devices(hass: HomeAssistant, entry: ConfigEntry, adv: dict[int, dict],
                          unicasts: list[int]) -> None:
    """Fiche de l'appareil : modèle et adresse Bluetooth d'après les annonces de l'ampoule ; firmware d'après
    une annonce qui le donne, sinon la plus récente entre la fiche (flashage depuis Home Assistant) et le
    compte Nordlux."""
    registry = dr.async_get(hass)
    # Appareils de cette entrée, par identifiant (async_get_device est déprécié : identifiants non uniques).
    by_id = {ident: device for device in dr.async_entries_for_config_entry(registry, entry.entry_id)
             for domain, ident in device.identifiers if domain == DOMAIN}
    for unicast in unicasts:
        device = by_id.get(f"{entry.entry_id}_{unicast:04x}")
        if device is None:
            continue
        a = adv.get(unicast) or {}
        changes: dict = {}
        version = a.get("version") or newest_version(device.sw_version, light_meta(entry, unicast).get("version"))
        if version and device.sw_version != version:
            changes["sw_version"] = version
        if not a:
            if changes:
                registry.async_update_device(device.id, **changes)
            continue
        if (model := model_info(a.get("code"))) is not None:
            if device.model != model[0]:
                changes["model"] = model[0]
            if device.model_id != model[1]:
                changes["model_id"] = model[1]
        connection = (dr.CONNECTION_BLUETOOTH, a["mac"])
        if connection not in device.connections:
            changes["merge_connections"] = {connection}
        if changes:
            registry.async_update_device(device.id, **changes)


async def async_setup_entry(hass: HomeAssistant, entry: NordluxConfigEntry) -> bool:
    hub = NordluxMeshHub(hass, entry)
    await hub.async_setup()
    entry.runtime_data = hub

    try:
        names = {u: n for n, u in parse_devices(entry_value(entry, CONF_DEVICES, ""))}
    except ValueError:
        names = {}
    async_clear_issues(hass, entry.entry_id)
    tracker = ResponseTracker(hass, entry, names)

    # Lecture périodique de l'état réel (Light CTL Get) de toutes les ampoules, sur une seule connexion.
    def _bootloader(adv: dict) -> set[int]:
        """Ampoules restées en mode mise à jour (hors flashage en cours) : alerte Réparations + bouton
        « Installer » sur leur entité Firmware."""
        found = bootloader_unicasts(hass, entry, list(names), {"adv": adv}) - hub.ota_running
        async_update_bootloader_issues(hass, entry, names, found, hub.firmware.has_credentials)
        return found

    async def _async_update() -> dict:
        # read_at : début de la lecture ; une entité ignore une lecture commencée avant sa dernière commande.
        read_at = time.monotonic()
        if not names:
            return {"read_at": read_at, "lightness": {}, "temperature": {}, "adv": {}, "seen": {},
                    "unresponsive": set(), "bootloader": set()}
        try:
            result, temperature = await hub.async_read_states(list(names))
        except Exception as err:  # noqa: BLE001
            tracker.poll_failed(list(names), err, bluetooth.async_scanner_count(hass, connectable=True) > 0)
            # Pas d'UpdateFailed : les entités doivent recevoir la liste des ampoules devenues indisponibles.
            _LOGGER.debug("Lecture de l'état impossible : %s", err)
            return {"read_at": read_at, "lightness": {}, "temperature": {}, "adv": {}, "seen": dict(hub.last_seen),
                    "unresponsive": tracker.unresponsive(), "bootloader": _bootloader({})}
        tracker.poll_ok(result)
        now = dt_util.utcnow()
        for unicast, value in result.items():
            if value is not None:
                hub.last_seen[unicast] = now
        adv = {u: a for u, a in adv_info(hass, known_macs(hass, entry, list(names))).items() if u in names}
        _async_update_devices(hass, entry, adv, list(names))
        return {"read_at": read_at, "lightness": result, "temperature": temperature, "adv": adv,
                "seen": dict(hub.last_seen),
                "unresponsive": tracker.unresponsive(), "bootloader": _bootloader(adv)}

    hub.coordinator = DataUpdateCoordinator(
        hass, _LOGGER, config_entry=entry, name=f"{DOMAIN} état",
        update_method=_async_update, update_interval=timedelta(seconds=STATE_POLL_S),
    )

    @callback
    def _on_replies(units: set[int]) -> None:
        """Réponse à une commande : compte comme une lecture réussie (« responding », alerte, dernière réponse)."""
        tracker.poll_ok(dict.fromkeys(units, 0))
        hub.last_seen.update(dict.fromkeys(units, dt_util.utcnow()))
        if hub.coordinator.data:
            hub.coordinator.data.update(seen=dict(hub.last_seen), unresponsive=tracker.unresponsive())
            hub.coordinator.async_update_listeners()

    hub.on_replies = _on_replies

    async def _async_first_poll(_now) -> None:
        await hub.coordinator.async_refresh()

    entry.async_on_unload(async_call_later(hass, FIRST_POLL_DELAY_S, _async_first_poll))

    # Firmware : dernières versions publiées, vérifiées une fois par jour si les identifiants sont enregistrés.
    hub.firmware = FirmwareManager(hass, entry)
    await hub.firmware.async_load()

    async def _async_check_firmware(_now) -> None:
        await hub.firmware.async_check()

    entry.async_on_unload(async_call_later(hass, FIRST_FIRMWARE_CHECK_S, _async_check_firmware))
    entry.async_on_unload(async_track_time_interval(hass, _async_check_firmware,
                                                    timedelta(hours=FIRMWARE_CHECK_HOURS)))
    # Appareils d'ampoules retirées de la liste (changement d'adresse, ampoule supprimée) : on les retire.
    registry = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
        if _is_stale(entry, device):
            _LOGGER.info("Suppression de l'appareil %s, absent de la liste des ampoules", device.name)
            registry.async_remove_device(device.id)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def async_remove_config_entry_device(hass: HomeAssistant, entry: NordluxConfigEntry,
                                           device: dr.DeviceEntry) -> bool:
    """Bouton « Supprimer » de l'appareil : réinitialisation à distance (au mieux) puis retrait de la liste.

    Appareil orphelin : supprimé directement. Ampoule configurée : réinitialisée à distance puis retirée de la
    liste. Si aucun proxy n'est joignable, elle est retirée quand même et une notification demande de la
    réinitialiser à la main."""
    if _is_stale(entry, device):
        return True
    prefix = f"{entry.entry_id}_"
    unicast = next((int(ident[len(prefix):], 16) for domain, ident in device.identifiers
                    if domain == DOMAIN and ident.startswith(prefix)), None)
    if unicast is None:
        return False
    new_options, reset_error = await async_remove_light(hass, entry, unicast, reset=True)
    if reset_error:
        _LOGGER.warning("Ampoule 0x%04X retirée sans réinitialisation : %s", unicast, reset_error)
        persistent_notification.async_create(
            hass,
            f"L'ampoule « {device.name} » (0x{unicast:04X}) a été retirée de Home Assistant, mais la "
            f"réinitialisation n'a pas pu lui être envoyée ({reset_error}).\n\n"
            "Elle fait donc toujours partie du réseau mesh. Pour la réutiliser, réinitialisez-la à la main : "
            "3 extinctions/rallumages à 2–4 s d'intervalle (elle clignote).",
            title="Nordlux : ampoule non réinitialisée",
            notification_id=f"{DOMAIN}_reset_{entry.entry_id}_{unicast:04x}",
        )
    else:
        _LOGGER.info("Ampoule 0x%04X réinitialisée et retirée de la liste", unicast)
    hass.config_entries.async_update_entry(entry, options=new_options)  # rechargement par l'écouteur
    return True


async def _async_reload(hass: HomeAssistant, entry: NordluxConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: NordluxConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        await entry.runtime_data.async_close()
    return ok


async def async_remove_entry(hass: HomeAssistant, entry: NordluxConfigEntry) -> None:
    async_clear_issues(hass, entry.entry_id)
