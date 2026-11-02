"""Site configuration: one site.yaml per land. Relative paths resolve against the yaml's folder."""
import os

import yaml
from osgeo import ogr, osr

ogr.UseExceptions()
osr.UseExceptions()


class Site:
    def __init__(self, path):
        self.path = os.path.abspath(path)
        self.base = os.path.dirname(self.path)
        with open(self.path) as f:
            self.raw = yaml.safe_load(f) or {}
        r = self.raw
        self.name = r.get("name") or os.path.basename(self.base)
        self.crs = r["crs"]
        self.res = float(r.get("resolution_m", 0.5))
        self.out = self.p(r.get("output_dir", "out"))
        self.dtm = [self.p(x) for x in _list(r.get("dtm"))]
        self.boundary = self.p(r["boundary"]) if r.get("boundary") else None
        self.window = self._window()

    def p(self, x):
        x = os.path.expanduser(str(x))
        return x if os.path.isabs(x) else os.path.normpath(os.path.join(self.base, x))

    def section(self, name, defaults):
        d = dict(defaults)
        d.update(self.raw.get(name) or {})
        return d

    def _window(self):
        r = self.raw
        if r.get("analysis_window"):
            xmin, ymin, xmax, ymax = map(float, r["analysis_window"])
        elif self.boundary:
            xmin, ymin, xmax, ymax = boundary_extent(self.boundary, self.crs)
            b = float(r.get("buffer_m", 150))
            xmin, ymin, xmax, ymax = xmin - b, ymin - b, xmax + b, ymax + b
        else:
            raise ValueError("site.yaml needs analysis_window or boundary")
        res = self.res  # snap to the pixel grid
        snap = lambda v, f: f(v / res) * res
        import math
        return (snap(xmin, math.floor), snap(ymin, math.floor), snap(xmax, math.ceil), snap(ymax, math.ceil))


def boundary_extent(path, crs):
    ds = ogr.Open(path)
    dst = osr.SpatialReference()
    dst.SetFromUserInput(crs)
    dst.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    env = None
    for i in range(ds.GetLayerCount()):
        lyr = ds.GetLayer(i)
        src = lyr.GetSpatialRef()
        tr = None
        if src is not None:
            src.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
            tr = osr.CoordinateTransformation(src, dst)
        for f in lyr:
            g = f.GetGeometryRef()
            if g is None:
                continue
            g = g.Clone()
            if tr:
                g.Transform(tr)
            e = g.GetEnvelope()  # xmin, xmax, ymin, ymax
            env = e if env is None else (min(env[0], e[0]), max(env[1], e[1]), min(env[2], e[2]), max(env[3], e[3]))
    if env is None:
        raise ValueError(f"no geometry in {path}")
    return env[0], env[2], env[1], env[3]


def _list(x):
    if x is None:
        return []
    return x if isinstance(x, list) else [x]


def load(path):
    return Site(path)
