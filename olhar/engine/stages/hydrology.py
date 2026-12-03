"""Hydrology: where water goes on the ground surface.

Breached DTM (least-cost), D8 flow directions and accumulation, drainage lines with the area
draining to them, wetness index (D-infinity), height above the nearest drainage line, and
catchments for named inflow points with storm volumes.

Runs on a wider extent than the site window by default (the whole DTM), because catchments that
reach the edge of the analysis area are cut short. Any catchment that still touches the edge is
flagged and reported as a minimum ("at least").
"""
import math
import os

import numpy as np
from osgeo import gdal, ogr, osr
from scipy import ndimage

from .. import burn, wbt
from ..grid import NODATA, read, write_cog

gdal.UseExceptions()
ogr.UseExceptions()

NAME = "hydrology"
VERSION = 5
DEFAULTS = {
    "extent": "buffer",           # "buffer" = window grown by buffer_m (within the DTM), "dtm" = whole DTM, "window"
    "buffer_m": 500,
    "breach_dist_cells": 200,
    "flat_increment_m": 0.0001,   # gradient given to filled flats and breach paths; must exceed float32
                                  # spacing at the site's elevation (3e-5 m at 450 m), or flats come back
    "stream_threshold_m2": 5000,  # drainage lines start where 0.5 ha drains to a cell
    "inflows": [],                # [{name, x, y}] in the site CRS
    "snap_m": 3.0,
    "snap_min_m2": 500,           # snap inflow points to the nearest cell with at least this much draining to it
    "flow_paths": [],             # [{path, layer?, names?, exclude?, where?, depth_m?, snap_m?}] lines seen carrying water
    "springs": [],                # [{path, layer?, where?, name_field?, equiv_m2, snap_m?}] water seen surfacing:
                                  # points, or lines (their higher end is the source). Each adds equiv_m2 of
                                  # stand-in catchment to every cell downhill of it (D8), so groundwater the
                                  # terrain cannot see still makes drainage lines, wetness and depth to water
    "splits": [],                 # [{path, layer?, where?, radius_m?}] channels that share the water reaching their
                                  # common start (e.g. a stream feeding two levadas). D8 sends water one way only, so
                                  # surfacing water routed into the shared start is divided equally between the lines
    "fd8_exponent": 1.1,          # spreading flow: higher = less spreading
    "spread_blur_m": 0.75,        # soften the spreading-flow wash (blur in log space)
    "dtw_source_m2": 1000,        # depth to water: water gathers where at least this much drains (0.1 ha)
    "dtw_smooth_m": 1.0,          # slope for depth to water from the DTM smoothed by this sigma
    "storm_mm": 50,
    "rain_mm_yr": [1800, 2500],
}
GROUP = "Water"


def inputs(site):
    T = site.section(NAME, DEFAULTS)
    return (list(site.dtm) + [site.p(fp["path"]) for fp in (T.get("flow_paths") or [])]
            + [site.p(s["path"]) for s in (T.get("springs") or [])]
            + [site.p(s["path"]) for s in (T.get("splits") or [])])


def _paths(site):
    d = os.path.join(site.out, NAME)
    w = os.path.join(d, "work")
    p = {k: os.path.join(d, f"{k}.tif") for k in ["flow_acc_m2", "wetness", "hand", "dtm_breached",
                                                   "spreading_flow_m2", "depth_to_water_m"]}
    p.update({k: os.path.join(w, f"{k}.tif") for k in ["dtm", "breached", "d8", "acc", "sca", "slope_deg",
                                                      "twi", "streams", "hand_w", "fd8", "dtw_src",
                                                      "dtw_cost", "dtw", "dtw_bl"]})
    p["gpkg"] = os.path.join(d, "hydrology.gpkg")
    p["dir"], p["work"] = d, w
    p["quicklook"] = os.path.join(site.out, "quicklook", "hydrology.png")
    return p


def outputs(site):
    p = _paths(site)
    return [p["flow_acc_m2"], p["wetness"], p["hand"], p["spreading_flow_m2"], p["depth_to_water_m"],
            p["gpkg"], p["quicklook"]]


def _extent(site, mode, buffer_m=500):
    if mode == "window":
        return site.window
    xs, ys = [], []
    for f in site.dtm:
        ds = gdal.Open(f)
        gt = ds.GetGeoTransform()
        xs += [gt[0], gt[0] + ds.RasterXSize * gt[1]]
        ys += [gt[3], gt[3] + ds.RasterYSize * gt[5]]
    r = site.res
    ext = (math.floor(min(xs) / r) * r, math.floor(min(ys) / r) * r,
           math.ceil(max(xs) / r) * r, math.ceil(max(ys) / r) * r)
    if mode == "buffer":
        w, b = site.window, float(buffer_m)
        ext = (max(ext[0], w[0] - b), max(ext[1], w[1] - b), min(ext[2], w[2] + b), min(ext[3], w[3] + b))
    return ext


def _plain_tif(path, arr, gt, wkt, nodata=NODATA, dtype=gdal.GDT_Float32):
    """Uncompressed working GeoTIFF that WhiteboxTools reads reliably."""
    h, w = arr.shape
    ds = gdal.GetDriverByName("GTiff").Create(path, w, h, 1, dtype)
    ds.SetGeoTransform(gt)
    ds.SetProjection(wkt)
    b = ds.GetRasterBand(1)
    b.SetNoDataValue(nodata)
    b.WriteArray(arr)
    ds = None


def run(site, st):
    T = site.section(NAME, DEFAULTS)
    p = _paths(site)
    os.makedirs(p["work"], exist_ok=True)
    res = site.res
    ext = _extent(site, T["extent"], T.get("buffer_m", 500))

    st.step(f"DTM for flow routing ({T['extent']} extent)", 0.03)
    vrt = gdal.BuildVRT("/vsimem/_h.vrt", site.dtm)
    src_res = abs(vrt.GetGeoTransform()[1])
    alg = "average" if res > src_res * 1.01 else "bilinear"
    gdal.Warp(p["dtm"], vrt, outputBounds=ext, xRes=res, yRes=res, dstSRS=site.crs, resampleAlg=alg,
              dstNodata=NODATA, outputType=gdal.GDT_Float32, creationOptions=["TILED=NO"])
    vrt = None
    gdal.Unlink("/vsimem/_h.vrt")
    z, zmask, gt, wkt = read(p["dtm"])
    st.log(f"  {z.shape[1]} x {z.shape[0]} cells ({(ext[2]-ext[0]):.0f} x {(ext[3]-ext[1]):.0f} m)")
    lines = burn.read_lines(site, T.get("flow_paths"))
    if lines:
        st.step(f"known flow paths ({len(lines)} line(s)) cut into the DTM", 0.06)
        zb = np.where(zmask, NODATA, z)
        burned = burn.burn(zb, zmask, gt, lines, log=st.log)
        _plain_tif(p["dtm"], zb.astype("float32"), gt, wkt)
        z = np.where(zmask, np.nan, zb)

    wd = p["work"]
    st.step("breach depressions (least cost)", 0.1)
    wbt.run("BreachDepressionsLeastCost", wd, dem=p["dtm"], output=p["breached"],
            dist=int(T["breach_dist_cells"]), fill=True, flat_increment=float(T["flat_increment_m"]))
    st.step("D8 flow directions and accumulation", 0.25)
    wbt.run("D8Pointer", wd, dem=p["breached"], output=p["d8"])
    wbt.run("D8FlowAccumulation", wd, input=p["d8"], output=p["acc"], out_type="catchment area", pntr=True)
    acc, amask, _, _ = read(p["acc"])
    acc[zmask] = np.nan
    springs = _read_springs(site, T.get("springs"), z, zmask, gt)
    spr = np.zeros(acc.shape, "float32")
    if springs:
        st.step(f"water surfacing at {len(springs)} surveyed point(s) routed downhill", 0.27)
        d8, _, _, _ = read(p["d8"])
        splits = _read_splits(site, T.get("splits"), z, zmask, gt, st.log)
        spr = _route_springs(springs, np.nan_to_num(d8, nan=0).astype("int32"), zmask, gt, st.log, splits)
        acc = np.where(zmask, np.nan, np.nan_to_num(acc, nan=0) + spr)
        _plain_tif(p["acc"], np.where(zmask, NODATA, acc).astype("float32"), gt, wkt)
    write_cog(p["flow_acc_m2"], np.nan_to_num(acc, nan=NODATA), gt, wkt, mask=zmask)
    st.output(p["flow_acc_m2"], "Flow accumulation (m² draining to each cell)", GROUP, style="flow_acc",
              visible=False, z=1)

    st.step("wetness index (D-infinity)", 0.4)
    wbt.run("DInfFlowAccumulation", wd, input=p["breached"], output=p["sca"], out_type="Specific Contributing Area")
    wbt.run("Slope", wd, dem=p["breached"], output=p["slope_deg"], units="degrees")
    wbt.run("WetnessIndex", wd, sca=p["sca"], slope=p["slope_deg"], output=p["twi"])
    twi, tmask, _, _ = read(p["twi"])
    tmask |= zmask
    if springs:
        sl, _, _, _ = read(p["slope_deg"])
        tanb = np.maximum(np.tan(np.radians(np.nan_to_num(sl, nan=0))), 1e-3)
        add = spr > 0
        twi[add] = np.log(np.exp(np.nan_to_num(twi[add], nan=0)) + (spr[add] / res) / tanb[add])
    write_cog(p["wetness"], twi, gt, wkt, mask=tmask)
    st.output(p["wetness"], "Wetness index (terrain shape, not soil moisture)", GROUP, style="wetness",
              visible=False, z=2)


    st.step("spreading flow (FD8: water may split between several downhill cells)", 0.45)
    wbt.run("FD8FlowAccumulation", wd, dem=p["breached"], output=p["fd8"], out_type="catchment area",
            exponent=float(T["fd8_exponent"]))
    fd8, fmask, _, _ = read(p["fd8"])
    fmask |= zmask
    lf = np.log10(np.clip(np.nan_to_num(fd8, nan=1.0) + spr, 1.0, None))
    sig = float(T["spread_blur_m"]) / res
    if sig > 0:
        lf = ndimage.gaussian_filter(lf, sig)
    write_cog(p["spreading_flow_m2"], (10 ** lf).astype("float32"), gt, wkt, mask=fmask)
    st.output(p["spreading_flow_m2"], "Spreading flow (m² gathering here)", GROUP, style="spreading_flow",
              visible=True, z=3)

    src_m2 = float(T["dtw_source_m2"])
    st.step(f"depth to water (rise above ground where {src_m2 / 1e4:g} ha or more gathers)", 0.5)
    zf = np.where(zmask, np.nanmean(z), z)
    zs = ndimage.gaussian_filter(zf, float(T["dtw_smooth_m"]) / res)
    gy, gx = np.gradient(zs, res)
    _plain_tif(p["dtw_cost"], np.where(zmask, NODATA, np.hypot(gx, gy)).astype("float32"), gt, wkt)
    _plain_tif(p["dtw_src"], np.where(zmask, NODATA, (np.nan_to_num(acc, nan=0) >= src_m2)).astype("float32"),
               gt, wkt)
    wbt.run("CostDistance", wd, source=p["dtw_src"], cost=p["dtw_cost"], out_accum=p["dtw"], out_backlink=p["dtw_bl"])
    dtw, dmask, _, _ = read(p["dtw"])
    dmask |= zmask
    write_cog(p["depth_to_water_m"], dtw, gt, wkt, mask=dmask)
    st.output(p["depth_to_water_m"], "Depth to water (m above where water gathers)", GROUP, style="depth_to_water",
              visible=True, z=2)

    thr = float(T["stream_threshold_m2"])
    st.step(f"drainage lines (from {thr / 1e4:g} ha)", 0.55)
    wbt.run("ExtractStreams", wd, flow_accum=p["acc"], output=p["streams"], threshold=thr, zero_background=True)
    shp = os.path.join(wd, "streams.shp")
    wbt.run("RasterStreamsToVector", wd, streams=p["streams"], d8_pntr=p["d8"], output=shp)

    st.step("height above nearest drainage line", 0.65)
    wbt.run("ElevationAboveStream", wd, dem=p["breached"], streams=p["streams"], output=p["hand_w"])
    hand, hmask, _, _ = read(p["hand_w"])
    hmask |= zmask
    write_cog(p["hand"], hand, gt, wkt, mask=hmask)
    st.output(p["hand"], "Height above nearest drainage line (m)", GROUP, style="hand", visible=False, z=2)

    srs = osr.SpatialReference()
    srs.SetFromUserInput(site.crs)
    tmp = p["gpkg"] + ".tmp.gpkg"
    if os.path.exists(tmp):
        os.remove(tmp)
    out = ogr.GetDriverByName("GPKG").CreateDataSource(tmp)

    st.step("drainage lines with the area draining to them", 0.72)
    dl = out.CreateLayer("drainage_lines", srs, ogr.wkbLineString)
    for name, typ in [("area_ha", ogr.OFTReal), ("storm_m3", ogr.OFTReal), ("spring_m2", ogr.OFTReal)]:
        dl.CreateField(ogr.FieldDefn(name, typ))
    src = ogr.Open(shp)
    sl = src.GetLayer(0)
    h, w = acc.shape
    storm = float(T["storm_mm"]) / 1000.0
    n = 0
    out.StartTransaction()
    for f in sl:
        g = f.GetGeometryRef()
        if g is None:
            continue
        g = g.Clone()
        g.FlattenTo2D()
        pts = g.GetPoints() or []
        best = sbest = 0.0
        for x, y in pts:
            j, i = int((x - gt[0]) / gt[1]), int((y - gt[3]) / gt[5])
            if 0 <= i < h and 0 <= j < w and np.isfinite(acc[i, j]):
                best = max(best, float(acc[i, j]))
                sbest = max(sbest, float(spr[i, j]))
        nf = ogr.Feature(dl.GetLayerDefn())
        nf.SetGeometry(g)
        nf.SetField("area_ha", round(best / 1e4, 3))
        nf.SetField("storm_m3", round(best * storm))
        nf.SetField("spring_m2", round(sbest))
        dl.CreateFeature(nf)
        n += 1
    out.CommitTransaction()
    src = None
    st.log(f"  {n} drainage line segments")

    if springs:
        sp = out.CreateLayer("springs", srs, ogr.wkbPoint)
        for name, typ in [("name", ogr.OFTString), ("equiv_m2", ogr.OFTReal), ("z_m", ogr.OFTReal),
                          ("routed_m", ogr.OFTReal)]:
            sp.CreateField(ogr.FieldDefn(name, typ))
        for s in springs:
            ft = ogr.Feature(sp.GetLayerDefn())
            ft.SetField("name", s["name"])
            ft.SetField("equiv_m2", s["equiv_m2"])
            ft.SetField("z_m", round(s["z"], 2))
            ft.SetField("routed_m", round(s.get("routed_m", 0.0), 1))
            ft.SetGeometry(ogr.CreateGeometryFromWkt(f"POINT ({s['x']} {s['y']})"))
            sp.CreateFeature(ft)

    inflows = T.get("inflows") or []
    if inflows:
        st.step(f"catchments for {len(inflows)} inflow point(s)", 0.8)
        _catchments(out, srs, inflows, acc, zmask, gt, wkt, p, T, st)

    win = out.CreateLayer("hydrology_extent", srs, ogr.wkbPolygon)
    ring = ogr.Geometry(ogr.wkbLinearRing)
    for x, y in [(ext[0], ext[1]), (ext[2], ext[1]), (ext[2], ext[3]), (ext[0], ext[3]), (ext[0], ext[1])]:
        ring.AddPoint_2D(x, y)
    poly = ogr.Geometry(ogr.wkbPolygon)
    poly.AddGeometry(ring)
    ft = ogr.Feature(win.GetLayerDefn())
    ft.SetGeometry(poly)
    win.CreateFeature(ft)
    out = None
    os.replace(tmp, p["gpkg"])
    st.output(p["gpkg"], "Drainage lines (width = area draining)", GROUP, style="drainage",
              layer="drainage_lines", visible=False, z=5)
    if springs:
        st.output(p["gpkg"], "Water surfacing (surveyed, routed downhill)", GROUP, style="inflow_points",
                  layer="springs", visible=True, z=6)
    if inflows:
        st.output(p["gpkg"], "Inflow catchments", GROUP, style="catchments", layer="catchments", visible=True, z=4)
        st.output(p["gpkg"], "Inflow points", GROUP, style="inflow_points", layer="inflow_points", visible=True, z=6)

    write_cog(p["dtm_breached"], np.nan_to_num(read(p["breached"])[0], nan=NODATA), gt, wkt, mask=zmask)
    st.step("quick-look image", 0.92)
    _quicklook(p, site, acc, gt)
    for k in ["dtm", "breached", "acc", "sca", "slope_deg", "twi", "hand_w", "fd8", "dtw_src", "dtw_cost", "dtw",
              "dtw_bl"]:
        wbt.clean(p[k])
    st.step("hydrology finished", 1.0)


# WhiteboxTools D8 pointer codes (1 = NE, clockwise to 128 = N; not the ESRI order) -> (row, col) step
_D8 = {1: (-1, 1), 2: (0, 1), 4: (1, 1), 8: (1, 0), 16: (1, -1), 32: (0, -1), 64: (-1, -1), 128: (-1, 0)}


def _read_springs(site, specs, z, zmask, gt):
    """Surveyed water-surfacing points -> [{name, x, y, z, equiv_m2, i, j}], snapped to the lowest cell
    within snap_m. A line counts from its higher end on the DTM (where the water first shows)."""
    dst = osr.SpatialReference()
    dst.SetFromUserInput(site.crs)
    dst.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    h, w = z.shape
    res = gt[1]

    def zat(x, y):
        i, j = int((y - gt[3]) / gt[5]), int((x - gt[0]) / gt[1])
        if 0 <= i < h and 0 <= j < w and not zmask[i, j]:
            return float(z[i, j])
        return -np.inf

    out = []
    for spec in specs or []:
        ds = ogr.Open(site.p(spec["path"]))
        lyr = ds.GetLayerByName(spec["layer"]) if spec.get("layer") else ds.GetLayer(0)
        if spec.get("where"):
            lyr.SetAttributeFilter(spec["where"])
        src = lyr.GetSpatialRef()
        tr = None
        if src is not None:
            src.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
            tr = osr.CoordinateTransformation(src, dst)
        field = spec.get("name_field", "name")
        snap = float(spec.get("snap_m", 1.0))
        for f in lyr:
            g = f.GetGeometryRef()
            if g is None:
                continue
            g = g.Clone()
            if tr:
                g.Transform(tr)
            g.FlattenTo2D()
            pts = g.GetPoints() or []
            if not pts:
                continue
            x, y = max([pts[0], pts[-1]], key=lambda q: zat(*q))[:2] if len(pts) > 1 else pts[0][:2]
            i0, j0 = int((y - gt[3]) / gt[5]), int((x - gt[0]) / gt[1])
            if not (0 <= i0 < h and 0 <= j0 < w):
                continue
            r = max(1, int(round(snap / res)))
            a, b = max(0, i0 - r), max(0, j0 - r)
            sub = np.where(zmask[a:i0 + r + 1, b:j0 + r + 1], np.inf, z[a:i0 + r + 1, b:j0 + r + 1])
            ii, jj = np.mgrid[a:a + sub.shape[0], b:b + sub.shape[1]]
            sub = np.where((ii - i0) ** 2 + (jj - j0) ** 2 <= r * r, sub, np.inf)
            if not np.isfinite(sub).any():
                continue
            di, dj = np.unravel_index(np.argmin(sub), sub.shape)
            nm = f.GetField(field) if field in f.keys() else str(f.GetFID())
            out.append(dict(name=f"{nm} ({f.GetFID()})", x=x, y=y, z=float(sub[di, dj]),
                            equiv_m2=float(spec.get("equiv_m2", 5000)), i=a + di, j=b + dj))
        ds = None
    return out


def _lines(site, spec, dst):
    ds = ogr.Open(site.p(spec["path"]))
    lyr = ds.GetLayerByName(spec["layer"]) if spec.get("layer") else ds.GetLayer(0)
    if spec.get("where"):
        lyr.SetAttributeFilter(spec["where"])
    src = lyr.GetSpatialRef()
    tr = None
    if src is not None:
        src.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        tr = osr.CoordinateTransformation(src, dst)
    out = []
    for f in lyr:
        g = f.GetGeometryRef()
        if g is None:
            continue
        g = g.Clone()
        if tr:
            g.Transform(tr)
        g.FlattenTo2D()
        out.append((f.GetFID(), [p[:2] for p in (g.GetPoints() or [])]))
    ds = None
    return out


def _lowest(z, zmask, gt, x, y, snap):
    h, w = z.shape
    res = gt[1]
    i0, j0 = int((y - gt[3]) / gt[5]), int((x - gt[0]) / gt[1])
    r = max(1, int(round(snap / res)))
    a, b = max(0, i0 - r), max(0, j0 - r)
    sub = np.where(zmask[a:i0 + r + 1, b:j0 + r + 1], np.inf, z[a:i0 + r + 1, b:j0 + r + 1])
    ii, jj = np.mgrid[a:a + sub.shape[0], b:b + sub.shape[1]]
    sub = np.where((ii - i0) ** 2 + (jj - j0) ** 2 <= r * r, sub, np.inf)
    if sub.size == 0 or not np.isfinite(sub).any():
        return None
    di, dj = np.unravel_index(np.argmin(sub), sub.shape)
    return a + di, b + dj


def _read_splits(site, specs, z, zmask, gt, log=None):
    """Each spec = the outlet lines of one junction. The junction is the mean of the outlet lines' higher ends;
    water routed into it (within radius_m) is shared equally between the lines, follows each line to its end,
    then runs on downhill (D8)."""
    dst = osr.SpatialReference()
    dst.SetFromUserInput(site.crs)
    dst.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    h, w = z.shape
    res = gt[1]

    def zat(x, y):
        i, j = int((y - gt[3]) / gt[5]), int((x - gt[0]) / gt[1])
        return float(z[i, j]) if 0 <= i < h and 0 <= j < w and not zmask[i, j] else -np.inf

    out = []
    for spec in specs or []:
        rad = float(spec.get("radius_m", 1.5))
        starts, outlets = [], []
        for fid, pts in _lines(site, spec, dst):
            if len(pts) < 2:
                continue
            if zat(*pts[-1]) > zat(*pts[0]):
                pts = pts[::-1]
            starts.append(pts[0])
            # the outlet channel itself: water stays in it to its end (a levada holds water across the slope,
            # which D8 on a 0.5 m DTM cannot), then runs on downhill from there
            cells = []
            for x, y in burn._densify(pts, res):
                c = (int((y - gt[3]) / gt[5]), int((x - gt[0]) / gt[1]))
                if not cells or c != cells[-1]:
                    cells.append(c)
            chain = [c for c in burn._chain4(cells) if 0 <= c[0] < h and 0 <= c[1] < w and not zmask[c]]
            if len(chain) >= 2:
                outlets.append(chain)
        if len(outlets) < 2:
            continue
        cx, cy = float(np.mean([s[0] for s in starts])), float(np.mean([s[1] for s in starts]))
        ci, cj = (cy - gt[3]) / gt[5], (cx - gt[0]) / gt[1]
        r = rad / res
        a0, a1 = int(ci - r - 1), int(ci + r + 2)
        b0, b1 = int(cj - r - 1), int(cj + r + 2)
        zone = set()
        for i in range(max(0, a0), min(h, a1)):
            for j in range(max(0, b0), min(w, b1)):
                if (i + 0.5 - ci) ** 2 + (j + 0.5 - cj) ** 2 <= r * r:
                    zone.add((i, j))
        out.append(dict(x=cx, y=cy, zone=zone, outlets=outlets))
        if log:
            log(f"  water split at ({cx:.1f}, {cy:.1f}) into {len(outlets)} channels")
    return out


def _route_springs(springs, d8, zmask, gt, log=None, splits=None):
    """Add each spring's equiv_m2 to every cell down its D8 path. Joined paths add up. A path entering a split
    zone stops there and its water restarts, shared equally, down each outlet channel."""
    h, w = d8.shape
    add = np.zeros((h, w), "float32")
    splits = splits or []
    for s in springs:
        queue = [(s["i"], s["j"], s["equiv_m2"], None)]
        n_tot = 0
        while queue:
            i, j, wgt, came_from = queue.pop()
            seen, n = set(), 0
            if came_from is not None:        # continuing from the end of an outlet channel already counted
                step = _D8.get(int(d8[i, j]))
                if step is None:
                    continue
                seen.add((i, j))
                i, j = i + step[0], j + step[1]
            while 0 <= i < h and 0 <= j < w and not zmask[i, j] and (i, j) not in seen:
                hit = next((k for k, sp in enumerate(splits) if (i, j) in sp["zone"]), None)
                if hit is not None and hit != came_from:
                    outs = splits[hit]["outlets"]
                    for chain in outs:
                        part = wgt / len(outs)
                        for c in chain:
                            add[c] += part
                        queue.append((chain[-1][0], chain[-1][1], part, hit))
                        n_tot += len(chain)
                    break
                seen.add((i, j))
                add[i, j] += wgt
                step = _D8.get(int(d8[i, j]))
                if step is None:
                    break
                i, j = i + step[0], j + step[1]
                n += 1
            n_tot = max(n_tot, n) if came_from is not None else n_tot + n
        s["routed_m"] = n_tot * gt[1]
        if log:
            log(f"  {s['name']}: {s['equiv_m2'] / 1e4:g} ha stand-in, from {s['z']:.1f} m, "
                f"routed {s['routed_m']:.0f} m downhill")
    return add


def _catchments(out, srs, inflows, acc, zmask, gt, wkt, p, T, st):
    h, w = acc.shape
    r = max(1, int(round(float(T["snap_m"]) / gt[1])))
    storm = float(T["storm_mm"]) / 1000.0
    lo, hi = [float(v) / 1000.0 for v in T["rain_mm_yr"]]
    cl = out.CreateLayer("catchments", srs, ogr.wkbMultiPolygon)
    pl = out.CreateLayer("inflow_points", srs, ogr.wkbPoint)
    for lyr in (cl, pl):
        for name, typ in [("name", ogr.OFTString), ("area_ha", ogr.OFTReal), ("storm_m3", ogr.OFTReal),
                          ("rain_yr_lo_m3", ogr.OFTReal), ("rain_yr_hi_m3", ogr.OFTReal),
                          ("at_least", ogr.OFTInteger), ("label", ogr.OFTString)]:
            lyr.CreateField(ogr.FieldDefn(name, typ))
    drv = ogr.GetDriverByName("ESRI Shapefile")
    for k, inf in enumerate(inflows):
        name = str(inf.get("name", k + 1))
        x, y = float(inf["x"]), float(inf["y"])
        i0, j0 = int((y - gt[3]) / gt[5]), int((x - gt[0]) / gt[1])
        a0, b0 = max(0, i0 - r), max(0, j0 - r)
        sub = acc[a0:i0 + r + 1, b0:j0 + r + 1]
        ii, jj = np.mgrid[a0:a0 + sub.shape[0], b0:b0 + sub.shape[1]]
        d2 = (ii - i0) ** 2 + (jj - j0) ** 2
        ok = np.nan_to_num(sub, nan=0) >= float(T.get("snap_min_m2", 500))
        if ok.any():
            di, dj = np.unravel_index(np.argmin(np.where(ok, d2, 1e9)), sub.shape)
        else:
            di, dj = np.unravel_index(np.nanargmax(sub), sub.shape)
        i, j = a0 + di, b0 + dj
        sx, sy = gt[0] + (j + 0.5) * gt[1], gt[3] + (i + 0.5) * gt[5]
        pp = os.path.join(p["work"], f"pp_{k}.shp")
        if os.path.exists(pp):
            drv.DeleteDataSource(pp)
        pds = drv.CreateDataSource(pp)
        plyr = pds.CreateLayer("pp", srs, ogr.wkbPoint)
        f = ogr.Feature(plyr.GetLayerDefn())
        pt = ogr.Geometry(ogr.wkbPoint)
        pt.AddPoint_2D(sx, sy)
        f.SetGeometry(pt)
        plyr.CreateFeature(f)
        pds = None
        ws = os.path.join(p["work"], f"ws_{k}.tif")
        wbt.run("Watershed", p["work"], d8_pntr=p["d8"], pour_pts=pp, output=ws)
        a, m, _, _ = read(ws)
        basin = (~m) & (a > 0)
        area = float(basin.sum()) * gt[1] * gt[1]
        edge = bool(basin[0, :].any() or basin[-1, :].any() or basin[:, 0].any() or basin[:, -1].any())
        # polygonise the basin
        rows, cols = np.where(basin)
        r0, r1, c0, c1 = rows.min(), rows.max() + 1, cols.min(), cols.max() + 1
        mem = gdal.GetDriverByName("MEM").Create("", int(c1 - c0), int(r1 - r0), 1, gdal.GDT_Byte)
        mem.SetGeoTransform((gt[0] + c0 * gt[1], gt[1], 0, gt[3] + r0 * gt[5], 0, gt[5]))
        mem.SetProjection(wkt)
        mem.GetRasterBand(1).WriteArray(basin[r0:r1, c0:c1].astype("uint8"))
        tds = (ogr.GetDriverByName("MEM") or ogr.GetDriverByName("Memory")).CreateDataSource("")  # keep a reference
        tl = tds.CreateLayer("t", srs, ogr.wkbPolygon)
        tl.CreateField(ogr.FieldDefn("v", ogr.OFTInteger))
        gdal.Polygonize(mem.GetRasterBand(1), mem.GetRasterBand(1), tl, 0)
        mp = ogr.Geometry(ogr.wkbMultiPolygon)
        for tf in tl:
            if tf.GetField("v") == 1:
                mp.AddGeometry(tf.GetGeometryRef().Clone())
        mp = mp.MakeValid() if hasattr(mp, "MakeValid") else mp
        ha = area / 1e4
        label = f"{name} · {'at least ' if edge else ''}{ha:.2f} ha · {area * storm:,.0f} m³ in a {T['storm_mm']} mm storm"
        vals = dict(name=name, area_ha=round(ha, 3), storm_m3=round(area * storm), rain_yr_lo_m3=round(area * lo),
                    rain_yr_hi_m3=round(area * hi), at_least=int(edge), label=label)
        for lyr, geom in ((cl, ogr.ForceToMultiPolygon(mp)), (pl, ogr.CreateGeometryFromWkt(f"POINT ({sx} {sy})"))):
            ft = ogr.Feature(lyr.GetLayerDefn())
            for kk, vv in vals.items():
                ft.SetField(kk, vv)
            ft.SetGeometry(geom)
            lyr.CreateFeature(ft)
        st.log(f"  {label}{' (reaches the edge of the DTM)' if edge else ''}")
        wbt.clean(ws)
        drv.DeleteDataSource(pp)


def _quicklook(p, site, acc, gt):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    os.makedirs(os.path.dirname(p["quicklook"]), exist_ok=True)
    xmin, ymin, xmax, ymax = site.window
    j0, j1 = int((xmin - gt[0]) / gt[1]), int((xmax - gt[0]) / gt[1])
    i0, i1 = int((ymax - gt[3]) / gt[5]), int((ymin - gt[3]) / gt[5])
    a = acc[max(i0, 0):i1, max(j0, 0):j1]
    fig, ax = plt.subplots(figsize=(8, 8 * a.shape[0] / max(a.shape[1], 1)), dpi=150)
    ax.imshow(np.log10(np.clip(np.nan_to_num(a, nan=1), 1, None)), cmap="Blues", extent=(xmin, xmax, ymin, ymax),
              vmin=0.5, vmax=5.5)
    ax.set_title("Hydrology: log10 of area draining to each cell (m²)", fontsize=9)
    ax.tick_params(labelsize=6)
    fig.tight_layout()
    tmp = p["quicklook"] + ".tmp.png"
    fig.savefig(tmp)
    plt.close(fig)
    os.replace(tmp, p["quicklook"])
