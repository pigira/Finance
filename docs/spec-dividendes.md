# Pécule : dividendes (historique + planning)

Spec amendée après trois tours de questions (28 décisions, Q1 à Q28) le 25/12/2026. Elle remplace la version initiale. Vocabulaire : `GLOSSARY.md`. Calcul des gains : `docs/adr/0002-income-counts-in-gains-not-contributions.md`.

## Contraintes

- Travailler uniquement avec les données fictives de `fixtures/`. Ne jamais lire ni modifier `data/portfolio.db`.
- Toute migration préserve les données existantes et est précédée d'une sauvegarde (`init_db` la fait et la vérifie déjà).
- Exclu : fiscalité, ligne de liquidités, frais de tenue de compte (Q3), saisie manuelle et modification d'un revenu (Q13), import de transactions dans l'interface (Q15).

## Modèle de données

### `cash_movements` : revenus réellement encaissés (source : courtier)

| Champ | Contenu |
|---|---|
| envelope_id | compte |
| asset_id (nullable) | titre ; vide pour les intérêts ou un titre non reconnu |
| isin (nullable), title | tels que lus dans le fichier (Q17) |
| lot_id (nullable) | lot lié à un `dividende_reinvesti` |
| lot_created | vrai si l'import a créé ce lot, faux s'il a été rattaché (Q22) |
| type | dividende, interet, indemnite, dividende_reinvesti |
| pay_date | date de paiement |
| gross, withholding, net, currency | devise d'origine ; withholding négatif = remboursement |
| fx_rate, fx_source | taux BCE à la date de paiement, vides en EUR, comme pour les lots |
| source, created_at | fichier d'origine, date d'import |

### `dividend_events` : ce que Yahoo publie, rien d'autre (Q16)

| Champ | Contenu |
|---|---|
| asset_id, ex_date | clé unique |
| pay_date (nullable) | si connue |
| amount_per_share (nullable) | vide pour une annonce sans montant (Q8) |
| currency | devise donnée par le fournisseur ; avec Yahoo, la devise de cotation |
| fetched_at | date de lecture |

Les projections, les quantités, les rapprochements et les statuts sont recalculés à chaque lecture, jamais stockés. Il n'y a pas de colonne `status`.

## Import CSV

- Format : séparateur `;`, point décimal, dates ISO, UTF-8. Colonnes : date_paiement, compte, type, titre, isin, devise, brut, retenue, net, parts_reinvesties, valeur_liquidative, source.
- **Compte** : sur le nom. S'il est inconnu, on le choisit une fois par nom parmi les comptes existants (Q19).
- **Titre** (Q10) : l'actif de cet ISIN détenu dans ce compte. S'il en reste plusieurs, choix dans l'aperçu. ISIN inconnu : revenu importé sans titre, avec un avertissement, sauf un réinvesti, bloqué. Un achat de cet ISIN saisi plus tard dans ce compte rattache le revenu (Q17).
- **Clé** : (compte, date, type, ISIN ou à défaut titre, devise, net). On compare le nombre d'exemplaires : n dans le fichier et m en base donnent n − m nouvelles lignes, au minimum 0 (Q11).
- **Doublons dans le fichier** : signalés, avec une case à cocher, décochée par défaut (Q11).
- **Lignes invalides** (Q19) : date illisible ou future, type inconnu, ou |brut − retenue − net| > 0,01. La ligne est exclue avec sa raison, les autres restent importables. Brut et retenue vides : brut = net.
- **Net négatif** (Q20) : accepté comme annulation, sauf pour un réinvesti.
- **Taux BCE introuvable** : l'import entier est refusé, avec un message.
- L'aperçu n'écrit rien en base : seule la validation enregistre.

### Réinvesti (Q2, Q21, Q22)

- Crée un lot d'origine `drip` : quantité = parts, prix = valeur liquidative, convertie au taux BCE du jour si la devise diffère de celle du titre. Bloqué si les parts ou la valeur manquent. Avertissement si parts × valeur s'écarte du net de plus de 1 %.
- Si un lot DRIP non lié existe à ± 7 jours et ± 1 % de quantité, l'aperçu propose de le rattacher au lieu d'en créer un.
- Un lot lié est en lecture seule, avec un lien vers son revenu. Exception : quantité et prix, à coût total constant, pour corriger un split.

### Après l'import

- Section « Revenus » à côté de « Ventes », sur le tableau de bord (selon la sélection) et sur la fiche (Q12).
- Suppression ligne par ligne (Q13). Pour un réinvesti : le lot créé par l'import est supprimé, sauf si une vente en dépend (suppression refusée) ; un lot rattaché est seulement détaché.
- Export CSV des revenus au format de l'import.
- Un compte qui contient des revenus ne peut pas être supprimé. Un compte avec revenus mais sans transaction apparaît dans la barre à 0,00 €, sans courbe (Q27).

## Gains (Q1, Q2, Q18)

- Les nets, convertis en EUR au taux de la date de paiement, comptent dans « Gain total », « Performance totale », le gain et la performance de période, à la date de paiement.
- « Versements » n'augmente ni ne baisse avec un revenu. Seuls les lots liés à un revenu en sortent ; un lot DRIP saisi à la main continue d'y compter.
- Les plus-values latente et réalisée restent hors dividendes.
- L'infobulle de la courbe indique « dont revenus ». Le chiffre clé indique « dont X € sans titre » quand il y en a.

## Yahoo

- **Historique** : `Ticker.dividends`. Les montants sont ajustés des splits et conservés tels quels, réécrits à chaque rafraîchissement. Ils s'accordent avec des lots corrigés à la main après un split, ce que le README doit expliquer (Q4).
- **Annonces** : `Ticker.calendar` donne une date de détachement, parfois de paiement, jamais de montant, et rien pour les ETF testés. Une date passée est ignorée (Q8).
- **Rafraîchissement** (Q9) : le job existant, `python -m app.refresh`, et une mise à jour en arrière-plan à l'ouverture de `/dividendes` si les données ont plus de 24 h. Concerne les titres détenus et ceux vendus depuis moins de 12 mois. L'écran lit la base, jamais Yahoo en direct.
- Yahoo ne crée jamais de `cash_movements`. Un titre sans donnée Yahoo n'a rien d'attendu, sans erreur.

## Attendu

- **Projection** : chaque détachement des 12 derniers mois, décalé d'un an, statut `estime`. Un détachement réel ou annoncé remplace **une seule** projection, la plus proche à ± 30 jours (Q25). Pour que chaque détachement récent consomme la sienne, on projette aussi l'année précédente, puis on ne garde que les 12 mois à venir.
- **Annonce** : statut `confirme`, c'est-à-dire date confirmée. Sans montant publié, celui de la projection remplacée, sinon le dernier versé, affiché comme estimé (Q8).
- **Quantité** : détenue la veille du détachement. Quantité nulle : ligne absente.
- **Assurance-vie** : aucune règle spéciale (Q5).
- **Dividende exceptionnel** : projeté comme les autres (Q26).
- **Rapprochement** (Q6) : un `dividende` ou `dividende_reinvesti` solde un seul événement, le détachement précédent le plus proche, même compte et même titre, jusqu'à 120 jours. Une `indemnite` ne solde rien (Q14). Si les paiements d'un événement s'annulent, il n'est plus soldé (Q20).
- **En attente** (Q7) : détachements passés non soldés des 12 derniers mois, postérieurs au premier revenu importé dans ce compte. Statut `attendu`, puis `attendu_non_recu` après 60 jours.

## Écran `/dividendes`

- Indicateurs : reçu depuis le 1er janvier (net), reçu au total (net), attendu sur 12 mois (brut), rendement sur coût = attendu 12 mois / coût en EUR des positions ouvertes qui ont au moins une ligne au planning.
- Planning 12 mois, groupé par mois : titre, compte, détachement, paiement si connu, montant par action, quantité, montant brut en EUR au taux du jour, statut.
- « En attente » : même contenu, avec son propre total, non compris dans l'attendu.
- Historique : filtres compte, année, titre ; graphique annuel empilé par compte, soumis aux mêmes filtres.
- Mode privé : montants et quantités masqués ; montant par action, dates et pourcentages visibles.

## Base de démo (Q15, Q28)

- Un script crée `data/demo_dividendes.db` à partir de `comptes_demo.csv` et `transactions_demo.csv`.
- Un fournisseur de démo lit `yahoo_demo.json` : cours, événements, et taux fixe de 1,20 USD pour 1 EUR à toute date.
- Un réglage réservé à la démo fige la date au 30/06/2026.

## Tests

Aucun appel réseau, date figée au 30/06/2026.

| Contrôle | Attendu |
|---|---|
| Lignes importées, puis réimport | 17, puis 0 nouvelle |
| Reçu total / reçu en 2026 | 225,62 / 29,62 EUR |
| Attendu sur 12 mois (10 lignes) | 210,53 EUR brut |
| En attente | 3, soit 139,33 EUR, dont 1 non reçu (Sanofi, quantité 10 et non 15) |
| ASML, vendu avant détachement | absent du planning |
| `dividendes_demo_doublon.csv` | 1 doublon signalé |
| Versements | 12 616,67 EUR |
| Gain total sans / avec revenus | 250,00 / 475,62 EUR |
| Performance totale | 3,39 % |
| Rendement sur coût | 2,37 % |
| `projection_mensuelle.json` | 12 détachements, avec ou sans annonce |

Détail : `fixtures/attendu.json`.

## Livraisons

1. Migration, import, section « Revenus », suppression, export, base de démo.
2. Revenus dans les gains et la courbe.
3. Données Yahoo, projection, rapprochement, rafraîchissement.
4. Écran `/dividendes`.

Entre 1 et 2, un lot réinvesti compte encore dans les Versements, comme un lot DRIP saisi aujourd'hui : aucun gain n'est faux entre-temps, il est seulement « hors dividendes ».

## Précisions ajoutées à la rédaction (à relire)

Points de détail non discutés pendant les questions :

- « Performance totale » : les lots liés sortent aussi du dénominateur, pour suivre les Versements.
- Fichier sans les colonnes attendues ou non UTF-8 : refusé en entier.
- Un détachement daté d'aujourd'hui est déjà passé : il va dans « En attente », pas au planning.
- Une annonce future que Yahoo ne publie plus est retirée au rafraîchissement suivant.
- Un titre coté en pence a ses dividendes convertis en livres, comme ses cours.
