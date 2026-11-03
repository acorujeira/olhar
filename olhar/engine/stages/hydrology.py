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
VERSION = 4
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
    "flow_paths": [],             # [{path, layer?, names?, depth_m?, snap_m?}] lines seen carrying water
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
    return list(site.dtm) + [site.p(fp["path"]) for fp in (T.get("flow_paths") or [])]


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
    write_cog(p["flow_acc_m2"], np.nan_to_num(acc, nan=NODATA), gt, wkt, mask=zmask)
    st.output(p["flow_acc_m2"], "Flow accumulation (m² draining to each cell)", GROUP, style="flow_acc",
              visible=False, z=1)

    st.step("wetness index (D-infinity)", 0.4)
    wbt.run("DInfFlowAccumulation", wd, input=p["breached"], output=p["sca"], out_type="Specific Contributing Area")
    wbt.run("Slope", wd, dem=p["breached"], output=p["slope_deg"], units="degrees")
    wbt.run("WetnessIndex", wd, sca=p["sca"], slope=p["slope_deg"], output=p["twi"])
    twi, tmask, _, _ = read(p["twi"])
    tmask |= zmask
    write_cog(p["wetness"], twi, gt, wkt, mask=tmask)
    st.output(p["wetness"], "Wetness index (terrain shape, not soil moisture)", GROUP, style="wetness",
              visible=False, z=2)


    st.step("spreading flow (FD8: water may split between several downhill cells)", 0.45)
    wbt.run("FD8FlowAccumulation", wd, dem=p["breached"], output=p["fd8"], out_type="catchment area",
            exponent=float(T["fd8_exponent"]))
    fd8, fmask, _, _ = read(p["fd8"])
    fmask |= zmask
    lf = np.log10(np.clip(np.nan_to_num(fd8, nan=1.0), 1.0, None))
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
    for name, typ in [("area_ha", ogr.OFTReal), ("storm_m3", ogr.OFTReal)]:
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
        best = 0.0
        for x, y in pts:
            j, i = int((x - gt[0]) / gt[1]), int((y - gt[3]) / gt[5])
            if 0 <= i < h and 0 <= j < w and np.isfinite(acc[i, j]):
                best = max(best, float(acc[i, j]))
        nf = ogr.Feature(dl.GetLayerDefn())
        nf.SetGeometry(g)
        nf.SetField("area_ha", round(best / 1e4, 3))
        nf.SetField("storm_m3", round(best * storm))
        dl.CreateFeature(nf)
        n += 1
    out.CommitTransaction()
    src = None
    st.log(f"  {n} drainage line segments")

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
