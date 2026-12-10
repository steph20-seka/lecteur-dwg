# -*- coding: utf-8 -*-
"""Lecteur DWG : plugin QGIS de lecture des DWG de toutes versions."""


def classFactory(iface):
    from .plugin import LecteurDWG
    return LecteurDWG(iface)
