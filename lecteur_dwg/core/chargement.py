# -*- coding: utf-8 -*-
"""
Lecteur DWG : chargement du GeoPackage dans le projet QGIS, avec un rendu
proche du dessin d'origine (couleurs CAO, textes à leur taille, angle et ancrage).

Deux modes :
  « calque »  un groupe par calque CAO, chaque couche filtrée sur la même table
              (aucune donnée dupliquée)
  « type »    quatre couches seulement (textes, points, lignes, polygones),
              le calque CAO restant dans le champ « calque »

Ordre d'empilement : textes et points au-dessus, puis lignes, polygones en dessous.
À appeler uniquement depuis le fil principal de QGIS.
"""
import os

from qgis.core import (
    Qgis, QgsCoordinateReferenceSystem, QgsFillSymbol, QgsGeometryGeneratorSymbolLayer,
    QgsLineSymbol, QgsMarkerSymbol, QgsSimpleLineSymbolLayer,
    QgsNullSymbolRenderer, QgsPalLayerSettings, QgsProject, QgsProperty, QgsRuleBasedRenderer,
    QgsSingleSymbolRenderer, QgsSymbolLayer, QgsTextFormat, QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
)
from qgis.PyQt.QtGui import QColor

ORDRE = ("textes", "points", "blocs", "lignes", "polygones")
LIBELLES = {"textes": "textes", "points": "points", "blocs": "blocs", "lignes": "lignes",
            "polygones": "polygones"}
COULEUR = 'coalesce("couleur", \'#000000\')'

# Ancrage des textes (codes 1 à 9 du style OGR) -> position QGIS autour du point
QUADRANT = ('CASE "ancrage" WHEN 1 THEN 2 WHEN 2 THEN 1 WHEN 3 THEN 0 '
            'WHEN 4 THEN 5 WHEN 5 THEN 4 WHEN 6 THEN 3 '
            'WHEN 7 THEN 8 WHEN 8 THEN 7 WHEN 9 THEN 6 ELSE 2 END')


# Rapport corps / hauteur des majuscules des polices courantes
# (la hauteur d'un texte CAO est celle des majuscules, la taille QGIS celle du corps)
TAILLE = ('coalesce("hauteur", 2.5) * CASE '
          'WHEN "police" ILIKE \'%times%\' THEN 1.51 '
          'WHEN "police" ILIKE \'%courier%\' THEN 1.75 '
          'ELSE 1.40 END')


def _style(couche, table):
    """Symbologie qui reproduit le dessin à partir des champs écrits par la lecture."""
    champs = couche.fields().names()
    if table == "textes":
        couche.setRenderer(QgsNullSymbolRenderer())
        reglage = QgsPalLayerSettings()
        reglage.fieldName = "texte"
        reglage.placement = Qgis.LabelPlacement.OverPoint
        fmt = QgsTextFormat()
        fmt.setSizeUnit(Qgis.RenderUnit.MapUnits)
        fmt.setSize(2.5)
        fmt.setColor(QColor("#000000"))
        reglage.setFormat(fmt)
        P = QgsPalLayerSettings.Property
        props = reglage.dataDefinedProperties()
        props.setProperty(P.Size, QgsProperty.fromExpression(TAILLE))
        props.setProperty(P.Color, QgsProperty.fromExpression(COULEUR))
        props.setProperty(P.LabelRotation,
                          QgsProperty.fromExpression('-coalesce("angle", 0)'))
        if "police" in champs:
            # lecture ezdxf : le point est le début de la ligne de base du texte
            props.setProperty(P.PositionX, QgsProperty.fromExpression("$x"))
            props.setProperty(P.PositionY, QgsProperty.fromExpression("$y"))
            props.setProperty(P.Hali, QgsProperty.fromValue("Left"))
            props.setProperty(P.Vali, QgsProperty.fromValue("Base"))
            props.setProperty(P.Family, QgsProperty.fromExpression('coalesce("police", \'Arial\')'))
            if hasattr(P, "FontStretchFactor"):
                props.setProperty(P.FontStretchFactor, QgsProperty.fromExpression(
                    'round(coalesce("facteur_largeur", 1) * 100)'))
        else:
            # lecture GDAL (secours) : ancrage approché
            props.setProperty(P.OffsetQuad, QgsProperty.fromExpression(QUADRANT))
        reglage.setDataDefinedProperties(props)
        reglage.displayAll = True  # comme dans la CAO : aucun texte masqué
        reglage.obstacleSettings().setIsObstacle(False)
        couche.setLabeling(QgsVectorLayerSimpleLabeling(reglage))
        couche.setLabelsEnabled(True)
        return

    epaisseur = ('CASE WHEN coalesce("epaisseur", 0) > 0.25 THEN "epaisseur" ELSE 0.18 END'
                 if "epaisseur" in champs else "0.18")
    if table == "blocs":
        # point d'insertion des blocs : invisible (le bloc est déjà dessiné),
        # mais interrogeable avec ses attributs
        sym = QgsMarkerSymbol.createSimple({"name": "cross", "size": "0",
                                            "outline_style": "no"})
        couche.setRenderer(QgsSingleSymbolRenderer(sym))
        return

    if table == "points":
        sym = QgsMarkerSymbol.createSimple({"name": "circle", "size": "0.8",
                                            "outline_style": "no"})
        sym.symbolLayer(0).setDataDefinedProperty(QgsSymbolLayer.Property.FillColor,
                                                  QgsProperty.fromExpression(COULEUR))
        # le point d'insertion d'un bloc n'est pas dessiné (il reste interrogeable)
        sym.symbolLayer(0).setDataDefinedProperty(QgsSymbolLayer.Property.Size,
                                                  QgsProperty.fromExpression(
            'CASE WHEN "type_cad" = \'INSERT\' THEN 0 ELSE 0.8 END'))
        couche.setRenderer(QgsSingleSymbolRenderer(sym))
        return

    if table == "lignes":
        couche.setRenderer(_rendu_traits(QgsLineSymbol, epaisseur, "motif" in champs))
        return

    # polygones : surfaces pleines remplies, contours fermés tracés seulement
    if "plein" in champs:
        remplissage = "CASE WHEN \"plein\" = 1 THEN " + COULEUR + " ELSE '0,0,0,0' END"
        couleur_bord = "CASE WHEN \"plein\" = 1 THEN '0,0,0,0' ELSE " + COULEUR + " END"
    else:
        remplissage = ("CASE WHEN regexp_match(\"type_cad\", 'Hatch|Solid|Trace|Face') "
                       "THEN set_color_part(" + COULEUR + ", 'alpha', 115) ELSE '0,0,0,0' END")
        couleur_bord = COULEUR
    couche.setRenderer(_rendu_traits(QgsFillSymbol, epaisseur, "motif" in champs,
                                     remplissage, couleur_bord))


def _symbole(classe, epaisseur, tirets, remplissage=None, couleur_bord=COULEUR):
    """Symbole d'un trait (ou d'une surface et de son contour)."""
    trait = QgsSimpleLineSymbolLayer()
    trait.setDataDefinedProperty(QgsSymbolLayer.Property.StrokeColor,
                                 QgsProperty.fromExpression(couleur_bord))
    trait.setDataDefinedProperty(QgsSymbolLayer.Property.StrokeWidth,
                                 QgsProperty.fromExpression(epaisseur))
    if tirets:
        # motif du type de ligne, en unités du dessin (champ « motif »)
        trait.setUseCustomDashPattern(True)
        trait.setCustomDashPatternUnit(Qgis.RenderUnit.MapUnits)
        trait.setDataDefinedProperty(QgsSymbolLayer.Property.CustomDash,
                                     QgsProperty.fromField("motif"))
    if classe is QgsLineSymbol:
        return QgsLineSymbol([trait])
    sym = QgsFillSymbol.createSimple({"outline_style": "no"})
    sym.symbolLayer(0).setDataDefinedProperty(QgsSymbolLayer.Property.FillColor,
                                              QgsProperty.fromExpression(remplissage))
    gen = QgsGeometryGeneratorSymbolLayer.create({"geometryModifier": "boundary($geometry)",
                                                  "SymbolType": "Line"})
    gen.setSubSymbol(QgsLineSymbol([trait]))
    sym.appendSymbolLayer(gen)
    return sym


def _rendu_traits(classe, epaisseur, avec_motif, remplissage=None, couleur_bord=COULEUR):
    """Deux règles : trait continu quand le type de ligne n'a pas de motif,
    trait tireté sinon (une seule règle si la table n'a pas de champ « motif »)."""
    if not avec_motif:
        return QgsSingleSymbolRenderer(_symbole(classe, epaisseur, False, remplissage,
                                                couleur_bord))
    racine = QgsRuleBasedRenderer.Rule(None)
    for filtre, tirets, nom in (('"motif" IS NULL', False, "continu"),
                                ('"motif" IS NOT NULL', True, "tireté")):
        regle = QgsRuleBasedRenderer.Rule(
            _symbole(classe, epaisseur, tirets, remplissage, couleur_bord), 0, 0, filtre, nom)
        racine.appendChild(regle)
    return QgsRuleBasedRenderer(racine)


def _couche(gpkg, table, nom, filtre=None):
    uri = "{}|layername={}".format(gpkg, table)
    couche = QgsVectorLayer(uri, nom, "ogr")
    if not couche.isValid():
        return None
    filtres = [filtre] if filtre else []
    if "hors_dessin" in couche.fields().names():
        # objets à coordonnées absurdes : gardés dans le fichier, masqués ici
        filtres.append('coalesce("hors_dessin", 0) = 0')
    if filtres:
        couche.setSubsetString(" AND ".join("({})".format(f) for f in filtres))
    _style(couche, table)
    return couche


def tables_presentes(gpkg):
    from osgeo import ogr
    ds = ogr.Open(gpkg)
    noms = {ds.GetLayer(i).GetName() for i in range(ds.GetLayerCount())}
    ds = None
    return [t for t in ORDRE if t in noms]


def calques_cad(gpkg, table, champ="calque"):
    from osgeo import ogr
    ds = ogr.Open(gpkg)
    res = ds.ExecuteSQL('SELECT DISTINCT "{}" FROM "{}" ORDER BY 1'.format(champ, table))
    valeurs = [f.GetField(0) for f in res]
    ds.ReleaseResultSet(res)
    ds = None
    return [v for v in valeurs if v is not None]


LIMITE_CALQUES = 80


def charger(gpkg, titre, mode="calque", srs_authid=None):
    """Ajoute le résultat au projet, en tête de l'arbre des couches.
    Renvoie (groupe, mode réellement utilisé)."""
    projet = QgsProject.instance()
    racine = projet.layerTreeRoot()

    # Projet encore vide : on lui donne le SCR du dessin
    if srs_authid and not projet.mapLayers():
        projet.setCrs(QgsCoordinateReferenceSystem(srs_authid))

    groupe = racine.insertGroup(0, titre)
    tables = tables_presentes(gpkg)

    par_calque = {}
    champ = "couleur" if mode == "couleur" else "calque"
    if mode in ("calque", "couleur"):
        for table in tables:
            for calque in calques_cad(gpkg, table, champ):
                par_calque.setdefault(calque, []).append(table)
        # Trop de calques : des centaines de couches ralentiraient QGIS
        if len(par_calque) > LIMITE_CALQUES:
            mode = "type"

    if mode == "type":
        for table in tables:
            c = _couche(gpkg, table, LIBELLES[table])
            if c:
                projet.addMapLayer(c, False)
                groupe.addLayer(c)
        return groupe, mode

    # Mode « calque » : un sous-groupe par calque CAO, couches filtrées
    for calque in sorted(par_calque, key=lambda s: s.lower()):
        sous = groupe.addGroup(calque)
        echappe = calque.replace("'", "''")
        for table in [t for t in ORDRE if t in par_calque[calque]]:
            c = _couche(gpkg, table, "{} ({})".format(calque, LIBELLES[table]),
                        "\"{}\" = '{}'".format(champ, echappe))
            if c:
                projet.addMapLayer(c, False)
                sous.addLayer(c)
        sous.setExpanded(False)
    return groupe, mode
