"""Display styles keyed by the manifest's style name. Light, sketchable defaults.

A QML file in the repo's styles/ folder with the same name takes priority, so styles can be
tuned in QGIS and saved there without touching code.
"""
import os

from qgis.core import (QgsLineSymbol, QgsPalettedRasterRenderer, QgsProperty, QgsSingleSymbolRenderer,
                       QgsFillSymbol, QgsSymbolLayer, QgsRasterLayer)
from qgis.PyQt.QtGui import QColor

QML_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "styles"))

SLOPE = [(1, "#f4f1de", "under 5%"), (2, "#e9e3bf", "5 to 10%"), (3, "#d9c79a", "10 to 20%"),
         (4, "#c9a26b", "20 to 30%"), (5, "#b5714a", "30 to 50%"), (6, "#8c3b2e", "over 50%")]
TPI = [(1, "#5b8fb9", "valley"), (2, "#ffffff00", "slope / flat"), (3, "#c48a3a", "ridge or spur")]


def _paletted(layer, classes, opacity):
    cl = [QgsPalettedRasterRenderer.Class(v, QColor(c), lab) for v, c, lab in classes]
    r = QgsPalettedRasterRenderer(layer.dataProvider(), 1, cl)
    layer.setRenderer(r)
    layer.setOpacity(opacity)


def apply(layer, style):
    if not style:
        return
    qml = os.path.join(QML_DIR, f"{style}.qml")
    if os.path.exists(qml):
        layer.loadNamedStyle(qml)
        layer.triggerRepaint()
        return
    if isinstance(layer, QgsRasterLayer):
        if style == "slope_classes":
            _paletted(layer, SLOPE, 0.55)
        elif style == "tpi_classes":
            _paletted(layer, TPI, 0.5)
        elif style == "hillshade":
            layer.setOpacity(1.0)
        else:
            layer.setOpacity(0.8)
    else:
        if style == "contours":
            sym = QgsLineSymbol.createSimple({"color": "122,92,62,170", "width": "0.12", "capstyle": "round"})
            sym.symbolLayer(0).setDataDefinedProperty(
                QgsSymbolLayer.Property.StrokeWidth,
                QgsProperty.fromExpression("CASE WHEN \"rank\"='5m' THEN 0.4 WHEN \"rank\"='1m' THEN 0.22 ELSE 0.1 END"))
            layer.setRenderer(QgsSingleSymbolRenderer(sym))
        elif style == "window":
            sym = QgsFillSymbol.createSimple({"color": "0,0,0,0", "outline_color": "90,90,90,200",
                                              "outline_width": "0.3", "outline_style": "dash"})
            layer.setRenderer(QgsSingleSymbolRenderer(sym))
    layer.triggerRepaint()
