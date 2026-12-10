# -*- coding: utf-8 -*-
"""
Lecteur DWG : extraction des entités CAO vers un GeoPackage.

Entrée : un DXF (issu d'ODA ou de LibreDWG, ou fourni tel quel), un DWG 2000 lu
par le pilote CAD de GDAL, ou un GeoJSON de dwgread.
Sortie : un GeoPackage à 4 tables, toutes en 2,5D (le Z des points cotés est gardé) :
    points     entités ponctuelles (POINT, sommets de blocs...)
    textes     TEXT, MTEXT, attributs de blocs : position, contenu, hauteur, angle, ancrage
    lignes     LINE, ARC, CERCLE, POLYLIGNES ouvertes, SPLINE (approximées)
    polygones  HATCH, SOLID, 3DFACE, polylignes fermées (option)
plus une table « infos » sans géométrie (source, version, moteur, date).

Champs communs : calque, type_cad, handle, couleur (#RRGGBB), type_ligne.
Seule bibliothèque : GDAL/OGR fourni avec QGIS (osgeo).
"""
import datetime
import os
import re

from osgeo import gdal, ogr, osr

gdal.UseExceptions()
ogr.UseExceptions()

TABLES = ("points", "textes", "lignes", "polygones")
TYPES_GEOM = {
    "points": ogr.wkbPoint25D,
    "textes": ogr.wkbPoint25D,
    "lignes": ogr.wkbMultiLineString25D,
    "polygones": ogr.wkbMultiPolygon25D,
}

RE_COULEUR = re.compile(r"\b(?:fc|c):#([0-9a-fA-F]{6})")
RE_ANGLE = re.compile(r"\ba:(-?[0-9.]+)")
RE_TAILLE = re.compile(r"\bs:([0-9.]+)g")
RE_ANCRAGE = re.compile(r"\bp:([0-9]+)")


class Annule(Exception):
    pass


def _champ(defn, *noms):
    """Indice du premier champ existant parmi plusieurs orthographes, ou -1."""
    for nom in noms:
        i = defn.GetFieldIndex(nom)
        if i >= 0:
            return i
    return -1


def _val(feat, i):
    if i < 0 or not feat.IsFieldSet(i) or feat.IsFieldNull(i):
        return None
    return feat.GetField(i)


def _couleur(style, couleur_brute=None):
    m = RE_COULEUR.search(style or "")
    if m:
        c = "#" + m.group(1).lower()
    elif couleur_brute:
        c = str(couleur_brute)
        if not c.startswith("#"):
            # pilote CAD : « r,g,b » ou nombre
            parts = re.findall(r"\d+", c)
            c = "#{:02x}{:02x}{:02x}".format(*map(int, parts[:3])) if len(parts) >= 3 else None
    else:
        c = None
    # Couleur 7 d'AutoCAD (blanc sur fond noir) : dessinée en noir sur la carte
    if c in ("#ffffff", "#fefefe"):
        c = "#000000"
    return c


def _num(regex, style):
    m = regex.search(style or "")
    return float(m.group(1)) if m else None


def _morceaux(geom):
    """Décompose collections et multi-géométries ; convertit les courbes en lignes."""
    if geom is None or geom.IsEmpty():
        return []
    if geom.HasCurveGeometry():
        geom = geom.GetLinearGeometry()
    t = ogr.GT_Flatten(geom.GetGeometryType())
    if t in (ogr.wkbGeometryCollection, ogr.wkbMultiPoint, ogr.wkbMultiLineString,
             ogr.wkbMultiPolygon):
        res = []
        for i in range(geom.GetGeometryCount()):
            res += _morceaux(geom.GetGeometryRef(i).Clone())
        return res
    if t in (ogr.wkbPolyhedralSurface, ogr.wkbTIN):
        return _morceaux(ogr.ForceToMultiPolygon(geom))
    return [geom]


def _est_fermee(ligne):
    n = ligne.GetPointCount()
    if n < 4:
        return False
    a, b = ligne.GetPoint(0), ligne.GetPoint(n - 1)
    return abs(a[0] - b[0]) < 1e-9 and abs(a[1] - b[1]) < 1e-9


def _ouvrir(source, moteur, encodage=None):
    """Ouvre la source avec le bon pilote et les bonnes options DXF."""
    opts = {
        "DXF_INLINE_BLOCKS": "TRUE",            # blocs éclatés à leur place
        "DXF_MERGE_BLOCK_GEOMETRIES": "FALSE",  # une entité par objet du bloc
        "DXF_TRANSLATE_ESCAPE_SEQUENCES": "TRUE",
        "DXF_INCLUDE_RAW_CODE_VALUES": "FALSE",
        "DXF_CLOSED_LINE_AS_POLYGON": "FALSE",  # géré plus bas, selon l'option
    }
    if encodage:
        opts["DXF_ENCODING"] = encodage
    for k, v in opts.items():
        gdal.SetThreadLocalConfigOption(k, v)
    pilote = {"gdal_cad": ["CAD"], "geojson": ["GeoJSON"]}.get(moteur, ["DXF"])
    return gdal.OpenEx(source, gdal.OF_VECTOR, allowed_drivers=pilote)


def _creer_sortie(chemin_gpkg, srs, ecraser):
    if os.path.exists(chemin_gpkg):
        if not ecraser:
            raise RuntimeError("{} existe déjà (cochez « Écraser »).".format(chemin_gpkg))
        ogr.GetDriverByName("GPKG").DeleteDataSource(chemin_gpkg)
    ds = ogr.GetDriverByName("GPKG").CreateDataSource(chemin_gpkg)
    couches = {}
    for nom in TABLES:
        lyr = ds.CreateLayer(nom, srs, TYPES_GEOM[nom], ["SPATIAL_INDEX=YES"])
        champs = [("calque", ogr.OFTString), ("type_cad", ogr.OFTString),
                  ("handle", ogr.OFTString), ("couleur", ogr.OFTString),
                  ("type_ligne", ogr.OFTString)]
        if nom == "textes":
            champs += [("texte", ogr.OFTString), ("hauteur", ogr.OFTReal),
                       ("angle", ogr.OFTReal), ("ancrage", ogr.OFTInteger)]
        if nom == "points":
            champs += [("x", ogr.OFTReal), ("y", ogr.OFTReal), ("z", ogr.OFTReal)]
        if nom == "lignes":
            champs += [("longueur", ogr.OFTReal)]
        if nom == "polygones":
            champs += [("surface", ogr.OFTReal)]
        for n, t in champs:
            lyr.CreateField(ogr.FieldDefn(n, t))
        couches[nom] = lyr
    return ds, couches


def _texte_suspect(texte):
    """Repère un texte mal décodé (accents en « Ã© » ou caractère de remplacement)."""
    return texte and ("Ã" in texte or "�" in texte)


def extraire(source, moteur, chemin_gpkg, wkt_srs, info_fichier, options,
             journal, progression, annule):
    """Lit la source et écrit le GeoPackage. Renvoie un bilan (dict).

    options : polygones_fermes (bool), espace_papier (bool), ecraser (bool)
    """
    srs = osr.SpatialReference()
    srs.ImportFromWkt(wkt_srs)
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)

    encodage = None
    for essai in range(2):
        bilan = _une_passe(source, moteur, chemin_gpkg, srs, info_fichier, options,
                           journal, progression, annule, encodage)
        if bilan["textes_suspects"] and essai == 0 and moteur not in ("geojson", "gdal_cad"):
            journal("  accents mal décodés dans {} texte(s) : nouvelle lecture en UTF-8"
                    .format(bilan["textes_suspects"]))
            encodage = "UTF-8"
            continue
        break
    return bilan


def _une_passe(source, moteur, chemin_gpkg, srs, info_fichier, options,
               journal, progression, annule, encodage):
    """Une lecture complète. En cas d'échec, le GeoPackage partiel est fermé puis
    supprimé, sinon Windows le garde verrouillé et le moteur suivant ne peut plus écrire."""
    etat = {}
    try:
        return _une_passe_brute(source, moteur, chemin_gpkg, srs, info_fichier, options,
                                journal, progression, annule, encodage, etat)
    except BaseException as erreur:
        # les cadres de la trace gardent la source ouverte : on les vide d'abord
        import traceback
        traceback.clear_frames(erreur.__traceback__)
        ds = etat.pop("ds_out", None)
        if ds is not None:
            try:
                ds.RollbackTransaction()
            except Exception:
                pass
        ds = None
        etat.clear()
        import gc
        gc.collect()
        try:
            if os.path.exists(chemin_gpkg):
                ogr.GetDriverByName("GPKG").DeleteDataSource(chemin_gpkg)
        except Exception:
            pass
        raise


def _une_passe_brute(source, moteur, chemin_gpkg, srs, info_fichier, options,
                     journal, progression, annule, encodage, etat):
    ds_in = _ouvrir(source, moteur, encodage)
    if ds_in is None or ds_in.GetLayerCount() == 0:
        raise RuntimeError("la source ne contient aucune couche lisible")

    ds_out, sorties = _creer_sortie(chemin_gpkg, srs, options.get("ecraser", True))
    etat["ds_out"] = ds_out
    compte = {t: 0 for t in TABLES}
    par_type, ignores, suspects = {}, 0, 0
    env = [None, None, None, None]

    total = sum(max(ds_in.GetLayer(i).GetFeatureCount(), 0) for i in range(ds_in.GetLayerCount()))
    vus = 0
    ds_out.StartTransaction()

    for il in range(ds_in.GetLayerCount()):
        lyr_in = ds_in.GetLayer(il)
        defn = lyr_in.GetLayerDefn()
        # Noms de champs selon le pilote : DXF, CAD ou GeoJSON de LibreDWG
        i_calque = _champ(defn, "Layer", "layer")
        i_type = _champ(defn, "SubClasses", "cadgeom_type", "type", "Type")
        i_handle = _champ(defn, "EntityHandle", "handle", "Handle")
        i_texte = _champ(defn, "Text", "text", "TEXT", "text_value")
        i_ltype = _champ(defn, "Linetype", "linetype", "ltype")
        i_papier = _champ(defn, "PaperSpace", "paperspace")
        i_coul = _champ(defn, "color (RGB)", "color", "Color")
        calque_defaut = lyr_in.GetName() if moteur == "gdal_cad" else "0"

        lyr_in.ResetReading()
        for feat in lyr_in:
            vus += 1
            if vus % 2000 == 0:
                if annule():
                    raise Annule()
                if total:
                    progression(min(99.0, vus * 100.0 / total))

            if i_papier >= 0 and _val(feat, i_papier) and not options.get("espace_papier"):
                ignores += 1
                continue

            calque = _val(feat, i_calque) or calque_defaut
            type_cad = str(_val(feat, i_type) or "")
            # « AcDbEntity:AcDbPolyline » -> « AcDbPolyline »
            type_court = type_cad.split(":")[-1] if type_cad else ""
            style = feat.GetStyleString() or ""
            texte = _val(feat, i_texte)
            commun = {
                "calque": str(calque),
                "type_cad": type_court,
                "handle": str(_val(feat, i_handle) or ""),
                "couleur": _couleur(style, _val(feat, i_coul)),
                "type_ligne": str(_val(feat, i_ltype) or ""),
            }
            par_type[type_court or "?"] = par_type.get(type_court or "?", 0) + 1

            geom = feat.GetGeometryRef()
            morceaux = _morceaux(geom.Clone()) if geom is not None else []
            if not morceaux:
                ignores += 1
                continue

            for g in morceaux:
                t = ogr.GT_Flatten(g.GetGeometryType())
                if t == ogr.wkbPoint:
                    est_texte = bool(texte) or "Text" in type_cad or "Attribute" in type_cad
                    table = "textes" if est_texte else "points"
                elif t == ogr.wkbLineString:
                    if options.get("polygones_fermes") and _est_fermee(g):
                        anneau = ogr.Geometry(ogr.wkbLinearRing)
                        for k in range(g.GetPointCount()):
                            anneau.AddPoint(*g.GetPoint(k))
                        poly = ogr.Geometry(ogr.wkbPolygon)
                        poly.AddGeometry(anneau)
                        g, table = poly, "polygones"
                    else:
                        table = "lignes"
                elif t == ogr.wkbPolygon:
                    table = "polygones"
                else:
                    ignores += 1
                    continue

                out = ogr.Feature(sorties[table].GetLayerDefn())
                for k, v in commun.items():
                    if v is not None:
                        out.SetField(k, v)
                if table == "textes":
                    if texte and _texte_suspect(str(texte)):
                        suspects += 1
                    out.SetField("texte", str(texte or ""))
                    h = _num(RE_TAILLE, style)
                    a = _num(RE_ANGLE, style)
                    p = _num(RE_ANCRAGE, style)
                    if h is not None:
                        out.SetField("hauteur", h)
                    out.SetField("angle", a or 0.0)
                    out.SetField("ancrage", int(p) if p else 1)
                elif table == "points":
                    out.SetField("x", g.GetX())
                    out.SetField("y", g.GetY())
                    out.SetField("z", g.GetZ())
                elif table == "lignes":
                    out.SetField("longueur", g.Length())
                elif table == "polygones":
                    out.SetField("surface", g.GetArea())

                g = ogr.ForceTo(g, TYPES_GEOM[table])
                out.SetGeometry(g)
                sorties[table].CreateFeature(out)
                compte[table] += 1

                xmin, xmax, ymin, ymax = g.GetEnvelope()
                env = [xmin if env[0] is None else min(env[0], xmin),
                       ymin if env[1] is None else min(env[1], ymin),
                       xmax if env[2] is None else max(env[2], xmax),
                       ymax if env[3] is None else max(env[3], ymax)]

    ds_out.CommitTransaction()

    # Table d'informations (sans géométrie)
    infos = ds_out.CreateLayer("infos", None, ogr.wkbNone)
    for n in ("cle", "valeur"):
        infos.CreateField(ogr.FieldDefn(n, ogr.OFTString))
    for cle, valeur in (("fichier_source", info_fichier.get("chemin", "")),
                        ("version_dwg", info_fichier.get("libelle", "")),
                        ("moteur", moteur),
                        ("date_import", datetime.datetime.now().isoformat(timespec="seconds")),
                        ("entites_ignorees", str(ignores))):
        f = ogr.Feature(infos.GetLayerDefn())
        f.SetField("cle", cle)
        f.SetField("valeur", valeur)
        infos.CreateFeature(f)

    # Les tables vides sont retirées pour ne pas encombrer le projet
    for nom in TABLES:
        if compte[nom] == 0:
            for i in range(ds_out.GetLayerCount()):
                if ds_out.GetLayer(i).GetName() == nom:
                    ds_out.DeleteLayer(i)
                    break
    etat.clear()
    sorties = None
    ds_out = None
    ds_in = None
    progression(100.0)
    return {"compte": compte, "par_type": par_type, "ignores": ignores,
            "textes_suspects": suspects, "emprise": env}


def diagnostic_coordonnees(emprise):
    """Phrase d'alerte sur la nature probable des coordonnées du dessin."""
    if not emprise or emprise[0] is None:
        return "aucune géométrie"
    xmin, ymin, xmax, ymax = emprise
    if -180 <= xmin and xmax <= 180 and -90 <= ymin and ymax <= 90 and (xmax - xmin) < 20:
        return ("très petites valeurs : soit des degrés (WGS 84, EPSG:4326), soit un plan "
                "local non géoréférencé ; vérifiez le SCR choisi")
    if 100000 <= xmin and xmax <= 900000 and 0 <= ymin and ymax <= 10000000:
        return "coordonnées compatibles avec une projection UTM (ex. EPSG:32630 ou 32629)"
    if max(abs(xmin), abs(xmax), abs(ymin), abs(ymax)) < 100000:
        return ("coordonnées locales probables : le plan ne semble pas géoréférencé "
                "(il faudra le caler sur des points connus)")
    return "coordonnées projetées hors plage UTM habituelle : vérifiez le SCR"
