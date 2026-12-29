"""Ajout d'une ampoule Nordlux réinitialisée au réseau, sans l'app (sans dépendance à Home Assistant).

Après réinitialisation, une ampoule PHY6222 rejoint seule un réseau d'usine ; ses données fabricant (0x6E78)
indiquent alors « clés non configurées ». L'app Nordlux (InformationConfigOfDevices2 / ConfigNodeRequest)
lui écrit en clair, sur un service GATT propriétaire, 6 messages de 18 octets : NetKey, AppKey, nouvelle
adresse unicast, n° de pièce et adresse de publication. L'ampoule se configure ensuite seule.
Validé sur une Candle DIM (tools/mesh_provision.py nx-add).
"""
from __future__ import annotations

NX_COMPANY = 0x6E78
NX_SERVICE = "4d124bf0-fee0-44bd-947f-e668f1228a9d"
NX_WRITE = "da3c026f-4f76-48e5-ab29-be11daa3604c"
NX_NOTIFY = "3db871af-558c-40ea-bb4f-f9991217a72f"
HOUSE_GROUP = 0xC000
HOUSE_ROOM = 1  # n° de pièce (octet delay) des messages de l'app pour toute la maison
ADD_RANGE = range(0x7E00, 0x7F00)  # adresses attribuées hors de l'app


# Catalogue des modèles PHY6222 (plateforme 2) de l'app : code annoncé (octets 0–3 des données fabricant)
# -> (nom, type complet, température min, max en K ; 1–100 = teinte en %).
PHY_MODELS: dict[str, tuple[str, str, int, int]] = {
    "0056": ("E27 SMD", "nx00566222", 2200, 6500),
    "0057": ("E27 DIM", "nx00576222", 2700, 2700),
    "0058": ("GU10 Plastic", "nx00586222", 2200, 6500),
    "0059": ("GU10 DIM", "nx00596222", 2700, 2700),
    "0060": ("GU10 Glass", "nx00606222", 2200, 6500),
    "0061": ("E14 Candle", "nx00616222", 2200, 6500),
    "0062": ("Candle DIM", "nx00626222", 2700, 2700),
    "0063": ("E14 Globe", "nx00636222", 2200, 6500),
    "0064": ("LANDON", "nx00646222", 2700, 6500),
    "0065": ("E27 A60 Filament", "nx00656222", 2200, 6500),
    "0066": ("E27 Globe Filament", "nx00666222", 2200, 6500),
    "0067": ("E27 Giant 95", "nx00676222", 2200, 6500),
    "0068": ("E27 Decorative", "nx00686222", 2700, 2700),
    "0069": ("Spot", "nx00696222", 2200, 6500),
    "0070": ("A60 Colour", "nx00706222", 2200, 6500),
    "0071": ("E27 Globe 95 Colour", "nx00716222", 2200, 6500),
    "0072": ("GU10 Colour", "nx00726222", 2200, 6500),
    "0073": ("DON Downlight Colour", "nx00736222", 2200, 6500),
    "0074": ("STRIP", "nx00746222", 2700, 2700),
    "0075": ("OJA", "nx00756222", 2200, 6500),
}
# Modèles couleur : messages D1/D2 et effets des ampoules couleur (STRIP : bande RGB + blanc fixe, build « rgbcw »).
COLOUR_MODELS = ("A60 Colour", "E27 Globe 95 Colour", "GU10 Colour", "DON Downlight Colour", "STRIP")
# Réveil et endormissement (D4 type 7) : pas de la durée N en secondes (montée, descente), d'après les firmwares
# 27.3 ; les blanches ont aussi la bougie (même gestionnaire D4 que la Candle DIM). Les firmwares couleur divisent
# le nombre de pas par 5, mais leur minuterie de fondu tourne à 5 ms au lieu de 1 ms : mêmes durées (non testé en réel).
FADE_STEPS = dict.fromkeys(
    ("Candle DIM", "E27 SMD", "E27 DIM", "GU10 Plastic", "GU10 DIM", "GU10 Glass", "E14 Candle", "E14 Globe", "LANDON",
     "E27 A60 Filament", "E27 Globe Filament", "E27 Giant 95", "E27 Decorative", "Spot", *COLOUR_MODELS), (25, 50)) | {
    "OJA": (30, 60)}


def model_info(code_or_beacon: str | None) -> tuple[str, str, int, int] | None:
    """Modèle d'après le code annoncé (« 0062 ») ou le type complet du cloud (« nx00626222 »)."""
    if not code_or_beacon:
        return None
    c = code_or_beacon.lower()
    if c.startswith("nx") and len(c) >= 6:
        c = c[2:6]
    return PHY_MODELS.get(c)


def parse_nx_mfr(d: bytes | None) -> dict | None:
    """Données fabricant 0x6E78 (24 o) : type, version, état des clés, adresse actuelle ; None si invalide."""
    if d is None or len(d) < 24 or (sum(b if b < 128 else b - 256 for b in d[:23]) & 0xFF) != d[23]:
        return None
    return {
        "beacon": d[0:4][::-1].decode("ascii", "replace"),
        "version": f"{d[6]}.{d[19]}",
        "configured": d[7:9] != b"\x00\x00" and d[9:11] != b"\x00\x00",
        "addr_raw": bytes(d[17:19]),
        "addr": int.from_bytes(d[17:19], "little"),
    }


def nx_config_messages(cur_addr_raw: bytes, netkey: bytes, appkey: bytes, new_addr: int,
                       room_num: int = 1, pub_addr: int = HOUSE_GROUP) -> list[bytes]:
    """Les 6 écritures de l'app (opcode 0x21), à envoyer dans l'ordre sur NX_WRITE."""
    head = b"CMD\x01\x21\x00\x00" + cur_addr_raw + b"\x08"
    return [head + body for body in (
        b"\x01" + netkey[0:7],
        b"\x02" + netkey[7:14],
        b"\x03\x64" + netkey[14:16] + new_addr.to_bytes(2, "little") + bytes([room_num & 0xFF, 0x64]),
        b"\x04" + appkey[0:7],
        b"\x05" + appkey[7:14],
        b"\x06\x00" + appkey[14:16] + pub_addr.to_bytes(2, "little") + b"\x00\x00",
    )]


def area_room(meta: dict[str, dict], area_id: str) -> int:
    """N° de pièce mesh d'une pièce Home Assistant : celui de ses ampoules déjà ajoutées, sinon le plus petit
    libre à partir de 2 (0 et 1 valent toute la maison)."""
    used = {m.get("room_number"): m.get("area_id") for m in meta.values()}
    return next((n for n, a in used.items() if a == area_id and n), None) or \
        next(n for n in range(2, 256) if n not in used)


def next_free_address(used: set[int], count: int = 1) -> int:
    """Première adresse libre de ADD_RANGE suivie de `count` - 1 adresses libres (un nœud à plusieurs éléments)."""
    for a in ADD_RANGE:
        if all(x not in used and x in ADD_RANGE for x in range(a, a + count)):
            return a
    raise ValueError("plus d'adresse libre dans 0x7E00–0x7EFF")
