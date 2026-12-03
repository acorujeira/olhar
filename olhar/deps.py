"""Finding what the engine needs: a Python that can run it, and WhiteboxTools.

The engine runs on QGIS's own Python (it already ships GDAL, numpy, scipy, matplotlib and
PyYAML), started as a separate process. WhiteboxTools is found in settings, the Olhar data
folder or PATH, or downloaded from whiteboxgeo.com on first use.
"""
import os
import platform
import shutil
import stat
import subprocess
import sys
import zipfile

from qgis.core import QgsApplication, QgsBlockingNetworkRequest, QgsSettings
from qgis.PyQt.QtCore import QUrl
from qgis.PyQt.QtNetwork import QNetworkRequest

PKG = __name__.split(".")[0]
PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
PARENT_DIR = os.path.dirname(PLUGIN_DIR)
ENGINE_MODULE = f"{PKG}.engine"

WBT_SETTING = "olhar/wbt_path"
WBT_BASE = "https://www.whiteboxgeo.com"
WBT_URLS = {
    ("Darwin", "arm64"): f"{WBT_BASE}/WBT_Darwin/WhiteboxTools_darwin_m_series.zip",
    ("Darwin", "x86_64"): f"{WBT_BASE}/WBT_Darwin/WhiteboxTools_darwin_amd64.zip",
    ("Linux", "x86_64"): f"{WBT_BASE}/WBT_Linux/WhiteboxTools_linux_amd64.zip",
    ("Windows", "AMD64"): f"{WBT_BASE}/WBT_Windows/WhiteboxTools_win_amd64.zip",
}

_python = None


def data_dir():
    d = os.path.join(QgsApplication.qgisSettingsDirPath(), "olhar")
    os.makedirs(d, exist_ok=True)
    return d


# ---- Python for the engine
def engine_env():
    env = {
        "PYTHONHOME": sys.prefix,
        "PYTHONPATH": os.pathsep.join([PARENT_DIR] + [p for p in sys.path if p and os.path.isdir(p)]),
        "PYTHONNOUSERSITE": "1",
        "PYTHONUNBUFFERED": "1",
    }
    for k in ("GDAL_DATA", "PROJ_DATA", "PROJ_LIB"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    return env


def _candidates():
    v = f"{sys.version_info.major}.{sys.version_info.minor}"
    exe_dir = os.path.dirname(sys.executable)
    c = []
    if os.name == "nt":
        c += [os.path.join(sys.prefix, "python.exe"), os.path.join(sys.prefix, "python3.exe"),
              os.path.join(exe_dir, "python.exe"), os.path.join(exe_dir, "python3.exe")]
    else:
        c += [os.path.join(exe_dir, f"python{v}"), os.path.join(exe_dir, "python3"), os.path.join(exe_dir, "python"),
              os.path.join(sys.prefix, "bin", f"python{v}"), os.path.join(sys.prefix, "bin", "python3"),
              # QGIS 3 macOS bundles keep Python under Contents/MacOS/bin
              os.path.join(exe_dir, "bin", f"python{v}"), os.path.join(exe_dir, "bin", "python3")]
    for name in (f"python{v}", "python3", "python"):
        w = shutil.which(name)
        if w:
            c.append(w)
    return list(dict.fromkeys(c))


def _works(py, env):
    test = "import numpy, scipy.ndimage, scipy.signal, yaml, matplotlib; from osgeo import gdal, ogr, osr"
    try:
        r = subprocess.run([py, "-c", test], env={**os.environ, **env}, capture_output=True, text=True, timeout=90)
        return r.returncode == 0
    except Exception:
        return False


def engine_python():
    """Return (python executable, env overrides) able to run the engine, or raise RuntimeError."""
    global _python
    env = engine_env()
    if _python:
        return _python, env
    for py in _candidates():
        if os.path.isfile(py) and os.access(py, os.X_OK) and _works(py, env):
            _python = py
            return py, env
    raise RuntimeError("Olhar could not find a Python with GDAL, numpy, scipy and PyYAML to run its analysis. "
                       f"Tried: {', '.join(_candidates()) or 'nothing'}")


# ---- WhiteboxTools
def _wbt_name():
    return "whitebox_tools.exe" if os.name == "nt" else "whitebox_tools"


def _search(root):
    for d, _, files in os.walk(root):
        if _wbt_name() in files:
            return os.path.join(d, _wbt_name())
    return None


def find_wbt():
    s = QgsSettings().value(WBT_SETTING, "") or ""
    if s and os.path.isfile(s):
        return s
    p = _search(os.path.join(data_dir(), "WBT"))
    return p or shutil.which(_wbt_name())


def wbt_url():
    return WBT_URLS.get((platform.system(), platform.machine()))


def download_wbt(task=None):
    """Download and unpack WhiteboxTools into the Olhar data folder. Runs in a QgsTask."""
    url = wbt_url()
    if not url:
        raise RuntimeError(f"No WhiteboxTools download for {platform.system()} {platform.machine()}; "
                           "install it yourself and set its path in Olhar settings.")
    req = QgsBlockingNetworkRequest()
    if task is not None:
        req.downloadProgress.connect(lambda got, total: task.setProgress(100.0 * got / total) if total > 0 else None)
    err = req.get(QNetworkRequest(QUrl(url)), True)
    if err != QgsBlockingNetworkRequest.ErrorCode.NoError:
        raise RuntimeError(f"Download failed: {req.errorMessage()}")
    data = bytes(req.reply().content())
    dest = os.path.join(data_dir(), "WBT")
    os.makedirs(dest, exist_ok=True)
    zp = os.path.join(dest, "wbt.zip")
    with open(zp, "wb") as f:
        f.write(data)
    with zipfile.ZipFile(zp) as z:
        z.extractall(dest)
    os.remove(zp)
    exe = _search(dest)
    if not exe:
        raise RuntimeError("WhiteboxTools downloaded, but the program was not found in the archive")
    os.chmod(exe, os.stat(exe).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return exe
