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
    Qgis, QgsCoordinateReferenceSystem, QgsFillSymbol, QgsLineSymbol, QgsMarkerSymbol,
    QgsNullSymbolRenderer, QgsPalLayerSettings, QgsProject, QgsProperty,
    QgsSingleSymbolRenderer, QgsSymbolLayer, QgsTextFormat, QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
)
from qgis.PyQt.QtGui import QColor

ORDRE = ("textes", "points", "lignes", "polygones")
LIBELLES = {"textes": "textes", "points": "points", "lignes": "lignes",
            "polygones": "polygones"}
COULEUR = 'coalesce("couleur", \'#000000\')'

# Ancrage des textes (codes 1 à 9 du style OGR) -> position QGIS autour du point
QUADRANT = ('CASE "ancrage" WHEN 1 THEN 2 WHEN 2 THEN 1 WHEN 3 THEN 0 '
            'WHEN 4 THEN 5 WHEN 5 THEN 4 WHEN 6 THEN 3 '
            'WHEN 7 THEN 8 WHEN 8 THEN 7 WHEN 9 THEN 6 ELSE 2 END')


def _style(couche, table):
    """Symbologie reprenant les couleurs du dessin (champ « couleur »)."""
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
        props = reglage.dataDefinedProperties()
        # hauteur DXF = hauteur des majuscules ; taille QGIS = corps (environ 1,4 fois)
        props.setProperty(QgsPalLayerSettings.Property.Size,
                          QgsProperty.fromExpression('coalesce("hauteur", 2.5) * 1.4'))
        props.setProperty(QgsPalLayerSettings.Property.Color,
                          QgsProperty.fromExpression(COULEUR))
        # angle DXF compté dans le sens trigonométrique, QGIS dans le sens horaire
        props.setProperty(QgsPalLayerSettings.Property.LabelRotation,
                          QgsProperty.fromExpression('-coalesce("angle", 0)'))
        props.setProperty(QgsPalLayerSettings.Property.OffsetQuad,
                          QgsProperty.fromExpression(QUADRANT))
        reglage.setDataDefinedProperties(props)
        reglage.displayAll = True  # comme dans la CAO : aucun texte masqué
        couche.setLabeling(QgsVectorLayerSimpleLabeling(reglage))
        couche.setLabelsEnabled(True)
        return

    if table == "points":
        sym = QgsMarkerSymbol.createSimple({"name": "circle", "size": "1.2",
                                            "outline_style": "no"})
        sym.symbolLayer(0).setDataDefinedProperty(QgsSymbolLayer.Property.FillColor,
                                                  QgsProperty.fromExpression(COULEUR))
    elif table == "lignes":
        sym = QgsLineSymbol.createSimple({"line_width": "0.25"})
        sym.symbolLayer(0).setDataDefinedProperty(QgsSymbolLayer.Property.StrokeColor,
                                                  QgsProperty.fromExpression(COULEUR))
    else:
        sym = QgsFillSymbol.createSimple({"outline_width": "0.2"})
        # remplissage réservé aux vraies surfaces (hachures, solides, faces) ;
        # une polyligne fermée (cadre, lot, bâtiment) ne garde que son contour
        sym.symbolLayer(0).setDataDefinedProperty(
            QgsSymbolLayer.Property.FillColor, QgsProperty.fromExpression(
                "CASE WHEN regexp_match(\"type_cad\", 'Hatch|Solid|Trace|Face') "
                "THEN set_color_part(" + COULEUR + ", 'alpha', 115) "
                "ELSE '0,0,0,0' END"))
        sym.symbolLayer(0).setDataDefinedProperty(QgsSymbolLayer.Property.StrokeColor,
                                                  QgsProperty.fromExpression(COULEUR))
    couche.setRenderer(QgsSingleSymbolRenderer(sym))


def _couche(gpkg, table, nom, filtre=None):
    uri = "{}|layername={}".format(gpkg, table)
    couche = QgsVectorLayer(uri, nom, "ogr")
    if not couche.isValid():
        return None
    if filtre:
        couche.setSubsetString(filtre)
    _style(couche, table)
    return couche


def tables_presentes(gpkg):
    from osgeo import ogr
    ds = ogr.Open(gpkg)
    noms = {ds.GetLayer(i).GetName() for i in range(ds.GetLayerCount())}
    ds = None
    return [t for t in ORDRE if t in noms]


def calques_cad(gpkg, table):
    from osgeo import ogr
    ds = ogr.Open(gpkg)
    res = ds.ExecuteSQL('SELECT DISTINCT calque FROM "{}" ORDER BY calque'.format(table))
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
    if mode == "calque":
        for table in tables:
            for calque in calques_cad(gpkg, table):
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
                        "\"calque\" = '{}'".format(echappe))
            if c:
                projet.addMapLayer(c, False)
                sous.addLayer(c)
        sous.setExpanded(False)
    return groupe, mode
