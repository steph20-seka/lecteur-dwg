# -*- coding: utf-8 -*-
"""
Lecteur DWG : moteurs capables de lire un DWG.

Ordre essayé en mode automatique, du plus fidèle au plus limité :
  1. ODA File Converter  DWG -> DXF   (si installé par l'utilisateur)
  2. LibreDWG dwg2dxf     DWG -> DXF   (libre, téléchargeable depuis le plugin)
  3. LibreDWG dwg2dxf     DWG -> DXF R2000 (réécriture, utile si le DXF natif ne s'ouvre pas)
  4. LibreDWG dwgread     DWG -> GeoJSON (dernier recours : géométries sans blocs ni styles)
  5. GDAL pilote « CAD »  lecture directe, format 2000 uniquement

Chaque moteur renvoie une « source » que extraction.py sait lire.
Le fichier d'origine n'est jamais modifié : on travaille sur une copie temporaire
au nom ASCII (LibreDWG et ODA gèrent mal les chemins accentués sous Windows).

Bibliothèques : Python standard + qgis.core (QgsSettings) ; GDAL fourni par QGIS.
"""
import glob
import hashlib
import os
import shutil
import subprocess
import tempfile
import time
import urllib.request
import zipfile

from qgis.core import QgsSettings

from .versions import CODES_GDAL_CAD

CLE = "lecteur_dwg/"

# LibreDWG figée sur une version stable, vérifiée par empreinte SHA-256
LIBREDWG_VERSION = "0.15"
LIBREDWG_URL = ("https://github.com/LibreDWG/libredwg/releases/download/"
                "{v}/libredwg-{v}-win64.zip").format(v=LIBREDWG_VERSION)
LIBREDWG_SHA256 = "d1470a554df855d6adc6423e6e6dc564ff1ac64506d552c34816ce6b454e23da"
LIBREDWG_TAILLE_MO = 13

ODA_PAGE = "https://www.opendesign.com/guestfiles/oda_file_converter"


class Annule(Exception):
    """Levée quand l'utilisateur annule la tâche."""


# ------------------------------------------------------------------ réglages

def dossier_outils():
    """Dossier où le plugin range LibreDWG (dans le profil de l'utilisateur)."""
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    d = os.path.join(base, "LecteurDWG")
    os.makedirs(d, exist_ok=True)
    return d


def _reglage(nom, defaut=""):
    return QgsSettings().value(CLE + nom, defaut)


def definir_reglage(nom, valeur):
    QgsSettings().setValue(CLE + nom, valeur)


# ------------------------------------------------------------------ détection

def trouver_oda():
    """Chemin d'ODAFileConverter.exe : réglage, puis emplacements d'installation courants."""
    p = _reglage("oda")
    if p and os.path.isfile(p):
        return p
    if os.name != "nt":
        for p in ("/usr/bin/ODAFileConverter", "/usr/local/bin/ODAFileConverter",
                  "/Applications/ODAFileConverter.app/Contents/MacOS/ODAFileConverter"):
            if os.path.isfile(p):
                return p
        return ""
    trouves = []
    for racine in (os.environ.get("ProgramFiles", r"C:\Program Files"),
                   os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")):
        for sous in ("ODA", "Open Design Alliance"):
            trouves += glob.glob(os.path.join(racine, sous, "*", "ODAFileConverter.exe"))
            trouves += glob.glob(os.path.join(racine, sous, "ODAFileConverter.exe"))
    p = shutil.which("ODAFileConverter")
    if p:
        trouves.append(p)
    return sorted(trouves)[-1] if trouves else ""


def trouver_libredwg(outil="dwg2dxf"):
    """Chemin de dwg2dxf(.exe) ou dwgread(.exe) : réglage, copie téléchargée, PATH."""
    exe = outil + (".exe" if os.name == "nt" else "")
    p = _reglage("libredwg")
    if p and os.path.isfile(p):
        candidat = os.path.join(os.path.dirname(p), exe)
        if os.path.isfile(candidat):
            return candidat
    trouves = glob.glob(os.path.join(dossier_outils(), "libredwg", "*", exe))
    if trouves:
        return sorted(trouves)[-1]
    return shutil.which(outil) or ""


def gdal_cad_disponible():
    try:
        from osgeo import ogr
        return ogr.GetDriverByName("CAD") is not None
    except Exception:
        return False


def etat_moteurs():
    """Ce qui est installé, pour l'affichage dans la fenêtre."""
    return {"oda": trouver_oda(), "libredwg": trouver_libredwg(),
            "gdal_cad": gdal_cad_disponible()}


# ------------------------------------------------------------------ exécution

def _executer(cmd, journal, annule, delai=None):
    """Lance un convertisseur (liste d'arguments, jamais de shell), sans fenêtre,
    en surveillant l'annulation et un délai. Renvoie (code, sortie).

    La sortie part dans un fichier et non dans un tube : un convertisseur bavard
    remplirait le tube et resterait bloqué indéfiniment."""
    if delai is None:
        # délai proportionnel à la taille du dessin : 2 min + 30 s par Mo
        taille = os.path.getsize(cmd[-1]) if os.path.isfile(cmd[-1]) else 0
        delai = 120 + int(taille / 1e6 * 30)
    options = {}
    if os.name == "nt":
        options["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    fd, log = tempfile.mkstemp(prefix="lecteur_dwg_", suffix=".log")
    try:
        with os.fdopen(fd, "wb") as sortie_fichier:
            proc = subprocess.Popen(cmd, stdout=sortie_fichier, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL,
                                    cwd=os.path.dirname(cmd[0]) or None, **options)
            debut = time.time()
            while proc.poll() is None:
                if annule():
                    proc.kill()
                    proc.wait()
                    raise Annule()
                if time.time() - debut > delai:
                    proc.kill()
                    proc.wait()
                    raise RuntimeError("délai dépassé ({} s), convertisseur arrêté".format(delai))
                time.sleep(0.2)
        with open(log, "rb") as f:
            f.seek(max(0, os.path.getsize(log) - 20000))
            texte = f.read().decode("utf-8", "replace")
        return proc.returncode, texte
    finally:
        try:
            os.remove(log)
        except OSError:
            pass


def _copie_ascii(chemin, dossier):
    """Copie le DWG sous un nom ASCII simple dans un dossier temporaire."""
    dest = os.path.join(dossier, "source.dwg")
    shutil.copy2(chemin, dest)
    return dest


def _resume(sortie, n=6):
    lignes = [l for l in sortie.splitlines() if l.strip()]
    return " | ".join(lignes[-n:])


def via_oda(chemin, tmp, journal, annule):
    exe = trouver_oda()
    entree = os.path.join(tmp, "oda_in")
    sortie = os.path.join(tmp, "oda_out")
    os.makedirs(entree)
    os.makedirs(sortie)
    _copie_ascii(chemin, entree)
    code, txt = _executer([exe, entree, sortie, "ACAD2018", "DXF", "0", "1", "*.DWG"],
                          journal, annule)
    dxf = glob.glob(os.path.join(sortie, "*.dxf"))
    if not dxf:
        raise RuntimeError("ODA n'a produit aucun DXF (code {}) {}".format(code, _resume(txt)))
    return dxf[0]


def via_libredwg(chemin, tmp, journal, annule, version_dxf=None, minimal=False):
    exe = trouver_libredwg("dwg2dxf")
    src = _copie_ascii(chemin, tmp)
    nom = "libredwg_{}.dxf".format("minimal" if minimal else (version_dxf or "natif"))
    out = os.path.join(tmp, nom)
    cmd = [exe, "-y"]
    if version_dxf:
        cmd += ["--as", version_dxf]
    if minimal:
        cmd += ["-m"]
    cmd += ["-o", out, src]
    code, txt = _executer(cmd, journal, annule)
    # dwg2dxf renvoie souvent un code non nul pour de simples avertissements :
    # on juge sur le fichier produit.
    if not os.path.isfile(out) or os.path.getsize(out) < 100:
        raise RuntimeError("dwg2dxf a échoué (code {}) {}".format(code, _resume(txt)))
    if code != 0:
        journal("  avertissements LibreDWG : " + _resume(txt, 3))
    return out


def via_geojson(chemin, tmp, journal, annule):
    exe = trouver_libredwg("dwgread")
    src = _copie_ascii(chemin, tmp)
    out = os.path.join(tmp, "libredwg.geojson")
    code, txt = _executer([exe, "-O", "GeoJSON", "-o", out, src], journal, annule)
    if not os.path.isfile(out) or os.path.getsize(out) < 50:
        raise RuntimeError("dwgread a échoué (code {}) {}".format(code, _resume(txt)))
    return out


def plan_lecture(info, preference="auto"):
    """Liste ordonnée des moteurs à essayer pour ce fichier :
    [(identifiant, libellé, fonction ou None pour lecture directe)]."""
    if info["type"] == "dxf":
        return [("dxf", "DXF lu directement par GDAL", None)]
    etapes = []
    oda = ("oda", "ODA File Converter", via_oda)
    libre = ("libredwg", "LibreDWG dwg2dxf",
             lambda c, t, j, a: via_libredwg(c, t, j, a))
    libre_2000 = ("libredwg_r2000", "LibreDWG dwg2dxf, DXF réécrit en R2000",
                  lambda c, t, j, a: via_libredwg(c, t, j, a, "r2000"))
    libre_r12 = ("libredwg_r12", "LibreDWG dwg2dxf, DXF réécrit en R12",
                 lambda c, t, j, a: via_libredwg(c, t, j, a, "r12"))
    libre_min = ("libredwg_minimal", "LibreDWG dwg2dxf, entités seules (tables abîmées ignorées)",
                 lambda c, t, j, a: via_libredwg(c, t, j, a, minimal=True))
    geojson = ("geojson", "LibreDWG dwgread vers GeoJSON (sans blocs ni styles)", via_geojson)

    a_oda, a_libre = bool(trouver_oda()), bool(trouver_libredwg())
    if a_oda and preference in ("auto", "oda"):
        etapes.append(oda)
    if a_libre:
        etapes += [libre, libre_2000, libre_r12, libre_min]
    if a_oda and preference == "libredwg":
        etapes.append(oda)
    if a_libre and trouver_libredwg("dwgread"):
        etapes.append(geojson)
    if info["code"] in CODES_GDAL_CAD and gdal_cad_disponible():
        etapes.append(("gdal_cad", "GDAL, pilote CAD (format 2000)", None))
    return etapes


# ------------------------------------------------------------------ téléchargement

def telecharger_libredwg(journal, pourcent=None, annule=lambda: False):
    """Télécharge LibreDWG (version figée) depuis ses publications officielles sur GitHub,
    vérifie l'empreinte SHA-256, puis extrait les .exe et .dll dans le dossier des outils."""
    if os.name != "nt":
        raise RuntimeError("Téléchargement prévu pour Windows. Ailleurs, installez "
                           "LibreDWG avec le gestionnaire de paquets (outil dwg2dxf).")
    zip_tmp = os.path.join(tempfile.gettempdir(), "libredwg-{}-win64.zip".format(LIBREDWG_VERSION))
    journal("Téléchargement de LibreDWG {} ({} Mo environ)...".format(LIBREDWG_VERSION,
                                                                     LIBREDWG_TAILLE_MO))
    req = urllib.request.Request(LIBREDWG_URL, headers={"User-Agent": "LecteurDWG"})
    h = hashlib.sha256()
    with urllib.request.urlopen(req, timeout=60) as r, open(zip_tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        recu = 0
        while True:
            if annule():
                raise Annule()
            bloc = r.read(256 * 1024)
            if not bloc:
                break
            f.write(bloc)
            h.update(bloc)
            recu += len(bloc)
            if total and pourcent:
                pourcent(recu * 100.0 / total)
    if h.hexdigest() != LIBREDWG_SHA256:
        os.remove(zip_tmp)
        raise RuntimeError("Empreinte SHA-256 inattendue : fichier refusé.")
    dest = os.path.join(dossier_outils(), "libredwg", LIBREDWG_VERSION)
    shutil.rmtree(dest, ignore_errors=True)
    os.makedirs(dest)
    with zipfile.ZipFile(zip_tmp) as z:
        for membre in z.namelist():
            # seuls les fichiers à la racine de l'archive sont utiles (exe et dll)
            if "/" in membre.strip("/") or not membre.lower().endswith((".exe", ".dll")):
                continue
            with z.open(membre) as s, open(os.path.join(dest, os.path.basename(membre)), "wb") as d:
                shutil.copyfileobj(s, d)
    os.remove(zip_tmp)
    exe = os.path.join(dest, "dwg2dxf.exe")
    if not os.path.isfile(exe):
        raise RuntimeError("dwg2dxf.exe absent de l'archive.")
    journal("LibreDWG prêt : " + dest)
    return exe


# ------------------------------------------------------------------ réparation DXF

def reparer_dxf(chemin):
    """Corrige les défauts de DXF qui font échouer GDAL (vus sur les DWG anciens
    convertis par LibreDWG) et renvoie le chemin d'une copie réparée :
      - 3DLINE (objet d'avant R13) renommé en LINE ;
      - POLYLINE sans aucun VERTEX supprimée (elle n'a pas de géométrie) ;
      - suite de VERTEX sans SEQEND final : SEQEND ajouté.
    Le DXF est lu par paires (code de groupe, valeur)."""
    with open(chemin, "r", encoding="latin-1", newline="") as f:
        lignes = f.read().splitlines()
    paires = [(lignes[i].strip(), lignes[i + 1]) for i in range(0, len(lignes) - 1, 2)]

    # découpage en entités : chaque bloc commence par un code 0
    entites, courant = [], []
    for code, val in paires:
        if code == "0" and courant:
            entites.append(courant)
            courant = []
        courant.append((code, val))
    if courant:
        entites.append(courant)

    sortie, i, n = [], 0, len(entites)
    while i < n:
        e = entites[i]
        nom = e[0][1].strip()
        if nom == "3DLINE":
            e = [("0", "LINE")] + e[1:]
        if nom == "POLYLINE":
            j = i + 1
            sommets = []
            while j < n and entites[j][0][1].strip() == "VERTEX":
                sommets.append(entites[j])
                j += 1
            if not sommets:
                i = j          # polyligne vide : on la retire
                continue
            sortie.append(e)
            sortie += sommets
            if j < n and entites[j][0][1].strip() == "SEQEND":
                sortie.append(entites[j])
                j += 1
            else:
                calque = next((v for c, v in e if c == "8"), "0")
                sortie.append([("0", "SEQEND"), ("8", calque)])
            i = j
            continue
        sortie.append(e)
        i += 1

    dest = os.path.splitext(chemin)[0] + "_repare.dxf"
    with open(dest, "w", encoding="latin-1", newline="\r\n") as f:
        for e in sortie:
            for code, val in e:
                f.write("{:>3}\n{}\n".format(code, val))
    return dest


# ------------------------------------------------------------------ calques

def lister_calques(chemin, annule=lambda: False):
    """Noms des calques d'un dessin, sans lire toute la géométrie.
    DWG : outil dwglayers de LibreDWG. DXF : lecture de la seule table LAYER."""
    if chemin.lower().endswith(".dxf"):
        noms, dans_table, prec = [], False, None
        with open(chemin, "r", encoding="utf-8", errors="replace") as f:
            for i, ligne in enumerate(f):
                v = ligne.strip()
                if i % 2 == 0:
                    code = v
                    continue
                if code == "0" and v == "TABLE":
                    prec = "TABLE"
                    continue
                if prec == "TABLE" and code == "2":
                    dans_table = (v == "LAYER")
                    prec = None
                    continue
                if dans_table and code == "0" and v == "ENDTAB":
                    break
                if code == "0" and v == "ENTITIES":
                    break
                if dans_table and code == "2":
                    noms.append(v)
        return sorted(set(noms), key=str.lower)
    exe = trouver_libredwg("dwglayers")
    if not exe:
        raise RuntimeError("LibreDWG absent : téléchargez-le depuis la fenêtre du plugin")
    tmp = tempfile.mkdtemp(prefix="lecteur_dwg_")
    try:
        src = _copie_ascii(chemin, tmp)
        code, txt = _executer([exe, src], print, annule)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    noms = [l.strip() for l in txt.splitlines()
            if l.strip() and not l.lower().startswith(("warning", "error", "erreur"))]
    return sorted(set(noms), key=str.lower)
