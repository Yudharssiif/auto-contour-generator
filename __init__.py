# -*- coding: utf-8 -*-
"""
Auto Contour Generator
-----------------------
A QGIS plugin that generates styled major/minor contour lines from a
raster DEM or an elevation point layer (via TIN or IDW interpolation),
with optional hillshade, slope, aspect and colour relief derivatives.

This file is the mandatory QGIS plugin entry point. QGIS calls
classFactory(iface) when the plugin is loaded, and expects an object
back that implements initGui()/unload().
"""


def classFactory(iface):  # pylint: disable=invalid-name
    """Load AutoContourGenerator class from file auto_contour_generator.py.

    :param iface: A QGIS interface instance.
    :type iface: QgsInterface
    """
    from .auto_contour_generator import AutoContourGenerator
    return AutoContourGenerator(iface)
