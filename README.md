# Lecteur DWG

Plugin QGIS (3.30 et plus) qui lit les DWG de toutes les versions d'AutoCAD et les importe proprement dans QGIS.

> Testé sur 15 dessins d'essai (DWG R1.4 à 2018) et sur trois dossiers techniques réels en DWG 2018, rendus comparés au dessin d'origine. Version encore expérimentale.

## Ce qu'il fait

- Reconnaît la version du DWG dès l'ajout du fichier, de R1.4 (1983) au format 2018 utilisé par AutoCAD 2018 à 2026.
- Convertit le dessin avec le meilleur moteur présent, et passe au suivant si l'un échoue :
  1. ODA File Converter, s'il est installé ;
  2. LibreDWG (logiciel libre, GPL-3.0), téléchargeable depuis la fenêtre du plugin, version figée et vérifiée par empreinte SHA-256 ;
  3. GDAL fourni avec QGIS, pour le seul format 2000.
- Lit le DXF obtenu avec ezdxf (fourni dans le plugin), qui applique les règles d'AutoCAD à n'importe quel dessin : couleurs DuCalque et DuBloc, types de ligne et LTSCALE, épaisseurs, blocs imbriqués et attributs, cotes, hachures, alignement exact des textes et des textes multilignes. GDAL reste en secours.
- Écrit un GeoPackage à quatre tables : `points`, `textes`, `lignes`, `polygones`, avec les champs `calque`, `type_cad`, `handle`, `couleur`, `type_ligne`. Les traits gardent `motif` (type de ligne en unités du dessin) et `epaisseur` (mm). Les textes gardent `texte`, `hauteur`, `angle`, `facteur_largeur` et `police`, posés sur leur ligne de base. Les points gardent `x`, `y`, `z`, et les blocs leur nom et leurs attributs (`bloc`, `attributs`).
- Charge le résultat dans le projet : un groupe par calque CAO (ou quatre couches par type), aux couleurs du dessin, textes à leur taille réelle.
- Tourne en arrière-plan : QGIS reste utilisable pendant l'import.

## Utilisation

- Menu `Vector > Lecteur DWG`, ou le bouton de la barre d'outils.
- Glisser-déposer un `.dwg` sur QGIS : import direct avec les derniers réglages.
- `Processing Toolbox > Lecteur DWG > Lire un DWG (toutes versions) vers GeoPackage`, utilisable en lot sur un dossier.

## À savoir

- Un DWG ne contient pas de système de coordonnées exploitable par QGIS : indiquez celui du plan (souvent EPSG:32630 ou 32629 en Côte d'Ivoire). Le journal signale un plan non géoréférencé (coordonnées locales).
- L'espace papier (cartouches des présentations) est ignoré par défaut.
- Les formats antérieurs à R13 sont lus de façon plus partielle.
- Les blocs sont éclatés à leur place ; leur point d'insertion reste interrogeable dans la table `points`.
- Les polices SHX d'AutoCAD n'existent pas hors d'AutoCAD : leurs textes s'affichent en Arial, à la même hauteur et au même emplacement.

## Licence

MIT. ezdxf (MIT, Manfred Moitzi) est fourni dans `lecteur_dwg/ext` avec sa licence. LibreDWG et ODA File Converter sont des programmes séparés, lancés comme outils externes, chacun sous sa propre licence.
