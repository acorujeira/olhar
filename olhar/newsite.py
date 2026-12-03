"""New site: a boundary and a terrain model from the current project become a site folder with site.yaml.

With no local terrain model, Olhar can download a global 30 m one (Copernicus GLO-30) for the site."""
import math
import os
import re

from qgis.core import (Qgis, QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsProject, QgsRasterLayer,
                       QgsVectorFileWriter, QgsVectorLayer, QgsWkbTypes)
from qgis.gui import QgsFileWidget, QgsMapLayerComboBox
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (QApplication, QCheckBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
                                 QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QVBoxLayout)

from . import globaldem

GLOBAL_RES = 10.0   # analysis grid for the 30 m global model: interpolated, so contours and flow lines run smoothly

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
        self.fetch = QCheckBox("No terrain model? Download a global 30 m one (Copernicus)")
        self.fetch.setToolTip("Free, worldwide, no login. Coarse: it shows the shape of the land and the "
                              "catchments around it, not small features. It includes tree canopy and buildings.")
        self.fetch.toggled.connect(self._fetch_toggled)
        form.addRow("", self.fetch)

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

    def _fetch_toggled(self, on):
        self.dtms.setEnabled(not on)
        if on:
            self.res.setValue(GLOBAL_RES)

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
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self.site_path = write_site(self.name.text().strip(), self.boundary.currentLayer(),
                                        [] if self.fetch.isChecked() else self._checked_dtms(),
                                        self.res.value(), self.folder.filePath().strip(),
                                        fetch_global=self.fetch.isChecked())
        except Exception as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "Olhar", str(e))
            return
        QApplication.restoreOverrideCursor()
        self.accept()


def scaled_settings(res):
    """Defaults that suit the analysis grid: a 30 m model wants coarser contours and wider windows than LiDAR."""
    for limit, ci in ((1, 0.5), (2, 1.0), (5, 2.0), (15, 5.0), (math.inf, 10.0)):
        if res <= limit:
            break
    return {
        "smooth_sigma_m": 1.0 if res < 5 else 2 * res,
        "contour_interval_m": ci,
        "contour_major_m": [2 * ci, 10 * ci],
        "tpi_radius_m": max(20.0, 15 * res),
        "stream_threshold_m2": 5000.0 if res < 5 else max(50000.0, 500 * res * res),  # coarse data: start lines at 5 ha
        "hydro_buffer_m": 500 if res < 5 else 1500,
    }


def _metric_crs(boundary):
    """The project CRS if it is a local metric grid covering the land, otherwise the UTM zone at its centre.

    Web Mercator (QGIS's default once a web basemap is added) is skipped: its metres are stretched away
    from the equator (by about 18% in Israel, 30% in Portugal)."""
    c = boundary.extent().center()
    ct = QgsCoordinateTransform(boundary.crs(), QgsCoordinateReferenceSystem("EPSG:4326"), QgsProject.instance())
    c = ct.transform(c)
    pcrs = QgsProject.instance().crs()
    if (pcrs.isValid() and not pcrs.isGeographic() and pcrs.authid() not in ("EPSG:3857", "EPSG:900913")
            and "mercator" not in pcrs.description().lower()):
        b = pcrs.bounds()   # area of use, lon/lat
        if b.isEmpty() or b.contains(c):
            return pcrs
    return QgsCoordinateReferenceSystem(f"EPSG:{globaldem.utm_epsg(c.x(), c.y())}")


def _fetch_global(boundary, crs, folder, pad_m):
    """Download Copernicus GLO-30 around the boundary, padded so catchments have room."""
    ct = QgsCoordinateTransform(boundary.crs(), QgsCoordinateReferenceSystem("EPSG:4326"), QgsProject.instance())
    if boundary.selectedFeatureCount():
        ext = boundary.boundingBoxOfSelected()
    else:
        ext = boundary.extent()
    e = ct.transformBoundingBox(ext)
    lat = (e.yMinimum() + e.yMaximum()) / 2
    dlat = pad_m / 111_000
    dlon = pad_m / (111_000 * max(0.2, math.cos(math.radians(lat))))
    os.makedirs(os.path.join(folder, "dtm"), exist_ok=True)
    out = os.path.join(folder, "dtm", "copernicus_glo30.tif")
    globaldem.fetch(e.xMinimum() - dlon, e.yMinimum() - dlat, e.xMaximum() + dlon, e.yMaximum() + dlat,
                    crs.authid() or crs.toWkt(), out)
    return out


def write_site(name, boundary, dtms, res, folder, fetch_global=False):
    if not name:
        raise ValueError("Give the site a name.")
    if not isinstance(boundary, QgsVectorLayer) or boundary.featureCount() == 0:
        raise ValueError("Choose a boundary layer with at least one polygon.")
    if not dtms and not fetch_global:
        raise ValueError("Tick at least one terrain model (DTM), or download the global one.")
    crs = _metric_crs(boundary) if fetch_global else dtms[0].crs()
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
    S = scaled_settings(res)
    source = ""
    if fetch_global:
        paths = [_fetch_global(boundary, crs, folder, 150 + S["hydro_buffer_m"] + 500)]
        source = (f"# Terrain: Copernicus DEM GLO-30 (about 30 m, a surface model: includes canopy and buildings),\n"
                  f"# resampled to a {res:g} m grid. Credit: {globaldem.CREDIT}\n")

    bpath = os.path.join(folder, "boundary.gpkg")
    opts = QgsVectorFileWriter.SaveVectorOptions()
    opts.driverName = "GPKG"
    opts.layerName = "boundary"
    opts.onlySelectedFeatures = boundary.selectedFeatureCount() > 0
    opts.ct = QgsCoordinateTransform(boundary.crs(), crs, QgsProject.instance())
    res_w = QgsVectorFileWriter.writeAsVectorFormatV3(boundary, bpath, QgsProject.instance().transformContext(), opts)
    if res_w[0] != QgsVectorFileWriter.WriterError.NoError:
        raise RuntimeError(f"Could not write the boundary: {res_w[1]}")

    dtm_lines = "\n".join(f"  - {os.path.relpath(p, folder) if p.startswith(folder) else p}" for p in paths)
    text = f"""# Olhar site: {name}
# Written by the Olhar plugin. Edit freely; relative paths resolve against this folder.
{source}
name: {slug(name)}
crs: {crs.authid() or crs.toWkt()}
resolution_m: {res:g}
output_dir: out

boundary: boundary.gpkg
buffer_m: 150             # analysis window = boundary extent grown by this much

dtm:
{dtm_lines}

terrain:
  smooth_sigma_m: {S['smooth_sigma_m']:g}     # slope, aspect, contours and valleys/ridges use a lightly smoothed DTM
  contour_interval_m: {S['contour_interval_m']:g}
  contour_major_m: [{S['contour_major_m'][0]:g}, {S['contour_major_m'][1]:g}]
  slope_classes_pct: [5, 10, 20, 30, 50]
  tpi_radius_m: {S['tpi_radius_m']:g}

hydrology:
  extent: buffer          # route water over the window grown by buffer_m, so catchments are not cut short
  buffer_m: {S['hydro_buffer_m']:g}
  stream_threshold_m2: {S['stream_threshold_m2']:g}
  storm_mm: 50
  rain_mm_yr: [800, 1200] # set to the local normal (a dry site may be 200 to 500)
  inflows: []             # points where outside water enters: - {{name: A, x: ..., y: ...}}
"""
    with open(site_yaml, "w") as f:
        f.write(text)
    return site_yaml
