"""Constantes de l'intégration Nordlux Smart (Bluetooth Mesh local)."""
DOMAIN = "nordlux_mesh"

CONF_NETKEY = "netkey"
CONF_APPKEY = "appkey"
CONF_IV_INDEX = "iv_index"
CONF_SRC = "source_address"
CONF_PROXIES = "proxies"
CONF_DEVICES = "devices"
# Informations par ampoule, indexées par « 0xNNNN » : source (cloud / ha), mac, beacon, version, pièce.
CONF_META = "meta"
# Assistant « compte Nordlux » : choix de la maison (identifiants enregistrés seulement pour le firmware).
CONF_HOUSE = "house"
# Réseau créé par Home Assistant, sans compte Nordlux : pièces Home Assistant, clés générées localement.
CONF_LOCAL = "local"
# Bridges Nordlux provisionnés par Home Assistant (données de l'entrée) : « 0xNNNN » -> mac, éléments, clé du nœud.
CONF_BRIDGES = "bridges"

# Adresse source propre à Home Assistant (le script PC utilise 0x7F01) : chaque émetteur
# doit avoir sa propre adresse, car l'anti-rejeu des nœuds suit le SEQ par adresse source.
DEFAULT_SRC = 0x7F10
# Déconnexion du proxy après N s d'inactivité (les proxys ESPHome ont peu de connexions), sauf si l'option
# « garder la connexion ouverte » (enregistrée dans les données de l'entrée) est choisie.
IDLE_DISCONNECT_S = 30
# Proxy entendu depuis moins de 30 s : essayé en premier (un proxy débranché reste « visible » ~3 min).
PROXY_FRESH_S = 30
CONF_KEEP_OPEN = "keep_open"
# Commandes émises à moins de BATCH_WINDOW_S d'intervalle (toutes les lampes d'un groupe Home Assistant)
# envoyées ensemble, puis leurs réponses attendues ensemble.
BATCH_WINDOW_S = 0.05
# Attente avant de lire l'état d'une ampoule servie en 825f (après la fin de la transition), et transition au-delà
# de laquelle on n'envoie pas au groupe de la maison.
GROUP_SETTLE_S = 0.6
GROUP_MAX_TRANSITION_S = 2.0
# Renvois d'une commande à une ampoule qui n'a pas répondu (même TID : une copie déjà reçue est ignorée).
# Le relais par l'ampoule proxy perd des messages (issue #1). Les renvois partent en 825f, suivis d'une lecture.
COMMAND_RETRIES = 2
# Nouvelle demande d'état aux ampoules muettes lors d'une lecture.
READ_RETRIES = 1
# Le SEQ est réservé par blocs : on enregistre la borne haute avant de l'atteindre, et on
# repart de cette borne au démarrage, pour ne jamais réutiliser un SEQ après un redémarrage.
SEQ_BLOCK = 64
SEQ_MAX = 0xFFFFFF  # 3 octets ; au-delà, il faut une autre adresse source (ou un nouvel IV index)
# Passage automatique à une autre adresse source de SRC_RANGE quand le compteur atteint ce seuil.
SEQ_SWITCH = SEQ_MAX + 1 - 0x10000
SRC_RANGE = range(0x7F10, 0x8000)
# Lecture de l'état réel des ampoules (Light CTL Get) : intervalle, et délai après le démarrage
# (laisse le temps aux proxys Bluetooth d'être découverts). Chaque lecture ouvre une connexion au proxy.
STATE_POLL_S = 120
FIRST_POLL_DELAY_S = 20
# Alerte (Réparations) après N lectures consécutives sans réponse (ampoule) ou en échec (aucun proxy).
UNRESPONSIVE_AFTER = 3
# Firmware : vérification auprès du compte Nordlux (identifiants enregistrés dans l'entrée).
FIRMWARE_CHECK_HOURS = 24
FIRST_FIRMWARE_CHECK_S = 60
STORAGE_VERSION = 1
