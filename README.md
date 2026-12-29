# ha-nordlux-mesh

Intégration Home Assistant pour piloter **localement**, sans le cloud Nordlux, les ampoules **Nordlux Smart Light** en Bluetooth Mesh (puce Phyplus PHY6222).

## Fonctionnalités

- Une entité `light` par ampoule : marche/arrêt, luminosité (avec transition) et, pour les modèles à blanc réglable, teinte (température de couleur), pour les modèles « Colour » et la STRIP, couleur et effets, pour les autres ampoules PHY6222, effet bougie, réveil et endormissement progressifs, avec relecture périodique de l'état réel. Effets de chaque modèle : [docs/effets.md](docs/effets.md).
- Connexion au réseau mesh via le Bluetooth de Home Assistant : adaptateur local ou **proxy Bluetooth ESPHome** en mode actif.
- Configuration automatique depuis le compte Nordlux (clés, ampoules et proxys), ou nouveau réseau sans compte, créé par Home Assistant.
- Ajout d'une ampoule réinitialisée directement depuis Home Assistant, sans l'app Nordlux, et suppression avec réinitialisation à distance.
- Mise à jour du firmware depuis Home Assistant (entité « Firmware »), y compris pour une ampoule restée bloquée en mode mise à jour.
- Alertes dans Réparations : ampoule qui ne répond plus, aucun proxy Bluetooth disponible, ampoule bloquée en mode mise à jour.
- Aucune dépendance au cloud une fois les clés du réseau connues.

**Testé** sur Candle DIM et E27 SMD (fw 27.3), via un proxy Bluetooth ESPHome, avec ou sans le bridge Nordlux allumé. **Non testé à ce jour** :
- les autres modèles d'ampoule ;
- la couleur et les effets des modèles « Colour » et de la STRIP ;
- l'ajout initial depuis le compte, déroulé de bout en bout ;
- la suppression quand aucun proxy n'est joignable ;
- le bridge ajouté à un réseau sans compte, comme répéteur vers une ampoule hors de portée des autres ;
- un compte à plusieurs maisons.

## Prérequis

1. Home Assistant 2025.2 ou plus récent.
2. **Un accès Bluetooth LE pour Home Assistant, à portée de l'ampoule ou du bridge Nordlux** :
   - soit un adaptateur Bluetooth local, reconnu par l'intégration Bluetooth ;
   - soit, le plus simple, un **ESP32 sous ESPHome configuré en proxy Bluetooth actif** :

     ```yaml
     esphome:
       name: proxy-ble-nordlux

     esp32:
       board: esp32dev
       framework:
         type: esp-idf
       cpu_frequency: 80MHZ     # économie : minimum de l'ESP32 avec Wi-Fi/Bluetooth (240 MHz par défaut)

     wifi:
       ssid: !secret wifi_ssid
       password: !secret wifi_password
       output_power: 13dB       # économie : seulement si le signal est bon (voir ci-dessous)

     api:
       encryption:
         key: !secret api_key

     ota:
       - platform: esphome

     logger:

     esp32_ble_tracker:
       scan_parameters:
         # Économie : écoute 30 ms toutes les 320 ms (~10 %). Sans ces lignes, ESPHome
         # écoute en continu (100 %). Le scan passif suffit : les annonces Mesh Proxy sont connectables.
         interval: 320ms
         window: 30ms
         active: false

     bluetooth_proxy:
       active: true   # indispensable : l'intégration ouvre une connexion GATT
       cache_services: false   # recommandé : les ampoules décalent leur table GATT à chaque connexion
     ```

     **`cache_services: false`** : les ampoules Nordlux décalent leur table Bluetooth (GATT) à chaque connexion. Une table gardée en cache par l'ESP32, ce que fait ESPHome par défaut, est donc toujours périmée. La connexion échoue alors sur « Invalid handle », puis réussit à la deuxième tentative, une fois le cache vidé. Sans cache, l'ESP32 redécouvre la table à chaque connexion, en environ 2 s.

     **Réglages d'économie d'énergie** (testés sur un ESP32 classique, avec une Candle DIM) : sans eux, le proxy écoute le Bluetooth en permanence, processeur à 240 MHz. Ils ne ralentissent pas le pilotage, car les ampoules s'annoncent plusieurs fois par seconde. Pour revenir en arrière :
     - si Home Assistant signale une ampoule « non visible », augmentez `window` (par exemple 60 ms, puis 100 ms) ;
     - si l'ESP32 se déconnecte du Wi-Fi, augmentez `output_power` (15, 17, puis 20 dB) ou supprimez la ligne. Son journal ESPHome indique le signal reçu : vers -70 dBm, ne réduisez plus la puissance ;
     - si les commandes deviennent lentes, passez `cpu_frequency` à 160MHZ.

     `power_save_mode: HIGH` est déconseillé pour un proxy : il économise peu et risque des déconnexions de Home Assistant. Le mode par défaut, `LIGHT`, suffit.
3. **Pour la configuration depuis le compte Nordlux** (recommandée) : l'e-mail et le mot de passe du compte, c'est tout. Les ampoules doivent d'abord avoir été ajoutées dans l'app Nordlux.
4. **Pour un nouveau réseau sans compte** : rien, mais chaque ampoule doit être réinitialisée avant d'être ajoutée depuis Home Assistant.

## Installation via HACS

1. Dans HACS, ouvrez le menu ⋮, puis **Dépôts personnalisés**.
2. Ajoutez `https://github.com/ludovicalchi/ha-nordlux-mesh` avec la catégorie **Intégration**.
3. Installez **Nordlux Smart (Bluetooth Mesh local)**, puis redémarrez Home Assistant.

L'installation manuelle reste possible : copiez `custom_components/nordlux_mesh/` dans le dossier `/config/custom_components/` de Home Assistant.

## Configuration

**Paramètres → Appareils et services → Ajouter une intégration → Nordlux Smart (Bluetooth Mesh local)**, puis choisissez l'une des deux méthodes : depuis le compte Nordlux, ou nouveau réseau sans compte.

### Depuis le compte Nordlux

1. Saisissez l'e-mail et le mot de passe du compte.
2. L'assistant se connecte au cloud **en lecture seule**. Il récupère la NetKey, l'AppKey, l'IV index, les ampoules (nom et adresse unicast) et les nœuds proxy : le bridge d'abord, puis les ampoules.
3. Si le compte a plusieurs maisons, choisissez-en une.
4. Vérifiez la liste des proxys et des ampoules, modifiable, puis validez. Les proxys sont essayés dans l'ordre : le bridge Nordlux, en premier, s'est montré le plus fiable. Un proxy dont aucune annonce n'a été reçue depuis 30 s (débranché par exemple) passe en dernier, et chaque proxy n'a qu'un essai quand il y en a plusieurs. L'adresse source est une adresse unicast **libre**, propre à Home Assistant, différente de celle de l'app (0x2001…) et de tout autre outil.

L'e-mail et le mot de passe sont **enregistrés** dans Home Assistant, non chiffrés comme les identifiants des autres intégrations. Ils resservent, sans nouvelle saisie, pour la mise à jour depuis le compte et pour la vérification quotidienne du firmware. Pour les modifier ou les oublier : Configurer → **Identifiants du compte Nordlux**. Le cloud n'est alors plus utilisé du tout. Le pilotage des ampoules, lui, ne passe jamais par le cloud.

Pour dialoguer avec le cloud, l'intégration utilise les clés d'API codées en dur dans l'app Android Nordlux (v2.6.2). Ces clés sont les mêmes pour tous les utilisateurs et ne donnent accès à aucun compte sans son e-mail et son mot de passe. Si une future version de l'app en change, l'assistant cessera de fonctionner jusqu'à une mise à jour de l'intégration. Le pilotage local, lui, continuera de fonctionner.

**Nouvelle ampoule ajoutée dans l'app** : dans l'intégration, ouvrez **Configurer → Mettre à jour depuis mon compte Nordlux**. Les noms déjà choisis sont conservés. Les identifiants enregistrés sont réutilisés : ils ne sont demandés que s'il n'y en a pas, ou si le compte les refuse. Décochez alors « Enregistrer les identifiants » pour qu'ils ne servent qu'une fois.

### Ajouter une ampoule sans l'app

**Configurer → Ajouter une ampoule Nordlux réinitialisée (sans l'app)**, pour un réseau sans compte. Avec le compte Nordlux, ce choix n'apparaît pas : ajoutez l'ampoule dans l'app, puis **Configurer → Mettre à jour depuis mon compte Nordlux**.

Étapes :

1. Réinitialisez l'ampoule : 3 extinctions/rallumages à 2–4 s d'intervalle. Elle clignote 3 fois.
2. L'intégration liste les ampoules Nordlux en attente de clés, vues par les adaptateurs ou proxys Bluetooth de Home Assistant. Choisissez-la et donnez-lui un nom. Sur un réseau sans compte, choisissez aussi sa pièce Home Assistant.
3. L'intégration lui envoie les clés du réseau et une adresse libre entre 0x7E00 et 0x7EFF, comme le fait l'app Nordlux. Elle attend ensuite que l'ampoule annonce sa nouvelle configuration.
4. L'ampoule est ajoutée à la liste, et à celle des proxys.

Après une réinitialisation, ces ampoules n'utilisent pas le provisioning Bluetooth Mesh standard. Elles rejoignent seules un réseau d'usine, puis l'app leur écrit en clair, sur un service GATT Nordlux, la NetKey, l'AppKey, l'adresse et le groupe de la maison (6 messages). L'intégration reproduit cet échange.

### Supprimer une ampoule

Utilisez le bouton **Supprimer** standard de l'appareil (⋮ sur la page de l'appareil).

L'intégration envoie d'abord à l'ampoule, par le réseau mesh, la réinitialisation que l'app utilise pour les firmwares 18 et plus : message vendeur `E1 11 11 0A 00`. L'ampoule clignote, quitte le réseau, et peut être ajoutée de nouveau, ici ou dans l'app. Il n'est pas nécessaire d'être à portée directe de l'ampoule : n'importe quel proxy du réseau convient.

L'ampoule est ensuite retirée de la liste, et de celle des proxys si elle est identifiée, puis son appareil disparaît. Un appareil peut porter deux adresses, quand une ampoule du compte a été réinitialisée puis rajoutée depuis Home Assistant : la réinitialisation part alors aux deux, et les deux sont retirées.

La suppression fonctionne même si l'ampoule est injoignable :
- **Éteinte ou hors de portée, mais un autre proxy répond** : le message part, mais l'ampoule ne le reçoit pas.
- **Aucun proxy joignable** : la réinitialisation ne peut pas être envoyée. Une notification Home Assistant vous demande alors de réinitialiser l'ampoule à la main (3 extinctions/rallumages).

Dans les deux cas, l'ampoule reste dans le réseau mesh jusqu'à sa réinitialisation.

Une ampoule ajoutée sans l'app **n'apparaît pas dans l'app Nordlux**. Pour la rendre à l'app, réinitialisez-la, puis ajoutez-la normalement depuis l'app.

### Nouveau réseau sans compte

Pour se passer complètement de l'app et du cloud Nordlux. Home Assistant crée les clés d'un nouveau réseau mesh (NetKey et AppKey aléatoires, IV index 0). Il ne reste qu'à choisir un nom et l'adresse source. Le réseau est vide au départ : ajoutez chaque ampoule par **Configurer → Ajouter une ampoule Nordlux réinitialisée**, après l'avoir réinitialisée. Elle quitte alors l'app Nordlux et son ancien réseau.

- **Pièces** : à l'ajout, choisissez la pièce Home Assistant de l'ampoule. Chaque pièce reçoit un numéro de pièce mesh, le même pour toutes ses ampoules, à partir de 2 (0 et 1 valent toute la maison). Ce numéro est donné à l'ampoule avec ses clés, comme le fait l'app, et permet l'envoi au groupe par pièce. Une ampoule sans pièce choisie est en pièce 1, toute la maison. **Changer ensuite l'ampoule de pièce dans Home Assistant** (page de l'appareil) la range dans le numéro de sa nouvelle pièce, comme l'app : Light Lightness Set sans réponse (`824D`, luminosité 101, numéro de pièce dans l'octet delay), vérifié par Light Lightness Get (`824B`), qui rend alors pièce × 256. Sans pièce, ou si sa pièce est supprimée, elle revient en pièce 1. Si l'ampoule ne confirme pas, une notification le signale, et elle garde son ancienne pièce mesh. La pièce tient après une coupure de courant.
- **Pas de mise à jour depuis le compte** : ce choix n'apparaît pas dans le menu Configurer.
- **Firmware** : la version et le modèle viennent des annonces de l'ampoule et des flashages faits depuis Home Assistant. La recherche et le téléchargement des mises à jour passent par le cloud Nordlux : ils ne fonctionnent que si des identifiants sont saisis dans **Configurer → Identifiants du compte Nordlux**. Ce compte ne sert alors qu'au firmware.
- **Ce qu'on perd** : l'app Nordlux et ce qu'elle configure dans les ampoules (télécommandes, capteurs, plannings, scènes). Pour rendre une ampoule à l'app, réinitialisez-la, puis ajoutez-la depuis l'app.

### Bridge Nordlux sur un réseau sans compte

Le bridge Nordlux peut rejoindre un réseau sans compte, comme **proxy et répéteur** : il relaie les messages des ampoules, et Home Assistant se connecte d'abord à lui. Son Wi-Fi et le cloud Nordlux ne sont pas configurés.

**Configurer → Ajouter un bridge Nordlux réinitialisé (proxy et répéteur)** :

1. Le bridge doit être hors de tout réseau mesh, c'est-à-dire en attente de provisioning. Un bridge de l'app se supprime d'abord dans l'app. Le bouton du bridge ne suffit pas : il ne lui a pas retiré ses clés mesh.
2. L'intégration liste les nœuds en attente de provisioning vus par les adaptateurs ou proxys Bluetooth de Home Assistant. Choisissez le bridge et donnez-lui un nom : il l'identifie ensuite dans **Retirer un bridge Nordlux** et dans l'ordre des proxys. Les bridges déjà ajoutés ne sont pas proposés. Home Assistant garde les services annoncés auparavant par un appareil : un bridge déjà dans un réseau peut donc y figurer, et l'ajout échoue alors avec « service de provisioning introuvable ».
3. Le bridge reçoit la NetKey, l'IV index et une adresse libre entre 0x7E00 et 0x7EFF, par le **provisioning Bluetooth Mesh standard** (PB-GATT, sans OOB), comme le fait l'app.
4. L'intégration se connecte ensuite au bridge lui-même, comme l'app, pour activer son proxy GATT et son relais (5 retransmissions espacées de 20 ms), avec la clé du nœud. Elle passe par le réseau mesh si cette connexion échoue. Si le bridge ne confirme pas, il est quand même ajouté, et le journal le signale.
5. Le bridge passe en tête des proxys. Il reste devant les ampoules dans **Connexion au proxy Bluetooth**.

Pour ajouter de nouveau un bridge déjà ajouté, retirez-le d'abord.

**Configurer → Retirer un bridge Nordlux** envoie au bridge la réinitialisation standard Config Node Reset, comme la suppression dans l'app. Le bridge quitte le réseau et attend de nouveau un provisioning, après environ 20 s. Il est ensuite retiré des proxys. S'il ne confirme pas, rien n'est retiré, sauf si « Le retirer même s'il ne répond pas » est coché : il garde alors les clés du réseau.

Le bridge répond aux messages de configuration par un message segmenté d'un seul segment : l'intégration le déchiffre et l'acquitte.

## Fonctionnement

- L'app Nordlux ne pilote pas la lumière avec les commandes mesh standard : Generic OnOff et Light Lightness sont acquittées par l'ampoule, mais sans effet. Elle **détourne Light CTL Set**, et l'intégration envoie exactement les mêmes messages :

  | Action | lightness | température | transition |
  |---|---|---|---|
  | Allumer | 0 | 10000 | 0 |
  | Éteindre | 0 | 15000 | 0 |
  | Luminosité | pourcentage 1–100 | 901 (garder la teinte) | 400 ms |
  | Teinte (app) | 101 (garder la luminosité) | 800 + teinte en %, de 801 à 900 | 400 ms |

  - Écoute de l'app le 14/12/2026 (action `sniff`) : **lightness 101 et température 901 veulent dire « ne pas changer »**. Le curseur de luminosité de l'app envoie 1 à 100 avec la température 901, et son curseur de teinte 101 avec une température de 801 à 900.
  - L'app envoie ses messages sans demander de réponse (Light CTL Set Unacknowledged, `825f`), et chaque réglage de luminosité ou de teinte deux fois. Pour la maison ou une pièce, elle envoie allumer ou éteindre une seule fois, à l'adresse de groupe `0xC000`, avec le numéro de la pièce dans l'octet « delay » du message (1 pour toute la maison). Les curseurs, eux, visent chaque ampoule.
  - Le code de l'app (v2.6.2) le confirme : toutes ses commandes d'éclairage passent « réponse demandée » à `false`, quels que soient le modèle et le firmware, et n'utilisent donc jamais le `825e` (Light CTL Set, avec réponse). Aucune raison n'y est donnée. L'intégration, elle, envoie d'abord le `825e`, car sa réponse confirme la commande plus vite (environ 0,2 s, contre environ 0,8 s pour un `825f` suivi d'une lecture), et garde le `825f` pour les renvois.

- **L'état réel est relu** toutes les 2 minutes, et 20 s après le démarrage, sur une seule connexion au proxy pour toutes les ampoules. Une commande qui arrive pendant cette lecture l'interrompt et part aussitôt ; les ampoules qui n'avaient pas encore répondu seront relues la fois suivante.
  - La lecture utilise la *present lightness* de **Light CTL Status** : la luminosité en %, 0 quand l'ampoule est éteinte.
  - Vérifié sur une Candle DIM : 0 éteinte, la valeur envoyée une fois allumée, et la même valeur après une coupure de courant à l'interrupteur.
  - Les statuts standard Generic OnOff et Light Lightness, eux, ne reflètent pas la lumière.
  - Après une commande, l'affichage change aussitôt, puis la lecture suivante le confirme ou le corrige.
  - Si l'ampoule ne répond pas à une lecture isolée, le dernier état connu est conservé.
  - L'entité s'affiche avec un interrupteur standard.
- **Teinte** : l'ampoule code la teinte de 1 à 100 % (température 801 à 900). L'intégration la convertit linéairement en kelvins sur la plage du modèle (catalogue de l'app, ou attribut `color_temperature_range` du capteur « Origine »), 1 % correspondant à la teinte la plus chaude et 100 % à la plus froide (vérifié le 14/12/2026 sur une E27 SMD : 6500 K demandé depuis Home Assistant → température 900, lumière froide, luminosité inchangée). Le modèle vient de l'ajout de l'ampoule ou de ses annonces Bluetooth.
- **Couleur** (modèles « Colour » du catalogue : A60, E27 Globe 95, GU10, DON Downlight, et la bande STRIP) : couleur RGB et effets intégrés (bougie, cycles de couleurs, réveil et endormissement). La STRIP, bande RGB + blanc fixe (firmware « rgbcw », même gestionnaire d'effets que les modèles « Colour »), a le mode « blanc » de Home Assistant à la place de la teinte : il envoie la teinte 100 %, comme le curseur de l'app à son maximum (non testé en réel). L'intégration envoie les messages constructeur de l'app (société `0x1111`) : `D2` pour la couleur, sur 8 octets, et `D4` pour les effets. Une couleur est suivie d'un « allumer » si l'ampoule était éteinte (une Globe éteinte garde la couleur sans s'allumer), sinon de la luminosité seule, qui garde la couleur : ce message confirme l'envoi. L'état lu ne dit rien de la couleur ni des effets : Home Assistant affiche ceux qu'il a envoyés en dernier, et ne voit pas un changement fait depuis l'app. Une teinte ou une couleur arrête l'effet en cours. Formats et comportements relevés par [dam57950](https://github.com/dam57950) (merci pour ces recherches) sur une E27 Globe 95 Colour, et recoupés avec le code de l'app : cette partie n'a pas été testée avec l'intégration.
- **Effet bougie de la Candle DIM et de l'E27 SMD** : l'app ne propose les effets qu'aux modèles couleur, mais le firmware 27.3 de ces deux ampoules traite l'effet bougie (`D4`, type 3) quand l'ampoule est allumée. Leur entité propose donc l'effet « Candle » : l'ampoule est allumée si besoin, puis scintille jusqu'au retour à « off ». Un changement de luminosité, l'extinction ou une coupure de courant arrêtent aussi l'effet : Home Assistant affiche alors « off » quand il éteint l'ampoule, la lit éteinte ou la voit ne plus répondre. Une ampoule qui ne répond plus pour une autre raison (portée radio) est aussi affichée à « off », même si elle scintille encore. Testé en réel sur les deux modèles. Les autres effets de l'app (cycles de couleurs, respiration) n'ont aucun effet visible sur elles. Le type 7 sert au réveil et à l'endormissement, ci-dessous.
- **Réveil (« Wake-up ») de la Candle DIM et de l'E27 SMD** : une ampoule éteinte s'allume progressivement (message `D4` type 7, valeur 1, qu'aucune fonction de l'app n'envoie). La durée se règle par ampoule avec l'entité **Durée du réveil** (catégorie Contrôles de l'appareil), de 0,5 à 106 min, 0,5 min par défaut ; le firmware monte en N × 25 s, N de 1 à 255, et la durée est arrondie au multiple de 25 s le plus proche. Testé en réel sur les deux modèles avec N = 1 (environ 20 s visibles), et sur l'E27 SMD avec 15 min (montée terminée au bout de 15 min environ) ; durées longues non testées sur la Candle DIM. Le firmware l'ignore si l'ampoule est allumée, ou si une montée est encore en cours. C'est une action ponctuelle : l'effet affiché revient à « off », et l'état lu pendant la montée vaut déjà 100 %.
- **Endormissement (« Sleep ») de la Candle DIM et de l'E27 SMD** : le même message avec la valeur 0 fait passer l'ampoule d'un coup à 30 %, puis l'éteint progressivement en N × 50 s (allumage avant si elle est éteinte). La durée se règle par ampoule avec l'entité **Durée de l'endormissement**, de 1 à 212,5 min, 1 min par défaut, arrondie au multiple de 50 s le plus proche. Le firmware l'ignore pendant une montée. L'état lu vaut 0 % dès le début de la descente. Testé en réel sur les deux modèles avec N = 1 (passage à 30 % puis extinction), et sur l'E27 SMD avec 5 min (extinction au bout de 5 min environ) et avec l'allumage avant ; durées longues et allumage avant non testés sur la Candle DIM.
- **Autres ampoules blanches PHY6222** (E27 DIM, GU10 Plastic, GU10 DIM, GU10 Glass, E14 Candle, E14 Globe, LANDON, E27 A60 Filament, E27 Globe Filament, E27 Giant 95, E27 Decorative, Spot, OJA) : leur firmware 27.3 a le même gestionnaire d'effets que la Candle DIM. Elles proposent donc les mêmes effets « Candle », « Wake-up » et « Sleep », avec les mêmes entités de durée. L'OJA compte des pas de 30 s et 60 s (réveil de 0,5 à 127,5 min, endormissement de 1 à 255 min). Non testé en réel.
- **Réveil et endormissement des modèles « Colour »** : mêmes effets « Wake-up » et « Sleep », mêmes niveaux et mêmes durées que la Candle DIM : montée en N × 25 s, descente en N × 50 s. Le firmware 27.3 de ces modèles divise le nombre de pas par 5, mais sa minuterie de fondu avance toutes les 5 ms au lieu de 1 ms ; la 0.21.0 n'avait vu que la division et affichait des durées cinq fois trop courtes. Mêmes constantes dans les firmwares des quatre modèles « Colour » et de la STRIP ; non testé en réel.
- **Réveil et endormissement en groupe** : avec la même durée sur toutes les ampoules visées, « Wake-up » et « Sleep » partent en un seul message au groupe `0xC000` (voir **Envoi au groupe** plus bas) ; si les durées diffèrent, chaque ampoule reçoit son propre message avec sa durée. Testé en réel sur la Candle DIM et les deux E27 SMD : réveil et endormissement de toute la maison, endormissement d'ampoules éteintes (allumage puis descente, au groupe), durées différentes (chaque ampoule monte à sa vitesse) et réveil limité à une pièce (seules les ampoules de cette pièce réagissent). Une ampoule qui ne répond pas à la première relecture reçoit en plus son propre message ; pendant un endormissement, cet « allumer » peut la ramener un instant à sa teinte précédente (non vérifié). La descente a la couleur imposée par le firmware, qui pilote directement un seul canal de LED, quelle que soit la température en cours : vu en réel sur l'E27 SMD, réglée à 6500 K, qui ne descend pas en blanc froid.
- **Fiche de l'appareil** :
  - **Modèle** : nom du catalogue de l'app, par exemple « Candle DIM », avec son type `nx00626222`.
  - **Firmware et adresse Bluetooth** : lus dans les annonces de l'ampoule, sans connexion, et tenus à jour. Une annonce est reliée à son ampoule par l'adresse mesh qu'elle contient, ou à défaut par l'adresse Bluetooth connue. Les E27 SMD annoncent `0000` à la place de leur adresse mesh. Leur annonce porte bien une version (27.3 sur les deux E27 SMD testées le 14/12/2026), mais l'intégration ne s'y fie pas pour ces ampoules : la version affichée est la plus récente entre celle enregistrée après un flashage depuis Home Assistant et celle du compte Nordlux. L'app Nordlux, elle, lit la version dans l'annonce à l'ajout de l'ampoule, puis ne la relit jamais : elle affiche la version enregistrée dans le compte, qui ne change qu'après une mise à jour du firmware faite depuis l'app (code de l'app v2.6.2).
  - **Pièce Nordlux** : proposée comme zone, pour les ampoules venant du compte.
- **Capteurs de diagnostic** :
  - **Signal Bluetooth** : RSSI, avec le proxy qui reçoit l'ampoule.
  - **Dernière réponse** : heure de la dernière réponse de l'ampoule, à une lecture d'état ou à une commande.
  - **Origine** :
    - « Compte Nordlux » : ampoule connue du cloud lors de la dernière lecture du compte ;
    - « Home Assistant » : ampoule ajoutée sans l'app, par Home Assistant ;
    - « Inconnue » : ampoule ajoutée par l'ancienne saisie manuelle.

    Ses attributs donnent l'adresse mesh, la plage de température de couleur du modèle, et le firmware et la pièce connus à l'enregistrement.

    Pour une ampoule du compte : `nordlux_room` et `nordlux_room_number` (nom et numéro de la pièce). Ils sont lus à l'ajout et à chaque **Mettre à jour depuis mon compte Nordlux** : relancez cette mise à jour après un changement dans l'app, ou pour les voir sur une installation plus ancienne. Le numéro sert à l'envoi au groupe d'une pièce (voir plus bas).
  - **Pièce Nordlux** : pièce de l'ampoule dans l'app, pour les ampoules venant du compte. Si elle change dans l'app, la zone Home Assistant ne suit pas.
- **Mise à jour du firmware** : une entité « Firmware » par ampoule, l'entité de mise à jour standard de Home Assistant.
  - **Vérification** : avec les identifiants du compte enregistrés, à l'ajout depuis le compte, par la mise à jour depuis le compte ou via Configurer → **Identifiants du compte Nordlux**, l'intégration demande au cloud, une fois par jour, la dernière version publiée pour chaque modèle (`getOTAInfo`). Le mot de passe est enregistré dans Home Assistant.
  - **Identifiants refusés** (mot de passe modifié dans l'app, par exemple) : Home Assistant affiche « Nouvelle authentification requise ». On saisit le nouveau mot de passe, et la vérification reprend environ une minute plus tard. Le pilotage des ampoules n'est pas concerné. Une coupure réseau ou un cloud indisponible ne déclenche pas cette demande : seulement un avertissement dans les journaux.
  - **Installation** : le bouton « Installer » affiche une barre de progression et se déroule en 4 étapes.
    1. Téléchargement de l'image, vérifiée par son MD5.
    2. Passage de l'ampoule en mode mise à jour : `01 02` sur le service OTA Phyplus.
    3. Flashage par le proxy Bluetooth, en paquets de 20 octets.
    4. Redémarrage. L'ampoule garde ses clés et son adresse.
  - **Durée** : environ 3 à 4 minutes en direct depuis un PC. Elle peut être plus longue via un proxy ESPHome.
  - **En cas d'échec** : l'ampoule reste en mode mise à jour, éteinte. Relancez l'installation : l'intégration détecte ce mode et reprend le flashage.
  - **Réinstaller la même version** : action `update.install`, avec `version` égale à la version publiée.
- **Commandes** : chaque commande est confirmée par la réponse de l'ampoule (Light CTL Status), qui est l'écho des valeurs envoyées et non l'état réel. Seule la lecture (Light CTL Get) donne l'état réel. Sans confirmation, elle est renvoyée jusqu'à 2 fois avec le même TID : une ampoule qui l'avait déjà reçue n'en tient pas compte. Si la lecture de l'état montre que l'ampoule répond mais n'a pas appliqué la commande, le renvoi suivant prend un nouveau TID : une ampoule a déjà ignoré trois envois du même TID, puis obéi au suivant. Ces renvois partent en `825f`, comme ceux de l'app, et l'état de l'ampoule est lu ensuite : une E27 Decorative en firmware 7 ignore le `825e` et n'obéit qu'au `825f`, sans y répondre (signalé dans l'issue #1 le 17/12/2026). Une ampoule qui n'a jamais répondu au `825e` et confirme ainsi, après un envoi individuel, reçoit ensuite le `825f` dès le premier envoi, jusqu'au prochain rechargement de l'intégration. Les commandes émises ensemble (groupe Home Assistant) sont écrites à la suite, à 50 ms d'intervalle, puis leurs réponses attendues ensemble.
- **Envoi au groupe `0xC000`** : quand une même commande vise toutes les ampoules connues, ou toutes celles d'une même pièce du compte Nordlux (au moins deux), elle part en un seul message au groupe `0xC000`, en `825f` avec le numéro de la pièce, comme l'app. Les ampoules changent alors ensemble, y compris celles qui ignorent le `825e`. Elles ne répondent pas à un message de groupe en `825f` et ne publient pas leur nouvel état : il est lu dès la transition finie, et celles qui n'ont pas appliqué la commande reçoivent ensuite leur propre message. Au-delà de 2 s de transition, l'envoi reste ampoule par ampoule. Si une seule ampoule de la maison ou de la pièce est écartée, l'envoi reste ampoule par ampoule, car elle réagirait aussi au message de groupe. Une ampoule ajoutée depuis Home Assistant est dans la pièce choisie à l'ajout (réseau sans compte), sinon en pièce 1. Ajoutée par une version antérieure, sa pièce est inconnue : elle empêche l'envoi par pièce. Les pièces 0 et 1 (la pièce par défaut de l'app) valent toute la maison. Une couleur ou un effet part aussi au groupe, comme dans l'app : le numéro de la pièce va dans l'octet pièce du message, et la couleur y porte une durée de 2 au lieu de 4. L'état relu ne dit pas si une ampoule a raté une couleur ou un effet envoyé au groupe : elle le garde jusqu'à la commande suivante. Après un changement de pièce dans l'app, relancez **Mettre à jour depuis mon compte Nordlux**. Le journal DEBUG donne la raison quand le groupe n'est pas utilisé (« Pas d'envoi au groupe : … »). Si la raison est l'ancienne adresse d'une ampoule réinitialisée puis rajoutée, une mise à jour depuis le compte Nordlux l'efface.
  - Une seule ampoule est connectée au proxy Bluetooth. Elle relaie les messages aux autres par la radio mesh, et ce relais perd des messages : c'est la raison des renvois.
- **Ampoule injoignable** : après 3 lectures de suite sans réponse, soit environ 6 minutes, une **alerte « … ne répond plus »** apparaît dans Paramètres → Réparations. Elle disparaît à la première réponse, à une lecture ou à une commande.
  - L'entité reste **disponible**, avec son dernier état connu, et son attribut `responding` passe à `false`. Home Assistant n'envoie en effet aucune commande à une entité « Indisponible » : les commandes seraient perdues sans message.
  - Causes possibles : hors tension, hors de portée, ou réinitialisée ou ajoutée ailleurs.
  - Cela vaut aussi quand l'ampoule éteinte était le seul proxy mesh joignable.
  - Le capteur « Dernière réponse » indique depuis quand elle ne répond plus.
- **Alerte (Paramètres → Réparations) « Aucun proxy Bluetooth disponible »** : Home Assistant n'a plus aucun adaptateur ni proxy Bluetooth connectable depuis 3 lectures (proxy ESPHome débranché ou déconnecté). Elle remplace alors les alertes par ampoule. Elle disparaît dès qu'une lecture réussit, et n'est pas conservée au redémarrage.
- **Diagnostic : action `nordlux_mesh.sniff`** (Outils de développement → Actions), reprise du fork [ljndk/nordlux-mesh](https://github.com/ljndk/nordlux-mesh). Pendant la durée choisie (30 s par défaut, 120 s au plus), elle renvoie tous les messages mesh que l'ampoule connectée entend et relaie : source, destination, opcode et paramètres, pour ceux chiffrés avec les clés du réseau.
  - Chaque message porte aussi son **TTL** et son **SEQ**. Un message relayé garde sa source et son SEQ, mais son TTL baisse d'un cran à chaque relais. L'écart avec le TTL d'envoi donne donc le nombre de relais traversés (Home Assistant envoie avec un TTL de 5), et un même couple source + SEQ reçu plusieurs fois montre qu'il est arrivé par plusieurs chemins. Utile pour savoir si le bridge Nordlux relaie.
  - Usage : la lancer, puis piloter les ampoules depuis l'app Nordlux, pour voir à quelle adresse et sous quelle forme l'app envoie ses commandes.
  - Chaque message capté est écrit dans le journal au fil de l'écoute (niveau DEBUG, « Sniff {…} »), et la liste complète à la fin (niveau INFO). Un client qui coupe l'appel avant la fin l'interrompt, et la réponse est alors perdue : avec un client limité à 60 s d'attente (cas d'un client MCP le 14/12/2026), choisir au plus 40 s, ou relire les lignes DEBUG.
  - Les commandes et lectures de Home Assistant attendent la fin de l'écoute. La connexion est ensuite fermée, et la commande suivante rétablit le filtre normal du proxy.
- **Anti-rejeu** : chaque message mesh porte un numéro de séquence qui ne doit jamais être réutilisé pour une même adresse source. L'intégration le réserve par blocs et l'enregistre dans le stockage de Home Assistant. Le prochain numéro reprend toujours au-delà du dernier bloc réservé, y compris après un redémarrage. Une nouvelle installation (intégration supprimée puis réinstallée, ou passage depuis le fork [ljndk/nordlux-mesh](https://github.com/ljndk/nordlux-mesh)) reprend au plus grand compteur laissé dans le stockage par une installation précédente : les ampoules se souviennent du dernier SEQ de chaque adresse source et ignoreraient sinon Home Assistant. Le compteur est tenu par adresse source : une adresse jamais utilisée repart de 1 (ou du compteur d'une installation précédente dont l'adresse n'a pas été enregistrée, comme celle du fork), et revenir à une ancienne adresse reprend son compteur. Le numéro tient sur 3 octets, soit environ 16,7 millions de messages par adresse source (une vingtaine d'années pour 3 ampoules, quelques mois pour une centaine, surtout à cause des relectures d'état). Quand il ne reste plus que 65 536 numéros, l'intégration passe d'elle-même à la première adresse source libre entre 0x7F10 et 0x7FFF : ni une ampoule ni un bridge connus, ni une adresse source déjà utilisée par cette entrée ou par une autre entrée Nordlux. Elle l'enregistre dans les options, se recharge et l'indique dans le journal. Une commande envoyée pendant ce rechargement peut échouer. L'intégration ne connaît pas les adresses des autres outils (l'app, par exemple) : si la nouvelle adresse est déjà prise, choisissez-en une autre dans les options. Si aucune adresse n'est libre, les commandes échouent au bout du compteur avec « Compteur SEQ épuisé pour l'adresse source … ». Passage automatique non testé en réel. Quand le réseau passe à un nouvel IV index (annoncé par la balise réseau du proxy, authentifiée avec la NetKey), le compteur repart de 0 avant la commande suivante, comme dans l'app, si cet IV est plus récent que tous ceux déjà utilisés. L'IV index est enregistré avec le compteur. N'utilisez pas la même adresse source dans un autre outil.
- La connexion au proxy est ouverte à la demande et fermée après 30 s d'inactivité, pour ne pas occuper durablement les connexions limitées d'un proxy ESPHome. La première commande suivante attend alors la connexion, environ 2 s, surtout pour relire la table Bluetooth de l'ampoule. Pour que les commandes partent tout de suite : Configurer → **Connexion au proxy Bluetooth** → « Garder la connexion ouverte ». La connexion occupe alors en permanence une des connexions du proxy (3 par défaut sur un proxy ESPHome), et l'ampoule par laquelle elle passe peut ne plus accepter celle du téléphone, qui passe alors par une autre ampoule. Si elle ne relaie plus rien, une commande ou une lecture sans aucune réponse la rouvre. Le même écran donne l'**ordre des proxys** : la liste des ampoules par leur nom, à réordonner en les glissant (Home Assistant 2025.8 ou plus récent). Mettez en premier celle que votre adaptateur ou proxy Bluetooth reçoit le mieux. Retirer une ampoule de la liste l'écarte des proxys ; l'ajouter en fait un proxy. Les nœuds sans ampoule, comme le bridge Nordlux, restent toujours en tête. C'est le seul moyen de changer cet ordre sur un réseau sans compte, où les proxys sont ajoutés dans l'ordre des ampoules.
- À l'ouverture, l'intégration attend que le proxy confirme son filtre d'adresses, au plus 1,5 s, au lieu d'attentes fixes (1,5 s jusqu'à la 0.13.0).
- Le bridge Nordlux peut rester allumé : il n'annule pas les commandes locales.
- Une ampoule retirée de la liste, ou dont l'adresse a changé, disparaît aussi des appareils au rechargement de l'intégration. Son appareil peut également être supprimé à la main.

## Avertissement

Projet personnel, non affilié à Nordlux ni à Yankon. À utiliser à vos risques.
