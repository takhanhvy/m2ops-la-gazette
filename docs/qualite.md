# Qualité des données : nettoyage, règles d'exclusion, contrôles

Entre les items bruts (`articles_bruts`, tout ce que les flux donnent) et la gazette, il y a le tri. Ce document dit **ce qu'on écarte, pourquoi, et comment on vérifie que les données restent saines**. Le code est dans `src/gazette/` : `normalisation.py`, `regles.toml` + `regles.py`, `nettoyage.py`, `controles.py`, `rapport.py`.

À chaque passage du DAG `collecte` (toutes les 30 min) :

```
collecter >> nettoyer >> controler >> rapport
```

1. **nettoyer** : chaque item brut pas encore traité est normalisé, puis jugé par les règles. Il va soit dans `articles_propres`, soit dans `rejets` avec l'identifiant de la règle qui l'a écarté.
2. **controler** : des faits sont vérifiés sur les vraies données, publiés en métriques, et une alerte part sur Discord si l'un devient faux.
3. **rapport** : `rapports/qualite-AAAA-MM-JJ.md` (et `.json`) est réécrit pour la journée.

## 1. Normalisation

Une fonction pure par transformation (`src/gazette/normalisation.py`), chacune testée dans `tests/test_normalisation.py`. « Pure » : le résultat ne dépend que de l'entrée, sans base ni réseau, donc facile à tester.

| Fonction | Ce qu'elle fait | Exemple |
|---|---|---|
| `reparer_encodage` | défait le double encodage UTF-8 lu comme du Windows-1252 | `Ã©tÃ©` → `été` |
| `decoder_entites` | décode les entités HTML, deux fois (certains flux encodent deux fois) | `&amp;eacute;` → `é` |
| `retirer_html` | retire les balises et le contenu des `<script>` | `<p>d<b>é</b>but</p>` → `début` |
| `normaliser_espaces` | espaces insécables, tabulations, caractères invisibles → une espace | |
| `borner` | extrait limité à **300 caractères**, coupé à la fin d'un mot, avec « … » | |
| `en_utc` | toute date ramenée en UTC | `10:00+01:00` → `09:00Z` |
| `retirer_prefixe_rubrique`, `cle_titre` | forme de comparaison du titre : sans préfixe (« Consommation. »), minuscules, sans accents ni ponctuation | `Guerre en Ukraine. Macron…` → `macron …` |
| `chemin_lien`, `date_du_lien` | le chemin d'URL sans domaine ; la date écrite dans l'URL | |

L'extrait est borné à 300 caractères pour rester une **courte citation** (conformité, voir `docs/donnees.md`).

## 2. Règles d'exclusion

Les règles sont écrites dans un fichier de configuration lisible, [`src/gazette/regles.toml`](../src/gazette/regles.toml) : des expressions régulières, des listes de mots, des seuils. Il n'y a pas de modèle (le regroupement sémantique, c'est au TD 5). Chaque règle a un identifiant `Rnn_nom` : c'est lui qui est enregistré dans `rejets.regle` et compté par le rapport.

- Les règles sont essayées **dans l'ordre**, et la première qui s'applique gagne. Les doublons sont testés en dernier : une publi publiée deux fois compte comme publi, sa vraie raison.
- `gazette regles` affiche le tableau ci-dessous à partir du fichier. Un test (`test_toutes_les_regles_sont_documentees`) échoue si une règle manque ici.
- **Modifier une règle** : changer `regles.toml`, ajouter un cas dans `tests/test_regles.py` (un cas écarté et un cas gardé), puis lancer `bash bin/test`. Changer aussi `version` en tête du fichier : elle est notée dans `nettoyages.version_regles` à chaque passage.

| Id | Ce qu'elle écarte | Pourquoi | Exemple réel |
|---|---|---|---|
| `R01_titre_invalide` | Titre vide, de moins de 3 mots, ou gabarit non rempli par le site | Rien à afficher ni à regrouper ; un gabarit cassé est un bug du flux, pas un article | Le Progrès : « Vidéo. $content.TitleNoTags » |
| `R02_encodage` | Encodage cassé qui reste après réparation (Ã©, â€™, caractère �) | Texte illisible dans la gazette, et faux voisins pour le regroupement par thèmes | « Le prÃ©sident Ã  Paris » quand la réparation automatique échoue |
| `R03_date_future` | Date de publication, ou date écrite dans le lien, dans le futur | Contenu programmé à l'avance ou date fausse : l'édition du jour ne doit pas le montrer | Le Progrès : lien daté /2027/01/31/ collecté le 16 décembre 2026 |
| `R04_publi` | Publi-reportages, contenus partenaires ou sponsorisés | Publicité déguisée : pas d'information, et on n'a pas à la republier | Libération /forums/ : « Un Institut pour une Terre habitable… » (événement partenaire) |
| `R05_horoscope_rituel` | Rubriques rituelles du jour : horoscope, astrologie, commentaire de l'Évangile, saint du jour | Contenu de service qui revient chaque jour, sans fait d'actualité | La Croix : « Un bouleversement radical du Royaume. Commentaire de l'Évangile du mercredi 16 décembre » |
| `R06_programme_tv` | Programmes TV, téléréalité, divertissement télévisé | Agenda de chaînes et promotion d'émissions : pas d'actualité à résumer | La Dépêche : « Prodiges 2026 : … à partir de ce mardi soir sur France 2 » |
| `R07_jeux_concours` | Jeux, concours, tirages et résultats de loterie, mots croisés, quiz | Animation commerciale ou ludique, pas de l'information | « Jeu-concours : gagnez deux places pour… », « Résultats du Loto du mercredi » |
| `R08_appel_lecteurs` | Appels à témoignages, sondages et questions posées aux lecteurs | Aucun fait rapporté : c'est la rédaction qui pose une question (un « appel à témoins » de la gendarmerie, lui, est une information et reste) | La Dépêche : « APPEL À TÉMOIGNAGES : Vous avez déjà été victime d'un accident avec un sanglier, racontez-nous » |
| `R09_conso_lifestyle` | Guides d'achat, bons plans, voyages, lifestyle et sélections commerciales | Contenu de service quasi commercial et intemporel, hors actualité | Le Figaro /voyages/ : « Ski en janvier : 10 beaux hôtels des Alpes à réserver… » |
| `R10_agenda_recap` | Récapitulatifs et agendas : l'actu du matin, résumé ou bilan du jour, sorties cinéma | Reprend des sujets déjà présents ailleurs : ferait des doublons dans les thèmes | Libération : « Déclaration finale du G20… L'actu de ce mercredi 16 décembre au matin » |
| `R11_galerie` | Galeries photo et diaporamas sans texte exploitable | Pas de texte à résumer ni à regrouper | Sud Ouest : « Le château de Puymartin… sous toutes les coutures en images » (résumé « PORTFOLIO - ») |
| `R12_question_sans_resume` | Titre en forme de question et résumé vide (sondage lecteurs) | Un sondage n'a rien à résumer ; un résumé vide seul est gardé (rare, Le Figaro) | Le Figaro : « Le RN doit-il assister à l'hommage national à Ginette Kolinka ? » (résumé vide) |
| `R13_doublon_exact` | Même article déjà gardé : même chemin de lien sur un autre domaine, ou même titre normalisé | Les titres d'un même groupe (EBRA) et les reprises de dépêches publient le même texte | L'Est Républicain et Le Progrès : /societe/2026/12/16/hemorragies-aux-yeux… sur les deux domaines |
| `R14_doublon_proche` | Titre presque identique à un article déjà gardé (indice de Jaccard sur les mots ≥ seuil) | Dépêche d'agence reprise par plusieurs titres avec deux ou trois mots changés | Le Monde / Sud Ouest : « Le militant d'extrême droite britannique Tommy Robinson condamné à un an de prison… » |

### Le dédoublonnage approximatif

Deux règles s'occupent des doublons. Elles comparent chaque article aux articles gardés **depuis 72 h** et aux articles gardés plus tôt dans le même passage. Le premier arrivé est gardé ; le suivant est rejeté, avec `rejets.doublon_de` = l'id de l'article gardé. Ainsi on sait toujours *combien de titres ont repris le même texte*, une information utile au TD 5.

- `R13_doublon_exact` : même chemin d'URL sur un autre domaine (le groupe EBRA publie le même article sur estrepublicain.fr et leprogres.fr), ou même `titre_cle`.
- `R14_doublon_proche` : l'**indice de Jaccard** sur les mots des deux titres normalisés. C'est le nombre de mots communs divisé par le nombre de mots distincts des deux titres réunis : 1 si les titres sont identiques, 0 s'ils n'ont aucun mot en commun. Par exemple, 12 mots dont 10 en commun et 2 changés donnent 10/14 = 0,71.

**Seuil : 0,7, sur des titres d'au moins 5 mots.** Il a été choisi sur les 435 items du 16 décembre :

| Jaccard | Paire réelle | Verdict |
|---|---|---|
| 0,92 | Figaro « EN DIRECT - Présidentielle 2027 : Teddy Riner reprend sa campagne à Toulouse… » / Sud Ouest « Présidentielle : Teddy Riner reprend sa campagne à Toulouse… » | doublon (même dépêche) |
| 0,86 | Le Monde / Sud Ouest « Le militant d'extrême droite britannique Tommy Robinson condamné… » | doublon |
| 0,71 | La Dépêche / Sud Ouest « Présidentielle 2027 : Marine Le Pen (se dit) prête à faire campagne avec un boulet… » | doublon |
| 0,68 | Le Monde « Affaire Patrick Bruel : la cour d'appel… demande aux juges… » / « … demande l'instruction… » | gardé : même affaire, autre rédaction |
| 0,62 | « Affaire Patrick Bruel : la cour d'appel… écarte la prescription » / « … demande l'instruction des plaintes » | gardé : deux informations différentes |
| 0,50 | « Le projet de loi sur la cybersécurité adopté définitivement… » / « Parlement : le projet de loi… définitivement adopté » | gardé : même sujet, ce sera un **thème** au TD 5 |

En dessous de 0,7, ce sont des articles différents sur le même sujet. Les regrouper, c'est le travail du TD 5, pas du nettoyage.

## 3. Premier passage sur les vraies données

Le 16 décembre 2026, sur les 435 items collectés depuis le 15 décembre (8 sources) : **389 gardés, 46 rejetés (11 %)**.

| Règle | Rejets | | Source | Taux de rejet | Règle la plus active |
|---|---:|---|---|---:|---|
| `R13_doublon_exact` | 11 | | L'Est Républicain | 32 % | `R13_doublon_exact` |
| `R09_conso_lifestyle` | 9 | | Le Progrès | 31 % | `R13_doublon_exact` |
| `R04_publi` | 5 | | Libération | 17 % | `R04_publi` |
| `R10_agenda_recap` | 5 | | Le Figaro | 11 % | `R09_conso_lifestyle` |
| `R01_titre_invalide` | 4 | | La Croix | 7 % | `R10_agenda_recap` |
| `R14_doublon_proche` | 4 | | La Dépêche du Midi | 5 % | `R06_programme_tv` |
| `R06_programme_tv` | 3 | | Sud Ouest | 5 % | `R11_galerie` |
| les 5 autres | 1 chacune | | Le Monde | 1 % | `R14_doublon_proche` |

Lecture : le taux élevé d'EBRA (L'Est Républicain, Le Progrès) vient des doublons entre les deux titres du groupe, pas d'une règle trop gourmande. Deux règles ont été resserrées après ce premier essai : `R04_publi` attrapait `/publicite-en-ligne-…` (un vrai article du Monde sur Meta), et `R08_appel_lecteurs` attrapait les « appels à témoins » de la gendarmerie, qui sont des informations.

## 4. Contrôles de qualité

Les tests de la CI vérifient le **code** des règles sur des exemples fixes. Les contrôles vérifient des **faits sur les vraies données**, après chaque passage, dans l'exploitation (tâche Airflow `controler`, `src/gazette/controles.py`).

| Contrôle | Le fait vérifié | Seuil |
|---|---|---|
| `aucune_date_future` | aucun article propre n'a une date de publication dans le futur (tolérance 2 h) | = 0 |
| `aucun_titre_vide` | aucun article propre n'a un titre vide | = 0 |
| `aucun_doublon_de_lien` | aucun lien n'apparaît deux fois dans `articles_propres` | = 0 |
| `extrait_borne` | aucun extrait ne dépasse 300 caractères | ≤ 300 |
| `tout_brut_traite` | chaque item brut de plus d'une heure est soit gardé, soit rejeté (rien ne se perd) | = 0 |
| `taux_rejet_max_par_source` | sur 24 h, aucune source (≥ 10 items) n'a plus de 80 % de rejets ; sinon une règle est trop gourmande ou le flux a changé | ≤ 0,8 (`GAZETTE_SEUIL_TAUX_REJET`) |
| `volume_24h` | au moins 30 articles propres sur 24 h | ≥ 30 |
| `fraicheur_collecte_h` | une collecte a réussi il y a moins de 2 h | ≤ 2 h |

**Outil : des assertions maison en SQL, plutôt que Great Expectations ou Soda.** Nous avons huit faits, et chacun s'écrit en une requête SQL qui renvoie un nombre, comparé à un seuil. Great Expectations ajouterait une grosse dépendance (des dizaines de paquets) à faire cohabiter avec Airflow, et une configuration à part à apprendre, pour un gain faible à cette échelle. Nos contrôles se lisent, se testent (`tests/test_nettoyage.py`, `tests/test_controles.py`) et vivent avec le reste du code. On changera d'outil si le nombre de contrôles explose.

À chaque passage :
- **historique** : chaque résultat est ajouté dans la table `controles` (valeur, seuil, ok, détail) ;
- **métriques** : `metriques/qualite.prom`, au format texte de Prometheus (`gazette_qualite_controle_ok{controle="…"}`, `gazette_qualite_controle_valeur`, `gazette_nettoyage_rejets_24h{regle="…"}`, gardés et rejetés par source). Au TD 8, Prometheus le lira avec le *textfile collector* de node_exporter ;
- **alerte** : un message sur le salon Discord de l'équipe (webhook dans `.env`, `GAZETTE_DISCORD_WEBHOOK`) quand un contrôle **passe au rouge**, puis « Rétabli » quand il repasse au vert. On n'alerte qu'au changement : pas un message toutes les 30 minutes tant que le problème dure ;
- **tâche rouge** dans Airflow tant qu'un contrôle échoue. La tâche `rapport` tourne quand même (`trigger_rule="all_done"`).

Pour vérifier la chaîne d'alerte sur de vraies données : `gazette controler --seuil-taux-rejet 0.2` rend le fait « taux de rejet ≤ 20 % » faux pour L'Est Républicain (32 %), ce qui déclenche l'alerte. Relancer ensuite `gazette controler` envoie « Rétabli ».

## 5. Le rapport de qualité

`rapports/qualite-AAAA-MM-JJ.md` (lisible) et `.json` (pour les machines), réécrits à chaque passage pour la journée (jour UTC). Ils donnent :
- le nombre d'items entrés, gardés et rejetés ;
- les rejets **par règle** (avec la part des entrés) et **par source** (avec la règle la plus active) ;
- les **cinq rejets les plus fréquents** (couples règle × source), avec un exemple et ce qui a déclenché la règle ;
- l'état des contrôles.

Comment repérer une règle trop gourmande : une ligne du tableau « par source » avec un taux qui grimpe, et une « règle la plus active » qui n'est pas un doublon ; l'exemple du top 5 dit si le rejet était justifié. Les rapports sont gardés dans `rapports/` (versionné : on commite celui du jour comme trace).

Les commandes, utiles à la main :

```bash
docker compose exec airflow-scheduler /opt/gazette/venv/bin/gazette nettoyer
docker compose exec airflow-scheduler /opt/gazette/venv/bin/gazette controler
docker compose exec airflow-scheduler /opt/gazette/venv/bin/gazette rapport
docker compose exec airflow-scheduler /opt/gazette/venv/bin/gazette regles
```

## 6. Relevé initial des données brutes (TD 3)

Relevé fait le 16 décembre 2026 sur les 357 items présents dans `articles_bruts` (8 sources actives, collecte du 15 au 16 décembre) : c'est la base des règles ci-dessus.

Pour parcourir les items :

```bash
docker compose exec postgres psql -U gazette -d gazette -c "SELECT source, rubrique, titre FROM articles_bruts ORDER BY recupere_le DESC LIMIT 100"
```

Et pour relire les rejets d'une règle :

```bash
docker compose exec postgres psql -U gazette -d gazette -c "SELECT r.regle, r.source, b.titre, r.detail FROM rejets r JOIN articles_bruts b USING (id) WHERE r.regle = 'R09_conso_lifestyle'"
```

### Items à exclure relevés à la main

| # | Source | Titre (ou extrait) | Lien | Pourquoi l'exclure | Règle possible |
|---|---|---|---|---|---|
| 1 | La Croix | Un bouleversement radical du Royaume. Commentaire de l'Évangile du mercredi 16 décembre | [lien](https://www.la-croix.com/religion/un-bouleversement-radical-du-royaume-commentaire-de-l-evangile-du-mercredi-16-decembre-20261210) | Méditation religieuse quotidienne, pas une information. Le lien est daté du 10 décembre : contenu préparé à l'avance. | Titre contient « Commentaire de l'Évangile » |
| 2 | La Dépêche du Midi | APPEL À TÉMOIGNAGES : Vous avez déjà été victime d'un accident avec un sanglier, racontez-nous | [lien](https://www.ladepeche.fr/2026/12/15/appel-a-temoignages-vous-avez-deja-ete-victime-dun-accident-avec-un-sanglier-racontez-nous-13704928.php) | Appel aux lecteurs, aucun fait rapporté. | Titre commence par « APPEL À TÉMOIGNAGES » (sans tenir compte de la casse) |
| 3 | La Dépêche du Midi | Prodiges 2026 : … ce qui vous attend dans la nouvelle saison à partir de ce mardi soir sur France 2 | [lien](https://www.ladepeche.fr/2026/12/15/prodiges-2026-instruments-inedits-oeuvres-nouvelles-ce-qui-vous-attend-dans-la-nouvelle-saison-a-partir-de-ce-mardi-soir-sur-france-2-13704770.php) | Programme TV. | Rubrique « Télé - médias » ou titre contenant « ce soir sur » + nom de chaîne |
| 4 | La Dépêche du Midi | L'amour est dans le pré 2027 : qui sont Benoît de l'Aveyron et Audrey du Gard… | [lien](https://www.ladepeche.fr/2026/12/16/lamour-est-dans-le-pre-2027-qui-sont-benoit-de-laveyron-et-audrey-du-gard-les-deux-agriculteurs-doccitanie-que-vous-decouvrirez-lan-prochain-13704769.php) | Promotion d'une émission de téléréalité. | Liste noire de rubriques/titres d'émissions TV (« L'Amour est dans le Pré », « Miss France »…) |
| 5 | Le Figaro | Ski en janvier : 10 beaux hôtels des Alpes à réserver à la dernière minute… | [lien](https://www.lefigaro.fr/voyages/hotels/ski-en-janvier-10-beaux-hotels-des-alpes-a-reserver-a-la-derniere-minute-pour-profiter-des-stations-sans-la-foule-20261216) | Guide d'achat / sélection d'hôtels, contenu quasi commercial. | Lien contient `/voyages/` |
| 6 | Le Figaro | Notre palmarès 2027 des meilleures stations de ski... pour ceux qui ne skient pas | [lien](https://www.lefigaro.fr/voyages/montagne/notre-palmares-2027-des-meilleures-stations-de-ski-pour-ceux-qui-ne-skient-pas-20261216) | Classement loisirs/voyage, intemporel. | Lien contient `/voyages/` ; titre contient « Notre palmarès » |
| 7 | Le Progrès | Consommation. Un Noël plus responsable et écologique : nos conseils pour offrir moins, mais mieux | [lien](https://www.leprogres.fr/magazine-lifestyle/2026/12/16/un-noel-plus-responsable-et-ecologique-nos-conseils-pour-offrir-moins-mais-mieux) | Conseils pratiques lifestyle, pas d'actualité. | Rubrique contient « Conseils pratiques » ou lien contient `/magazine-lifestyle/` |
| 8 | Libération | L'amante (3/5) : «J'ai des doutes, mais il m'écrit des mots qu'on ne m'a jamais dits» | [lien](https://www.liberation.fr/lifestyle/intimites/lamante-35-jai-des-doutes-mais-il-mecrit-des-mots-quon-ne-ma-jamais-dits-20261216_FNXHY2375NAMLNY5V73SMVJ2UE/) | Feuilleton témoignage (épisode 3 sur 5), hors actualité. | Lien contient `/lifestyle/` ; titre avec motif `(n/m)` |
| 9 | Libération | «L'objectif est de mettre les personnes en situation quasi réelle», une formation pour mieux gérer les écosystèmes | [lien](https://www.liberation.fr/forums/lobjectif-est-de-mettre-les-personnes-en-situation-quasi-reelle-une-formation-pour-mieux-gerer-les-ecosystemes-20261216_UCAS5BEV3ZE2RD4QT3ZQDUAJJM/) | Rubrique « forums » : contenus liés aux événements organisés avec des partenaires, proches du publi-rédactionnel (5 items de ce type dans la collecte). | Lien contient `/forums/` |
| 10 | Libération | Déclaration finale du G20, échange de prisonniers…, hommage à Ginette Kolinka… L'actu de ce mercredi 16 décembre au matin | [lien](https://www.liberation.fr/international/europe/declaration-finale-du-g20-echange-de-prisonniers-entre-kyiv-et-moscou-hommage-a-ginette-kolinka-lactu-de-ce-mercredi-16-decembre-au-matin-20261216_CETBCOO3UBDW7NDXMM4L3Z32KY/) | Récapitulatif qui reprend des sujets déjà présents : ferait des doublons dans les thèmes. | Titre contient « L'actu de ce » ou résumé « compile les principales infos » |
| 11 | La Croix | « La Bola Negra », « Dune », « Carmen, l'oiseau rebelle »… Les sorties cinéma du mercredi 16 décembre 2026 | [lien](https://www.la-croix.com/culture/la-bola-negra-dune-carmen-l-oiseau-rebelle-les-sorties-cinema-du-mercredi-16-decembre-2026-20261216) | Agenda / liste de sorties, pas un article (même cas chez Libération : « Nos critiques des sorties cinéma de la semaine »). | Titre contient « sorties cinéma » |
| 12 | Sud Ouest | Dordogne - Le château de Puymartin à Marquay sous toutes les coutures en images | [lien](https://www.sudouest.fr/dordogne/marquay/dordogne-le-chateau-de-puymartin-a-marquay-sous-toutes-les-coutures-en-images-31925259.php) | Galerie photo (résumé « PORTFOLIO - … »), pas de texte exploitable. | Résumé commence par « PORTFOLIO » ou titre finit par « en images » |
| 13 | Le Figaro | Le RN doit-il assister à l'hommage national à Ginette Kolinka ? | [lien](https://www.lefigaro.fr/politique/le-rn-doit-il-assister-a-l-hommage-national-a-ginette-kolinka-20261216) | Résumé vide et titre en question : probablement un sondage lecteurs, rien à résumer. | Résumé vide **et** titre terminé par « ? » → exclure ; résumé vide seul → garder mais marquer |

### Autres constats (et ce qu'on en a fait)

- **Mêmes articles sur deux sources du groupe EBRA** : L'Est Républicain et Le Progrès publient au moins 6 articles identiques (Foodwatch et le saumon, Macron et l'Ukraine, Luigi Mangione, motions de censure, production agricole, Patrick Bruel), avec le même chemin d'URL sur deux domaines. → traité par `R13_doublon_exact` (même chemin de lien sur deux domaines).
- **Dates incohérentes** : La Croix « Cuba libère 700 prisonniers… » a un lien daté `20260313` (mars 2026) alors que `publie_le` est récent : article ancien remis à jour. Le Progrès « Loire. Dans l'imaginaire, les malades psychiatriques tuent… » a un lien daté `2027/01/31`, dans le futur. → la date future est écartée par `R03_date_future` ; un lien ancien avec une date de publication récente (article mis à jour) est gardé.
- **Directs dont le titre change** : les items « DIRECT », « EN DIRECT », « REPLAY » (La Dépêche, Le Monde, Le Figaro, Libération) gardent le même lien mais leur titre évolue ; on ne garde que la première version. → gardés : ce sont des informations. On garde la première version du titre ; le préfixe « EN DIRECT - » est ignoré dans la clé de comparaison (`titre_cle`).
- **Préfixes de rubrique dans le titre** : EBRA met la rubrique en tête (« Consommation. », « Politique. », « Ain. ») ; La Dépêche ajoute « REPORTAGE. », « ENTRETIEN. », « TÉMOIGNAGE. ». → gardés dans `titre` (ils informent : « Nancy. »), retirés dans `titre_cle`, la forme utilisée pour les doublons et, au TD 5, pour le regroupement.
- **Rubriques** : vides pour La Croix, Le Monde, Libération et Sud Ouest ; listes de 5 à 12 étiquettes chez EBRA. On ne peut donc pas filtrer seulement sur la rubrique ; les règles regardent aussi le titre et le chemin du lien.
- **Résumés vides** : 2 items sur 357, tous chez Le Figaro. → écartés seulement si le titre est une question (`R12_question_sans_resume`).
