"""Cœur Bluetooth Mesh pour les ampoules Nordlux Smart (PHY6222), sans dépendance à Home Assistant.

Repris de tools/mesh_onoff.py (validé sur une Candle DIM) :
  - dérivation de clés k1..k4, chiffrement AES-CCM réseau / application, obfuscation ;
  - Proxy PDU (0x2ADD écriture, 0x2ADE notification), filtre en liste d'autorisation ;
  - commandes Nordlux : Light CTL Set détourné (ON = temp 10000, OFF = 15000,
    luminosité = lightness 1–100 %, teinte = température 801–900 ; lightness 101 et température 901
    veulent dire « ne pas changer », relevé à l'écoute de l'app).
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Awaitable, Callable

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESCCM
from cryptography.hazmat.primitives.cmac import CMAC

_LOGGER = logging.getLogger(__name__)

PROXY_SERVICE = "00001828-0000-1000-8000-00805f9b34fb"
PROXY_IN = "00002add-0000-1000-8000-00805f9b34fb"
PROXY_OUT = "00002ade-0000-1000-8000-00805f9b34fb"
PROV_SERVICE = "00001827-0000-1000-8000-00805f9b34fb"
PROV_IN = "00002adb-0000-1000-8000-00805f9b34fb"
PROV_OUT = "00002adc-0000-1000-8000-00805f9b34fb"
# Messages de configuration (clé du nœud) envoyés par l'app au bridge (ConfigurationGatewayOperation2) : proxy GATT
# et relais activés, relais à 5 retransmissions espacées de 20 ms.
OP_CFG_GATT_PROXY_SET, OP_CFG_GATT_PROXY_STATUS = b"\x80\x13", b"\x80\x14"
OP_CFG_RELAY_SET, OP_CFG_RELAY_STATUS = b"\x80\x27", b"\x80\x28"
BRIDGE_RELAY_RETRANSMIT = (1 << 3) | 5
OP_CFG_NODE_RESET, OP_CFG_NODE_RESET_STATUS = b"\x80\x49", b"\x80\x4a"

OP_CTL_GET = b"\x82\x5d"
OP_CTL_SET = b"\x82\x5e"
OP_CTL_SET_UNACK = b"\x82\x5f"
OP_CTL_STATUS = b"\x82\x60"
OP_LIGHTNESS_GET = b"\x82\x4b"
OP_LIGHTNESS_SET_UNACK = b"\x82\x4d"
OP_LIGHTNESS_STATUS = b"\x82\x4e"

NX_TEMP_ON = 10000
NX_TEMP_OFF = 15000
# Valeurs « ne pas changer » de l'app Nordlux (relevées à l'écoute) : son curseur de luminosité envoie
# lightness 1–100 avec la température 901, son curseur de teinte lightness 101 avec la température 801–900.
# Une température de 900 pour une simple luminosité mettait la teinte à 100 % (vérifié sur E27 SMD fw 10 :
# 801 avant, 900 après).
NX_TEMP_KEEP = 901
NX_LIGHTNESS_KEEP = 101
# Opcode vendeur 0xE1, société 0x1111 (modèle 0x3333), données 0A 00 = réinitialisation
NX_RESET_ACCESS = bytes([0xE1, 0x11, 0x11, 0x0A, 0x00])
# Messages constructeur des ampoules couleur (société 0x1111, sans réponse ni TID) : couleur et effets.
OP_NX_RGB = b"\xd2\x11\x11"
OP_NX_EFFECT = b"\xd4\x11\x11"
NX_ROOM_ALL = 1  # n° de pièce que l'app met pour une ampoule seule : toute la maison

# Écart entre deux écritures successives sur le proxy : sans réponse, les écritures n'ont aucun contrôle de
# flux à travers un proxy ESPHome, et l'ampoule proxy relaie les messages un par un.
WRITE_GAP_S = 0.05
# Attente maximale de la confirmation du filtre du proxy à l'ouverture (ancienne attente fixe : 1,5 s).
FILTER_TIMEOUT_S = 1.5
# Les ampoules répondent l'une après l'autre, à environ 0,33 s d'intervalle (mesuré par le fork
# ljndk/nordlux-mesh) : l'attente des réponses grandit avec leur nombre.
REPLY_SPACING_S = 0.4
# Intervalle auquel une attente interruptible (`stop`) vérifie s'il faut cesser.
STOP_POLL_S = 0.05


class NoReplyError(Exception):
    """Aucune ampoule n'a répondu sur un lien déjà ouvert : il paraît ouvert mais ne relaie plus rien."""


# ------------------------------------------------------------------ crypto
def _cmac(key: bytes, msg: bytes) -> bytes:
    c = CMAC(algorithms.AES(key))
    c.update(msg)
    return c.finalize()


def aes_ecb(key: bytes, block: bytes) -> bytes:
    e = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return e.update(block) + e.finalize()


def s1(m: bytes) -> bytes:
    return _cmac(bytes(16), m)


def k1(n: bytes, salt: bytes, p: bytes) -> bytes:
    return _cmac(_cmac(salt, n), p)


def k2(n: bytes, p: bytes = b"\x00") -> tuple[int, bytes, bytes]:
    t = _cmac(s1(b"smk2"), n)
    t1 = _cmac(t, p + b"\x01")
    t2 = _cmac(t, t1 + p + b"\x02")
    t3 = _cmac(t, t2 + p + b"\x03")
    return t1[15] & 0x7F, t2, t3


def k3(n: bytes) -> bytes:
    return k1(n, s1(b"smk3"), b"id64\x01")[-8:]


def k4(n: bytes) -> int:
    return _cmac(_cmac(s1(b"smk4"), n), b"id6\x01")[-1] & 0x3F


def _xor(a: bytes, b: bytes) -> bytes:
    return bytes(x ^ y for x, y in zip(a, b))


def selftest() -> bool:
    """Vecteurs de la spécification Mesh Profile (§8.1)."""
    n = bytes.fromhex("f7a2a44f8e8a8029064f173ddc1e2b00")
    nid, ek, pk = k2(n)
    return (nid == 0x7F and ek.hex() == "9f589181a0f50de73c8070c7a6d27f46"
            and pk.hex() == "4c715bd4a64b938f99b453351653124f"
            and k3(n).hex() == "ff046958233db014"
            and k4(bytes.fromhex("3216d1509884b533248541792b877f98")) == 0x38)


def transition_byte(ms: int) -> int:
    """Encodage Generic Default Transition Time (pas de 100 ms, 1 s, 10 s ou 10 min)."""
    for res, step in ((0, 100), (1, 1000), (2, 10000), (3, 600000)):
        n = round(ms / step)
        if n <= 0x3E:
            return (res << 6) | n
    return 0xFE


def transition_seconds(b: int) -> float:
    """Durée codée par transition_byte (0xFE et plus : inconnue, comptée comme nulle)."""
    if b & 0x3F > 0x3E:
        return 0.0
    return (b & 0x3F) * (0.1, 1.0, 10.0, 600.0)[b >> 6]


# ------------------------------------------------------------------ réseau
class MeshNetwork:
    """Construction / décodage des PDU pour un couple NetKey/AppKey."""

    def __init__(self, netkey: bytes, appkey: bytes, iv_index: int, src: int,
                 seq_alloc: Callable[[], int]) -> None:
        self.nid, self.ek, self.pk = k2(netkey)
        self.network_id = k3(netkey)
        self.beacon_key = k1(netkey, s1(b"nkbk"), b"id128\x01")
        self.appkey = appkey
        self.aid = k4(appkey)
        self.devkeys: dict[int, bytes] = {}  # adresse -> clé du nœud, pour lire ses réponses de configuration
        self.seg_rx: tuple[int, int] | None = None  # (source, SeqZero) du dernier message segmenté lu, à acquitter
        self.iv = iv_index
        self.src = src
        self._seq_alloc = seq_alloc

    def beacon_iv(self, beacon: bytes) -> int | None:
        """IV index d'émission annoncé par une balise réseau sécurisée de ce réseau, authentifiée par la NetKey ;
        None sinon. Pendant une mise à jour (drapeau IV Update), on émet encore avec l'IV précédent."""
        if (len(beacon) < 22 or beacon[0] != 0x01 or beacon[2:10] != self.network_id
                or _cmac(self.beacon_key, beacon[1:14])[:8] != beacon[14:22]):
            return None
        return int.from_bytes(beacon[10:14], "big") - (beacon[1] >> 1 & 1)

    def _net(self, ctl: int, ttl: int, dst: int, transport: bytes, seq: int, proxy: bool = False) -> bytes:
        ctl_ttl = (ctl << 7) | ttl
        iv4, seq3, src2 = self.iv.to_bytes(4, "big"), seq.to_bytes(3, "big"), self.src.to_bytes(2, "big")
        nonce = bytes([0x03 if proxy else 0x00, 0x00 if proxy else ctl_ttl]) + seq3 + src2 + b"\x00\x00" + iv4
        enc = AESCCM(self.ek, tag_length=8 if ctl else 4).encrypt(nonce, dst.to_bytes(2, "big") + transport, None)
        pecb = aes_ecb(self.pk, b"\x00" * 5 + iv4 + enc[:7])
        return bytes([((self.iv & 1) << 7) | self.nid]) + _xor(bytes([ctl_ttl]) + seq3 + src2, pecb[:6]) + enc

    def access_pdu(self, dst: int, access: bytes, ttl: int = 5, devkey: bytes | None = None) -> bytes:
        """Message d'accès chiffré avec l'AppKey, ou avec la clé du nœud `devkey` (configuration)."""
        seq = self._seq_alloc()
        nonce = ((b"\x02" if devkey else b"\x01") + b"\x00" + seq.to_bytes(3, "big") + self.src.to_bytes(2, "big")
                 + dst.to_bytes(2, "big") + self.iv.to_bytes(4, "big"))
        upper = AESCCM(devkey or self.appkey, tag_length=4).encrypt(nonce, access, None)
        if len(upper) > 15:
            raise ValueError("message trop long pour un PDU non segmenté")
        return b"\x00" + self._net(0, ttl, dst, bytes([0x00 if devkey else 0x40 | self.aid]) + upper, seq)

    def seg_ack_pdu(self, dst: int, seqzero: int) -> bytes:
        """Segment Acknowledgment (contrôle 0x00) d'un message d'un seul segment : le nœud cesse de le répéter."""
        return b"\x00" + self._net(1, 5, dst, b"\x00" + (seqzero << 2).to_bytes(2, "big") + (1).to_bytes(4, "big"),
                                   self._seq_alloc())

    def proxy_cfg_pdu(self, payload: bytes) -> bytes:
        return b"\x02" + self._net(1, 0, 0x0000, payload, self._seq_alloc(), proxy=True)

    def header(self, pdu: bytes) -> tuple[int, int, int] | None:
        """(TTL, SEQ, source) d'un PDU réseau de ce réseau, sans le déchiffrer (diagnostic). Un message
        relayé garde sa source et son SEQ ; son TTL baisse d'un cran à chaque relais."""
        if not pdu or (pdu[0] & 0x3F) not in (0x00, 0x02):
            return None
        body = pdu[1:]
        if len(body) < 14 or (body[0] & 0x7F) != self.nid:
            return None
        iv = self.iv if (body[0] >> 7) == (self.iv & 1) else self.iv - 1
        hdr = _xor(body[1:7], aes_ecb(self.pk, b"\x00" * 5 + iv.to_bytes(4, "big") + body[7:14])[:6])
        return hdr[0] & 0x7F, int.from_bytes(hdr[1:4], "big"), int.from_bytes(hdr[4:6], "big")

    def decode(self, pdu: bytes) -> tuple[str, int | None, int | None, bytes] | None:
        """Renvoie (type, src, dst, données) : type parmi beacon, proxycfg, control, access, …"""
        if not pdu:
            return None
        kind, body = pdu[0] & 0x3F, pdu[1:]
        if kind == 0x01:
            return ("beacon", None, None, body)
        if kind not in (0x00, 0x02) or len(body) < 14 or (body[0] & 0x7F) != self.nid:
            return None
        iv = self.iv if (body[0] >> 7) == (self.iv & 1) else self.iv - 1
        iv4 = iv.to_bytes(4, "big")
        hdr = _xor(body[1:7], aes_ecb(self.pk, b"\x00" * 5 + iv4 + body[7:14])[:6])
        ctl, seq3, src = hdr[0] >> 7, hdr[1:4], int.from_bytes(hdr[4:6], "big")
        proxy = kind == 0x02
        nonce = bytes([0x03 if proxy else 0x00, 0x00 if proxy else hdr[0]]) + seq3 + hdr[4:6] + b"\x00\x00" + iv4
        try:
            plain = AESCCM(self.ek, tag_length=8 if ctl else 4).decrypt(nonce, body[7:], None)
        except Exception:  # noqa: BLE001 - autre réseau / PDU corrompu
            return None
        dst, tr = int.from_bytes(plain[:2], "big"), plain[2:]
        if proxy:
            return ("proxycfg", src, dst, tr)
        if ctl:
            return ("control", src, dst, tr)
        if tr[0] & 0x80:
            # Réponse de configuration du bridge (pile Silicon Labs) : message segmenté d'un seul segment, clé du nœud.
            h = int.from_bytes(tr[1:4], "big") if len(tr) > 8 else 0
            if tr[0] == 0x80 and src in self.devkeys and h & 0x3FF == 0:
                szmic, seqzero, seq = h >> 23, (h >> 10) & 0x1FFF, int.from_bytes(seq3, "big")
                seq_auth = (seq & ~0x1FFF) | seqzero
                if seq_auth > seq:
                    seq_auth -= 0x2000
                dnonce = bytes([0x02, szmic << 7]) + seq_auth.to_bytes(3, "big") + hdr[4:6] + plain[:2] + iv4
                try:
                    data = AESCCM(self.devkeys[src], tag_length=8 if szmic else 4).decrypt(dnonce, tr[4:], None)
                except Exception:  # noqa: BLE001
                    return ("bad-devkey", src, dst, tr)
                self.seg_rx = (src, seqzero)
                return ("access", src, dst, data)
            return ("segmented", src, dst, tr)
        if not (tr[0] & 0x40) and tr[0] == 0x00 and src in self.devkeys:
            dnonce = b"\x02\x00" + seq3 + hdr[4:6] + plain[:2] + iv4
            try:
                return ("access", src, dst, AESCCM(self.devkeys[src], tag_length=4).decrypt(dnonce, tr[1:], None))
            except Exception:  # noqa: BLE001
                return ("bad-devkey", src, dst, tr)
        if not (tr[0] & 0x40) or (tr[0] & 0x3F) != self.aid:
            return ("other-key", src, dst, tr)
        anonce = b"\x01\x00" + seq3 + hdr[4:6] + plain[:2] + iv4
        try:
            return ("access", src, dst, AESCCM(self.appkey, tag_length=4).decrypt(anonce, tr[1:], None))
        except Exception:  # noqa: BLE001
            return None


def status_matches(access: bytes, status: bytes) -> bool:
    """Le Light CTL Status `status` confirme-t-il la commande `access` ?

    La réponse des ampoules à un Light CTL Set « Nordlux » est l'écho des valeurs envoyées (lightness et
    température), pas l'état réel : allumer (0, 10000) répond 0000 1027 (Candle DIM fw 27.3 et
    E27 SMD fw 10). Cet écho confirme la commande. En secours, la luminosité présente
    (2 premiers octets) : allumer > 0, éteindre 0, luminosité à 2 % près. Les octets « cible » d'un statut
    long ne sont pas fiables (E27 SMD fw 10 : 9b94 960c, 695f 6407, ou 0000 0000 pour
    une ampoule allumée à 50 %)."""
    if access[:2] != OP_CTL_SET or len(access) < 6 or len(status) < 2:
        return True
    if len(status) >= 4:
        if status[0:4] == access[2:6]:
            return True
        if int.from_bytes(status[2:4], "little") in (NX_TEMP_ON, NX_TEMP_OFF):
            return False  # écho d'une autre commande marche/arrêt, pas un état réel
    lightness = int.from_bytes(status[0:2], "little")
    temperature = int.from_bytes(access[4:6], "little")
    if temperature == NX_TEMP_OFF:
        return lightness == 0
    if temperature == NX_TEMP_ON:
        return lightness > 0
    if int.from_bytes(access[2:4], "little") == NX_LIGHTNESS_KEEP:  # teinte seule : température présente
        return len(status) >= 4 and abs(int.from_bytes(status[2:4], "little") - temperature) <= 1
    return abs(lightness - int.from_bytes(access[2:4], "little")) <= 2


def nx_ctl_access(lightness_pct: int, temperature: int, transition: int, tid: int, delay_steps: int = 1) -> bytes:
    """Light CTL Set au format de l'app Nordlux (lightness = %, temp = code, 800 + teinte % ou 901)."""
    return (OP_CTL_SET + lightness_pct.to_bytes(2, "little") + temperature.to_bytes(2, "little")
            + (0).to_bytes(2, "little") + bytes([tid & 0xFF, transition, delay_steps]))


def unacknowledged(access: bytes) -> bytes:
    """Le même Light CTL Set, sans demande de réponse (825f) : le seul que l'app envoie. Un autre message
    (couleur, effet) est rendu tel quel."""
    return OP_CTL_SET_UNACK + access[2:] if access[:2] == OP_CTL_SET else access


def nx_rgb_access(r: int, g: int, b: int, pct: int) -> bytes:
    """Couleur, comme l'app : R, V, B, uv (2 octets), durée (4), pièce, luminosité 1–100 %. L'ampoule lit
    toujours 8 octets ; plus court, elle complète avec des restes de sa mémoire."""
    return OP_NX_RGB + bytes([r & 0xFF, g & 0xFF, b & 0xFF, 0, 0, 4, NX_ROOM_ALL, max(1, min(100, int(pct)))])


def nx_effect_access(kind: int, value: int) -> bytes:
    """Effet intégré, comme l'app : type (3 bougie, 4 cycle de couleurs), pièce, uv (2 octets), valeur."""
    return OP_NX_EFFECT + bytes([kind, NX_ROOM_ALL, 0, 0, value & 0xFF])


# ------------------------------------------------------------------ lien proxy
class ProxyLink:
    """Connexion GATT à un proxy mesh. `connect` est fourni par l'appelant (bleak ou HA)."""

    def __init__(self, network: MeshNetwork, connect: Callable[[], Awaitable[object]],
                 extra_filter: list[int] | None = None) -> None:
        self.net = network
        self._connect = connect
        self._client = None
        self._queue: asyncio.Queue[bytes] = asyncio.Queue()
        self._extra_filter = extra_filter or []
        self._tid = int(time.time()) & 0xFF
        # Nouvel IV index annoncé par la balise : le hub l'applique avant la commande suivante (remise à zéro du SEQ).
        self.on_iv: Callable[[int], None] | None = None

    @property
    def connected(self) -> bool:
        return self._client is not None and getattr(self._client, "is_connected", False)

    def next_tid(self) -> int:
        self._tid = (self._tid + 1) & 0xFF
        return self._tid

    async def open(self) -> None:
        if self.connected:
            return
        if self._client is not None:
            # Connexion tombée d'elle-même : la table GATT mise en cache par le proxy ESP32 est périmée (les
            # handles changent à chaque connexion), la première écriture échouerait (« Illegal parameter »).
            client, self._client = self._client, None
            await self._release(client, clear_cache=True)
        self._queue = asyncio.Queue()
        client = await self._connect()
        try:
            await client.start_notify(PROXY_OUT, self._on_notify)
            self._client = client
            # Filtre : liste d'autorisation contenant notre adresse (+ adresses demandées). La balise réseau
            # (IV index) reçue entre-temps est traitée, comme celles reçues plus tard.
            await self._write(self.net.proxy_cfg_pdu(b"\x00\x00"))
            addrs = [self.net.src] + self._extra_filter
            await self._write(self.net.proxy_cfg_pdu(b"\x01" + b"".join(a.to_bytes(2, "big") for a in addrs)))
            await self._wait_filter(len(addrs), FILTER_TIMEOUT_S)
        except Exception:
            # Échec dès l'ouverture : souvent un cache GATT périmé (l'ampoule peut réorganiser ses
            # handles, par ex. Mesh Proxy passé de 0x42 à 0xF1) -> on oublie le cache.
            self._client = None
            await self._release(client, clear_cache=True)
            raise

    async def close(self, clear_cache: bool = False) -> None:
        """Ferme la connexion ; `clear_cache` force une nouvelle découverte des services la prochaine fois."""
        client, self._client = self._client, None
        if client is not None:
            await self._release(client, clear_cache)

    @staticmethod
    async def _release(client, clear_cache: bool) -> None:
        if clear_cache and hasattr(client, "clear_cache"):
            try:
                await client.clear_cache()
            except Exception:  # noqa: BLE001
                pass
        try:
            await client.disconnect()
        except Exception:  # noqa: BLE001
            pass

    async def _write(self, pdu: bytes) -> None:
        await self._client.write_gatt_char(PROXY_IN, pdu, response=False)

    def _handle(self, raw: bytes):
        r = self.net.decode(raw)
        if r and r[0] == "beacon" and (iv := self.net.beacon_iv(r[3])) is not None and iv != self.net.iv:
            if self.on_iv:
                self.on_iv(iv)
            else:
                _LOGGER.info("IV index mis à jour par la balise réseau : %s -> %s", self.net.iv, iv)
                self.net.iv = iv
        return r

    def _on_notify(self, _handle, data) -> None:
        self._queue.put_nowait(bytes(data))

    def _discard_pending(self) -> None:
        """Jette les réponses restées dans la file (réponse tardive à une commande précédente), pour qu'elles
        ne soient pas prises pour la réponse à la suivante. Les balises réseau sont quand même traitées."""
        while not self._queue.empty():
            self._handle(self._queue.get_nowait())

    async def _wait_filter(self, size: int, timeout: float) -> None:
        """Attend le Filter Status (0x03) du proxy annonçant `size` adresses : avant, nos réponses peuvent ne
        pas nous parvenir. Sans lui (proxy qui ne l'envoie pas), on continue après `timeout`."""
        end = time.monotonic() + timeout
        while (left := end - time.monotonic()) > 0:
            try:
                raw = await asyncio.wait_for(self._queue.get(), left)
            except asyncio.TimeoutError:
                break
            r = self._handle(raw)
            if r and r[0] == "proxycfg" and r[3][:1] == b"\x03" and int.from_bytes(r[3][2:4], "big") == size:
                return
        _LOGGER.debug("Filtre du proxy non confirmé après %.1f s", timeout)

    async def send(self, dst: int, access: bytes, expect: bytes | None = None, timeout: float = 3.0,
                   devkey: bytes | None = None) -> bytes | None:
        """Envoie un message d'accès ; si `expect` (opcode de statut) est donné, attend la réponse."""
        await self.open()
        self._discard_pending()
        _LOGGER.debug("TX 0x%04X %s", dst, access.hex())
        if devkey:
            self.net.devkeys[dst] = devkey
        await self._write(self.net.access_pdu(dst, access, devkey=devkey))
        if expect is None:
            return None
        end = time.monotonic() + timeout
        while (left := end - time.monotonic()) > 0:
            try:
                raw = await asyncio.wait_for(self._queue.get(), left)
            except asyncio.TimeoutError:
                break
            r = self._handle(raw)
            if r and r[0] == "access" and r[1] == dst and r[3][: len(expect)] == expect:
                if self.net.seg_rx and self.net.seg_rx[0] == dst:
                    await self._write(self.net.seg_ack_pdu(dst, self.net.seg_rx[1]))
                    self.net.seg_rx = None
                return r[3][len(expect):]
            if r and r[0] not in ("beacon", "proxycfg"):
                hdr = self.net.header(raw)
                _LOGGER.debug("RX ignoré pendant l'attente de 0x%04X : %s 0x%04X -> 0x%04X TTL %s %s", dst, r[0],
                              r[1], r[2], hdr and hdr[0], r[3].hex())
        return None

    async def send_many(self, items: list[tuple[int, bytes]], expect: bytes, want: dict[int, int],
                        timeout: float | None = None,
                        accept: dict[int, Callable[[bytes], bool]] | None = None,
                        stop: Callable[[], bool] | None = None,
                        ) -> tuple[dict[int, list[bytes]], bool]:
        """Écrit plusieurs messages d'accès à la suite, puis attend les réponses ensemble.

        `want` : nombre de statuts `expect` attendus de chaque adresse ; avec `accept`, une adresse est servie
        dès qu'un de ses statuts satisfait `accept[adresse]`. L'attente cesse dès que `stop()` est vrai. Tout écrire d'abord fait réagir les
        ampoules presque en même temps et évite d'attendre chaque réponse l'une après l'autre (idée reprise du
        fork ljndk/nordlux-mesh). Renvoie (statuts reçus par adresse, dans l'ordre d'arrivée ; vrai si un
        message quelconque d'une ampoule a été reçu, preuve que le lien relaie)."""
        if timeout is None:
            timeout = max(1.5, 0.8 + REPLY_SPACING_S * sum(want.values()))
        await self.open()
        self._discard_pending()
        for i, (dst, access) in enumerate(items):
            if i:
                await asyncio.sleep(WRITE_GAP_S)
            _LOGGER.debug("TX 0x%04X %s", dst, access.hex())
            await self._write(self.net.access_pdu(dst, access))
        got: dict[int, list[bytes]] = {}
        heard = False

        def served(u: int, n: int) -> bool:
            if accept and u in accept:
                return any(accept[u](st) for st in got.get(u, ()))
            return len(got.get(u, ())) >= n

        def complete() -> bool:
            return all(served(u, n) for u, n in want.items())

        end = time.monotonic() + timeout
        while not complete() and (left := end - time.monotonic()) > 0:
            if stop is not None and stop():
                break
            try:
                raw = await asyncio.wait_for(self._queue.get(), min(left, STOP_POLL_S) if stop else left)
            except asyncio.TimeoutError:
                continue
            r = self._handle(raw)
            if r and r[0] == "access":
                heard = True
                _LOGGER.debug("RX 0x%04X -> 0x%04X %s", r[1], r[2], r[3].hex())
                if r[3][: len(expect)] == expect:
                    if r[1] in want:
                        got.setdefault(r[1], []).append(r[3][len(expect):])
        return got, heard

    async def sniff(self, duration: float) -> list[dict]:
        """Écoute tout le trafic mesh que le proxy relaie pendant `duration` secondes (diagnostic).

        Le filtre du proxy passe en liste de rejet vide : tout PDU réseau entendu par l'ampoule connectée nous
        est transmis. Les messages chiffrés avec nos clés sont décodés (source, destination, TTL, SEQ, opcode,
        paramètres). Le lien est fermé à la fin : la commande suivante rétablit la liste d'autorisation.
        Repris du fork ljndk/nordlux-mesh."""
        await self.open()
        await self._write(self.net.proxy_cfg_pdu(b"\x00\x01"))  # Set Filter Type : liste de rejet (vide)
        seen: list[dict] = []
        start = time.monotonic()
        end = start + duration
        try:
            while (left := end - time.monotonic()) > 0:
                try:
                    raw = await asyncio.wait_for(self._queue.get(), left)
                except asyncio.TimeoutError:
                    break
                r = self._handle(raw)
                if not r or r[0] not in ("access", "segmented", "other-key", "bad-devkey", "control"):
                    continue
                kind, src, dst, data = r
                entry = {"t": round(time.monotonic() - start, 2), "kind": kind,
                         "src": f"0x{src:04X}", "dst": f"0x{dst:04X}"}
                if (hdr := self.net.header(raw)) is not None:
                    entry["ttl"], entry["seq"] = hdr[0], hdr[1]
                if kind == "access" and data:
                    op_len = 1 if data[0] < 0x80 else (2 if data[0] < 0xC0 else 3)
                    entry["opcode"] = data[:op_len].hex()
                    entry["params"] = data[op_len:].hex()
                else:
                    entry["raw"] = data.hex()
                # Au fil de l'écoute : un appel coupé avant la fin (délai du client) ne perd pas tout.
                _LOGGER.debug("Sniff %s", entry)
                seen.append(entry)
        finally:
            await self.close(clear_cache=True)
        return seen

    # Commandes Nordlux -------------------------------------------------
    # Les *_access construisent le message (avec son TID) sans l'envoyer : un message renvoyé faute de
    # réponse garde le même TID, et l'ampoule ignore la copie si elle avait déjà reçu le premier.
    def nx_on_access(self) -> bytes:
        return nx_ctl_access(0, NX_TEMP_ON, 0x00, self.next_tid())

    def nx_off_access(self) -> bytes:
        return nx_ctl_access(0, NX_TEMP_OFF, 0x00, self.next_tid())

    def nx_brightness_access(self, pct: int, cct_pct: int | None = None, transition_ms: int = 400) -> bytes:
        """Luminosité 1–100 %. Sans `cct_pct`, la teinte en cours est gardée (température 901, comme l'app)."""
        pct = max(1, min(100, int(pct)))
        temp = NX_TEMP_KEEP if cct_pct is None else 800 + max(1, min(100, int(cct_pct)))
        return nx_ctl_access(pct, temp, transition_byte(transition_ms), self.next_tid())

    def nx_tone_access(self, cct_pct: int, transition_ms: int = 400) -> bytes:
        """Teinte seule, 1–100 % : la luminosité en cours est gardée (lightness 101, comme l'app)."""
        temp = 800 + max(1, min(100, int(cct_pct)))
        return nx_ctl_access(NX_LIGHTNESS_KEEP, temp, transition_byte(transition_ms), self.next_tid())

    async def nx_on(self, dst: int) -> bytes | None:
        return await self.send(dst, self.nx_on_access(), OP_CTL_STATUS)

    async def nx_off(self, dst: int) -> bytes | None:
        return await self.send(dst, self.nx_off_access(), OP_CTL_STATUS)

    async def nx_brightness(self, dst: int, pct: int, cct_pct: int | None = None,
                            transition_ms: int = 400) -> bytes | None:
        return await self.send(dst, self.nx_brightness_access(pct, cct_pct, transition_ms), OP_CTL_STATUS)

    async def nx_reset(self, dst: int, repeat: int = 2) -> None:
        """Réinitialisation à distance (suppression dans l'app, firmware ≥ 18) : message vendeur sans réponse.
        Testé : l'ampoule clignote et revient en « clés non configurées »."""
        for _ in range(repeat):
            await self.send(dst, NX_RESET_ACCESS)
            await asyncio.sleep(0.3)

    async def bridge_config(self, dst: int, devkey: bytes) -> bool:
        """Active le proxy GATT et le relais d'un nœud provisionné (bridge), comme l'app ; vrai si les deux
        sont confirmés."""
        proxy = await self.send(dst, OP_CFG_GATT_PROXY_SET + b"\x01", OP_CFG_GATT_PROXY_STATUS, devkey=devkey)
        relay = await self.send(dst, OP_CFG_RELAY_SET + bytes([1, BRIDGE_RELAY_RETRANSMIT]), OP_CFG_RELAY_STATUS,
                                devkey=devkey)
        _LOGGER.debug("Bridge 0x%04X : proxy GATT %s, relais %s", dst, proxy and proxy.hex(), relay and relay.hex())
        return proxy == b"\x01" and relay is not None and relay[:1] == b"\x01"

    async def node_reset(self, dst: int, devkey: bytes) -> bool:
        """Config Node Reset (suppression d'un nœud dans l'app, factoryResetDevice) : le nœud quitte le réseau et
        redevient « non provisionné ». Vrai s'il confirme."""
        for _ in range(2):
            if await self.send(dst, OP_CFG_NODE_RESET, OP_CFG_NODE_RESET_STATUS, devkey=devkey) is not None:
                return True
        return False

    async def nx_set_room(self, dst: int, room: int) -> bool:
        """Range l'ampoule dans la pièce `room`, comme l'app (addDeviceToRoom) : Light Lightness Set sans réponse,
        luminosité 101, n° de pièce dans l'octet delay. Le Light Lightness Get rend ensuite pièce × 256."""
        access = OP_LIGHTNESS_SET_UNACK + (101).to_bytes(2, "little") + bytes([self.next_tid(), 0, room])
        for _ in range(2):
            await self.send(dst, access)
            r = await self.send(dst, OP_LIGHTNESS_GET, OP_LIGHTNESS_STATUS)
            if r is not None and len(r) >= 2 and int.from_bytes(r[:2], "little") == room << 8:
                return True
        return False

    async def ctl_get(self, dst: int) -> bytes | None:
        """Lecture (sans effet sur la lumière) : utile pour vérifier la liaison."""
        return await self.send(dst, OP_CTL_GET, OP_CTL_STATUS)

    async def nx_read_lightness(self, dst: int) -> int | None:
        """Luminosité réelle en % (0 = éteinte), d'après la « present lightness » de Light CTL Status.

        Vérifié sur une Candle DIM : 0 éteinte, valeur envoyée une fois allumée, conservée après
        une coupure de courant. Generic OnOff et Light Lightness, eux, ne reflètent pas la lumière."""
        r = await self.ctl_get(dst)
        if r is None or len(r) < 4:
            return None
        return int.from_bytes(r[0:2], "little")


# --- Provisioning Bluetooth Mesh standard (PB-GATT, sans OOB), pour le bridge Nordlux réinitialisé
class ProvisionError(Exception):
    pass


def _sar_split(data: bytes, chunk: int) -> list[bytes]:
    """PDU de provisioning (type proxy 0x03) découpé en écritures GATT de `chunk` octets."""
    if len(data) + 1 <= chunk:
        return [b"\x03" + data]
    parts = [data[i:i + chunk - 1] for i in range(0, len(data), chunk - 1)]
    return [bytes([(0x40 if i == 0 else 0xC0 if i == len(parts) - 1 else 0x80) | 0x03]) + p
            for i, p in enumerate(parts)]


async def provision(client, netkey: bytes, iv_index: int, alloc: Callable[[int], int],
                    timeout: float = 20.0) -> tuple[bytes, int, int]:
    """Provisionne le nœud connecté (service 0x1827) : NetKey, IV index et adresse donnée par `alloc(nombre
    d'éléments)`. Renvoie (clé du nœud, nombre d'éléments, adresse). Méthode de la norme Mesh (§5.4), reprise de tools/mesh_provision.py."""
    queue: asyncio.Queue[bytes] = asyncio.Queue()
    buf = bytearray()

    def on_notify(_h, data) -> None:
        nonlocal buf
        data = bytes(data)
        sar = data[0] >> 6
        if sar in (0, 1):
            buf = bytearray()
        buf += data[1:]
        if sar in (0, 3):
            queue.put_nowait(bytes(buf))

    chunk = max(20, min(getattr(client, "mtu_size", 23) - 3, 64))

    async def tx(pdu: bytes) -> None:
        for part in _sar_split(pdu, chunk):
            await client.write_gatt_char(PROV_IN, part, response=False)
            await asyncio.sleep(0.02)

    async def rx(ptype: int, wait: float = timeout) -> bytes:
        try:
            pdu = await asyncio.wait_for(queue.get(), wait)
        except asyncio.TimeoutError:
            raise ProvisionError(f"pas de réponse (PDU {ptype:#04x} attendu)") from None
        if pdu[:1] == b"\x09":
            raise ProvisionError(f"provisioning refusé, code {pdu[1] if len(pdu) > 1 else '?'}")
        if pdu[:1] != bytes([ptype]):
            raise ProvisionError(f"PDU {pdu[:1].hex()} reçu, {ptype:#04x} attendu")
        return pdu[1:]

    await client.start_notify(PROV_OUT, on_notify)
    invite = b"\x05"
    await tx(b"\x00" + invite)
    caps = await rx(0x01)
    if len(caps) < 11 or not int.from_bytes(caps[1:3], "big") & 1:
        raise ProvisionError("capacités inattendues : " + caps.hex())
    n_el = caps[0]
    addr = alloc(n_el)
    start = bytes(5)  # FIPS P-256, pas de clé publique OOB, pas d'authentification
    await tx(b"\x02" + start)
    priv = ec.generate_private_key(ec.SECP256R1())
    nums = priv.public_key().public_numbers()
    pub = nums.x.to_bytes(32, "big") + nums.y.to_bytes(32, "big")
    await tx(b"\x03" + pub)
    dev_pub = await rx(0x03)
    if len(dev_pub) != 64:
        raise ProvisionError("clé publique du nœud invalide")
    secret = priv.exchange(ec.ECDH(), ec.EllipticCurvePublicNumbers(
        int.from_bytes(dev_pub[:32], "big"), int.from_bytes(dev_pub[32:], "big"), ec.SECP256R1()).public_key())
    conf_salt = s1(invite + caps + start + pub + dev_pub)
    conf_key = k1(secret, conf_salt, b"prck")
    rand_p = os.urandom(16)
    await tx(b"\x05" + _cmac(conf_key, rand_p + bytes(16)))
    conf_d = await rx(0x05)
    await tx(b"\x06" + rand_p)
    rand_d = await rx(0x06)
    if _cmac(conf_key, rand_d + bytes(16)) != conf_d:
        raise ProvisionError("confirmation du nœud incorrecte")
    salt = s1(conf_salt + rand_p + rand_d)
    data = netkey + b"\x00\x00" + b"\x00" + iv_index.to_bytes(4, "big") + addr.to_bytes(2, "big")
    await tx(b"\x07" + AESCCM(k1(secret, salt, b"prsk"), tag_length=8).encrypt(k1(secret, salt, b"prsn")[-13:], data, None))
    await rx(0x08, 30)
    return k1(secret, salt, b"prdk"), n_el, addr
