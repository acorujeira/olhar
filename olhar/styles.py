"""Display styles keyed by the manifest's style name. Light, sketchable defaults.

A QML file in the plugin's styles/ folder with the same name takes priority, so styles can be
tuned in QGIS and saved there without touching code.
"""
import os

from qgis.core import (QgsColorRampShader, QgsFillSymbol, QgsLineSymbol, QgsMarkerSymbol,
                       QgsPalettedRasterRenderer, QgsPalLayerSettings, QgsProperty, QgsRasterLayer,
                       QgsRasterShader, QgsSingleBandPseudoColorRenderer, QgsSingleSymbolRenderer,
                       QgsSymbolLayer, QgsTextFormat, QgsVectorLayerSimpleLabeling)
from qgis.PyQt.QtGui import QColor, QFont, QPainter

QML_DIR = os.path.join(os.path.dirname(os.path.realpath(__file__)), "styles")

SLOPE = [(1, "#f4f1de", "under 5%"), (2, "#e9e3bf", "5 to 10%"), (3, "#d9c79a", "10 to 20%"),
         (4, "#c9a26b", "20 to 30%"), (5, "#b5714a", "30 to 50%"), (6, "#8c3b2e", "over 50%")]
TPI = [(1, "#5b8fb9", "valley"), (2, "#ffffff00", "slope / flat"), (3, "#c48a3a", "ridge or spur")]
WATER = "#2f6f9f"


def _qc(c):
    """'#rrggbb' or '#rrggbbaa' (CSS order; Qt alone would read 8 digits as #aarrggbb)."""
    c = c.lstrip("#")
    if len(c) == 8:
        return QColor(int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), int(c[6:8], 16))
    return QColor("#" + c)


def _paletted(layer, classes, opacity):
    cl = [QgsPalettedRasterRenderer.Class(v, _qc(c), lab) for v, c, lab in classes]
    layer.setRenderer(QgsPalettedRasterRenderer(layer.dataProvider(), 1, cl))
    layer.setOpacity(opacity)


def _ramp(layer, stops, opacity, discrete=False):
    """stops: [(value, '#rrggbbaa' or '#rrggbb', label)]"""
    sh = QgsColorRampShader()
    sh.setColorRampType(QgsColorRampShader.Type.Discrete if discrete else QgsColorRampShader.Type.Interpolated)
    sh.setColorRampItemList([QgsColorRampShader.ColorRampItem(v, _qc(c), lab) for v, c, lab in stops])
    rs = QgsRasterShader()
    rs.setRasterShaderFunction(sh)
    r = QgsSingleBandPseudoColorRenderer(layer.dataProvider(), 1, rs)
    r.setClassificationMin(stops[0][0])
    r.setClassificationMax(stops[-1][0])
    layer.setRenderer(r)
    layer.setOpacity(opacity)


def _labels(layer, expr, size=7.5, color="#1f4e73", placement=None):
    s = QgsPalLayerSettings()
    s.isExpression = True
    s.fieldName = expr
    fmt = QgsTextFormat()
    fmt.setFont(QFont("Helvetica"))
    fmt.setSize(size)
    fmt.setColor(QColor(color))
    buf = fmt.buffer()
    buf.setEnabled(True)
    buf.setSize(0.8)
    buf.setColor(QColor(255, 255, 255, 200))
    fmt.setBuffer(buf)
    s.setFormat(fmt)
    if placement is not None:
        s.placement = placement
    layer.setLabeling(QgsVectorLayerSimpleLabeling(s))
    layer.setLabelsEnabled(True)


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
        elif style == "wetness":
            _ramp(layer, [(4, "#ffffff00", "dry"), (7, "#bcd7ea", ""), (10, "#5b9bd1", ""),
                          (14, "#1f5f94", "wet")], 0.6)
        elif style == "hand":
            _ramp(layer, [(0, "#2f6f9f", "0 m"), (1, "#8fbfdf", "1 m"), (3, "#e6f0f7", "3 m"),
                          (6, "#ffffff00", "6 m +")], 0.6)
        elif style == "flow_acc":
            _ramp(layer, [(0, "#ffffff00", ""), (500, "#c6dbef", "0.05 ha"), (5000, "#6baed6", "0.5 ha"),
                          (50000, "#2171b5", "5 ha"), (500000, "#08306b", "50 ha")], 0.7)
        elif style == "spreading_flow":
            _ramp(layer, [(25, "#c6dbef00", ""), (80, "#9ecae178", "80 m²"), (300, "#6baed6b4", "300 m²"),
                          (1000, "#3182bdd7", "0.1 ha"), (5000, "#08519cf0", "0.5 ha"), (30000, "#08306bff", "3 ha +")],
                  1.0)
            layer.setBlendMode(QPainter.CompositionMode.CompositionMode_Multiply)
        elif style == "depth_to_water":
            _ramp(layer, [(0.25, "#01665ed2", "under 0.25 m (wet)"), (0.5, "#35978faa", "0.25 to 0.5 m"),
                          (1, "#80cdc182", "0.5 to 1 m (moist)"), (2, "#c7eae550", "1 to 2 m"),
                          (1e9, "#ffffff00", "over 2 m (dry)")], 1.0, discrete=True)
            layer.setBlendMode(QPainter.CompositionMode.CompositionMode_Multiply)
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
        elif style == "drainage":
            sym = QgsLineSymbol.createSimple({"color": WATER, "width": "0.2", "capstyle": "round",
                                              "joinstyle": "round"})
            sym.symbolLayer(0).setDataDefinedProperty(
                QgsSymbolLayer.Property.StrokeWidth,
                QgsProperty.fromExpression("min(1.4, 0.15 + 0.35 * log10(1 + \"area_ha\" * 10))"))
            layer.setRenderer(QgsSingleSymbolRenderer(sym))
            layer.setOpacity(0.85)
        elif style == "catchments":
            sym = QgsFillSymbol.createSimple({"color": "47,111,159,28", "outline_color": "47,111,159,190",
                                              "outline_width": "0.35", "outline_style": "dash"})
            layer.setRenderer(QgsSingleSymbolRenderer(sym))
        elif style == "inflow_points":
            sym = QgsMarkerSymbol.createSimple({"name": "circle", "color": "255,255,255,255",
                                                "outline_color": WATER, "outline_width": "0.5", "size": "2.4"})
            layer.setRenderer(QgsSingleSymbolRenderer(sym))
            _labels(layer, "\"label\"")
    layer.triggerRepaint()
