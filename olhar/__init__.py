"""Olhar: a QGIS plugin for reading a piece of land.

The analysis runs in a separate Python process (olhar.engine), so a heavy or failing stage
never takes QGIS down. The plugin chooses the site, starts runs and shows results as they land.
"""


def classFactory(iface):
    from .plugin import OlharPlugin
    return OlharPlugin(iface)
