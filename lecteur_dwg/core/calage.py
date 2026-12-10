# -*- coding: utf-8 -*-
"""
Lecteur DWG : calage (géoréférencement) d'un dessin importé en coordonnées papier.

Deux façons de caler, sur le GeoPackage produit par l'import :
  - automatique : le tableau des coordonnées du plan (« B1  769230.366  642672.312 »)
    est lu dans les textes, chaque borne est retrouvée dans le dessin (texte « B1 »
    posé près d'un sommet) et rattachée à ce sommet ;
  - par points : couples (x dessin, y dessin, X terrain, Y terrain) fournis par
    l'utilisateur.

La transformation est une similitude (Helmert à 4 paramètres : translation, rotation,
échelle unique), ajustée par moindres carrés dès qu'il y a plus de deux points ; l'écart
moyen quadratique des résidus (EMQ) mesure la qualité. Le plan n'est pas déformé.

Bibliothèques : Python standard, GDAL/OGR fourni avec QGIS.
"""
import math
import re

from osgeo import ogr

ogr.UseExceptions()

RE_NOMBRE = re.compile(r"^-?\d{1,8}(?:[.,]\d+)?$")
RE_BORNE = re.compile(r"^[A-Za-z]{0,3}\d{1,4}$")
TABLES = ("points", "blocs", "textes", "lignes", "polygones")


# ------------------------------------------------------------------ calcul

def helmert(couples):
    """Similitude X = a*x - b*y + tx ; Y = b*x + a*y + ty par moindres carrés.
    couples : [((x, y), (X, Y)), ...] (au moins 2). Renvoie (a, b, tx, ty, emq, residus)."""
    n = len(couples)
    if n < 2:
        raise ValueError("au moins deux points de calage sont nécessaires")
    mx = sum(c[0][0] for c in couples) / n
    my = sum(c[0][1] for c in couples) / n
    MX = sum(c[1][0] for c in couples) / n
    MY = sum(c[1][1] for c in couples) / n
    sxx = sxy = syx = syy = 0.0
    num_a = num_b = den = 0.0
    for (x, y), (X, Y) in couples:
        dx, dy, dX, dY = x - mx, y - my, X - MX, Y - MY
        num_a += dx * dX + dy * dY
        num_b += dx * dY - dy * dX
        den += dx * dx + dy * dy
    if den == 0:
        raise ValueError("points de calage confondus")
    a, b = num_a / den, num_b / den
    tx = MX - a * mx + b * my
    ty = MY - b * mx - a * my
    residus = []
    for (x, y), (X, Y) in couples:
        ex = a * x - b * y + tx - X
        ey = b * x + a * y + ty - Y
        residus.append(math.hypot(ex, ey))
    emq = math.sqrt(sum(r * r for r in residus) / n)
    return a, b, tx, ty, emq, residus


# ------------------------------------------------------------------ lecture du plan

def _textes(ds):
    lyr = ds.GetLayerByName("textes")
    if lyr is None:
        return []
    res = []
    for f in lyr:
        if f.GetFieldIndex("hors_dessin") >= 0 and f["hors_dessin"] == 1:
            continue
        g = f.GetGeometryRef()
        if g is None:
            continue
        res.append({"t": (f["texte"] or "").strip(), "x": g.GetX(), "y": g.GetY(),
                    "h": f["hauteur"] or 1.0, "a": f["angle"] or 0.0})
    return res


def _sommets(ds):
    """Sommets des traits et des contours : (x, y, identifiant de l'objet)."""
    pts = []

    def parcourir(g, ident):
        if g.GetGeometryCount():
            for i in range(g.GetGeometryCount()):
                parcourir(g.GetGeometryRef(i), ident)
        else:
            for i in range(g.GetPointCount()):
                x, y = g.GetPoint_2D(i)
                pts.append((x, y, ident))
    for nom in ("polygones", "lignes"):
        lyr = ds.GetLayerByName(nom)
        if lyr is None:
            continue
        for f in lyr:
            if f.GetFieldIndex("hors_dessin") >= 0 and f["hors_dessin"] == 1:
                continue
            g = f.GetGeometryRef()
            if g is not None:
                parcourir(g, (nom, f.GetFID()))
    return pts


def _nombre(t):
    return float(t.replace(",", ".")) if RE_NOMBRE.match(t) else None


def lire_tableau(textes):
    """Lignes du tableau des coordonnées : un nom de borne suivi, sur la même ligne,
    de deux grands nombres (X puis Y). Renvoie ({nom: (X, Y)}, ids des textes du tableau)."""
    tableau, utilises = {}, set()
    horizontaux = [t for t in textes if abs(t["a"]) < 1]
    for i, t in enumerate(horizontaux):
        if not RE_BORNE.match(t["t"]):
            continue
        voisins = []
        for u in horizontaux:
            if u is t or u["x"] <= t["x"]:
                continue
            if abs(u["y"] - t["y"]) > 0.6 * max(t["h"], u["h"]):
                continue
            if u["x"] - t["x"] > 60 * t["h"]:
                continue
            v = _nombre(u["t"])
            if v is not None and abs(v) >= 1000:
                voisins.append((u["x"], v, u))
        voisins.sort(key=lambda w: w[0])
        if len(voisins) >= 2 and t["t"] not in tableau:
            tableau[t["t"]] = (voisins[0][1], voisins[1][1])
            utilises.add(id(t))
            utilises.update(id(w[2]) for w in voisins[:2])
    return tableau, utilises


def couples_automatiques(ds, journal=print):
    """Couples (sommet du dessin, coordonnées du tableau) trouvés dans le plan."""
    textes = _textes(ds)
    tableau, utilises = lire_tableau(textes)
    if len(tableau) < 2:
        return [], "tableau des coordonnées introuvable (au moins deux bornes avec X et Y)"
    sommets = _sommets(ds)
    # bornes posées dans le dessin (hors tableau) et leurs sommets voisins
    bornes = []
    for t in textes:
        if id(t) in utilises or t["t"] not in tableau or t["t"] in [b[0] for b in bornes]:
            continue
        rayon = 4 * t["h"]
        proches = [(math.hypot(x - t["x"], y - t["y"]), (x, y), ident)
                   for (x, y, ident) in sommets
                   if abs(x - t["x"]) < rayon and abs(y - t["y"]) < rayon]
        proches = [p for p in proches if p[0] < rayon]
        if proches:
            bornes.append((t["t"], proches))
    if len(bornes) < 2:
        return [], ("bornes du tableau ({}) non retrouvées dans le dessin"
                    .format(", ".join(sorted(tableau))))
    noms = [b[0] for b in bornes]

    def evaluer(points):
        couples = [(points[i], tableau[noms[i]]) for i in range(len(noms))]
        try:
            return couples, (helmert(couples)[4] if len(couples) >= 3 else 0.0)
        except ValueError:
            return couples, None

    # 1. un même objet (le contour du lot) porte toutes les bornes : c'est le cas sûr
    meilleure, emq_min = None, None
    objets = set(p[2] for p in bornes[0][1])
    for b in bornes[1:]:
        objets &= set(p[2] for p in b[1])
    for ident in objets:
        points = [min((p for p in b[1] if p[2] == ident), key=lambda p: p[0])[1] for b in bornes]
        couples, emq = evaluer(points)
        if emq is not None and (emq_min is None or emq < emq_min):
            meilleure, emq_min = couples, emq
    # 2. sinon : sommet le plus proche de chaque borne
    if meilleure is None:
        points = [min(b[1], key=lambda p: p[0])[1] for b in bornes]
        meilleure, emq_min = evaluer(points)
        journal("    calage : aucun contour ne porte toutes les bornes, sommets les plus proches")
    journal("    calage : bornes {} retrouvées dans le dessin".format(", ".join(noms)))
    return meilleure, ""


# ------------------------------------------------------------------ application

RE_COORD = re.compile(r"(-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?) (-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)")


def _transformer_geom(g, a, b, tx, ty):
    """Nouvelle géométrie transformée, construite à partir de son texte WKT
    (méthode indépendante de la version de GDAL)."""
    wkt = g.ExportToIsoWkt()

    def conv(m):
        x, y = float(m.group(1)), float(m.group(2))
        return "{!r} {!r}".format(a * x - b * y + tx, b * x + a * y + ty)
    # seuls les deux premiers nombres de chaque sommet sont transformés (le Z suit tel quel)
    return ogr.CreateGeometryFromWkt(RE_COORD.sub(conv, wkt))


def appliquer(chemin_gpkg, a, b, tx, ty, emq=None, origine=""):
    """Applique la similitude à toutes les tables du GeoPackage."""
    echelle = math.hypot(a, b)
    rot = math.degrees(math.atan2(b, a))
    ds = ogr.Open(chemin_gpkg, 1)
    ds.StartTransaction()
    noms = []
    echecs = 0
    for nom in TABLES:
        lyr = ds.GetLayerByName(nom)
        if lyr is None:
            continue
        noms.append(nom)
        idx = {n: lyr.GetLayerDefn().GetFieldIndex(n) for n in
               ("hauteur", "angle", "rotation", "x", "y", "longueur", "surface", "motif")}
        # on relève d'abord les identifiants : modifier une table pendant qu'on la
        # parcourt fait échouer certaines versions de GDAL
        fids = [f.GetFID() for f in lyr]
        for fid in fids:
            f = lyr.GetFeature(fid)
            g = f.GetGeometryRef() if f is not None else None
            if g is None:
                continue
            try:
                g = _transformer_geom(g, a, b, tx, ty)
            except Exception:
                echecs += 1
                continue
            f.SetGeometry(g)
            if idx["hauteur"] >= 0 and f.IsFieldSetAndNotNull(idx["hauteur"]):
                f.SetField(idx["hauteur"], f.GetField(idx["hauteur"]) * echelle)
            if idx["angle"] >= 0:
                f.SetField(idx["angle"], (f.GetField(idx["angle"]) or 0.0) + rot)
            if idx["rotation"] >= 0:
                f.SetField(idx["rotation"], (f.GetField(idx["rotation"]) or 0.0) + rot)
            if idx["x"] >= 0 and nom in ("points", "blocs"):
                f.SetField(idx["x"], g.GetX())
                f.SetField(idx["y"], g.GetY())
            if idx["longueur"] >= 0:
                f.SetField(idx["longueur"], g.Length())
            if idx["surface"] >= 0:
                f.SetField(idx["surface"], g.GetArea())
            if idx["motif"] >= 0 and f.IsFieldSetAndNotNull(idx["motif"]):
                f.SetField(idx["motif"], ";".join(
                    "{:.6g}".format(float(v) * echelle) for v in f.GetField(idx["motif"]).split(";")))
            lyr.SetFeature(f)
    ds.CommitTransaction()
    for nom in noms:
        ds.ExecuteSQL('RECOMPUTE EXTENT ON {}'.format(nom))
    infos = ds.GetLayerByName("infos")
    if infos is not None:
        for cle, val in (("calage", origine),
                         ("calage_parametres", "a={:.10g} b={:.10g} tx={:.6f} ty={:.6f}"
                          .format(a, b, tx, ty)),
                         ("calage_echelle", "{:.6g}".format(echelle)),
                         ("calage_rotation_deg", "{:.4f}".format(rot)),
                         ("calage_emq", "" if emq is None else "{:.3f}".format(emq))):
            f = ogr.Feature(infos.GetLayerDefn())
            f.SetField("cle", cle)
            f.SetField("valeur", val)
            infos.CreateFeature(f)
    ds = None
    return echelle, rot


def caler_auto(chemin_gpkg, journal=print, emq_max_relative=0.002):
    """Calage automatique par le tableau des bornes. Renvoie un dict ou None."""
    ds = ogr.Open(chemin_gpkg)
    couples, raison = couples_automatiques(ds, journal)
    ds = None
    if not couples:
        journal("    calage automatique impossible : " + raison)
        return None
    a, b, tx, ty, emq, residus = helmert(couples)
    # tolérance : EMQ rapporté à l'étendue des points de terrain
    xs = [c[1][0] for c in couples]
    ys = [c[1][1] for c in couples]
    etendue = max(max(xs) - min(xs), max(ys) - min(ys), 1e-9)
    if len(couples) >= 3 and emq > max(etendue * emq_max_relative, 0.05):
        journal("    calage automatique refusé : écart {:.3f} trop fort pour {} bornes "
                "(sommets mal reconnus)".format(emq, len(couples)))
        return None
    echelle, rot = appliquer(chemin_gpkg, a, b, tx, ty, emq if len(couples) >= 3 else None,
                             "automatique, tableau des bornes ({} points)".format(len(couples)))
    journal("    plan calé : {} bornes, échelle {:.6g}, rotation {:.3f} degrés, écart moyen {}"
            .format(len(couples), echelle, rot,
                    "{:.3f}".format(emq) if len(couples) >= 3 else "non mesurable (2 points)"))
    return {"points": len(couples), "emq": emq, "echelle": echelle, "rotation": rot}


def caler_points(chemin_gpkg, couples, journal=print):
    """Calage par points fournis : [((x, y), (X, Y)), ...]."""
    a, b, tx, ty, emq, residus = helmert(couples)
    echelle, rot = appliquer(chemin_gpkg, a, b, tx, ty, emq if len(couples) >= 3 else None,
                             "par points ({})".format(len(couples)))
    for i, r in enumerate(residus, 1):
        journal("    point {} : résidu {:.3f}".format(i, r))
    journal("    plan calé : échelle {:.6g}, rotation {:.3f} degrés, écart moyen {:.3f}"
            .format(echelle, rot, emq))
    return {"points": len(couples), "emq": emq, "echelle": echelle, "rotation": rot}


def lire_couples(texte):
    """« x y X Y » par ligne (valeurs séparées par des espaces ou des points-virgules) -> couples."""
    couples = []
    for ligne in re.split(r"[\n|]+", texte or ""):
        vals = [v for v in re.split(r"[;\s]+", ligne.strip()) if v]
        if not vals:
            continue
        if len(vals) != 4:
            raise ValueError("ligne de calage invalide : « {} » (attendu x y X Y)".format(ligne))
        x, y, X, Y = (float(v.replace(",", ".")) for v in vals)
        couples.append(((x, y), (X, Y)))
    return couples
