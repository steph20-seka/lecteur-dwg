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
    QgsProcessingParameterFileDestination, QgsProcessingProvider, QgsVectorLayer,
    QgsProcessingContext, Qgis,
)
from qgis.PyQt.QtGui import QIcon

from .core import import_dwg

ICONE = os.path.join(os.path.dirname(__file__), "icone.png")


class AlgoLireDWG(QgsProcessingAlgorithm):
    ENTREE, SCR, POLY, PAPIER, PRIORITE, SORTIE, MOTEUR = (
        "ENTREE", "SCR", "POLY", "PAPIER", "PRIORITE", "SORTIE", "MOTEUR")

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
        }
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


class FournisseurLecteurDWG(QgsProcessingProvider):

    def loadAlgorithms(self):
        self.addAlgorithm(AlgoLireDWG())

    def id(self):
        return "lecteurdwg"

    def name(self):
        return "Lecteur DWG"

    def icon(self):
        return QIcon(ICONE)
