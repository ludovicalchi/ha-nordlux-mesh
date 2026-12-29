"""Hub : connexion au proxy mesh via le Bluetooth de Home Assistant, SEQ persistant, sérialisation."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import STORAGE_DIR, Store

from .const import (
    BATCH_WINDOW_S, COMMAND_RETRIES, CONF_APPKEY, CONF_BRIDGES, CONF_KEEP_OPEN, CONF_DEVICES, CONF_IV_INDEX, CONF_META, CONF_NETKEY,
    CONF_PROXIES, CONF_SRC, DEFAULT_SRC, DOMAIN, GROUP_MAX_TRANSITION_S, GROUP_SETTLE_S, IDLE_DISCONNECT_S, PROXY_FRESH_S, READ_RETRIES,
    SEQ_BLOCK, SEQ_MAX, SEQ_SWITCH, SRC_RANGE, STORAGE_VERSION,
)
from .mesh import (
    NX_TEMP_ON, OP_CTL_GET, OP_CTL_SET, OP_CTL_STATUS, OP_NX_RGB, PROXY_SERVICE, MeshNetwork, NoReplyError, ProxyLink,
    status_matches, transition_seconds, unacknowledged,
)
from .nxadd import HOUSE_GROUP, HOUSE_ROOM, NX_COMPANY, parse_nx_mfr

_LOGGER = logging.getLogger(__name__)
# Préfixe des adresses Bluetooth des ampoules Nordlux vues jusqu'ici (Candle DIM, E27 SMD).
NX_OUI = "E4:98:BB"
_adv_logged: dict[str, tuple] = {}


def _log_adv(si: bluetooth.BluetoothServiceInfoBleak, info: dict | None) -> None:
    """Diagnostic (DEBUG) : contenu des annonces d'une ampoule Nordlux, écrit à chaque changement. Sert à
    décoder les modèles dont les données fabricant 0x6E78 ne sont pas reconnues (E27 SMD fw 10 : jamais
    décodées)."""
    if NX_COMPANY not in si.manufacturer_data and not si.address.upper().startswith(NX_OUI):
        return
    content = (tuple(sorted((k, bytes(v).hex()) for k, v in si.manufacturer_data.items())),
               tuple(sorted((k, bytes(v).hex()) for k, v in si.service_data.items())),
               tuple(sorted(si.service_uuids)), si.name, si.connectable)
    if _adv_logged.get(si.address) == content:
        return
    _adv_logged[si.address] = content
    _LOGGER.debug("Annonce %s (%s dBm, via %s, %s) : nom %r, fabricant %s, service_data %s, services %s ; "
                  "décodée : %s", si.address, si.rssi, si.source,
                  "connectable" if si.connectable else "non connectable", si.name,
                  {f"0x{k:04X}": v for k, v in content[0]} or "-", dict(content[1]) or "-",
                  list(content[2]) or "-", info if info else "non reconnue")


def _addrs(unicasts) -> str:
    return ", ".join(f"0x{u:04X}" for u in sorted(unicasts))


def parse_devices(text: str) -> list[tuple[str, int]]:
    """« Nom = 0x2005 » par ligne -> [(nom, adresse unicast)]. Lève ValueError si invalide."""
    out: list[tuple[str, int]] = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ValueError(f"ligne sans « = » : {line}")
        name, addr = (p.strip() for p in line.rsplit("=", 1))
        unicast = int(addr, 0)
        if not name or not 0x0001 <= unicast <= 0x7FFF:
            raise ValueError(f"adresse unicast invalide : {line}")
        out.append((name, unicast))
    if len({u for _, u in out}) != len(out):
        raise ValueError("adresse unicast en double")
    return out


def entry_value(entry: ConfigEntry, key: str, default: Any = None) -> Any:
    """Les options (modifiables après coup) priment sur les données initiales."""
    return entry.options.get(key, entry.data.get(key, default))


def known_macs(hass: HomeAssistant, entry: ConfigEntry, unicasts: list[int]) -> dict[str, int]:
    """Adresse Bluetooth -> adresse unicast des ampoules dont la MAC est connue : enregistrée à l'ajout (compte
    ou Home Assistant), sinon dans la fiche de l'appareil."""
    meta = entry_value(entry, CONF_META, {}) or {}
    devices = {ident: device for device in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
               for domain, ident in device.identifiers if domain == DOMAIN}
    out: dict[str, int] = {}
    for unicast in unicasts:
        mac = (meta.get(f"0x{unicast:04X}") or {}).get("mac")
        if not mac and (device := devices.get(f"{entry.entry_id}_{unicast:04x}")) is not None:
            mac = next((v for kind, v in device.connections if kind == dr.CONNECTION_BLUETOOTH), None)
        if mac:
            out[mac.upper()] = unicast
    return out


def adv_info(hass: HomeAssistant, macs: dict[str, int] | None = None) -> dict[int, dict[str, Any]]:
    """Ampoules configurées visibles, d'après leurs annonces (données 0x6E78), indexées par adresse unicast :
    mac, rssi, source (adaptateur ou proxy qui la reçoit), code du modèle, version du firmware.

    L'adresse unicast vient de l'annonce, sinon de `macs` (adresse Bluetooth -> unicast) : les E27 SMD
    annoncent 0000 à la place de leur adresse. Leur annonce ne donne pas non plus la version : les octets lus
    comme « 27.3 » restent identiques en fw 10 et en fw 27.3. La version n'est donc
    retenue que pour une annonce qui porte l'adresse mesh (None sinon)."""
    out: dict[int, dict[str, Any]] = {}
    for si in bluetooth.async_discovered_service_info(hass, connectable=False):
        info = parse_nx_mfr(si.manufacturer_data.get(NX_COMPANY))
        _log_adv(si, info)
        if not info or not info["configured"]:
            continue
        addr = info["addr"] or (macs or {}).get(si.address.upper())
        if not addr:
            continue
        prev = out.get(addr)
        if prev is None or si.rssi > prev["rssi"]:
            out[addr] = {"mac": si.address.upper(), "rssi": si.rssi, "source": si.source,
                         "code": info["beacon"], "version": info["version"] if info["addr"] else None}
    return out


def mac_of_unicast(hass: HomeAssistant, entry: ConfigEntry, unicast: int) -> str | None:
    """Adresse BLE de l'ampoule : celle qui annonce (données 0x6E78) cette adresse unicast si elle est visible,
    sinon celle enregistrée."""
    macs = known_macs(hass, entry, [unicast])
    found = adv_info(hass, macs).get(unicast)
    return found["mac"] if found else next(iter(macs), None)


async def async_remove_light(hass: HomeAssistant, entry: ConfigEntry, unicasts: list[int],
                             reset: bool) -> tuple[dict[str, Any], str | None]:
    """Réinitialise l'ampoule (si demandé, au mieux) à chacune de ses adresses et renvoie (nouvelles options
    sans elles, erreur de réinitialisation).

    La suppression n'est jamais bloquée : si aucun proxy n'est joignable, l'erreur est renvoyée à l'appelant."""
    macs = {mac_of_unicast(hass, entry, u) for u in unicasts}
    reset_error: str | None = None
    if reset:
        async def _reset(link: ProxyLink) -> None:
            for u in unicasts:
                await link.nx_reset(u)
        try:
            await entry.runtime_data.run(_reset, needed=2 * len(unicasts))
        except Exception as err:  # noqa: BLE001
            reset_error = str(err)
    devices = parse_devices(entry_value(entry, CONF_DEVICES, ""))
    proxies = [m.strip() for m in entry_value(entry, CONF_PROXIES, "").split(",") if m.strip()]
    # Une ampoule réinitialisée reste un proxy, mais d'un autre réseau : on la retire des proxys.
    for mac in macs:
        if mac and mac in proxies and len(proxies) > 1:
            proxies.remove(mac)
    meta = dict(entry_value(entry, CONF_META, {}) or {})
    for u in unicasts:
        meta.pop(f"0x{u:04X}", None)
    return {
        CONF_IV_INDEX: entry_value(entry, CONF_IV_INDEX, 0),
        CONF_PROXIES: ", ".join(proxies),
        CONF_DEVICES: "\n".join(f"{n} = 0x{u:04X}" for n, u in devices if u not in unicasts),
        CONF_META: meta,
    }, reset_error


def merge_meta(old: dict[str, Any], account: dict[str, Any], listed: set[int]) -> dict[str, Any]:
    """Informations par ampoule après une mise à jour depuis le compte : celles du compte, plus les anciennes
    des ampoules ajoutées sans l'app ou encore dans la liste (`listed`)."""
    kept = {k: v for k, v in old.items() if v.get("source") != "cloud" or int(k, 16) in listed}
    return {**kept, **account}


Builder = Callable[[ProxyLink], bytes]


@dataclass
class _Command:
    """Commande en attente d'envoi : messages d'une ampoule, construits une fois (TID conservé pour les renvois,
    sauf si l'ampoule lue ne l'a pas appliquée)."""
    cid: int
    dst: int
    builders: list[Builder]
    fut: asyncio.Future
    payloads: list[bytes] | None = field(default=None)


def interleave(commands: list[_Command]) -> list[tuple[int, bytes]]:
    """Ordre étape par étape : chaque ampoule reçoit son 1er message, puis chacune son 2e… Les ampoules
    changent ainsi ensemble plutôt que l'une après l'autre (idée reprise du fork ljndk/nordlux-mesh)."""
    out: list[tuple[int, bytes]] = []
    for step in range(max((len(c.payloads or ()) for c in commands), default=0)):
        out.extend((c.dst, c.payloads[step]) for c in commands if c.payloads and step < len(c.payloads))
    return out


def _without_tid(access: bytes) -> bytes:
    """Light CTL Set sans son TID (octet 8 : opcode 2, lightness 2, température 2, delta UV 2, puis TID). Une
    couleur ou un effet n'en a pas."""
    return access[:8] + access[9:] if access[:2] == OP_CTL_SET else access


def _for_room(access: bytes, room: int, link: ProxyLink) -> bytes:
    """Le message pour le groupe, comme l'app : n° de pièce dans l'octet delay d'un Light CTL Set (en 825f,
    avec son propre TID), dans l'octet pièce d'une couleur (durée 2 au lieu de 4) ou d'un effet."""
    if access[:2] == OP_CTL_SET:
        return unacknowledged(access[:8] + bytes([link.next_tid(), access[9], room]))
    if access[:3] == OP_NX_RGB:
        return access[:8] + bytes([2, room]) + access[10:]
    return access[:4] + bytes([room]) + access[5:]


def _is_on(access: bytes) -> bool:
    return (access[:2] == OP_CTL_SET and access[2:4] == b"\x00\x00"
            and int.from_bytes(access[4:6], "little") == NX_TEMP_ON)


def group_payloads(commands: list[_Command], members: set[int],
                    rooms: dict[int, int | None]) -> tuple[list[bytes], int] | None:
    """Messages à envoyer une seule fois au groupe HOUSE_GROUP, comme l'app pour la maison ou une pièce, et le
    n° de pièce à y mettre (HOUSE_ROOM : toute la maison) ; None si l'envoi doit rester
    ampoule par ampoule.

    Il faut que les commandes visent au moins deux ampoules, et toutes les ampoules connues (`members`), ou
    toutes celles d'une même pièce du compte (`rooms` : n° de pièce par adresse) : une ampoule écartée
    réagirait aussi au message de groupe. Et qu'elles soient identiques au TID près, à un « allumer »
    initial près : une ampoule déjà allumée reçoit alors aussi « allumer », sans effet visible (la
    luminosité reprend sa valeur, puis la luminosité demandée suit). Et que la transition soit courte : la
    confirmation attend sa fin."""
    if len(commands) < 2:
        return None
    room: int | None = HOUSE_ROOM
    if (targets := {c.dst for c in commands}) != members:
        found = {rooms.get(u) for u in targets}
        room = found.pop() if len(found) == 1 else None
        if room in (None, 0, HOUSE_ROOM):  # les pièces 0 et 1 valent toute la maison
            _LOGGER.debug("Pas d'envoi au groupe : ampoule(s) connue(s) non visée(s) %s, et pas une pièce entière",
                          _addrs(members - targets))
            return None
        # Une ampoule sans n° de pièce connu (ajoutée sans le compte) peut être dans cette pièce.
        if left := {u for u in members - targets if rooms.get(u) in (None, room)}:
            _LOGGER.debug("Pas d'envoi au groupe : ampoule(s) de la pièce %d ou de pièce inconnue non visée(s) %s",
                          room, _addrs(left))
            return None
    longest = max((c.payloads or [] for c in commands), key=len)
    ref = [_without_tid(p) for p in longest]
    for c in commands:
        p = c.payloads or []
        extra = len(longest) - len(p)
        if [_without_tid(x) for x in p] != ref[extra:] or not all(_is_on(x) for x in longest[:extra]):
            _LOGGER.debug("Pas d'envoi au groupe : commandes différentes selon les ampoules")
            return None
    if any(p[:2] == OP_CTL_SET and (len(p) < 10 or transition_seconds(p[9]) > GROUP_MAX_TRANSITION_S)
           for p in longest):
        _LOGGER.debug("Pas d'envoi au groupe : transition de plus de %s s", GROUP_MAX_TRANSITION_S)
        return None
    return longest, room


def _highest_seq_hwm(folder: str, src: int, iv: int) -> int:
    """Plus grande borne SEQ de l'adresse source `src` enregistrée dans `folder` par une entrée nordlux_mesh,
    même supprimée. Un fichier sans borne par adresse (ancien format, ou fork ljndk/nordlux-mesh, même nom
    de fichier, issue #3) ne dit pas son adresse : sa borne vaut pour toutes. Un fichier dont l'IV index est
    plus ancien que `iv` est ignoré ; sans IV index, il compte."""
    best = 1
    for path in Path(folder).glob(f"{DOMAIN}.*.seq"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))["data"]
            if int(data.get("iv_index", iv)) < iv:
                continue
            best = max(best, int(data["seq"].get(str(src), 1) if "seq" in data else data["seq_hwm"]))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return best


class NordluxMeshHub:
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self._store: Store[dict[str, int]] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}.seq")
        self._seq = 1
        self._hwm = 1
        self._hwm_by_src: dict[str, int] = {}  # borne SEQ de chaque adresse source déjà utilisée par l'entrée
        # IV index sous lequel courent les compteurs, et s'il est sûr (enregistré) : un SEQ ne repart de 0 qu'avec
        # un IV plus récent que tous ceux déjà utilisés.
        self._iv_base = 0
        self._iv_known = False
        self._new_iv: int | None = None  # IV annoncé par la balise, appliqué avant la commande suivante
        self._lock = asyncio.Lock()
        self._idle_unsub: Callable[[], None] | None = None
        self.proxies: list[str] = [m.strip().upper() for m in entry_value(entry, CONF_PROXIES, "").split(",") if m.strip()]
        self.net: MeshNetwork | None = None
        self.link: ProxyLink | None = None
        self.coordinator: Any = None  # DataUpdateCoordinator de l'état réel, créé dans __init__.py
        self.last_seen: dict[int, Any] = {}  # adresse unicast -> datetime de la dernière réponse
        self.on_replies: Callable[[set[int]], None] | None = None  # ampoules ayant répondu à une commande
        self.fade_steps: dict[tuple[str, int], int] = {}  # (effet, adresse unicast) -> durée N, number.py
        self.ota_running: set[int] = set()  # ampoules en cours de flashage (pas d'alerte « mode mise à jour »)
        # Commandes regroupées (async_command) ; seule la plus récente de chaque ampoule est envoyée.
        self._pending: list[_Command] = []
        self._flush_task: asyncio.Task | None = None
        self._command_id = 0
        self._commands_waiting = 0  # commandes émises et pas encore terminées : la lecture leur cède la place
        self._latest: dict[int, int] = {}
        self._acks: set[int] = set()  # ampoules ayant déjà répondu à un 825e
        self._unack: set[int] = set()  # ampoules qui n'obéissent qu'au 825f (E27 Decorative fw 7, issue #1)
        self._src_switching = False  # passage à une autre adresse source demandé (_switch_src)

    async def async_setup(self) -> None:
        src = int(entry_value(self.entry, CONF_SRC))
        data = await self._store.async_load() or {}
        self._hwm_by_src = data.get("seq") or ({str(src): data["seq_hwm"]} if "seq_hwm" in data else {})
        self._iv_known = "iv_index" in data
        self._iv_base = max(int(entry_value(self.entry, CONF_IV_INDEX, 0)), int(data.get("iv_index", 0)))
        # Les ampoules suivent le SEQ par adresse source et rejettent tout SEQ plus bas (anti-rejeu) : on reprend
        # au plus grand compteur de cette adresse, y compris celui d'une installation précédente. On repart de la
        # borne haute : les SEQ réservés mais non utilisés sont perdus, jamais réutilisés.
        self._seq = self._hwm = await self.hass.async_add_executor_job(
            _highest_seq_hwm, self.hass.config.path(STORAGE_DIR), src, self._iv_base)
        if self._hwm > self._hwm_by_src.get(str(src), 1):
            _LOGGER.info("SEQ de 0x%04X repris à %d, borne d'une installation précédente", src, self._hwm)
        self.net = MeshNetwork(
            bytes.fromhex(entry_value(self.entry, CONF_NETKEY)),
            bytes.fromhex(entry_value(self.entry, CONF_APPKEY)),
            self._iv_base,
            src,
            self._alloc_seq,
        )
        # Le filtre du proxy laisse aussi passer ce qui est adressé au groupe de la maison : les ampoules
        # qui publient leur statut après un message de groupe l'envoient à 0xC000, pas à notre adresse.
        self.link = ProxyLink(self.net, self._connect, extra_filter=[HOUSE_GROUP])
        self.link.on_iv = self._on_iv
        _LOGGER.debug("Hub Nordlux prêt : src 0x%04X, SEQ %d, proxys %s", self.net.src, self._seq, self.proxies)

    def _alloc_seq(self) -> int:
        if self._seq >= self._hwm:
            # Ne devrait pas arriver : _reserve_seq() est appelée avant chaque commande.
            raise HomeAssistantError("SEQ mesh non réservé")
        s = self._seq
        self._seq += 1
        return s

    def _on_iv(self, iv: int) -> None:
        self._new_iv = iv

    def _apply_iv(self, iv: int) -> None:
        """IV index annoncé par la balise réseau. Plus récent que tous ceux déjà utilisés, il permet de repartir
        de SEQ 0, comme l'app : les ampoules suivent l'anti-rejeu par IV index. Sans IV enregistré (première
        version qui l'enregistre, ou nouvelle entrée), une installation précédente a pu émettre sous cet IV :
        le SEQ continue."""
        assert self.net is not None
        if iv > self._iv_base:
            if self._iv_known:
                _LOGGER.info("IV index %d : SEQ remis à 0", iv)
                self._seq = self._hwm = 0
                self._hwm_by_src = {}
            self._iv_base, self._iv_known = iv, True
        _LOGGER.info("IV index mis à jour par la balise réseau : %s -> %s", self.net.iv, iv)
        self.net.iv = iv

    async def _reserve_seq(self, needed: int = 8) -> None:
        assert self.net is not None
        if self._new_iv is not None:
            self._apply_iv(self._new_iv)
            self._new_iv = None
        if self._seq + needed >= self._hwm:
            if self._seq + needed > SEQ_MAX + 1:
                raise HomeAssistantError(
                    f"Compteur SEQ épuisé pour l'adresse source 0x{self.net.src:04X} : choisissez une autre adresse "
                    "source libre dans les options de l'intégration")
            self._hwm = min(self._seq + needed + SEQ_BLOCK, SEQ_MAX + 1)
            self._hwm_by_src[str(self.net.src)] = self._hwm
            if self._hwm > SEQ_SWITCH:
                self._switch_src()
            # seq_hwm : borne de l'adresse en cours, lue par une version antérieure en cas de retour en arrière.
            await self._store.async_save({"seq": self._hwm_by_src, "seq_hwm": self._hwm, "iv_index": self._iv_base})

    def _switch_src(self) -> None:
        """Compteur SEQ bientôt épuisé : première adresse source libre de SRC_RANGE, jamais utilisée par cette
        entrée, enregistrée dans les options. Le rechargement qui suit repart de son propre compteur."""
        if self._src_switching:
            return
        self._src_switching = True  # une seule tentative par chargement
        used = self.all_lights() | {int(k) for k in self._hwm_by_src}
        # Adresses sources des autres entrées : deux entrées du même réseau ne doivent pas prendre la même.
        used |= {int(entry_value(e, CONF_SRC, DEFAULT_SRC)) for e in self.hass.config_entries.async_entries(DOMAIN)}
        for a, b in (entry_value(self.entry, CONF_BRIDGES, {}) or {}).items():
            used.update(range(int(a, 16), int(a, 16) + b["elements"]))
        if (new := next((a for a in SRC_RANGE if a not in used), None)) is None:
            _LOGGER.warning("Compteur SEQ de 0x%04X bientôt épuisé, et plus d'adresse source libre", self.net.src)
            return
        _LOGGER.warning("Compteur SEQ de 0x%04X bientôt épuisé : passage à l'adresse source 0x%04X",
                        self.net.src, new)
        # shortcut: le rechargement peut interrompre une commande en cours (une fois tous les quelques mois ou
        # années) ; à reporter au repos du lien si cela gêne.
        self.hass.config_entries.async_update_entry(self.entry, options={**self.entry.options, CONF_SRC: new})

    async def _connect(self):
        errors = []

        def fail(mac: str, why) -> None:
            _LOGGER.debug("Proxy %s injoignable : %s", mac, why)
            errors.append(f"{mac} : {why}")

        # Un proxy débranché reste « visible » ~3 min pour HA et coûtait 3 essais de ~20 s :
        # ceux entendus récemment passent devant, un seul essai chacun s'il y a un suivant.
        now = time.monotonic()

        def stale(mac: str) -> bool:
            info = bluetooth.async_last_service_info(self.hass, mac, connectable=True)
            return info is None or now - info.time > PROXY_FRESH_S

        proxies = sorted(self.proxies, key=stale)
        for mac in proxies:
            device = bluetooth.async_ble_device_from_address(self.hass, mac, connectable=True)
            if device is None:
                fail(mac, "non visible")
                continue
            try:
                # Jamais de table GATT mémorisée : les ampoules Nordlux décalent leurs handles à chaque
                # connexion (+24 : 66, 90, 114…), toute table en cache est périmée.
                client = await establish_connection(BleakClientWithServiceCache, device, f"nordlux {mac}",
                                                    max_attempts=3 if len(proxies) == 1 else 1,
                                                    use_services_cache=False)
            except Exception as err:  # noqa: BLE001
                fail(mac, err)
                continue
            if client.services.get_service(PROXY_SERVICE) is None:
                await client.clear_cache()
                await client.disconnect()
                fail(mac, "pas de service Mesh Proxy")
                continue
            _LOGGER.debug("Connecté au proxy mesh %s", mac)
            return client
        raise HomeAssistantError("Aucun proxy Nordlux joignable (" + " ; ".join(errors or ["aucun proxy configuré"]) + ")")

    @asynccontextmanager
    async def exclusive(self):
        """Accès exclusif au Bluetooth (mise à jour du firmware) : lien proxy fermé, commandes et lectures
        en attente jusqu'à la fin."""
        async with self._lock:
            self._cancel_idle()
            if self.link:
                await self.link.close(clear_cache=True)
            yield

    async def async_read_states(self, unicasts: list[int]) -> tuple[dict[int, int | None], dict[int, int]]:
        """Luminosité réelle (%) de chaque ampoule (None si pas de réponse), et température présente des
        ampoules qui ont répondu (800 + teinte en %, de 801 à 900 ; 900 pour une ampoule à teinte fixe).

        Toutes les ampoules sont interrogées d'un coup et les réponses attendues ensemble ; les muettes sont
        interrogées encore READ_RETRIES fois. Une commande en attente interrompt la lecture : les ampoules qui
        n'ont pas encore répondu sont alors absentes du résultat, au lieu de valoir None."""
        async def _read(link: ProxyLink) -> tuple[dict[int, int | None], dict[int, int]]:
            got: dict[int, bytes] = {}
            todo = list(unicasts)
            heard = False

            def yielded() -> bool:
                return self._commands_waiting > 0

            for attempt in range(1 + READ_RETRIES):
                replies, h = await link.send_many([(u, OP_CTL_GET) for u in todo], OP_CTL_STATUS,
                                                  {u: 1 for u in todo}, stop=yielded)
                heard = heard or h
                got.update({u: r[0] for u, r in replies.items()})
                todo = [u for u in todo if u not in got]
                if not todo or yielded():
                    break
                _LOGGER.debug("Lecture : pas de réponse de %s (essai %d)", _addrs(todo), attempt + 1)
            if todo and yielded():
                _LOGGER.debug("Lecture interrompue par une commande, sans réponse de %s", _addrs(todo))
                unicasts_read = list(got)
            elif not heard:
                # Lien qui ne relaie rien, même neuf (cache GATT du proxy périmé après un redémarrage de HA, non
                # testé en réel) : run() reconnecte en vidant le cache, et relit.
                raise NoReplyError("aucune ampoule n'a répondu, lien proxy probablement périmé")
            else:
                unicasts_read = unicasts
            ok = {u: s for u, s in got.items() if len(s) >= 4}
            return ({u: (int.from_bytes(ok[u][0:2], "little") if u in ok else None) for u in unicasts_read},
                    {u: int.from_bytes(s[2:4], "little") for u, s in ok.items()})
        return await self.run(_read, needed=4 + (1 + READ_RETRIES) * len(unicasts))

    async def async_command(self, dst: int, builders: list[Builder]) -> bytes | None:
        """Envoie les messages `builders` à l'ampoule `dst` ; renvoie son dernier Light CTL Status (None sans
        réponse, ou si une commande plus récente pour la même ampoule l'a remplacée avant l'envoi).

        Les commandes émises à moins de BATCH_WINDOW_S d'intervalle sont écrites à la suite, puis leurs
        réponses attendues ensemble. Une ampoule qui ne répond pas reçoit ses messages encore
        COMMAND_RETRIES fois, avec les mêmes TID, mais en 825f : son état est alors lu. Si la lecture montre
        la commande non appliquée, le renvoi suivant prend de nouveaux TID."""
        self._command_id += 1
        self._latest[dst] = self._command_id
        fut: asyncio.Future = self.hass.loop.create_future()
        self._pending.append(_Command(self._command_id, dst, list(builders), fut))
        if self._flush_task is None:
            self._flush_task = self.hass.async_create_background_task(self._flush(), f"{DOMAIN} commandes")
        self._commands_waiting += 1
        try:
            return await fut
        finally:
            self._commands_waiting -= 1

    async def _flush(self) -> None:
        await asyncio.sleep(BATCH_WINDOW_S)
        batch, self._pending, self._flush_task = self._pending, [], None

        def live() -> list[_Command]:
            # Décidé une fois le lien obtenu : une commande remplacée entre-temps n'est plus envoyée.
            return [c for c in batch if self._latest.get(c.dst) == c.cid and not c.fut.done()]

        async def _send(link: ProxyLink) -> dict[int, bytes]:
            commands = live()
            if not commands:
                return {}
            for c in commands:
                if c.payloads is None:
                    c.payloads = [build(link) for build in c.builders]
            reused = link.connected  # lien déjà ouvert : il peut ne plus relayer (NoReplyError)
            got: dict[int, bytes] = {}
            heard = False
            todo = commands
            group = group_payloads(commands, self.all_lights(), self.rooms())
            # Commande finie par un effet : aucun Light CTL Set à confirmer, l'état est seulement lu ensuite.
            unconfirmed = {c.dst for c in commands if c.payloads[-1][:2] != OP_CTL_SET}
            for attempt in range(1 + COMMAND_RETRIES):
                # Une ampoule est servie quand un de ses statuts montre son dernier message appliqué : un
                # statut seul ne suffit pas (celui d'« allumer » quand la luminosité qui suivait s'est perdue).
                accept = {c.dst: (lambda st, last=c.payloads[-1]: status_matches(last, st)) for c in todo}
                want = {c.dst: 1 for c in todo}
                quiet: set[int] = set()  # ampoules servies en 825f : aucune réponse à attendre
                if attempt == 0 and group:
                    # Un seul message pour toutes les ampoules, avec son propre TID : elles changent ensemble.
                    # En 825f comme l'app : les ampoules qui ignorent le 825e (issue #1) obéissent aussi. Comme
                    # l'app, le n° de pièce va dans le message (_for_room) ; seules les ampoules de cette pièce
                    # obéissent.
                    # Aucune ne répond ni ne publie son nouvel état : il est lu dès la transition finie ; celles
                    # qui ne l'ont pas appliqué reçoivent ensuite leur propre message.
                    payloads, room = group
                    items = [(HOUSE_GROUP, _for_room(p, room, link)) for p in payloads]
                    _LOGGER.debug("Même commande pour %s : envoi au groupe 0x%04X", "toutes les ampoules"
                                  if room == HOUSE_ROOM else f"la pièce {room}", HOUSE_GROUP)
                    settle = max((transition_seconds(p[9]) for p in payloads if p[:2] == OP_CTL_SET), default=0)
                    replies, h = await link.send_many(items, OP_CTL_STATUS, want, timeout=settle,
                                                      accept=accept)
                    silent = [c.dst for c in todo if not any(accept[c.dst](st) for st in replies.get(c.dst, ()))]
                else:
                    # Certaines ampoules ignorent le 825e mais obéissent au 825f, sans y répondre (issue #1) :
                    # les renvois l'utilisent, puis l'état est lu. Cela rattrape aussi une réponse perdue.
                    quiet = {c.dst for c in todo if attempt or c.dst in self._unack or c.dst in unconfirmed}
                    replies, h = await link.send_many(
                        [(u, unacknowledged(p) if u in quiet else p) for u, p in interleave(todo)], OP_CTL_STATUS,
                        {u: 1 for u in want if u not in quiet}, accept=accept)
                    self._acks |= replies.keys()
                    if silent := sorted(quiet):
                        # shortcut: état lu 2 s au plus après l'envoi, une transition plus longue finit non
                        # confirmée ; attendre sa fin si une ampoule en 825f en a besoin.
                        await asyncio.sleep(GROUP_SETTLE_S + min(GROUP_MAX_TRANSITION_S, max(
                            (transition_seconds(p[9]) for c in todo if c.dst in quiet for p in c.payloads
                             if p[:2] == OP_CTL_SET), default=0)))
                read: set[int] = set()
                if silent:
                    _LOGGER.debug("Pas de statut reçu de %s : lecture de leur état", _addrs(silent))
                    more, h2 = await link.send_many([(u, OP_CTL_GET) for u in silent], OP_CTL_STATUS,
                                                    {u: 1 for u in silent}, accept={u: accept[u] for u in silent})
                    h = h or h2
                    read = set(more)
                    for u, r in more.items():
                        replies.setdefault(u, []).extend(r)
                heard = heard or h
                for u, r in replies.items():
                    got[u] = next((st for st in reversed(r) if accept[u](st)), r[-1])
                todo = [c for c in todo if not any(accept[c.dst](st) for st in replies.get(c.dst, ()))]
                # Lue mais pas appliquée : l'ampoule a pu ignorer ce TID comme déjà vu (issue #1, 0x2021 a
                # ignoré trois envois du même TID puis obéi au suivant) ; un nouveau TID ne risque rien.
                if attempt < COMMAND_RETRIES and (stale := [c for c in todo if c.dst in read]):
                    for c in stale:
                        c.payloads = [build(link) for build in c.builders]
                    _LOGGER.debug("Commande non appliquée par %s : nouveau TID", _addrs(c.dst for c in stale))
                # Après un envoi au groupe (déjà en 825f), une confirmation tardive vient d'une réponse perdue.
                if not group and (new := quiet - unconfirmed - {c.dst for c in todo} - self._acks - self._unack):
                    self._unack |= new
                    _LOGGER.debug("Ampoule(s) %s : 825f utilisé dès le premier envoi désormais", _addrs(new))
                if not todo:
                    break
                if attempt < COMMAND_RETRIES:
                    _LOGGER.debug("Pas de statut confirmant la commande de %s : nouvel envoi", _addrs(c.dst for c in todo))
            if not heard and reused:
                raise NoReplyError("aucune ampoule n'a répondu, lien proxy probablement périmé")
            if todo:
                _LOGGER.info("Ampoule(s) %s : commande non confirmée après %d envois", _addrs(c.dst for c in todo),
                             1 + COMMAND_RETRIES)
            return got

        # + une lecture par ampoule et par essai
        needed = 4 + (1 + COMMAND_RETRIES) * sum(len(c.builders) + 1 for c in batch)
        try:
            got = await self.run(_send, needed=needed)
        except Exception as err:  # noqa: BLE001
            for c in batch:
                if not c.fut.done():
                    c.fut.set_exception(err)
            return
        for c in batch:
            if not c.fut.done():
                c.fut.set_result(got.get(c.dst))
        if got and self.on_replies:
            self.on_replies(set(got))

    def all_lights(self) -> set[int]:
        """Adresses de toutes les ampoules connues : liste de l'intégration et informations du compte."""
        units = {u for _, u in parse_devices(entry_value(self.entry, CONF_DEVICES, ""))}
        for key in entry_value(self.entry, CONF_META, {}) or {}:
            try:
                units.add(int(key, 16))
            except (TypeError, ValueError):
                continue
        return units

    def rooms(self) -> dict[int, int | None]:
        """N° de pièce de chaque ampoule : du compte (roomCode), lu à l'ajout ou à la mise à jour, ou donné à
        l'ajout depuis Home Assistant (1 sans pièce choisie)."""
        out: dict[int, int | None] = {}
        for key, meta in (entry_value(self.entry, CONF_META, {}) or {}).items():
            try:
                out[int(key, 16)] = meta.get("room_number")
            except (AttributeError, TypeError, ValueError):
                continue
        return out

    async def run(self, action: Callable[[ProxyLink], Awaitable[Any]], needed: int = 8) -> Any:
        """Exécute une commande sur le lien proxy (une seule à la fois, une nouvelle tentative).

        `needed` : nombre de messages mesh que l'action peut émettre (réservation des SEQ)."""
        assert self.link is not None
        async with self._lock:
            self._cancel_idle()
            try:
                for attempt in (1, 2):
                    await self._reserve_seq(needed)
                    try:
                        return await action(self.link)
                    except HomeAssistantError:
                        raise
                    except Exception as err:  # noqa: BLE001 - lien BLE perdu, on reconnecte une fois
                        _LOGGER.debug("Commande mesh en échec (essai %d) : %s", attempt, err)
                        # Cache GATT vidé : l'essai suivant redécouvre les services (handles modifiés).
                        await self.link.close(clear_cache=True)
                        if attempt == 2:
                            raise HomeAssistantError(f"Échec de la commande Nordlux : {err}") from err
            finally:
                if not self.entry.data.get(CONF_KEEP_OPEN):
                    self._idle_unsub = async_call_later(self.hass, IDLE_DISCONNECT_S, self._on_idle)

    @callback
    def _cancel_idle(self) -> None:
        if self._idle_unsub:
            self._idle_unsub()
            self._idle_unsub = None

    async def _on_idle(self, _now) -> None:
        self._idle_unsub = None
        async with self._lock:
            if self.link:
                # Cache vidé à chaque déconnexion (Home Assistant et cache flash de l'ESP32) : la prochaine
                # connexion redécouvre les services au lieu d'échouer sur « Invalid handle ».
                await self.link.close(clear_cache=True)
                _LOGGER.debug("Lien proxy fermé après %d s sans commande", IDLE_DISCONNECT_S)

    async def async_close(self) -> None:
        self._cancel_idle()
        if self._flush_task is not None:
            self._flush_task.cancel()
            self._flush_task = None
        for c in self._pending:
            if not c.fut.done():
                c.fut.set_exception(HomeAssistantError("Intégration Nordlux déchargée"))
        self._pending = []
        if self.link:
            await self.link.close(clear_cache=True)
