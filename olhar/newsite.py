"""New site: a boundary and a terrain model from the current project become a site folder with site.yaml."""
import os
import re

from qgis.core import (Qgis, QgsCoordinateTransform, QgsProject, QgsRasterLayer, QgsVectorFileWriter,
                       QgsVectorLayer, QgsWkbTypes)
from qgis.gui import QgsFileWidget, QgsMapLayerComboBox
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QLabel, QLineEdit,
                                 QListWidget, QListWidgetItem, QMessageBox, QVBoxLayout)

DTM_HINT = re.compile(r"(mdt|dtm|dem|terrain|elev|lidar)", re.I)


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-") or "site"


class NewSiteDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Olhar · new site")
        self.setMinimumWidth(460)
        lay = QVBoxLayout(self)
        intro = QLabel("A site is one piece of land: a boundary, a terrain model and the analysis settings. "
                       "Olhar writes them to a folder you choose, with the results beside them.")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        form = QFormLayout()
        self.name = QLineEdit()
        form.addRow("Name", self.name)

        self.boundary = QgsMapLayerComboBox()
        flt = getattr(Qgis, "LayerFilter", None)
        try:
            self.boundary.setFilters(flt.PolygonLayer if flt else 0x8)
        except Exception:
            pass
        form.addRow("Boundary layer", self.boundary)
        self.only_sel = QLabel("")
        form.addRow("", self.only_sel)
        self.boundary.layerChanged.connect(self._boundary_changed)

        self.dtms = QListWidget()
        self.dtms.setMaximumHeight(130)
        for lyr in QgsProject.instance().mapLayers().values():
            if isinstance(lyr, QgsRasterLayer) and lyr.providerType() == "gdal" and lyr.bandCount() == 1:
                it = QListWidgetItem(lyr.name())
                it.setData(Qt.ItemDataRole.UserRole, lyr.id())
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                it.setCheckState(Qt.CheckState.Unchecked)
                self.dtms.addItem(it)
        form.addRow("Terrain model (DTM)", self.dtms)
        hint = QLabel("Tick the bare-earth terrain raster(s) covering the land and its surroundings. "
                      "Several tiles are joined.")
        hint.setWordWrap(True)
        form.addRow("", hint)

        self.res = QDoubleSpinBox()
        self.res.setRange(0.1, 30)
        self.res.setDecimals(2)
        self.res.setSingleStep(0.25)
        self.res.setValue(0.5)
        self.res.setSuffix(" m")
        form.addRow("Analysis grid", self.res)

        self.folder = QgsFileWidget()
        self.folder.setStorageMode(QgsFileWidget.StorageMode.GetDirectory)
        form.addRow("Site folder", self.folder)
        lay.addLayout(form)

        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.name.textChanged.connect(self._default_folder)
        self.dtms.itemChanged.connect(self._dtm_changed)
        self.site_path = None
        self._boundary_changed(self.boundary.currentLayer())
        self._preselect()

    def _preselect(self):
        for i in range(self.dtms.count()):
            it = self.dtms.item(i)
            if DTM_HINT.search(it.text()) and not re.search(r"hillshade|slope|aspect", it.text(), re.I):
                it.setCheckState(Qt.CheckState.Checked)
                break

    def _boundary_changed(self, lyr):
        if isinstance(lyr, QgsVectorLayer):
            n = lyr.selectedFeatureCount()
            self.only_sel.setText(f"Uses the {n} selected feature(s)" if n else "Uses all features in the layer")
            if not self.name.text():
                self.name.setText(lyr.name())

    def _dtm_changed(self, item):
        lyr = QgsProject.instance().mapLayer(item.data(Qt.ItemDataRole.UserRole))
        if item.checkState() == Qt.CheckState.Checked and lyr:
            px = lyr.rasterUnitsPerPixelX()
            if px > 0 and not lyr.crs().isGeographic():
                self.res.setValue(max(px, 0.25))

    def _default_folder(self, text):
        proj = QgsProject.instance().absolutePath()
        base = os.path.join(proj, "olhar") if proj else os.path.join(os.path.expanduser("~"), "Documents", "Olhar")
        self.folder.setFilePath(os.path.join(base, slug(text)))

    def _checked_dtms(self):
        out = []
        for i in range(self.dtms.count()):
            it = self.dtms.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                lyr = QgsProject.instance().mapLayer(it.data(Qt.ItemDataRole.UserRole))
                if lyr:
                    out.append(lyr)
        return out

    def _ok(self):
        try:
            self.site_path = write_site(self.name.text().strip(), self.boundary.currentLayer(), self._checked_dtms(),
                                        self.res.value(), self.folder.filePath().strip())
        except Exception as e:
            QMessageBox.warning(self, "Olhar", str(e))
            return
        self.accept()


def write_site(name, boundary, dtms, res, folder):
    if not name:
        raise ValueError("Give the site a name.")
    if not isinstance(boundary, QgsVectorLayer) or boundary.featureCount() == 0:
        raise ValueError("Choose a boundary layer with at least one polygon.")
    if not dtms:
        raise ValueError("Tick at least one terrain model (DTM).")
    crs = dtms[0].crs()
    if not crs.isValid() or crs.isGeographic():
        raise ValueError("The terrain model needs a projected CRS in metres (for example ETRS89 / PT-TM06, "
                         "EPSG:3763). Reproject it first.")
    paths = []
    for d in dtms:
        src = d.source().split("|")[0]
        if not os.path.isfile(src):
            raise ValueError(f"'{d.name()}' is not a file on disk ({src}).")
        if d.crs() != crs:
            raise ValueError(f"'{d.name()}' has a different CRS from '{dtms[0].name()}'.")
        paths.append(src)
    if not folder:
        raise ValueError("Choose a site folder.")
    os.makedirs(folder, exist_ok=True)
    site_yaml = os.path.join(folder, "site.yaml")
    if os.path.exists(site_yaml):
        raise ValueError(f"{site_yaml} already exists. Open it instead, or choose another folder.")

    bpath = os.path.join(folder, "boundary.gpkg")
    opts = QgsVectorFileWriter.SaveVectorOptions()
    opts.driverName = "GPKG"
    opts.layerName = "boundary"
    opts.onlySelectedFeatures = boundary.selectedFeatureCount() > 0
    opts.ct = QgsCoordinateTransform(boundary.crs(), crs, QgsProject.instance())
    res_w = QgsVectorFileWriter.writeAsVectorFormatV3(boundary, bpath, QgsProject.instance().transformContext(), opts)
    if res_w[0] != QgsVectorFileWriter.WriterError.NoError:
        raise RuntimeError(f"Could not write the boundary: {res_w[1]}")

    dtm_lines = "\n".join(f"  - {p}" for p in paths)
    text = f"""# Olhar site: {name}
# Written by the Olhar plugin. Edit freely; relative paths resolve against this folder.

name: {slug(name)}
crs: {crs.authid() or crs.toWkt()}
resolution_m: {res:g}
output_dir: out

boundary: boundary.gpkg
buffer_m: 150             # analysis window = boundary extent grown by this much

dtm:
{dtm_lines}

terrain:
  smooth_sigma_m: 1.0     # slope, aspect, contours and valleys/ridges use a lightly smoothed DTM
  contour_interval_m: 0.5
  contour_major_m: [1, 5]
  slope_classes_pct: [5, 10, 20, 30, 50]
  tpi_radius_m: 20

hydrology:
  extent: buffer          # route water over the window grown by buffer_m, so catchments are not cut short
  buffer_m: 500
  stream_threshold_m2: 5000
  storm_mm: 50
  rain_mm_yr: [800, 1200] # set to the local normal
  inflows: []             # points where outside water enters: - {{name: A, x: ..., y: ...}}
"""
    with open(site_yaml, "w") as f:
        f.write(text)
    return site_yaml
