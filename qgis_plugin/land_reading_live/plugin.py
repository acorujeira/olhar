"""Land Reading Live: a dock that mirrors a harness run in QGIS.

It only reads two small JSON files every 1.5 s (status.json, manifest.json) and the
modification times of the outputs listed in the manifest. It never computes anything.
"""
import json
import os

from qgis.core import (QgsLayerTreeLayer, QgsProject, QgsRasterLayer, QgsSettings,
                       QgsVectorLayer, QgsCoordinateReferenceSystem, QgsRectangle,
                       QgsCoordinateTransform)
from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtWidgets import (QDockWidget, QFileDialog, QHBoxLayout, QLabel,
                                 QPlainTextEdit, QProgressBar, QPushButton, QVBoxLayout, QWidget)

from . import styles

SETTING = "land_reading_live/folder"


class LivePlugin:
    def __init__(self, iface):
        self.iface = iface
        self.dock = None

    def initGui(self):
        self.dock = LiveDock(self.iface)
        self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock)

    def unload(self):
        if self.dock:
            self.dock.timer.stop()
            self.iface.removeDockWidget(self.dock)
            self.dock.deleteLater()
            self.dock = None


class LiveDock(QDockWidget):
    def __init__(self, iface):
        super().__init__("Land reading · live")
        self.setObjectName("LandReadingLiveDock")
        self.iface = iface
        self.folder = QgsSettings().value(SETTING, "") or ""
        self.seen = {}        # manifest key -> (mtime, layer id)
        self.status_mtime = 0
        self.manifest_mtime = 0
        self.window = None
        self.crs = None

        w = QWidget()
        lay = QVBoxLayout(w)
        row = QHBoxLayout()
        self.folder_label = QLabel()
        self.folder_label.setWordWrap(True)
        pick = QPushButton("Folder…")
        pick.clicked.connect(self.choose)
        row.addWidget(self.folder_label, 1)
        row.addWidget(pick)
        lay.addLayout(row)
        self.state = QLabel("No run yet")
        self.state.setWordWrap(True)
        lay.addWidget(self.state)
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        lay.addWidget(self.bar)
        self.logbox = QPlainTextEdit()
        self.logbox.setReadOnly(True)
        self.logbox.setMaximumBlockCount(200)
        lay.addWidget(self.logbox, 1)
        row2 = QHBoxLayout()
        zoom = QPushButton("Zoom to window")
        zoom.clicked.connect(self.zoom)
        sync = QPushButton("Reload all")
        sync.clicked.connect(self.reload_all)
        row2.addWidget(zoom)
        row2.addWidget(sync)
        lay.addLayout(row2)
        self.setWidget(w)
        self._show_folder()

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(1500)

    # ---- ui
    def _show_folder(self):
        self.folder_label.setText(self.folder or "Choose a site's output folder")

    def choose(self):
        d = QFileDialog.getExistingDirectory(self, "Site output folder", self.folder or os.path.expanduser("~"))
        if d:
            self.folder = d
            QgsSettings().setValue(SETTING, d)
            self.seen = {}
            self.status_mtime = self.manifest_mtime = 0
            self._show_folder()
            self.poll()

    def zoom(self):
        if not self.window or not self.crs:
            return
        rect = QgsRectangle(*self.window)
        src = QgsCoordinateReferenceSystem(self.crs)
        dst = self.iface.mapCanvas().mapSettings().destinationCrs()
        if src.isValid() and dst.isValid() and src != dst:
            rect = QgsCoordinateTransform(src, dst, QgsProject.instance()).transformBoundingBox(rect)
        self.iface.mapCanvas().setExtent(rect)
        self.iface.mapCanvas().refresh()

    def reload_all(self):
        for key in list(self.seen):
            self.seen[key] = (0, self.seen[key][1])
        self.manifest_mtime = 0
        self.poll()

    # ---- polling
    def poll(self):
        if not self.folder or not os.path.isdir(self.folder):
            return
        try:
            self._poll_status()
            self._poll_manifest()
        except Exception as e:  # never let a read error disturb QGIS
            self.state.setText(f"Waiting… ({e})")

    def _poll_status(self):
        p = os.path.join(self.folder, "status.json")
        if not os.path.exists(p):
            return
        m = os.path.getmtime(p)
        if m == self.status_mtime:
            return
        self.status_mtime = m
        s = json.load(open(p))
        self.window, self.crs = s.get("window"), s.get("crs")
        state = s.get("state", "")
        stage, step = s.get("stage"), s.get("step")
        if state == "running":
            txt = f"<b>{s.get('site')}</b> · running · {stage or ''}<br>{step or ''}"
        elif state == "failed":
            txt = f"<b>{s.get('site')}</b> · <span style='color:#b03a2e'>failed</span><br>{s.get('error', '')}"
        else:
            done = ", ".join(f"{d['stage']} {d['seconds']} s" for d in s.get("stages_done", []))
            txt = f"<b>{s.get('site')}</b> · {state} · {s.get('updated', '')}<br>{done}"
        self.state.setText(txt)
        self.bar.setValue(int(100 * float(s.get("progress") or 0)))
        self.logbox.setPlainText("\n".join(s.get("log", [])))
        self.logbox.verticalScrollBar().setValue(self.logbox.verticalScrollBar().maximum())

    def _poll_manifest(self):
        p = os.path.join(self.folder, "manifest.json")
        if not os.path.exists(p):
            return
        man = json.load(open(p))
        for e in sorted(man.get("layers", []), key=lambda e: e.get("z", 0)):
            path = os.path.join(self.folder, e["path"])
            if not os.path.exists(path):
                continue
            m = os.path.getmtime(path)
            prev = self.seen.get(e["key"])
            if prev and prev[0] == m and QgsProject.instance().mapLayer(prev[1]):
                continue
            self._place(e, path, m, prev[1] if prev else None)

    def _group(self, name):
        root = QgsProject.instance().layerTreeRoot()
        top = root.findGroup("Live")
        if top is None:
            top = root.insertGroup(0, "Live")
        g = top.findGroup(name)
        if g is None:
            g = top.addGroup(name)
        return g

    def _place(self, e, path, mtime, old_id):
        proj = QgsProject.instance()
        group = self._group(e.get("group") or "Results")
        visible = e.get("visible", True)
        index = None
        if old_id and proj.mapLayer(old_id):
            node = proj.layerTreeRoot().findLayer(old_id)
            if node is not None:
                visible = node.isVisible()
                parent = node.parent()
                if parent is group:
                    index = parent.children().index(node)
            proj.removeMapLayer(old_id)
        if path.lower().endswith((".tif", ".tiff", ".vrt")):
            lyr = QgsRasterLayer(path, e["name"])
        else:
            uri = f"{path}|layername={e['layer']}" if e.get("layer") else path
            lyr = QgsVectorLayer(uri, e["name"], "ogr")
        if not lyr.isValid():
            return
        try:
            styles.apply(lyr, e.get("style"))
        except Exception:
            pass
        lyr.setCustomProperty("land_reading/key", e["key"])
        lyr.setCustomProperty("land_reading/z", e.get("z", 0))
        proj.addMapLayer(lyr, False)
        if index is None:
            # keep higher z on top within the group
            z = e.get("z", 0)
            index = 0
            for i, ch in enumerate(group.children()):
                if isinstance(ch, QgsLayerTreeLayer) and ch.layer() is not None:
                    if float(ch.layer().customProperty("land_reading/z", 0)) >= z:
                        index = i + 1
        node = group.insertLayer(index, lyr)
        node.setItemVisibilityChecked(bool(visible))
        self.seen[e["key"]] = (mtime, lyr.id())
