# -*- coding: utf-8 -*-
"""
Lecteur DWG : point d'entrée du plugin.

- menu Vector > Lecteur DWG et bouton de barre d'outils
- glisser-déposer d'un .dwg sur QGIS : import direct avec les derniers réglages
- algorithme Processing (utilisable en lot et dans les modèles)
"""
import os

from qgis.core import QgsApplication, QgsCoordinateReferenceSystem, QgsSettings
from qgis.gui import QgsCustomDropHandler
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction

from .dialogue import CLE, DialogueLecteurDWG, lancer_import, options_courantes
from .fournisseur import FournisseurLecteurDWG

ICONE = os.path.join(os.path.dirname(__file__), "icone.png")


class DepotDWG(QgsCustomDropHandler):
    """Un .dwg déposé sur QGIS passe par le plugin (QGIS seul ne lit que le DWG 2000)."""

    def customUriProviderKey(self):
        return "lecteur_dwg"

    def handleFileDrop(self, chemin):
        if not chemin.lower().endswith(".dwg"):
            return False
        srs = QgsCoordinateReferenceSystem(QgsSettings().value(CLE + "srs", "EPSG:32630"))
        lancer_import([chemin], QgsSettings().value(CLE + "sortie", ""), srs,
                      options_courantes())
        return True


class LecteurDWG:

    def __init__(self, iface):
        self.iface = iface
        self.dialogue = None
        self.action = None
        self.depot = None
        self.fournisseur = None

    def initProcessing(self):
        self.fournisseur = FournisseurLecteurDWG()
        QgsApplication.processingRegistry().addProvider(self.fournisseur)

    def initGui(self):
        self.initProcessing()
        self.action = QAction(QIcon(ICONE), "Lecteur DWG", self.iface.mainWindow())
        self.action.setToolTip("Lire des DWG de toutes versions et les importer")
        self.action.triggered.connect(self.ouvrir)
        self.iface.addPluginToVectorMenu("&Lecteur DWG", self.action)
        self.iface.addToolBarIcon(self.action)
        self.depot = DepotDWG()
        self.iface.registerCustomDropHandler(self.depot)

    def unload(self):
        self.iface.removePluginVectorMenu("&Lecteur DWG", self.action)
        self.iface.removeToolBarIcon(self.action)
        if self.depot:
            self.iface.unregisterCustomDropHandler(self.depot)
        if self.fournisseur:
            QgsApplication.processingRegistry().removeProvider(self.fournisseur)
        if self.dialogue:
            self.dialogue.close()
            self.dialogue = None

    def ouvrir(self):
        if self.dialogue is None:
            self.dialogue = DialogueLecteurDWG(self.iface, self.iface.mainWindow())
        self.dialogue.actualiser_moteurs()
        self.dialogue.show()
        self.dialogue.showNormal()
        self.dialogue.raise_()
        self.dialogue.activateWindow()
