# Effets des ampoules Nordlux Smart Light

Effets lumineux traités par le firmware de chaque ampoule, d'après l'analyse de leur firmware et de l'app Nordlux, et ce que l'intégration en propose.

## Les effets (message constructeur `D4`)

Format, comme l'app : `D4 11 11 [type, pièce, uv bas, uv haut, valeur, …]` (société `0x1111`).

| Type | Effet | Valeur |
|---|---|---|
| 1 | couleur prise sur détection de mouvement | uv du capteur, luminosité, R, V, B |
| 2 | couleur prise selon la lumière du jour | idem |
| 3 | bougie (scintillement) | 1 = marche, 0 = arrêt |
| 4 | cycle de couleurs | masque des couleurs du cycle (l'app propose 255, 192, 96, 48, 24, 12, 6, 3) |
| 5 | mémoire de couleur | 1 = marche, 0 = arrêt |
| 6 | respiration | marche/arrêt, puis durée |
| 7 | montée progressive (réveil) ou descente progressive (endormissement), envoyé par aucune fonction de l'app | 1 = montée (ampoule éteinte seulement), 0 = descente (ampoule allumée seulement), puis durée N (1 à 255) |

Les types 1 et 2 règlent la réaction à un capteur : ce ne sont pas des effets qu'on lance.

Type 7 : la montée part d'environ 1 % et finit à 50 % sur chacun des deux canaux de LED ; la descente passe d'un coup à 30 % sur un seul canal, puis va à 0. La couleur est imposée par le firmware, quelle que soit la température réglée avant.

## Par ampoule

### PHY6222, ampoules blanches

| Modèle | Type | Effets du firmware | Pas de durée du type 7 (montée / descente) | Proposés par l'intégration | Testé en réel |
|---|---|---|---|---|---|
| Candle DIM | `nx00626222` | 3, 7 | 25 s / 50 s | bougie, réveil, endormissement | oui |
| E27 SMD | `nx00566222` | 3, 7 | 25 s / 50 s | bougie, réveil, endormissement | oui |
| E27 DIM | `nx00576222` | 3, 7 | 25 s / 50 s | bougie, réveil, endormissement | non |
| GU10 Plastic | `nx00586222` | 3, 7 | 25 s / 50 s | bougie, réveil, endormissement | non |
| GU10 DIM | `nx00596222` | 3, 7 | 25 s / 50 s | bougie, réveil, endormissement | non |
| GU10 Glass | `nx00606222` | 3, 7 | 25 s / 50 s | bougie, réveil, endormissement | non |
| E14 Candle | `nx00616222` | 3, 7 | 25 s / 50 s | bougie, réveil, endormissement | non |
| E14 Globe | `nx00636222` | 3, 7 | 25 s / 50 s | bougie, réveil, endormissement | non |
| LANDON | `nx00646222` | 3, 7 | 25 s / 50 s | bougie, réveil, endormissement | non |
| E27 A60 Filament | `nx00656222` | 3, 7 | 25 s / 50 s | bougie, réveil, endormissement | non |
| E27 Globe Filament | `nx00666222` | 3, 7 | 25 s / 50 s | bougie, réveil, endormissement | non |
| E27 Giant 95 | `nx00676222` | 3, 7 | 25 s / 50 s | bougie, réveil, endormissement | non |
| E27 Decorative | `nx00686222` | 3, 7 | 25 s / 50 s | bougie, réveil, endormissement | non |
| Spot | `nx00696222` | 3, 7 | 25 s / 50 s | bougie, réveil, endormissement | non |
| OJA | `nx00756222` | 3, 7 | **30 s / 60 s** | bougie, réveil, endormissement | non |

Le firmware de tous ces modèles traite les effets comme celui de la Candle DIM. Les types 1, 2, 4, 5 et 6 sont ignorés : le cycle de couleurs et la respiration, essayés sur la Candle DIM et l'E27 SMD, n'ont aucun effet visible.

### PHY6222, ampoules couleur

| Modèle | Type | Effets du firmware | Pas de durée du type 7 | Proposés par l'intégration | Testé en réel |
|---|---|---|---|---|---|
| A60 Colour | `nx00706222` | 1, 2, 3, 4, 7 | 25 s / 50 s | bougie, arc-en-ciel + 7 cycles, réveil, endormissement | non |
| E27 Globe 95 Colour | `nx00716222` | 1, 2, 3, 4, 7 | 25 s / 50 s | idem | bougie, arc-en-ciel et rouge-orange vus en réel par [dam57950](https://github.com/dam57950), pas avec l'intégration |
| GU10 Colour | `nx00726222` | 1, 2, 3, 4, 7 | 25 s / 50 s | idem | non |
| DON Downlight Colour | `nx00736222` | 1, 2, 3, 4, 7 | 25 s / 50 s | idem | non |
| STRIP | `nx00746222` | 1, 2, 3, 4, 7 | 25 s / 50 s | couleur, mode « blanc », bougie, arc-en-ciel + 7 cycles, réveil, endormissement | non |

Le firmware couleur divise le nombre de pas du type 7 par 5, mais sa minuterie de fondu avance toutes les 5 ms, au lieu de 1 ms sur les ampoules blanches : les durées sont les mêmes. Il en va de même pour la durée de transition du message `D2` : la durée réelle vaut le cinquième de la valeur envoyée (400 ms envoyées, environ 80 ms de fondu). Non testé en réel.

Les types 5 et 6 sont ignorés. Le type 4 accepte n'importe quel masque de 1 à 255 ; l'intégration propose les 8 de l'app.

La STRIP est une bande RGB + blanc fixe à 2700 K. N'ayant pas de teinte réglable, elle a le mode « blanc » de Home Assistant, qui envoie la teinte 100 %, comme le curseur de l'app à son maximum (non testé en réel).

### Autres plateformes

| Modèle | Type | Effets du firmware | Proposés par l'intégration |
|---|---|---|---|
| E27 Globe (Airoha 1611) | `nx00391611` | aucun (messages constructeur `C1` et `C2` seulement) | aucun |
| E27 SMD (Airoha 1611) | `nx00321611` | aucun (messages constructeur `C1` et `C2` seulement) | aucun |
| Ava (Silicon Labs) | `nx0015bg13` | aucun (pas de message `D4`) | aucun |
| HARLOW 60 RGB (Silicon Labs) | `nx0049bg21` | inconnu | — |
| E27 Colour (Airoha 1611) | `nx00201611` | inconnu | — |

## Autres messages constructeur (pas des effets)

| Message | Modèles | Rôle |
|---|---|---|
| `C2` | PHY6222, Airoha, Ava | lumière liée : `[commande, masque de groupe sur 2 octets]` ; 1 = allume et ajoute les groupes, 2 = les retire et éteint s'il n'en reste aucun |
| `D3` | PHY6222 | lecture de l'effet en cours |
| `E1` / `E2` | PHY6222 | réglages et lectures : liens avec capteurs et télécommandes, identité de l'ampoule |
| `D1` | PHY6222 couleur, LANDON, STRIP | lecture de la couleur en cours (R, V, B) |
| `D2` | PHY6222 couleur, STRIP | réglage de la couleur |
| `C5` | LANDON | d'après l'app, réglage d'un second éclairage (« double anneau ») ; non analysé |

L'intégration n'utilise que `D2` et `D4`.

## Limites

- Seules la Candle DIM et l'E27 SMD ont été essayées en réel avec l'intégration ; le reste vient de l'analyse du code.
- Modèles couleur et STRIP : comparés sur le début du traitement des effets et sur les constantes de durée.
