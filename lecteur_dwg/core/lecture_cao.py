# -*- coding: utf-8 -*-
"""
Lecteur DWG : lecture fidèle d'un DXF avec ezdxf (moteur principal).

ezdxf applique au dessin les règles d'AutoCAD, quel que soit le fichier :
couleurs DuCalque / DuBloc, couleur 7 noire sur fond blanc, types de ligne et
échelle LTSCALE, épaisseurs, blocs imbriqués et leurs attributs, cotes, hachures,
textes et textes multilignes avec leur alignement exact.

Chaque objet est réduit en éléments simples captés ici :
  - traits (lignes, arcs, polylignes...) -> table « lignes », avec le motif du type
    de ligne en unités du dessin et l'épaisseur en mm ;
  - surfaces pleines (hachures, solides, polylignes larges) -> table « polygones » ;
  - points et points d'insertion des blocs (avec leurs attributs) -> table « points » ;
  - chaque ligne de texte -> table « textes » : point de base gauche sur la ligne de
    base, rotation, hauteur des majuscules, facteur de largeur, police.

Bibliothèques : ezdxf 1.4.5 (fourni dans le dossier ext du plugin, licence MIT),
GDAL/OGR fourni avec QGIS.
"""
import datetime
import json
import math
import os
import sys

_EXT = os.path.join(os.path.dirname(os.path.dirname(__file__)), "ext")
try:
    import ezdxf  # noqa: F401  version déjà installée dans le Python de QGIS
except ImportError:
    if _EXT not in sys.path:
        sys.path.insert(0, _EXT)

import ezdxf
from ezdxf import bbox, recover
from ezdxf.addons.drawing import Frontend, RenderContext
from ezdxf.addons.drawing.backend import BackendInterface, oriented_paths
from ezdxf.addons.drawing.config import (BackgroundPolicy, ColorPolicy, Configuration,
                                         HatchPolicy, LinePolicy, LineweightPolicy,
                                         ProxyGraphicPolicy)
from ezdxf.addons.drawing.properties import LayoutProperties
from ezdxf.fonts import fonts
from osgeo import ogr, osr

ogr.UseExceptions()

TABLES = ("points", "blocs", "textes", "lignes", "polygones")
TYPES_GEOM = {"points": ogr.wkbPoint25D, "blocs": ogr.wkbPoint25D, "textes": ogr.wkbPoint,
              "lignes": ogr.wkbMultiLineString, "polygones": ogr.wkbMultiPolygon}
CHAMPS_COMMUNS = [("calque", ogr.OFTString), ("type_cad", ogr.OFTString),
                  ("handle", ogr.OFTString), ("couleur", ogr.OFTString),
                  ("type_ligne", ogr.OFTString), ("motif", ogr.OFTString),
                  ("epaisseur", ogr.OFTReal), ("espace", ogr.OFTString),
                  ("hors_dessin", ogr.OFTInteger)]
CHAMPS = {
    "textes": [("texte", ogr.OFTString), ("hauteur", ogr.OFTReal), ("angle", ogr.OFTReal),
               ("facteur_largeur", ogr.OFTReal), ("police", ogr.OFTString)],
    "points": [("x", ogr.OFTReal), ("y", ogr.OFTReal), ("z", ogr.OFTReal)],
    "blocs": [("bloc", ogr.OFTString), ("rotation", ogr.OFTReal), ("echelle_x", ogr.OFTReal),
              ("echelle_y", ogr.OFTReal), ("x", ogr.OFTReal), ("y", ogr.OFTReal),
              ("z", ogr.OFTReal)],
    "lignes": [("longueur", ogr.OFTReal)],
    "polygones": [("surface", ogr.OFTReal), ("plein", ogr.OFTInteger)],
}
POLICE_DEFAUT = "Arial"


class Annule(Exception):
    pass


# ------------------------------------------------------------------ capture

class Capteur(BackendInterface):
    """Reçoit les éléments simples produits par ezdxf et les écrit dans le GeoPackage."""

    def __init__(self, couches, sagitta, options, annule, espace, total=0,
                 progression=None, champs_attributs=None):
        self.couches = couches
        self.total = total
        self.progression = progression
        self.champs_attributs = champs_attributs or {}
        self.objets = []            # (table, fid, xmin, ymin, xmax, ymax) pour le contrôle
        self.sagitta = sagitta
        self.options = options
        self.annule = annule
        self.espace = espace
        self.props = None           # propriétés complètes de l'objet en cours
        self.entite = None          # objet (éventuellement virtuel) en cours
        self.haut = None            # objet de premier niveau (handle, type)
        self.ltscale = 1.0
        self.compte = {t: 0 for t in TABLES}
        self.par_type = {}
        self.vus = 0
        self.env = [None, None, None, None]

    # --- interface ezdxf
    def configure(self, config):
        pass

    def enter_entity(self, entity, properties):
        self.entite = entity
        self.props = properties
        if not entity.is_virtual:
            self.haut = entity
            t = entity.dxftype()
            self.par_type[t] = self.par_type.get(t, 0) + 1
            self.vus += 1
            if self.vus % 500 == 0:
                if self.annule():
                    raise Annule()
                if self.progression and self.total:
                    self.progression(min(99.0, self.vus * 100.0 / self.total))
            if t == "INSERT":
                self._point_bloc(entity)

    def exit_entity(self, entity):
        pass

    def set_background(self, color):
        pass

    def clear(self):
        pass

    def finalize(self):
        pass

    def draw_image(self, image_data, properties):
        pass

    def draw_point(self, pos, properties):
        z = 0.0
        e = self.entite
        if e is not None and e.dxftype() == "POINT":
            z = float(e.dxf.location.z)
        g = ogr.Geometry(ogr.wkbPoint25D)
        g.AddPoint(pos.x, pos.y, z)
        f = self._objet("points", g, properties)
        f.SetField("x", pos.x)
        f.SetField("y", pos.y)
        f.SetField("z", z)
        self._ecrire("points", f, g)

    def draw_line(self, start, end, properties):
        self._lignes([[start, end]], properties)

    def draw_solid_lines(self, lines, properties):
        self._lignes([[a, b] for a, b in lines], properties)

    def draw_path(self, path, properties):
        parts = []
        for sous in path.sub_paths():
            pts = list(sous.flattening(self.sagitta))
            if len(pts) >= 2:
                parts.append(pts)
        if not parts:
            return
        # polyligne fermée : en polygone si l'option est cochée (contour seulement à l'affichage)
        h = self.haut
        if (self.options.get("polygones_fermes", True) and h is not None and h is self.entite
                and h.dxftype() in ("LWPOLYLINE", "POLYLINE") and _fermee(h)
                and all(len(p) >= 4 for p in parts)):
            self._polygones([(p, []) for p in parts], properties, plein=0)
            return
        self._lignes(parts, properties)

    def draw_filled_paths(self, paths, properties):
        exterieurs, trous = oriented_paths(paths)
        anneaux_ext = [list(p.flattening(self.sagitta)) for p in exterieurs]
        anneaux_trous = [list(p.flattening(self.sagitta)) for p in trous]
        polys = [(e, []) for e in anneaux_ext if len(e) >= 3]
        for t in anneaux_trous:
            if len(t) < 3:
                continue
            for e, liste in polys:
                if _dedans(t[0], e):
                    liste.append(t)
                    break
        self._polygones(polys, properties)

    def draw_filled_polygon(self, points, properties):
        pts = list(points.vertices()) if hasattr(points, "vertices") else list(points)
        if len(pts) >= 3:
            self._polygones([(pts, [])], properties)

    # --- texte (appelé par le pipeline adapté)
    def texte(self, chaine, matrice, properties, hauteur, police):
        chaine = chaine.strip("\n")
        if not chaine.strip():
            return
        o = matrice.transform((0, 0, 0))
        ux = matrice.transform_direction((1, 0, 0))
        uy = matrice.transform_direction((0, 1, 0))
        lx, ly = math.hypot(ux.x, ux.y), math.hypot(uy.x, uy.y)
        g = ogr.Geometry(ogr.wkbPoint)
        g.AddPoint_2D(o.x, o.y)
        f = self._objet("textes", g, properties)
        f.SetField("texte", chaine)
        f.SetField("hauteur", hauteur * ly)
        f.SetField("angle", math.degrees(math.atan2(ux.y, ux.x)))
        f.SetField("facteur_largeur", (lx / ly) if ly else 1.0)
        f.SetField("police", police)
        self._ecrire("textes", f, g)

    # --- outils
    def _point_bloc(self, insert):
        """Point d'insertion du bloc : nom, rotation, échelles, altitude et
        un champ par attribut (numéro de borne, altitude, matricule...)."""
        p = insert.dxf.insert
        try:
            p = insert.ocs().to_wcs(p)
        except Exception:
            pass
        g = ogr.Geometry(ogr.wkbPoint25D)
        g.AddPoint(p.x, p.y, p.z)
        f = ogr.Feature(self.couches["blocs"].GetLayerDefn())
        f.SetField("calque", insert.dxf.layer)
        f.SetField("type_cad", "INSERT")
        f.SetField("handle", insert.dxf.handle)
        f.SetField("espace", self.espace)
        f.SetField("bloc", insert.dxf.name)
        f.SetField("rotation", float(insert.dxf.get("rotation", 0.0)))
        f.SetField("echelle_x", float(insert.dxf.get("xscale", 1.0)))
        f.SetField("echelle_y", float(insert.dxf.get("yscale", 1.0)))
        f.SetField("x", p.x)
        f.SetField("y", p.y)
        f.SetField("z", p.z)
        try:
            for a in insert.attribs:
                champ = self.champs_attributs.get(a.dxf.tag)
                if champ:
                    f.SetField(champ, a.dxf.text)
        except Exception:
            pass
        self._ecrire("blocs", f, g)

    def _objet(self, table, g, properties):
        f = ogr.Feature(self.couches[table].GetLayerDefn())
        p = self.props
        h = self.haut
        type_cad = h.dxftype() if h is not None else ""
        f.SetField("calque", properties.layer)
        f.SetField("type_cad", type_cad)
        f.SetField("handle", getattr(properties, "handle", "") or (h.dxf.handle if h is not None else ""))
        f.SetField("couleur", properties.color[:7])
        f.SetField("espace", self.espace)
        if p is not None and table in ("lignes", "polygones"):
            f.SetField("type_ligne", p.linetype_name)
            motif = _motif(p.linetype_pattern, p.linetype_scale * self.ltscale)
            if motif:
                f.SetField("motif", motif)
        f.SetField("epaisseur", float(properties.lineweight))
        return f

    def _lignes(self, parties, properties):
        g = ogr.Geometry(ogr.wkbMultiLineString)
        for pts in parties:
            ls = ogr.Geometry(ogr.wkbLineString)
            for v in pts:
                ls.AddPoint_2D(v.x, v.y)
            g.AddGeometry(ls)
        f = self._objet("lignes", g, properties)
        f.SetField("longueur", g.Length())
        self._ecrire("lignes", f, g)

    def _polygones(self, polys, properties, plein=1):
        g = ogr.Geometry(ogr.wkbMultiPolygon)
        for ext, trous in polys:
            poly = ogr.Geometry(ogr.wkbPolygon)
            for anneau in [ext] + trous:
                r = ogr.Geometry(ogr.wkbLinearRing)
                for v in anneau:
                    r.AddPoint_2D(v.x, v.y)
                r.CloseRings()
                poly.AddGeometry(r)
            g.AddGeometry(poly)
        if g.GetGeometryCount() == 0:
            return
        f = self._objet("polygones", g, properties)
        f.SetField("surface", g.GetArea())
        f.SetField("plein", plein)
        self._ecrire("polygones", f, g)

    def _ecrire(self, table, f, g):
        f.SetGeometry(g)
        self.couches[table].CreateFeature(f)
        self.compte[table] += 1
        xmin, xmax, ymin, ymax = g.GetEnvelope()
        self.objets.append((table, f.GetFID(), xmin, ymin, xmax, ymax))
        e = self.env
        self.env = [xmin if e[0] is None else min(e[0], xmin),
                    ymin if e[1] is None else min(e[1], ymin),
                    xmax if e[2] is None else max(e[2], xmax),
                    ymax if e[3] is None else max(e[3], ymax)]


def _fermee(e):
    try:
        return bool(e.closed if e.dxftype() == "LWPOLYLINE" else e.is_closed)
    except Exception:
        return False


def _dedans(pt, anneau):
    """Point dans polygone (lancer de rayon)."""
    x, y = pt.x, pt.y
    dedans = False
    n = len(anneau)
    for i in range(n):
        a, b = anneau[i], anneau[i - 1]
        if (a.y > y) != (b.y > y):
            xi = (b.x - a.x) * (y - a.y) / ((b.y - a.y) or 1e-30) + a.x
            if x < xi:
                dedans = not dedans
    return dedans


def _motif(pattern, echelle):
    """Motif ezdxf (alternance trait, espace) -> chaîne « trait;espace;... » en unités
    du dessin pour QGIS. Les points (longueur 0) deviennent un trait très court."""
    if not pattern or len(pattern) < 2:
        return ""
    valeurs = [abs(v) * echelle for v in pattern]
    total = sum(valeurs)
    if total <= 0:
        return ""
    mini = total * 0.01
    valeurs = [v if v > 0 else mini for v in valeurs]
    if len(valeurs) % 2:
        valeurs = valeurs * 2
    return ";".join("{:.6g}".format(v) for v in valeurs)


# ------------------------------------------------------------------ texte

def _choisir_police(props):
    """Police TrueType du style si elle existe sur le poste, sinon Arial
    (les polices SHX d'AutoCAD n'existent pas hors d'AutoCAD)."""
    ff = props.font if props is not None else None
    famille = POLICE_DEFAUT
    if ff is not None and str(ff.filename).lower().endswith((".ttf", ".ttc", ".otf")):
        famille = ff.family or POLICE_DEFAUT
    trouvee = fonts.find_best_match(family=famille)
    if trouvee is None or trouvee.family.lower() != famille.lower():
        trouvee = fonts.find_best_match(family=POLICE_DEFAUT) or trouvee
    return trouvee


def _creer_frontend(ctx, capteur, config):
    """Frontend ezdxf dont le texte n'est pas dessiné en contours mais capté
    ligne par ligne (ou mot par mot pour les textes multilignes complexes)."""
    front = Frontend(ctx, capteur, config)
    pipeline = front.pipeline

    def get_font_face(properties):
        return _choisir_police(properties)
    front.get_font_face = get_font_face

    def draw_text(text, transform, properties, cap_height, dxftype="TEXT"):
        face = _choisir_police(properties)
        capteur.texte(text, transform, properties, cap_height,
                      face.family if face else POLICE_DEFAUT)
    pipeline.draw_text = draw_text
    return front


# ------------------------------------------------------------------ point d'entrée

def lire(source, chemin_gpkg, wkt_srs, info_fichier, options, journal, progression,
         annule, moteur="dxf"):
    """Lit un DXF avec ezdxf et écrit le GeoPackage. Renvoie un bilan (dict)."""
    try:
        doc, audit = recover.readfile(source)
    except Exception as e:
        raise RuntimeError("ezdxf ne peut pas ouvrir le DXF : {}".format(e))
    if audit.has_errors:
        journal("    {} défaut(s) du DXF corrigé(s) à la lecture".format(len(audit.errors)))

    _signaler_xref(doc, info_fichier.get("chemin", source), journal)

    srs = osr.SpatialReference()
    srs.ImportFromWkt(wkt_srs)
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    champs_attributs = _champs_attributs(doc)
    ds, couches = _creer_sortie(chemin_gpkg, srs, options.get("ecraser", True),
                                champs_attributs)
    calques = options.get("calques") or None
    filtre = (lambda e: e.dxf.get("layer", "0") in calques) if calques else None

    try:
        msp = doc.modelspace()
        try:
            boite = bbox.extents(msp, fast=True)
            diag = boite.size.magnitude if boite.has_data else 1000.0
        except Exception:
            diag = 1000.0
        sagitta = max(diag / 20000.0, 1e-6)

        config = Configuration(
            background_policy=BackgroundPolicy.WHITE,
            color_policy=ColorPolicy.COLOR,
            line_policy=LinePolicy.SOLID,            # motif laissé à QGIS (champ « motif »)
            hatch_policy=HatchPolicy.NORMAL,
            lineweight_policy=LineweightPolicy.ABSOLUTE,
            proxy_graphic_policy=ProxyGraphicPolicy.SHOW,
        )
        ltscale = float(doc.header.get("$LTSCALE", 1.0) or 1.0)

        dispositions = [msp]
        if options.get("espace_papier"):
            dispositions += [l for l in doc.layouts if not l.is_modelspace]

        bilan_total = None
        ds.StartTransaction()
        for i, disp in enumerate(dispositions):
            espace = "objet" if disp.is_modelspace else "papier : " + disp.name
            ctx = RenderContext(doc)
            lp = LayoutProperties.from_layout(disp)
            lp.set_colors("#ffffff")               # fond blanc : couleur 7 en noir
            capteur = Capteur(couches, sagitta, options, annule, espace, len(disp),
                              progression if len(dispositions) == 1 else None,
                              champs_attributs)
            capteur.ltscale = ltscale
            front = _creer_frontend(ctx, capteur, config)
            front.draw_layout(disp, finalize=True, layout_properties=lp, filter_func=filtre)
            progression((i + 1) * 100.0 / len(dispositions))
            if bilan_total is None:
                bilan_total = capteur
            else:
                for t in TABLES:
                    bilan_total.compte[t] += capteur.compte[t]
                bilan_total.objets += capteur.objets
                for k, v in capteur.par_type.items():
                    bilan_total.par_type[k] = bilan_total.par_type.get(k, 0) + v
                e1, e2 = bilan_total.env, capteur.env
                if e2[0] is not None:
                    bilan_total.env = e2 if e1[0] is None else [
                        min(e1[0], e2[0]), min(e1[1], e2[1]),
                        max(e1[2], e2[2]), max(e1[3], e2[3])]
        hors, emprise = _controle_coordonnees(couches, bilan_total.objets)
        if hors:
            journal("    {} objet(s) à des coordonnées sans rapport avec le reste du dessin : "
                    "gardés mais masqués (champ hors_dessin = 1)".format(hors))
        ds.CommitTransaction()
    except BaseException:
        try:
            ds.RollbackTransaction()
        except Exception:
            pass
        couches.clear()
        ds = None
        import gc
        gc.collect()
        try:
            ogr.GetDriverByName("GPKG").DeleteDataSource(chemin_gpkg)
        except Exception:
            pass
        raise

    _infos(ds, info_fichier, moteur + " + ezdxf " + ezdxf.__version__, 0)
    for nom in TABLES:
        if bilan_total.compte[nom] == 0:
            for i in range(ds.GetLayerCount()):
                if ds.GetLayer(i).GetName() == nom:
                    ds.DeleteLayer(i)
                    break
    couches.clear()
    ds = None
    return {"compte": bilan_total.compte, "par_type": bilan_total.par_type, "ignores": 0,
            "textes_suspects": 0, "emprise": emprise or bilan_total.env, "hors_dessin": hors}


def _creer_sortie(chemin_gpkg, srs, ecraser, champs_attributs=None):
    pilote = ogr.GetDriverByName("GPKG")
    if os.path.exists(chemin_gpkg):
        if not ecraser:
            raise RuntimeError("{} existe déjà (cochez « Écraser »).".format(chemin_gpkg))
        pilote.DeleteDataSource(chemin_gpkg)
    ds = pilote.CreateDataSource(chemin_gpkg)
    couches = {}
    for nom in TABLES:
        lyr = ds.CreateLayer(nom, srs, TYPES_GEOM[nom], ["SPATIAL_INDEX=YES"])
        for n, t in CHAMPS_COMMUNS + CHAMPS[nom]:
            lyr.CreateField(ogr.FieldDefn(n, t))
        if nom == "blocs":
            for champ in (champs_attributs or {}).values():
                lyr.CreateField(ogr.FieldDefn(champ, ogr.OFTString))
        couches[nom] = lyr
    return ds, couches


def _infos(ds, info_fichier, moteur, ignores):
    infos = ds.CreateLayer("infos", None, ogr.wkbNone)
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


# ------------------------------------------------------------------ outils de lecture

def _champs_attributs(doc):
    """Étiquettes d'attributs présentes dans les blocs du dessin -> nom de champ
    « att_<étiquette> » (une colonne par étiquette, interrogeable dans QGIS)."""
    noms, pris = {}, set()
    for bloc in doc.blocks:
        for d in bloc.query("ATTDEF"):
            tag = d.dxf.tag
            if tag in noms:
                continue
            base = "att_" + "".join(c if c.isalnum() else "_" for c in tag.lower())[:40]
            nom, i = base, 2
            while nom in pris:
                nom, i = "{}_{}".format(base, i), i + 1
            pris.add(nom)
            noms[tag] = nom
    return noms


def _signaler_xref(doc, chemin_source, journal):
    """Liste les références externes (XREF) et dit lesquelles sont introuvables."""
    dossier = os.path.dirname(chemin_source)
    for bloc in doc.blocks:
        b = bloc.block
        if b is None or not b.is_xref:
            continue
        cible = b.dxf.get("xref_path", "")
        candidats = [cible, os.path.join(dossier, cible),
                     os.path.join(dossier, os.path.basename(cible.replace("\\", "/")))]
        if any(c and os.path.isfile(c) for c in candidats):
            journal("    référence externe présente mais non lue : {}".format(cible))
        else:
            journal("    référence externe introuvable (partie du dessin absente) : {}".format(cible))


def _controle_coordonnees(couches, objets):
    """Repère les objets très éloignés du reste du dessin (coordonnées absurdes,
    restes d'anciens calages) : ils restent dans la table avec hors_dessin = 1.
    Renvoie (nombre, emprise robuste)."""
    if len(objets) < 20:
        return 0, None
    xs = sorted((o[2] + o[4]) / 2 for o in objets)
    ys = sorted((o[3] + o[5]) / 2 for o in objets)
    n = len(xs)

    def q(v, p):
        return v[min(n - 1, max(0, int(p * (n - 1))))]
    x1, x2, y1, y2 = q(xs, 0.02), q(xs, 0.98), q(ys, 0.02), q(ys, 0.98)
    portee = max(x2 - x1, y2 - y1, 1e-9)
    marge = portee * 10
    bx1, bx2, by1, by2 = x1 - marge, x2 + marge, y1 - marge, y2 + marge
    hors = 0
    env = [None, None, None, None]
    for table, fid, a, b, c, d in objets:
        if a < bx1 or c > bx2 or b < by1 or d > by2:
            lyr = couches[table]
            f = lyr.GetFeature(fid)
            if f is not None:
                f.SetField("hors_dessin", 1)
                lyr.SetFeature(f)
                hors += 1
            continue
        env = [a if env[0] is None else min(env[0], a), b if env[1] is None else min(env[1], b),
               c if env[2] is None else max(env[2], c), d if env[3] is None else max(env[3], d)]
    return hors, env
