"""Known flow paths: lines the steward has seen carry water (road edges, rills, ditches).

Each line is snapped, point by point, to the lowest ground within snap_m of the traced position
(tracing by eye is rarely better than a few metres), joined into a 4-connected chain of cells so
D8 flow cannot slip diagonally across it, and lowered by depth_m. The chain keeps the natural fall
of the ground along it, so a road that runs over a crest still sheds both ways.
"""
import os

import numpy as np
from osgeo import ogr, osr

ogr.UseExceptions()


def read_lines(site, specs):
    """[{path, layer?, names?, exclude?, where?, depth_m?, snap_m?}] -> list of (name, [(x, y)...], depth, snap)."""
    dst = osr.SpatialReference()
    dst.SetFromUserInput(site.crs)
    dst.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    out = []
    for spec in specs or []:
        path = site.p(spec["path"])
        ds = ogr.Open(path)
        lyr = ds.GetLayerByName(spec["layer"]) if spec.get("layer") else ds.GetLayer(0)
        src = lyr.GetSpatialRef()
        tr = None
        if src is not None:
            src.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
            tr = osr.CoordinateTransformation(src, dst)
        names = spec.get("names")
        exclude = set(str(x) for x in (spec.get("exclude") or []))
        field = spec.get("name_field", "name")
        if spec.get("where"):
            lyr.SetAttributeFilter(spec["where"])
        for f in lyr:
            nm = f.GetField(field) if field in f.keys() else str(f.GetFID())
            if names and nm not in names:
                continue
            if exclude and (str(nm) in exclude or str(f.GetFID()) in exclude):
                continue
            g = f.GetGeometryRef()
            if g is None:
                continue
            g = g.Clone()
            if tr:
                g.Transform(tr)
            g.FlattenTo2D()
            parts = [g.GetGeometryRef(i) for i in range(g.GetGeometryCount())] if g.GetGeometryCount() else [g]
            for part in parts:
                opts = {k: spec[k] for k in ("grade", "bank_m") if k in spec}
                out.append((nm, part.GetPoints() or [], float(spec.get("depth_m", 0.3)),
                            float(spec.get("snap_m", 3.0)), opts))
        ds = None
    return out


def _densify(pts, step):
    res = []
    for (x0, y0), (x1, y1) in zip(pts[:-1], pts[1:]):
        n = max(1, int(np.ceil(np.hypot(x1 - x0, y1 - y0) / step)))
        for t in np.arange(n) / n:
            res.append((x0 + t * (x1 - x0), y0 + t * (y1 - y0)))
    res.append(pts[-1])
    return res


def _chain4(cells):
    """Join cells into a 4-connected chain (no diagonal steps)."""
    out = [cells[0]]
    for i1, j1 in cells[1:]:
        i0, j0 = out[-1]
        while (i0, j0) != (i1, j1):
            di, dj = np.sign(i1 - i0), np.sign(j1 - j0)
            # step along the axis with the larger remaining gap first
            if abs(i1 - i0) >= abs(j1 - j0) and di:
                i0 += di
            elif dj:
                j0 += dj
            else:
                i0 += di
            out.append((int(i0), int(j0)))
    return out


def burn(z, zmask, gt, lines, log=None):
    """Lower z in place along each line. Returns a boolean mask of burned cells."""
    h, w = z.shape
    res = gt[1]
    burned = np.zeros(z.shape, bool)
    z0 = z.copy()   # ground before any burning, for contour-channel heights
    for line in lines:
        nm, pts, depth, snap = line[:4]
        opts = line[4] if len(line) > 4 else {}
        if len(pts) < 2:
            continue
        r = max(1, int(round(snap / res)))
        cells = []
        for x, y in _densify(pts, res):
            i0, j0 = int((y - gt[3]) / gt[5]), int((x - gt[0]) / gt[1])
            a, b = max(0, i0 - r), max(0, j0 - r)
            sub = np.where(zmask[a:i0 + r + 1, b:j0 + r + 1], np.inf, z[a:i0 + r + 1, b:j0 + r + 1])
            if sub.size == 0 or not np.isfinite(sub).any():
                continue
            # keep the search inside a disc, not a square
            ii, jj = np.mgrid[a:a + sub.shape[0], b:b + sub.shape[1]]
            sub = np.where((ii - i0) ** 2 + (jj - j0) ** 2 <= r * r, sub, np.inf)
            di, dj = np.unravel_index(np.argmin(sub), sub.shape)
            c = (a + di, b + dj)
            if not cells or c != cells[-1]:
                cells.append(c)
        if len(cells) < 2:
            continue
        chain = [(i, j) for i, j in _chain4(cells) if 0 <= i < h and 0 <= j < w and not zmask[i, j]]
        ii = np.array([c[0] for c in chain])
        jj = np.array([c[1] for c in chain])
        # profile along the chain = lowest ground of the snapped cells, smoothed lightly so the
        # connecting cells (which may sit on a bank) don't make a dam
        if opts.get("grade") is not None:
            # contour channel (levada): the ground model can't see a narrow channel under trees, so
            # give it a steady fall from its higher end, set it in, and raise a small bank on both
            # sides so routed water stays in it until its end (Eska 30 Nov: levadas run almost on contour)
            lo2 = np.array([np.median(z0[max(0, i - 1):i + 2, max(0, j - 1):j + 2]) for i, j in chain], float)
            m = max(1, int(round(3.0 / res)))
            if np.median(lo2[-m:]) > np.median(lo2[:m]):
                chain, lo2 = chain[::-1], lo2[::-1]
                ii, jj = ii[::-1], jj[::-1]
            dist = np.concatenate([[0.0], np.cumsum(np.hypot(np.diff(ii), np.diff(jj)) * res)])
            new = np.median(lo2[:m]) - depth - float(opts["grade"]) * dist
            done = burned[ii, jj]
            z[ii, jj] = np.where(done, np.minimum(z[ii, jj], new), new)
            bank = float(opts.get("bank_m", 0.3))
            inchain = set(chain)
            tail = max(2, int(round(1.0 / res)))
            for n, (i, j) in enumerate(chain[:-tail]):
                for di in (-1, 0, 1):
                    for dj in (-1, 0, 1):
                        c = (i + di, j + dj)
                        if c in inchain or not (0 <= c[0] < h and 0 <= c[1] < w) or zmask[c] or burned[c]:
                            continue
                        z[c] = max(z[c], new[n] + bank)
            burned[ii, jj] = True
            if log:
                log(f"  contour channel '{nm}': {len(chain)} cells, {dist[-1]:.0f} m, from {np.median(lo2[:m]):.2f} m "
                    f"falling {float(opts['grade']) * 100:g}% (ground along it ranged "
                    f"{lo2.min():.2f} to {lo2.max():.2f} m), bank {bank:g} m")
            continue
        prof = z[ii, jj].astype(float)
        k = max(1, int(round(2.0 / res)))
        lo = np.array([prof[max(0, n - k):n + k + 1].min() for n in range(len(prof))])
        new = lo - depth
        z[ii, jj] = np.minimum(z[ii, jj], new)
        burned[ii, jj] = True
        if log:
            log(f"  flow path '{nm}': {len(chain)} cells, {len(chain) * res:.0f} m, lowered {depth:g} m "
                f"(snapped within {snap:g} m)")
    return burned
