# -*- coding: utf-8 -*-
"""
Lecteur DWG : enchaînement complet pour un fichier, et tâche QGIS d'arrière-plan.

Pour chaque fichier : identification de la version, puis essai des moteurs dans
l'ordre de lecteurs.plan_lecture() jusqu'à obtenir au moins une entité.
Le travail lourd tourne dans une QgsTask : QGIS reste utilisable pendant l'import.
"""
import os
import shutil
import tempfile

from qgis.core import Qgis, QgsMessageLog, QgsTask

from . import calage, chargement, extraction, lecteurs
from .versions import CODES_ANCIENS, decrire

TAG = "Lecteur DWG"


def _coordonnees_locales(emprise):
    return bool(emprise and emprise[0] is not None and
                max(abs(v) for v in emprise) < 100000)


def _suites(bilan, options, journal):
    """Après la lecture : calage automatique, reprojection, export Shapefile."""
    from osgeo import gdal
    gpkg = bilan["gpkg"]
    if options.get("calage_auto", True) and _coordonnees_locales(bilan["emprise"]):
        try:
            bilan["calage"] = calage.caler_auto(gpkg, journal)
        except Exception as e:
            journal("    calage automatique impossible : {}".format(e))
    cible = options.get("srs_cible_wkt")
    if cible:
        tmp = gpkg[:-5] + "_reproj.gpkg"
        gdal.VectorTranslate(tmp, gpkg, format="GPKG", dstSRS=cible, reproject=True,
                             accessMode="overwrite")
        os.replace(tmp, gpkg)
        journal("    reprojeté vers " + options.get("srs_cible_nom", "le SCR cible"))
    if options.get("shapefile"):
        dossier = gpkg[:-5] + "_shp"
        os.makedirs(dossier, exist_ok=True)
        gdal.VectorTranslate(dossier, gpkg, format="ESRI Shapefile",
                             layerCreationOptions=["ENCODING=UTF-8"], accessMode="overwrite")
        journal("    Shapefile écrit dans " + dossier)


def _lire_source(source, ident, gpkg, wkt_srs, info, options, journal, progression,
                 annule):
    """DXF : lecture fidèle par ezdxf, puis GDAL en secours.
    GeoJSON et DWG 2000 en lecture directe : GDAL."""
    if str(source).lower().endswith(".dxf"):
        try:
            from . import lecture_cao
            return lecture_cao.lire(source, gpkg, wkt_srs, info, options, journal,
                                    progression, annule, ident)
        except (lecteurs.Annule, extraction.Annule):
            raise
        except Exception as e:
            if "Annule" in type(e).__name__:
                raise lecteurs.Annule()
            journal("    lecture ezdxf impossible ({}), lecture GDAL en secours"
                    .format(str(e).splitlines()[0][:150] if str(e) else type(e).__name__))
    return extraction.extraire(source, ident, gpkg, wkt_srs, info, options,
                               journal, progression, annule)


def importer_fichier(chemin, dossier_sortie, wkt_srs, options, journal,
                     progression=lambda p: None, annule=lambda: False):
    """Convertit un DWG/DXF en GeoPackage. Renvoie un dict de résultat."""
    info = decrire(chemin)
    info["chemin"] = chemin
    journal("{} : {}".format(os.path.basename(chemin), info["libelle"]))
    if info["type"] == "inconnu":
        raise RuntimeError("fichier non reconnu comme DWG")
    if info["code"] in CODES_ANCIENS:
        journal("  format antérieur à R13 : lecture possible mais parfois partielle")

    base = os.path.splitext(os.path.basename(chemin))[0]
    gpkg = os.path.join(dossier_sortie or os.path.dirname(chemin), base + ".gpkg")
    etapes = lecteurs.plan_lecture(info, options.get("preference", "auto"))
    if not etapes:
        raise RuntimeError("aucun moteur ne sait lire ce DWG : téléchargez LibreDWG "
                           "depuis la fenêtre du plugin, ou indiquez ODA File Converter")

    erreurs = []
    tmp = tempfile.mkdtemp(prefix="lecteur_dwg_")
    try:
        for ident, libelle, fonction in etapes:
            if annule():
                raise lecteurs.Annule()
            journal("  essai : " + libelle)
            try:
                sous = os.path.join(tmp, ident)
                os.makedirs(sous)
                source = fonction(chemin, sous, journal, annule) if fonction else chemin
                try:
                    bilan = _lire_source(source, ident, gpkg, wkt_srs, info, options,
                                         journal, progression, annule)
                except (lecteurs.Annule, extraction.Annule):
                    raise
                except Exception as e_dxf:
                    if not str(source).lower().endswith(".dxf"):
                        raise
                    # DXF refusé par GDAL : on le répare puis on réessaie une fois
                    journal("    DXF refusé ({}), réparation puis nouvel essai"
                            .format(str(e_dxf).splitlines()[0][-120:]))
                    source = lecteurs.reparer_dxf(source)
                    bilan = _lire_source(source, ident, gpkg, wkt_srs, info, options,
                                                journal, progression, annule)
            except (lecteurs.Annule, extraction.Annule):
                raise lecteurs.Annule()
            except Exception as e:
                erreurs.append("{} : {}".format(libelle, e))
                journal("    échec : {}".format(e))
                continue
            total = sum(bilan["compte"].values())
            if total == 0:
                erreurs.append("{} : aucune entité".format(libelle))
                journal("    aucune entité lue, moteur suivant")
                continue
            bilan.update({"gpkg": gpkg, "moteur": libelle, "info": info})
            _suites(bilan, options, journal)
            c = bilan["compte"]
            journal("    réussi : {} textes, {} points, {} lignes, {} polygones"
                    .format(c["textes"], c["points"], c["lignes"], c["polygones"]))
            if bilan["ignores"]:
                journal("    {} entité(s) ignorée(s) (espace papier ou géométrie vide)"
                        .format(bilan["ignores"]))
            if bilan.get("calage"):
                journal("    plan calé : coordonnées terrain dans le SCR choisi")
            else:
                journal("    " + extraction.diagnostic_coordonnees(bilan["emprise"]))
            return bilan
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    raise RuntimeError("aucun moteur n'a réussi.\n  " + "\n  ".join(erreurs))


class TacheImport(QgsTask):
    """Importe une liste de fichiers en arrière-plan, puis charge les résultats."""

    def __init__(self, fichiers, dossier_sortie, wkt_srs, authid, options,
                 journal_ui=None, fin_ui=None):
        super().__init__("Lecteur DWG : import de {} fichier(s)".format(len(fichiers)),
                         QgsTask.CanCancel)
        self.fichiers = fichiers
        self.dossier_sortie = dossier_sortie
        self.wkt_srs = wkt_srs
        self.authid = authid
        self.options = options
        self.journal_ui = journal_ui
        self.fin_ui = fin_ui
        self.resultats = []
        self.erreurs = []
        self.lignes = []

    def _journal(self, texte):
        # appelé depuis le fil de la tâche : on garde le texte, affichage à la fin
        self.lignes.append(texte)
        QgsMessageLog.logMessage(texte, TAG, Qgis.Info)

    def run(self):
        n = len(self.fichiers)
        for i, chemin in enumerate(self.fichiers):
            if self.isCanceled():
                return False
            try:
                r = importer_fichier(
                    chemin, self.dossier_sortie, self.wkt_srs, self.options, self._journal,
                    lambda p, i=i: self.setProgress((i + p / 100.0) * 100.0 / n),
                    self.isCanceled)
                self.resultats.append(r)
            except lecteurs.Annule:
                self._journal("Import annulé.")
                return False
            except Exception as e:
                self.erreurs.append((chemin, str(e)))
                self._journal("{} : ÉCHEC, {}".format(os.path.basename(chemin), e))
        return True

    def finished(self, ok):
        # fil principal : on peut toucher au projet
        if self.options.get("charger", True):
            for r in self.resultats:
                info = r["info"]
                titre = "{} (DWG {})".format(os.path.splitext(os.path.basename(info["chemin"]))[0],
                                             info["nom"]) if info["type"] == "dwg" else \
                    os.path.basename(info["chemin"])
                try:
                    _, mode = chargement.charger(r["gpkg"], titre,
                                                 self.options.get("mode", "calque"),
                                                 self.options.get("srs_cible_nom") or self.authid)
                    if mode != self.options.get("mode", "calque"):
                        self._journal("  plus de {} calques CAO : chargé par type d'entité"
                                      .format(chargement.LIMITE_CALQUES))
                except Exception as e:
                    self._journal("Chargement impossible de {} : {}".format(r["gpkg"], e))
        if self.journal_ui:
            for ligne in self.lignes:
                self.journal_ui(ligne)
        if self.fin_ui:
            self.fin_ui(ok, self.resultats, self.erreurs)
