# -*- coding: utf-8 -*-
"""
Lecteur DWG : fenêtre principale (non modale, réductible).

Bibliothèques : PyQt (fourni par QGIS 3.44), qgis.core, qgis.gui.
"""
import os
import webbrowser

from qgis.core import (Qgis, QgsApplication, QgsCoordinateReferenceSystem, QgsMessageLog,
                       QgsSettings, QgsTask)
from qgis.gui import QgsFileWidget, QgsProjectionSelectionWidget
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QFrame,
    QGroupBox, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMessageBox,
    QPlainTextEdit, QProgressBar, QPushButton, QVBoxLayout,
)

from .core import lecteurs
from .core.import_dwg import TAG, TacheImport
from .core.versions import decrire

CLE = "lecteur_dwg/"


class TacheTelechargement(QgsTask):
    def __init__(self, fin):
        super().__init__("Lecteur DWG : téléchargement de LibreDWG", QgsTask.CanCancel)
        self.fin = fin
        self.erreur = ""

    def run(self):
        try:
            lecteurs.telecharger_libredwg(
                lambda t: QgsMessageLog.logMessage(t, TAG, Qgis.Info),
                self.setProgress, self.isCanceled)
            return True
        except Exception as e:
            self.erreur = str(e)
            return False

    def finished(self, ok):
        self.fin(ok, self.erreur)


class TacheCalques(QgsTask):
    def __init__(self, chemin, fin):
        super().__init__("Lecteur DWG : lecture des calques", QgsTask.CanCancel)
        self.chemin, self.fin, self.noms, self.erreur = chemin, fin, [], ""

    def run(self):
        try:
            self.noms = lecteurs.lister_calques(self.chemin, self.isCanceled)
            return True
        except Exception as e:
            self.erreur = str(e)
            return False

    def finished(self, ok):
        self.fin(self.noms, self.erreur)


class DialogueLecteurDWG(QDialog):

    def __init__(self, iface, parent=None):
        super().__init__(parent)
        self.iface = iface
        self.tache = None
        self.setWindowTitle("Lecteur DWG")
        # fenêtre indépendante, réductible comme celles des autres plugins
        self.setWindowFlags(Qt.Window | Qt.WindowMinimizeButtonHint | Qt.WindowCloseButtonHint)
        self.resize(760, 820)
        self._construire()
        self.actualiser_moteurs()
        QgsApplication.messageLog().messageReceived.connect(self._message)

    # ------------------------------------------------------------ interface
    def _construire(self):
        s = QgsSettings()
        lay = QVBoxLayout(self)

        # Fichiers
        g_fich = QGroupBox("Dessins à lire (DWG toutes versions, DXF)")
        lf = QVBoxLayout(g_fich)
        self.liste = QListWidget()
        self.liste.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.liste.setMinimumHeight(110)
        lf.addWidget(self.liste)
        lb = QHBoxLayout()
        b_aj = QPushButton("Ajouter...")
        b_aj.clicked.connect(self.ajouter)
        b_ret = QPushButton("Retirer")
        b_ret.clicked.connect(lambda: [self.liste.takeItem(self.liste.row(i))
                                       for i in self.liste.selectedItems()])
        lb.addWidget(b_aj)
        lb.addWidget(b_ret)
        lb.addStretch()
        lf.addLayout(lb)
        lay.addWidget(g_fich)

        # Calques CAO à importer
        g_cal = QGroupBox("Calques à importer (tous si la liste est vide)")
        lc = QVBoxLayout(g_cal)
        self.l_calques = QListWidget()
        self.l_calques.setMaximumHeight(110)
        lc.addWidget(self.l_calques)
        hc = QHBoxLayout()
        b_lister = QPushButton("Lister les calques du dessin sélectionné")
        b_lister.clicked.connect(self.lister_calques)
        b_tous = QPushButton("Tout cocher")
        b_tous.clicked.connect(lambda: self._cocher(Qt.Checked))
        b_aucun = QPushButton("Tout décocher")
        b_aucun.clicked.connect(lambda: self._cocher(Qt.Unchecked))
        for b in (b_lister, b_tous, b_aucun):
            hc.addWidget(b)
        hc.addStretch()
        lc.addLayout(hc)
        lay.addWidget(g_cal)

        # Moteurs de lecture
        g_mot = QGroupBox("Moteurs de lecture")
        lm = QFormLayout(g_mot)
        self.l_libre = QLabel()
        b_tel = QPushButton("Télécharger LibreDWG ({} Mo)".format(lecteurs.LIBREDWG_TAILLE_MO))
        b_tel.clicked.connect(self.telecharger)
        self.b_tel = b_tel
        h1 = QHBoxLayout()
        h1.addWidget(self.l_libre, 1)
        h1.addWidget(b_tel)
        lm.addRow("LibreDWG :", h1)
        self.l_oda = QLabel()
        b_oda = QPushButton("Indiquer...")
        b_oda.clicked.connect(self.indiquer_oda)
        b_oda_web = QPushButton("Page ODA")
        b_oda_web.clicked.connect(lambda: webbrowser.open(lecteurs.ODA_PAGE))
        h2 = QHBoxLayout()
        h2.addWidget(self.l_oda, 1)
        h2.addWidget(b_oda)
        h2.addWidget(b_oda_web)
        lm.addRow("ODA File Converter :", h2)
        self.l_gdal = QLabel()
        lm.addRow("GDAL (QGIS) :", self.l_gdal)
        self.c_pref = QComboBox()
        self.c_pref.addItem("Automatique (ODA puis LibreDWG)", "auto")
        self.c_pref.addItem("LibreDWG d'abord", "libredwg")
        self.c_pref.setCurrentIndex(max(0, self.c_pref.findData(s.value(CLE + "pref", "auto"))))
        lm.addRow("Priorité :", self.c_pref)
        lay.addWidget(g_mot)

        # Options
        g_opt = QGroupBox("Options")
        lo = QFormLayout(g_opt)
        self.w_srs = QgsProjectionSelectionWidget()
        self.w_srs.setCrs(QgsCoordinateReferenceSystem(s.value(CLE + "srs", "EPSG:32630")))
        lo.addRow("SCR du dessin :", self.w_srs)
        self.c_mode = QComboBox()
        self.c_mode.addItem("Un groupe par calque CAO", "calque")
        self.c_mode.addItem("Une couche par type d'objet", "type")
        self.c_mode.addItem("Un groupe par couleur (dessins tout sur le calque 0)", "couleur")
        self.c_mode.setCurrentIndex(max(0, self.c_mode.findData(s.value(CLE + "mode", "calque"))))
        lo.addRow("Chargement :", self.c_mode)
        self.k_poly = QCheckBox("Polylignes fermées en polygones (lots, bâtiments)")
        self.k_poly.setChecked(s.value(CLE + "poly", True, type=bool))
        self.k_papier = QCheckBox("Inclure l'espace papier (cartouches des présentations)")
        self.k_papier.setChecked(s.value(CLE + "papier", False, type=bool))
        self.k_charger = QCheckBox("Charger le résultat dans le projet")
        self.k_charger.setChecked(s.value(CLE + "charger", True, type=bool))
        self.k_ecraser = QCheckBox("Écraser un GeoPackage existant de même nom")
        self.k_ecraser.setChecked(s.value(CLE + "ecraser", True, type=bool))
        self.k_calage = QCheckBox("Caler automatiquement les plans en coordonnées papier "
                                  "(tableau des bornes)")
        self.k_calage.setChecked(s.value(CLE + "calage", True, type=bool))
        self.k_shp = QCheckBox("Exporter aussi en Shapefile")
        self.k_shp.setChecked(s.value(CLE + "shp", False, type=bool))
        for k in (self.k_poly, self.k_calage, self.k_papier, self.k_charger, self.k_ecraser,
                  self.k_shp):
            lo.addRow("", k)
        self.k_reproj = QCheckBox("Reprojeter vers :")
        self.k_reproj.setChecked(s.value(CLE + "reproj", False, type=bool))
        self.w_srs_cible = QgsProjectionSelectionWidget()
        self.w_srs_cible.setCrs(QgsCoordinateReferenceSystem(
            s.value(CLE + "srs_cible", "EPSG:4326")))
        self.w_srs_cible.setEnabled(self.k_reproj.isChecked())
        self.k_reproj.toggled.connect(self.w_srs_cible.setEnabled)
        lo.addRow(self.k_reproj, self.w_srs_cible)
        self.w_sortie = QgsFileWidget()
        self.w_sortie.setStorageMode(QgsFileWidget.GetDirectory)
        self.w_sortie.setFilePath(s.value(CLE + "sortie", ""))
        self.w_sortie.lineEdit().setPlaceholderText("vide : à côté de chaque dessin")
        lo.addRow("Dossier du GeoPackage :", self.w_sortie)
        lay.addWidget(g_opt)

        # Journal et boutons
        self.journal = QPlainTextEdit()
        self.journal.setReadOnly(True)
        self.journal.setMinimumHeight(120)
        lay.addWidget(self.journal, 1)
        self.barre = QProgressBar()
        self.barre.setValue(0)
        lay.addWidget(self.barre)
        lbtn = QHBoxLayout()
        sig = QLabel("Lecteur DWG")
        sig.setStyleSheet("color: #7a6e5d;")
        lbtn.addWidget(sig)
        lbtn.addStretch()
        self.b_annuler = QPushButton("Annuler l'import")
        self.b_annuler.setEnabled(False)
        self.b_annuler.clicked.connect(lambda: self.tache and self.tache.cancel())
        self.b_go = QPushButton("Lire et importer")
        self.b_go.setDefault(True)
        self.b_go.clicked.connect(self.lancer)
        b_fermer = QPushButton("Fermer")
        b_fermer.clicked.connect(self.close)
        for b in (self.b_annuler, self.b_go, b_fermer):
            lbtn.addWidget(b)
        lay.addLayout(lbtn)

    # ------------------------------------------------------------ actions
    def _message(self, texte, tag, niveau):
        if tag == TAG:
            self.journal.appendPlainText(texte)

    def actualiser_moteurs(self):
        e = lecteurs.etat_moteurs()
        self.l_libre.setText("prêt" if e["libredwg"] else "absent : nécessaire pour les DWG "
                                                         "autres que 2000")
        self.b_tel.setText("Réinstaller" if e["libredwg"] else
                           "Télécharger LibreDWG ({} Mo)".format(lecteurs.LIBREDWG_TAILLE_MO))
        self.l_oda.setText("trouvé" if e["oda"] else "absent (facultatif)")
        self.l_gdal.setText("lit seulement le DWG 2000 et le DXF" if e["gdal_cad"]
                            else "DXF seulement")

    def ajouter(self, chemins=None):
        if not chemins:
            dernier = QgsSettings().value(CLE + "dossier", "")
            chemins, _ = QFileDialog.getOpenFileNames(
                self, "Choisir des dessins", dernier, "Dessins CAO (*.dwg *.DWG *.dxf *.DXF)")
        deja = {self.liste.item(i).data(Qt.UserRole) for i in range(self.liste.count())}
        for c in chemins:
            if c in deja:
                continue
            info = decrire(c)
            it = QListWidgetItem("{}    {}".format(os.path.basename(c), info["libelle"]))
            it.setData(Qt.UserRole, c)
            it.setToolTip(c)
            self.liste.addItem(it)
        if chemins:
            QgsSettings().setValue(CLE + "dossier", os.path.dirname(chemins[0]))

    def _cocher(self, etat):
        for i in range(self.l_calques.count()):
            self.l_calques.item(i).setCheckState(etat)

    def lister_calques(self):
        it = self.liste.currentItem() or (self.liste.item(0) if self.liste.count() else None)
        if it is None:
            QMessageBox.information(self, "Lecteur DWG", "Ajoutez d'abord un dessin.")
            return
        chemin = it.data(Qt.UserRole)
        self.journal.appendPlainText("Lecture des calques de " + os.path.basename(chemin) + "...")
        self.tache_calques = TacheCalques(chemin, self._fin_calques)
        QgsApplication.taskManager().addTask(self.tache_calques)

    def _fin_calques(self, noms, erreur):
        self.l_calques.clear()
        if erreur:
            self.journal.appendPlainText("Calques illisibles : " + erreur)
            return
        for n in noms:
            it = QListWidgetItem(n)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked)
            self.l_calques.addItem(it)
        self.journal.appendPlainText("{} calque(s) trouvé(s).".format(len(noms)))

    def calques_choisis(self):
        n = self.l_calques.count()
        coches = [self.l_calques.item(i).text() for i in range(n)
                  if self.l_calques.item(i).checkState() == Qt.Checked]
        return coches if 0 < n != len(coches) else None

    def indiquer_oda(self):
        p, _ = QFileDialog.getOpenFileName(self, "ODAFileConverter.exe", "",
                                           "Programme (ODAFileConverter*.exe)")
        if p:
            lecteurs.definir_reglage("oda", p)
            self.actualiser_moteurs()

    def telecharger(self):
        rep = QMessageBox.question(
            self, "Télécharger LibreDWG",
            "LibreDWG {} (logiciel libre GPL-3.0, environ {} Mo) va être téléchargé depuis ses "
            "publications officielles sur GitHub puis vérifié par empreinte SHA-256.\n\n"
            "Continuer ?".format(lecteurs.LIBREDWG_VERSION, lecteurs.LIBREDWG_TAILLE_MO))
        if rep != QMessageBox.Yes:
            return
        self.b_tel.setEnabled(False)
        self.tache_tel = TacheTelechargement(self._fin_telechargement)
        self.tache_tel.progressChanged.connect(lambda p: self.barre.setValue(int(p)))
        QgsApplication.taskManager().addTask(self.tache_tel)

    def _fin_telechargement(self, ok, erreur):
        self.b_tel.setEnabled(True)
        self.barre.setValue(100 if ok else 0)
        if not ok:
            self.journal.appendPlainText("Téléchargement impossible : " + erreur)
        self.actualiser_moteurs()

    def _memoriser(self):
        s = QgsSettings()
        s.setValue(CLE + "pref", self.c_pref.currentData())
        s.setValue(CLE + "srs", self.w_srs.crs().authid())
        s.setValue(CLE + "mode", self.c_mode.currentData())
        s.setValue(CLE + "poly", self.k_poly.isChecked())
        s.setValue(CLE + "papier", self.k_papier.isChecked())
        s.setValue(CLE + "charger", self.k_charger.isChecked())
        s.setValue(CLE + "ecraser", self.k_ecraser.isChecked())
        s.setValue(CLE + "sortie", self.w_sortie.filePath())
        s.setValue(CLE + "calage", self.k_calage.isChecked())
        s.setValue(CLE + "shp", self.k_shp.isChecked())
        s.setValue(CLE + "reproj", self.k_reproj.isChecked())
        s.setValue(CLE + "srs_cible", self.w_srs_cible.crs().authid())

    def lancer(self):
        fichiers = [self.liste.item(i).data(Qt.UserRole) for i in range(self.liste.count())]
        if not fichiers:
            QMessageBox.information(self, "Lecteur DWG", "Ajoutez au moins un dessin.")
            return
        srs = self.w_srs.crs()
        if not srs.isValid():
            QMessageBox.information(self, "Lecteur DWG", "Choisissez le SCR du dessin.")
            return
        self._memoriser()
        self.journal.clear()
        self.barre.setValue(0)
        options = options_courantes()
        calques = self.calques_choisis()
        if calques is not None:
            if not calques:
                QMessageBox.information(self, "Lecteur DWG", "Aucun calque coché.")
                return
            options["calques"] = set(calques)
        self.tache = lancer_import(fichiers, self.w_sortie.filePath(), srs, options,
                                   self._fin_import)
        self.tache.progressChanged.connect(lambda p: self.barre.setValue(int(p)))
        self.b_go.setEnabled(False)
        self.b_annuler.setEnabled(True)

    def _fin_import(self, ok, resultats, erreurs):
        self.b_go.setEnabled(True)
        self.b_annuler.setEnabled(False)
        self.barre.setValue(100 if ok else self.barre.value())
        bilan = "{} dessin(s) importé(s), {} échec(s).".format(len(resultats), len(erreurs))
        self.journal.appendPlainText(bilan)
        niveau = Qgis.Success if not erreurs else Qgis.Warning
        self.iface.messageBar().pushMessage("Lecteur DWG", bilan, niveau, 8)

    def closeEvent(self, ev):
        try:
            QgsApplication.messageLog().messageReceived.disconnect(self._message)
        except TypeError:
            pass
        super().closeEvent(ev)


def options_courantes():
    """Options mémorisées (servent aussi au glisser-déposer)."""
    s = QgsSettings()
    options = {
        "preference": s.value(CLE + "pref", "auto"),
        "mode": s.value(CLE + "mode", "calque"),
        "polygones_fermes": s.value(CLE + "poly", True, type=bool),
        "espace_papier": s.value(CLE + "papier", False, type=bool),
        "charger": s.value(CLE + "charger", True, type=bool),
        "ecraser": s.value(CLE + "ecraser", True, type=bool),
        "calage_auto": s.value(CLE + "calage", True, type=bool),
        "shapefile": s.value(CLE + "shp", False, type=bool),
    }
    if s.value(CLE + "reproj", False, type=bool):
        cible = QgsCoordinateReferenceSystem(s.value(CLE + "srs_cible", "EPSG:4326"))
        if cible.isValid():
            options["srs_cible_wkt"] = cible.toWkt(Qgis.CrsWktVariant.PreferredGdal)
            options["srs_cible_nom"] = cible.authid()
    return options


_taches = []  # garde une référence aux tâches en cours


def lancer_import(fichiers, dossier_sortie, srs, options, fin=None):
    def _fin(ok, res, err):
        if fin:
            fin(ok, res, err)
        if t in _taches:
            _taches.remove(t)
    t = TacheImport(fichiers, dossier_sortie or "",
                    srs.toWkt(Qgis.CrsWktVariant.PreferredGdal), srs.authid(), options,
                    None, _fin)
    _taches.append(t)
    QgsApplication.taskManager().addTask(t)
    return t
