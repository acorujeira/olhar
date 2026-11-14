"""Olhar dock: choose a site, run stages in a separate process, and watch results arrive.

The dock only reads two small JSON files every 1.5 s (status.json, manifest.json) and the
modification times of listed outputs. All computing happens in the engine process.
"""
import glob
import json
import os
import signal
import subprocess

from qgis.core import (Qgis, QgsApplication, QgsCoordinateReferenceSystem, QgsCoordinateTransform,
                       QgsLayerTreeGroup, QgsLayerTreeLayer, QgsProject, QgsRasterLayer, QgsRectangle, QgsSettings, QgsTask,
                       QgsVectorLayer)
from qgis.PyQt.QtCore import QProcess, QProcessEnvironment, Qt, QTimer, QUrl
from qgis.PyQt.QtGui import QDesktopServices
from qgis.PyQt.QtWidgets import (QCheckBox, QDockWidget, QFileDialog, QGroupBox, QHBoxLayout, QLabel,
                                 QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QVBoxLayout, QWidget)

from . import deps, styles

STAGES = [
    ("terrain", "Terrain", "Hillshade, slope, aspect, contours, valleys and ridges"),
    ("hydrology", "Water", "Flow, drainage lines, wetness, height above drainage, catchments"),
]
NEEDS_WBT = {"hydrology"}
KEY = "olhar/key"
OLD_KEYS = ("land_reading/key",)
SITE_SETTING = "olhar/site"  # last site used anywhere; only a starting folder for Open…, never loaded on its own


class OlharPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.dock = None
        self.action = None

    def initGui(self):
        self.dock = OlharDock(self.iface)
        self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock)
        self.action = self.dock.toggleViewAction()
        self.action.setText("Olhar")
        self.iface.addPluginToMenu("Olhar", self.action)

    def unload(self):
        if self.dock:
            self.dock.shutdown()
            self.iface.removePluginMenu("Olhar", self.action)
            self.iface.removeDockWidget(self.dock)
            self.dock.deleteLater()
            self.dock = None


def _read_yaml(path):
    import yaml
    with open(path) as f:
        return yaml.safe_load(f) or {}


def _out_dir(path, y=None):
    """Output folder of a site.yaml (output_dir, relative to the yaml's folder)."""
    y = _read_yaml(path) if y is None else y
    base = os.path.dirname(os.path.abspath(path))
    out = os.path.expanduser(str(y.get("output_dir", "out")))
    return out if os.path.isabs(out) else os.path.normpath(os.path.join(base, out))


def _alive(pid):
    if not pid:
        return False
    if os.name == "nt":
        r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True)
        return str(pid) in r.stdout
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


class OlharDock(QDockWidget):
    def __init__(self, iface):
        super().__init__("Olhar")
        self.setObjectName("OlharDock")
        self.iface = iface
        self.site = None
        self.site_name = None
        self.out = None
        self.pid = None
        self.seen = {}
        self.status_mtime = 0
        self.window = None
        self.crs = None
        self._task = None

        w = QWidget()
        lay = QVBoxLayout(w)

        self.site_label = QLabel("No site yet")
        self.site_label.setWordWrap(True)
        self.site_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.site_label)
        row = QHBoxLayout()
        for text, tip, fn in [("New site…", "Make a site from a boundary and a terrain model in this project",
                               self.new_site),
                              ("Open…", "Open an existing site.yaml", self.open_site),
                              ("Settings", "Open site.yaml in your text editor", self.edit_site)]:
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            row.addWidget(b)
        lay.addLayout(row)

        box = QGroupBox("Read the land")
        bl = QVBoxLayout(box)
        self.checks = {}
        for name, label, tip in STAGES:
            c = QCheckBox(label)
            c.setToolTip(tip)
            c.setChecked(True)
            bl.addWidget(c)
            self.checks[name] = c
        self.force = QCheckBox("Rerun even if up to date")
        bl.addWidget(self.force)
        rr = QHBoxLayout()
        self.run_btn = QPushButton("Run")
        self.run_btn.clicked.connect(self.run)
        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop)
        rr.addWidget(self.run_btn)
        rr.addWidget(self.stop_btn)
        bl.addLayout(rr)
        lay.addWidget(box)

        self.state = QLabel("")
        self.state.setWordWrap(True)
        lay.addWidget(self.state)
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        lay.addWidget(self.bar)
        self.logbox = QPlainTextEdit()
        self.logbox.setReadOnly(True)
        self.logbox.setMaximumBlockCount(300)
        lay.addWidget(self.logbox, 1)
        r2 = QHBoxLayout()
        for text, fn in [("Zoom to site", self.zoom), ("Reload layers", self.reload_all),
                         ("Output folder", self.open_folder)]:
            b = QPushButton(text)
            b.clicked.connect(fn)
            r2.addWidget(b)
        lay.addLayout(r2)
        self.setWidget(w)

        QgsProject.instance().readProject.connect(self._on_read)
        QgsProject.instance().cleared.connect(self._clear_site)
        self._from_project()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(1500)

    def shutdown(self):
        self.timer.stop()
        try:
            QgsProject.instance().readProject.disconnect(self._on_read)
            QgsProject.instance().cleared.disconnect(self._clear_site)
        except Exception:
            pass

    def _on_read(self, *args):
        self._from_project()

    # ---- site
    def _from_project(self):
        """Each project shows only its own site: the one saved in the project, or the one its
        Olhar layers come from. A project with neither gets no site, so nothing loads into it."""
        path, ok = QgsProject.instance().readEntry("olhar", "site", "")
        if not (path and os.path.isfile(path)):
            path = self._site_from_layers()
        if path:
            self.set_site(path, save=False)
        else:
            self._clear_site()

    def _site_from_layers(self):
        """site.yaml behind Olhar layers already in this project (projects saved before the site entry)."""
        for lyr in QgsProject.instance().mapLayers().values():
            key = lyr.customProperty(KEY) or next((lyr.customProperty(o) for o in OLD_KEYS
                                                   if lyr.customProperty(o)), None)
            if not key:
                continue
            rel = os.path.normpath(str(key).split("|")[0])
            src = os.path.normpath(lyr.source().split("|")[0])
            if not src.endswith(os.sep + rel):
                continue
            out = src[: -len(rel) - 1]
            base = os.path.dirname(out)
            for c in [os.path.join(base, "site.yaml")] + sorted(glob.glob(os.path.join(base, "*.yaml"))):
                try:
                    if os.path.isfile(c) and _out_dir(c) == out:
                        return c
                except Exception:
                    continue
        return None

    def _clear_site(self, *args):
        self.site = self.site_name = self.out = self.pid = None
        self.seen = {}
        self.status_mtime = 0
        self._last = None
        self.window = self.crs = None
        self.site_label.setText("No site in this project. Use New site… or Open….")
        self.logbox.clear()
        self.state.setText("")
        self.bar.setValue(0)
        self.run_btn.setEnabled(self._task is None)
        self.stop_btn.setEnabled(False)

    def set_site(self, path, save=True):
        try:
            y = _read_yaml(path)
        except Exception as e:
            QMessageBox.warning(self, "Olhar", f"Could not read {path}:\n{e}")
            return
        base = os.path.dirname(os.path.abspath(path))
        self.site = os.path.abspath(path)
        self.site_name = y.get("name") or os.path.basename(base)
        self.out = _out_dir(path, y)
        self.seen = {}
        self.status_mtime = 0
        self.pid = None
        self.window, self.crs = None, y.get("crs")
        try:
            from .engine.config import load
            self.window = list(load(self.site).window)
        except Exception:
            pass
        self.site_label.setText(f"<b>{self.site_name}</b><br><span style='color:#777'>{self.site}</span>")
        self.logbox.clear()
        self.state.setText("")
        self.bar.setValue(0)
        if save:
            QgsProject.instance().writeEntry("olhar", "site", self.site)
            QgsSettings().setValue(SITE_SETTING, self.site)
        self.poll()

    def new_site(self):
        from .newsite import NewSiteDialog
        d = NewSiteDialog(self)
        if d.exec() and d.site_path:
            self.set_site(d.site_path)
            self.iface.messageBar().pushMessage("Olhar", f"Site written to {d.site_path}. Press Run.",
                                                Qgis.MessageLevel.Success, 6)

    def open_site(self):
        last = QgsSettings().value(SITE_SETTING, "") or ""
        start = os.path.dirname(self.site or last) if (self.site or last) else os.path.expanduser("~")
        p, _ = QFileDialog.getOpenFileName(self, "Open Olhar site", start, "Olhar site (site.yaml *.yaml)")
        if p:
            self.set_site(p)

    def edit_site(self):
        if self.site:
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.site))

    def open_folder(self):
        if self.out:
            os.makedirs(self.out, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.out))

    # ---- running
    def _stages(self):
        return [n for n, _, _ in STAGES if self.checks[n].isChecked()]

    def run(self):
        if not self.site:
            QMessageBox.information(self, "Olhar", "Make or open a site first.")
            return
        if self.pid and _alive(self.pid):
            return
        stages = self._stages()
        if not stages:
            return
        wbt = deps.find_wbt()
        if not wbt and NEEDS_WBT & set(stages):
            if not deps.wbt_url():
                QMessageBox.warning(self, "Olhar", "Water analysis needs WhiteboxTools, and there is no download "
                                    "for this computer. Install it and set olhar/wbt_path in the QGIS settings.")
                return
            q = QMessageBox.question(self, "Olhar", "Water analysis uses WhiteboxTools (free and open source, "
                                     "about 25 MB, from whiteboxgeo.com). Download it now?")
            if q != QMessageBox.StandardButton.Yes:
                return
            self._download_wbt()
            return
        try:
            py, env = deps.engine_python()
        except RuntimeError as e:
            QMessageBox.warning(self, "Olhar", str(e))
            return
        os.makedirs(self.out, exist_ok=True)
        args = ["-m", deps.ENGINE_MODULE, "run", self.site, "--stages", ",".join(stages)]
        if self.force.isChecked():
            args.append("--force")
        penv = QProcessEnvironment.systemEnvironment()
        for k, v in env.items():
            penv.insert(k, v)
        if wbt:
            penv.insert("OLHAR_WBT", wbt)
        proc = QProcess()
        proc.setProgram(py)
        proc.setArguments(args)
        proc.setProcessEnvironment(penv)
        proc.setWorkingDirectory(os.path.dirname(self.site))
        proc.setStandardOutputFile(os.path.join(self.out, "stdout.log"))
        proc.setStandardErrorFile(os.path.join(self.out, "stderr.log"))
        res = proc.startDetached()
        ok, pid = res if isinstance(res, tuple) else (bool(res), None)
        if not ok:
            QMessageBox.warning(self, "Olhar", f"Could not start the analysis with {py}.")
            return
        self.pid = pid
        self.run_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.state.setText(f"Starting: {', '.join(stages)}…")
        self.bar.setValue(0)
        self.status_mtime = 0

    def stop(self):
        if not self.pid:
            return
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(self.pid), "/T", "/F"], capture_output=True)
            else:
                os.kill(int(self.pid), signal.SIGTERM)
        except OSError:
            pass
        self.state.setText("Stopping…")

    def _download_wbt(self):
        self.state.setText("Downloading WhiteboxTools…")
        self.run_btn.setEnabled(False)

        def done(exception, result=None):
            self.run_btn.setEnabled(True)
            self._task = None
            if exception or not result:
                self.state.setText("")
                QMessageBox.warning(self, "Olhar", f"WhiteboxTools download failed:\n{exception}")
                return
            QgsSettings().setValue(deps.WBT_SETTING, result)
            self.state.setText("WhiteboxTools ready.")
            self.run()

        self._task = QgsTask.fromFunction("Olhar: downloading WhiteboxTools", deps.download_wbt, on_finished=done)
        QgsApplication.taskManager().addTask(self._task)

    # ---- polling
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
        self.poll()

    def poll(self):
        if not self.out or not os.path.isdir(self.out):
            return
        try:
            self._poll_status()
            self._poll_manifest()
        except Exception as e:  # a half-read file or a closed project must never disturb QGIS
            self.state.setText(f"Waiting… ({e})")

    def _poll_status(self):
        p = os.path.join(self.out, "status.json")
        if not os.path.exists(p):
            return
        m = os.path.getmtime(p)
        s = None
        if m != self.status_mtime:
            self.status_mtime = m
            s = json.load(open(p))
            self._last = s
        s = s or getattr(self, "_last", None)
        if not s:
            return
        state = s.get("state", "")
        pid = s.get("pid")
        running = state == "running" and (os.name == "nt" or _alive(pid))
        if state == "running" and not running:
            state = "ended without finishing (stopped or crashed)"
        if running:
            self.pid = pid
        self.run_btn.setEnabled(not running and self._task is None)
        self.stop_btn.setEnabled(running)
        self.window = s.get("window") or self.window
        self.crs = s.get("crs") or self.crs
        if running:
            txt = f"<b>Running</b> · {s.get('stage') or ''}<br>{s.get('step') or ''}"
        elif state == "failed":
            txt = f"<span style='color:#b03a2e'><b>Failed</b></span> · {s.get('error', '')}"
        elif state == "done":
            done = ", ".join(f"{d['stage']} {d['seconds']} s" for d in s.get("stages_done", []))
            txt = f"<b>Done</b> · {s.get('updated', '')}" + (f"<br>{done}" if done else "")
        else:
            txt = f"<b>{state.capitalize()}</b> · {s.get('updated', '')}"
        self.state.setText(txt)
        self.bar.setValue(int(100 * float(s.get("progress") or 0)))
        log = "\n".join(s.get("log", []))
        if log != self.logbox.toPlainText():
            self.logbox.setPlainText(log)
            self.logbox.verticalScrollBar().setValue(self.logbox.verticalScrollBar().maximum())

    def _poll_manifest(self):
        p = os.path.join(self.out, "manifest.json")
        if not os.path.exists(p):
            return
        man = json.load(open(p))
        for e in sorted(man.get("layers", []), key=lambda e: e.get("z", 0)):
            path = os.path.join(self.out, e["path"])
            if not os.path.exists(path):
                continue
            m = os.path.getmtime(path)
            prev = self.seen.get(e["key"])
            if prev and prev[0] == m and QgsProject.instance().mapLayer(prev[1]):
                continue
            if prev is None:
                found = self._adopt(e, path)
                if found:  # saved in the project already: leave it where and as the user left it
                    self.seen[e["key"]] = (m, found)
                    continue
            old = prev[1] if prev and QgsProject.instance().mapLayer(prev[1]) else self._adopt(e, path)
            self._place(e, path, m, old)

    def _adopt(self, e, path):
        """Find a layer from an earlier session (same output) so it is replaced, not duplicated."""
        for lyr in QgsProject.instance().mapLayers().values():
            k = lyr.customProperty(KEY) or next((lyr.customProperty(o) for o in OLD_KEYS
                                                 if lyr.customProperty(o)), None)
            if k == e["key"] and os.path.normpath(lyr.source().split("|")[0]) == os.path.normpath(path):
                return lyr.id()
        return None

    def _group(self, name):
        root = QgsProject.instance().layerTreeRoot()
        top_name = f"Olhar · {self.site_name}"
        top = root.findGroup(top_name)
        if top is None:
            top = root.insertGroup(0, top_name)
        g = top.findGroup(name)
        if g is None:
            g = top.addGroup(name)
        _order_groups(top)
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
            self._prune_empty()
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
        lyr.setCustomProperty(KEY, e["key"])
        lyr.setCustomProperty("olhar/z", e.get("z", 0))
        proj.addMapLayer(lyr, False)
        if index is None:
            z = e.get("z", 0)
            index = 0
            for i, ch in enumerate(group.children()):
                if isinstance(ch, QgsLayerTreeLayer) and ch.layer() is not None:
                    if float(ch.layer().customProperty("olhar/z", ch.layer().customProperty("land_reading/z", 0))) >= z:
                        index = i + 1
        node = group.insertLayer(index, lyr)
        node.setItemVisibilityChecked(bool(visible))
        self.seen[e["key"]] = (mtime, lyr.id())
        _sort_by_z(group)

    def _prune_empty(self):
        """Remove the old 'Live' group (from the first prototype) once its layers have been replaced."""
        root = QgsProject.instance().layerTreeRoot()
        live = root.findGroup("Live")
        if live is not None and not live.findLayers():
            root.removeChildNode(live)


def _sort_by_z(group):
    """Keep layers in a group ordered by their olhar z (highest on top), so a replaced layer can't
    stay above the layers it should sit under (e.g. an opaque hillshade over the water washes)."""
    def z(ch):
        lyr = ch.layer() if isinstance(ch, QgsLayerTreeLayer) else None
        if lyr is None:
            return None
        return float(lyr.customProperty("olhar/z", lyr.customProperty("land_reading/z", 0)))
    kids = list(group.children())
    layers = [(z(ch), i, ch) for i, ch in enumerate(kids) if z(ch) is not None]
    want = [ch for _, _, ch in sorted(layers, key=lambda t: (-t[0], t[1]))]
    have = [ch for ch in kids if z(ch) is not None]
    if want == have:
        return
    start = len(kids) - len(have)  # other nodes (subgroups) stay on top
    for k, ch in enumerate(want):
        clone = ch.clone()
        group.insertChildNode(start + len(want) + k, clone)
    for ch in have:
        group.removeChildNode(ch)


# Stage groups from top to bottom. Terrain holds the opaque hillshade, so it stays at the bottom and
# the water washes (multiply blend) lie over it. Unknown groups go above Terrain in creation order.
GROUP_ORDER = ["Water", "Terrain"]


def _order_groups(top):
    kids = [ch for ch in top.children() if isinstance(ch, QgsLayerTreeGroup)]
    rank = lambda ch: GROUP_ORDER.index(ch.name()) if ch.name() in GROUP_ORDER else -1
    want = sorted(kids, key=lambda ch: (rank(ch), kids.index(ch)))
    if want == kids:
        return
    clones = [ch.clone() for ch in want]
    for ch in kids:
        top.removeChildNode(ch)
    for c in clones:
        top.addChildNode(c)
