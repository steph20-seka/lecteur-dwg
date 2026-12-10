# -*- coding: utf-8 -*-
"""
Lecteur DWG : identification de la version d'un fichier DWG.

La version est lue dans les 6 premiers octets de l'en-tête (« AC1032 », « AC1.40 », ...).
Aucune dépendance externe : Python standard uniquement.
"""
import os

# Code d'en-tête -> (nom court, versions d'AutoCAD qui écrivent ce format)
VERSIONS_DWG = {
    "MC0.0": ("R1.1", "AutoCAD 1.1 (1982)"),
    "AC1.2": ("R1.2", "AutoCAD 1.2"),
    "AC1.3": ("R1.3", "AutoCAD 1.3"),
    "AC1.40": ("R1.4", "AutoCAD 1.4"),
    "AC1.50": ("R2.0", "AutoCAD 2.0"),
    "AC2.10": ("R2.1", "AutoCAD 2.1"),
    "AC2.21": ("R2.21", "AutoCAD 2.21"),
    "AC2.22": ("R2.22", "AutoCAD 2.22"),
    "AC1001": ("R2.4", "AutoCAD 2.4"),
    "AC1002": ("R2.5", "AutoCAD 2.5"),
    "AC1003": ("R2.6", "AutoCAD 2.6"),
    "AC1004": ("R9", "AutoCAD Release 9"),
    "AC1006": ("R10", "AutoCAD Release 10"),
    "AC1009": ("R11/R12", "AutoCAD Release 11 et 12"),
    "AC1012": ("R13", "AutoCAD Release 13"),
    "AC1013": ("R13c3", "AutoCAD Release 13 c3"),
    "AC1014": ("R14", "AutoCAD Release 14"),
    "AC1015": ("2000", "AutoCAD 2000 à 2002"),
    "AC1018": ("2004", "AutoCAD 2004 à 2006"),
    "AC1021": ("2007", "AutoCAD 2007 à 2009"),
    "AC1024": ("2010", "AutoCAD 2010 à 2012"),
    "AC1027": ("2013", "AutoCAD 2013 à 2017"),
    "AC1032": ("2018", "AutoCAD 2018 et suivants"),
}

# Formats antérieurs à R13 : lecture plus partielle chez LibreDWG
CODES_ANCIENS = {c for c in VERSIONS_DWG if c not in
                 ("AC1012", "AC1013", "AC1014", "AC1015", "AC1018",
                  "AC1021", "AC1024", "AC1027", "AC1032")}

# Le pilote « CAD » de GDAL (libopencad) ne lit que le format 2000
CODES_GDAL_CAD = {"AC1015"}


def lire_code(chemin):
    """Renvoie le code d'en-tête (ex. 'AC1032'), ou '' si ce n'est pas un DWG reconnaissable."""
    try:
        with open(chemin, "rb") as f:
            tete = f.read(6)
    except OSError:
        return ""
    texte = tete.decode("ascii", "ignore")
    if texte.startswith("AC") or texte.startswith("MC"):
        # 'AC1.2' fait 5 caractères : on enlève un éventuel octet nul
        return texte.rstrip("\x00").strip()
    return ""


def decrire(chemin):
    """Dictionnaire décrivant le fichier : type, code, nom de version, libellé lisible."""
    ext = os.path.splitext(chemin)[1].lower()
    if ext == ".dxf":
        return {"type": "dxf", "code": "", "nom": "DXF", "libelle": "DXF (lu directement)"}
    code = lire_code(chemin)
    if not code:
        return {"type": "inconnu", "code": "", "nom": "?",
                "libelle": "en-tête non reconnu (fichier abîmé ou pas un DWG)"}
    nom, detail = VERSIONS_DWG.get(code, (code, "version inconnue, plus récente que 2018 ?"))
    return {"type": "dwg", "code": code, "nom": nom,
            "libelle": "DWG {} ({}, {})".format(nom, code, detail)}
