# -*- coding: utf-8 -*-
"""
Lecteur DWG : fournisseur et algorithme Processing
« Lire un DWG (toutes versions) vers GeoPackage ».
Le mode « Exécuter par lot » de Processing permet de traiter un dossier entier.
"""
import os

from qgis.core import (
    QgsProcessing, QgsProcessingAlgorithm, QgsProcessingException,
    QgsProcessingOutputString, QgsProcessingParameterBoolean, QgsProcessingParameterCrs,
    QgsProcessingParameterEnum, QgsProcessingParameterFile,
    QgsProcessingParameterFileDestination, QgsProcessingParameterString,
    QgsProcessingProvider, QgsVectorLayer,
    QgsProcessingContext, Qgis,
)
from qgis.PyQt.QtGui import QIcon

from .core import import_dwg

ICONE = os.path.join(os.path.dirname(__file__), "icone.png")


class AlgoLireDWG(QgsProcessingAlgorithm):
    ENTREE, SCR, POLY, PAPIER, PRIORITE, SORTIE, MOTEUR = (
        "ENTREE", "SCR", "POLY", "PAPIER", "PRIORITE", "SORTIE", "MOTEUR")
    CALAGE, CIBLE, SHP, CALQUES = "CALAGE", "CIBLE", "SHP", "CALQUES"

    def name(self):
        return "lire_dwg"

    def displayName(self):
        return "Lire un DWG (toutes versions) vers GeoPackage"

    def shortHelpString(self):
        return ("Lit un DWG de n'importe quelle version (R1.4 à 2018 et suivants) ou un DXF, "
                "et écrit un GeoPackage à quatre tables : points, textes, lignes, polygones, "
                "avec le calque CAO, la couleur, le type de ligne et, pour les textes, la "
                "hauteur, l'angle et l'ancrage.\n\nMoteurs : ODA File Converter s'il est "
                "installé, sinon LibreDWG (à télécharger depuis la fenêtre du plugin), sinon "
                "GDAL pour le seul format 2000.\n\nLe SCR n'est pas lu dans le DWG : "
                "indiquez celui dans lequel le plan a été dessiné.")

    def icon(self):
        return QIcon(ICONE)

    def createInstance(self):
        return AlgoLireDWG()

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFile(
            self.ENTREE, "Dessin DWG ou DXF", fileFilter="Dessins CAO (*.dwg *.dxf)"))
        self.addParameter(QgsProcessingParameterCrs(self.SCR, "SCR du dessin", "EPSG:32630"))
        self.addParameter(QgsProcessingParameterBoolean(
            self.POLY, "Polylignes fermées en polygones", True))
        self.addParameter(QgsProcessingParameterBoolean(
            self.PAPIER, "Inclure l'espace papier", False))
        self.addParameter(QgsProcessingParameterBoolean(
            self.CALAGE, "Caler automatiquement les plans en coordonnées papier", True))
        self.addParameter(QgsProcessingParameterString(
            self.CALQUES, "Calques à importer (séparés par des virgules, vide = tous)",
            optional=True))
        self.addParameter(QgsProcessingParameterCrs(
            self.CIBLE, "Reprojeter vers (facultatif)", optional=True))
        self.addParameter(QgsProcessingParameterBoolean(
            self.SHP, "Exporter aussi en Shapefile", False))
        self.addParameter(QgsProcessingParameterEnum(
            self.PRIORITE, "Priorité des moteurs",
            ["Automatique (ODA puis LibreDWG)", "LibreDWG d'abord"], defaultValue=0))
        self.addParameter(QgsProcessingParameterFileDestination(
            self.SORTIE, "GeoPackage", "GeoPackage (*.gpkg)"))
        self.addOutput(QgsProcessingOutputString(self.MOTEUR, "Moteur utilisé"))

    def processAlgorithm(self, parameters, context, feedback):
        chemin = self.parameterAsFile(parameters, self.ENTREE, context)
        srs = self.parameterAsCrs(parameters, self.SCR, context)
        sortie = self.parameterAsFileOutput(parameters, self.SORTIE, context)
        options = {
            "polygones_fermes": self.parameterAsBoolean(parameters, self.POLY, context),
            "espace_papier": self.parameterAsBoolean(parameters, self.PAPIER, context),
            "preference": ["auto", "libredwg"][self.parameterAsEnum(parameters, self.PRIORITE,
                                                                      context)],
            "ecraser": True,
            "calage_auto": self.parameterAsBoolean(parameters, self.CALAGE, context),
            "shapefile": self.parameterAsBoolean(parameters, self.SHP, context),
        }
        calques = [c.strip() for c in (self.parameterAsString(parameters, self.CALQUES, context)
                                       or "").split(",") if c.strip()]
        if calques:
            options["calques"] = set(calques)
        cible = self.parameterAsCrs(parameters, self.CIBLE, context)
        if cible.isValid() and cible != srs:
            options["srs_cible_wkt"] = cible.toWkt(Qgis.CrsWktVariant.PreferredGdal)
            options["srs_cible_nom"] = cible.authid()
        dossier = os.path.dirname(sortie)
        cible = os.path.join(dossier, os.path.splitext(os.path.basename(chemin))[0] + ".gpkg")
        try:
            r = import_dwg.importer_fichier(
                chemin, dossier, srs.toWkt(Qgis.CrsWktVariant.PreferredGdal), options,
                feedback.pushInfo, feedback.setProgress, feedback.isCanceled)
        except Exception as e:
            raise QgsProcessingException(str(e))
        # le GeoPackage est nommé d'après le dessin, puis renommé selon la sortie demandée
        if os.path.normcase(cible) != os.path.normcase(sortie):
            if os.path.exists(sortie):
                os.remove(sortie)
            os.replace(cible, sortie)
        for table, n in r["compte"].items():
            if n:
                couche = QgsVectorLayer("{}|layername={}".format(sortie, table),
                                        "{} {}".format(os.path.basename(chemin), table), "ogr")
                context.temporaryLayerStore().addMapLayer(couche)
                context.addLayerToLoadOnCompletion(
                    couche.id(), QgsProcessingContext.LayerDetails(
                        couche.name(), context.project(), self.SORTIE))
        return {self.SORTIE: sortie, self.MOTEUR: r["moteur"]}


class AlgoCaler(QgsProcessingAlgorithm):
    """Calage d'un GeoPackage déjà importé : automatique ou par points de calage."""
    GPKG, MODE, POINTS = "GPKG", "MODE", "POINTS"

    def name(self):
        return "caler_import"

    def displayName(self):
        return "Caler un dessin importé (tableau des bornes ou points de calage)"

    def shortHelpString(self):
        return ("Met à sa vraie place un dessin importé en coordonnées papier, par une "
                "similitude (translation, rotation, échelle unique) ajustée par moindres "
                "carrés.\n\nAutomatique : lit le tableau des coordonnées (B1 X Y...) et "
                "retrouve les bornes dans le dessin.\nPar points : une ligne par point, "
                "« x_dessin y_dessin X_terrain Y_terrain » (au moins deux points, trois pour "
                "mesurer l'écart). Le journal donne le résidu de chaque point.\n\nLe "
                "GeoPackage est modifié sur place.")

    def icon(self):
        return QIcon(ICONE)

    def createInstance(self):
        return AlgoCaler()

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFile(
            self.GPKG, "GeoPackage produit par Lecteur DWG", fileFilter="GeoPackage (*.gpkg)"))
        self.addParameter(QgsProcessingParameterEnum(
            self.MODE, "Méthode", ["Automatique (tableau des bornes)", "Par points de calage"],
            defaultValue=0))
        self.addParameter(QgsProcessingParameterString(
            self.POINTS, "Points de calage (x y X Y, un point par ligne)", multiLine=True,
            optional=True))
        self.addOutput(QgsProcessingOutputString(self.MODE, "Résultat"))

    def processAlgorithm(self, parameters, context, feedback):
        from .core import calage
        gpkg = self.parameterAsFile(parameters, self.GPKG, context)
        try:
            if self.parameterAsEnum(parameters, self.MODE, context) == 0:
                r = calage.caler_auto(gpkg, feedback.pushInfo)
                if r is None:
                    raise QgsProcessingException("calage automatique impossible (voir journal)")
            else:
                couples = calage.lire_couples(self.parameterAsString(parameters, self.POINTS,
                                                                      context))
                r = calage.caler_points(gpkg, couples, feedback.pushInfo)
        except QgsProcessingException:
            raise
        except Exception as e:
            raise QgsProcessingException(str(e))
        return {self.MODE: "échelle {:.6g}, rotation {:.3f} degrés, écart {:.3f}".format(
            r["echelle"], r["rotation"], r["emq"])}


class FournisseurLecteurDWG(QgsProcessingProvider):

    def loadAlgorithms(self):
        self.addAlgorithm(AlgoLireDWG())
        self.addAlgorithm(AlgoCaler())

    def id(self):
        return "lecteurdwg"

    def name(self):
        return "Lecteur DWG"

    def icon(self):
        return QIcon(ICONE)
