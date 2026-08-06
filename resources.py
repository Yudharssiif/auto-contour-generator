# -*- coding: utf-8 -*-
"""
resources.py
------------
Normally this file is auto-generated from resources.qrc by running:

    pyrcc5 -o resources.py resources.qrc          (PyQt5 / Qt5 QGIS)
    pyside6-rcc -o resources.py resources.qrc      (Qt6 QGIS builds)

That step requires the Qt resource compiler, which is not guaranteed to
be on every developer's PATH. To keep this plugin installable without a
build step, the plugin does NOT rely on the compiled ":/plugins/..."
resource paths at runtime - icon.png is loaded directly from disk via
os.path.join(os.path.dirname(__file__), 'icon.png') in
auto_contour_generator.py instead.

This module is kept as a harmless placeholder (and import target) so
the standard Plugin Builder file layout is preserved. If you regenerate
a real resources.py from resources.qrc, it will safely replace this
file - nothing else in the plugin imports symbols from it.
"""

def qInitResources():
    """No-op: resources are loaded from disk, not from a compiled .qrc."""
    return None


def qCleanupResources():
    """No-op: nothing was registered by qInitResources()."""
    return None


qInitResources()
