"""Terrain: DTM on the analysis grid, smoothed DTM, hillshade, slope (and classes), aspect, contours, valley/ridge (TPI).

Every product says what it rests on in its manifest name: slope and contours come from the smoothed DTM
(sigma in metres from site.yaml), the hillshade from the unsmoothed one.
"""
import os

import numpy as np
from osgeo import gdal, ogr, osr
from scipy import ndimage, signal

from ..grid import NODATA, read, write_cog

gdal.UseExceptions()
ogr.UseExceptions()

NAME = "terrain"
VERSION = 1
DEFAULTS = {
    "smooth_sigma_m": 1.0,
    "contour_interval_m": 0.5,
    "contour_major_m": [1.0, 5.0],
    "slope_classes_pct": [5, 10, 20, 30, 50],
    "tpi_radius_m": 20.0,
    "tpi_threshold_sd": 0.5,
}
GROUP = "Terrain"


def inputs(site):
    return list(site.dtm)


def _paths(site):
    d = os.path.join(site.out, NAME)
    names = ["dtm", "dtm_smooth", "hillshade", "slope_pct", "slope_classes", "aspect", "tpi", "tpi_classes"]
    p = {n: os.path.join(d, f"{n}.tif") for n in names}
    p["gpkg"] = os.path.join(d, "terrain.gpkg")
    p["dir"] = d
    p["quicklook"] = os.path.join(site.out, "quicklook", "terrain.png")
    return p


def outputs(site):
    p = _paths(site)
    return [v for k, v in p.items() if k not in ("dir",)]


def smooth(z, mask, sigma_px):
    """Gaussian smoothing that ignores nodata (normalised convolution)."""
    if sigma_px <= 0:
        return z.copy()
    v = (~mask).astype("float64")
    num = ndimage.gaussian_filter(np.where(mask, 0.0, z), sigma_px)
    den = ndimage.gaussian_filter(v, sigma_px)
    with np.errstate(invalid="ignore", divide="ignore"):
        out = num / den
    out[mask] = np.nan
    return out


def _dem(op, src_path, **kw):
    ds = gdal.DEMProcessing("/vsimem/_dem.tif", src_path, op, computeEdges=True, **kw)
    a = ds.GetRasterBand(1).ReadAsArray().astype("float64")
    nd = ds.GetRasterBand(1).GetNoDataValue()
    ds = None
    gdal.Unlink("/vsimem/_dem.tif")
    return a, nd


def run(site, st):
    T = site.section(NAME, DEFAULTS)
    p = _paths(site)
    os.makedirs(p["dir"], exist_ok=True)
    res = site.res
    xmin, ymin, xmax, ymax = site.window

    st.step(f"DTM on {res} m grid from {len(site.dtm)} file(s)", 0.05)
    missing = [x for x in site.dtm if not os.path.exists(x)]
    if missing:
        raise FileNotFoundError(f"DTM not found: {missing}")
    vrt = gdal.BuildVRT("/vsimem/_src.vrt", site.dtm)
    src_res = abs(vrt.GetGeoTransform()[1])
    alg = "average" if res > src_res * 1.01 else "bilinear"
    gdal.Warp("/vsimem/_dtm.tif", vrt, outputBounds=(xmin, ymin, xmax, ymax), xRes=res, yRes=res,
              dstSRS=site.crs, resampleAlg=alg, dstNodata=NODATA, outputType=gdal.GDT_Float32)
    vrt = None
    z, mask, gt, wkt = read("/vsimem/_dtm.tif")
    gdal.Unlink("/vsimem/_dtm.tif")
    gdal.Unlink("/vsimem/_src.vrt")
    cover = 1 - mask.mean()
    if cover < 0.01:
        raise ValueError("the DTM does not cover the analysis window")
    st.log(f"  grid {z.shape[1]} x {z.shape[0]} cells, DTM covers {cover:.0%} of the window, "
           f"{np.nanmin(np.where(mask, np.nan, z)):.1f} to {np.nanmax(np.where(mask, np.nan, z)):.1f} m")
    write_cog(p["dtm"], z, gt, wkt, mask=mask)
    st.output(p["dtm"], "DTM", GROUP, style="dtm", visible=False, z=0)

    st.step("hillshade", 0.15)
    hs, hnd = _dem("hillshade", p["dtm"], multiDirectional=True)
    write_cog(p["hillshade"], hs, gt, wkt, nodata=0, dtype=gdal.GDT_Byte)
    st.output(p["hillshade"], "Hillshade", GROUP, style="hillshade", visible=True, z=1)

    sig = float(T["smooth_sigma_m"])
    st.step(f"smoothed DTM (sigma {sig} m)", 0.25)
    zs = smooth(z, mask, sig / res)
    write_cog(p["dtm_smooth"], np.nan_to_num(zs, nan=NODATA), gt, wkt, mask=mask)
    st.output(p["dtm_smooth"], f"DTM smoothed (sigma {sig} m)", GROUP, style="dtm", visible=False, z=0)

    st.step("slope and slope classes", 0.4)
    sl, snd = _dem("slope", p["dtm_smooth"], slopeFormat="percent")
    smask = mask | (sl == snd) if snd is not None else mask
    write_cog(p["slope_pct"], sl, gt, wkt, mask=smask)
    st.output(p["slope_pct"], "Slope %", GROUP, style="slope_pct", visible=False, z=2)
    bins = [float(b) for b in T["slope_classes_pct"]]
    cls = (np.digitize(sl, bins) + 1).astype("uint8")
    cls[smask] = 0
    write_cog(p["slope_classes"], cls, gt, wkt, nodata=0, dtype=gdal.GDT_Byte)
    st.output(p["slope_classes"], "Slope classes", GROUP, style="slope_classes", visible=True, z=3)
    v = sl[~smask]
    edges = [0] + bins + [None]
    shares = []
    for i in range(len(edges) - 1):
        lo, hi = edges[i], edges[i + 1]
        n = ((v >= lo) & (v < hi)).sum() if hi is not None else (v >= lo).sum()
        shares.append(f"{lo:g}{'-' + format(hi, 'g') if hi is not None else '+'}%: {n / v.size:.0%}")
    st.log("  slope " + ", ".join(shares))

    st.step("aspect", 0.5)
    asp, and_ = _dem("aspect", p["dtm_smooth"], zeroForFlat=True)
    write_cog(p["aspect"], asp, gt, wkt, mask=smask)
    st.output(p["aspect"], "Aspect (deg from north)", GROUP, style="aspect", visible=False, z=2)

    rad = float(T["tpi_radius_m"])
    st.step(f"valley/ridge (TPI, radius {rad:g} m)", 0.6)
    r = int(round(rad / res))
    yy, xx = np.mgrid[-r:r + 1, -r:r + 1]
    k = ((xx ** 2 + yy ** 2) <= r * r).astype("float64")
    valid = (~mask).astype("float64")
    num = signal.fftconvolve(np.where(mask, 0.0, np.nan_to_num(zs)), k, mode="same")
    den = signal.fftconvolve(valid, k, mode="same")
    with np.errstate(invalid="ignore", divide="ignore"):
        tpi = np.nan_to_num(zs) - num / den
    tmask = mask | (den < k.sum() * 0.5)
    write_cog(p["tpi"], tpi, gt, wkt, mask=tmask)
    st.output(p["tpi"], f"TPI {rad:g} m (m above surroundings)", GROUP, style="tpi", visible=False, z=2)
    sd = float(np.nanstd(tpi[~tmask]))
    thr = float(T["tpi_threshold_sd"]) * sd
    tc = np.full(tpi.shape, 2, "uint8")
    tc[tpi < -thr] = 1
    tc[tpi > thr] = 3
    tc[tmask] = 0
    write_cog(p["tpi_classes"], tc, gt, wkt, nodata=0, dtype=gdal.GDT_Byte)
    st.output(p["tpi_classes"], "Valleys and ridges", GROUP, style="tpi_classes", visible=False, z=4)
    st.log(f"  TPI threshold +/-{thr:.2f} m; valleys {np.mean(tc[~tmask] == 1):.0%}, ridges {np.mean(tc[~tmask] == 3):.0%}")

    ci = float(T["contour_interval_m"])
    st.step(f"contours every {ci:g} m", 0.75)
    tmp = p["gpkg"] + ".tmp.gpkg"
    if os.path.exists(tmp):
        os.remove(tmp)
    drv = ogr.GetDriverByName("GPKG")
    out = drv.CreateDataSource(tmp)
    srs = osr.SpatialReference()
    srs.SetFromUserInput(site.crs)
    lyr = out.CreateLayer("contours", srs, ogr.wkbLineString)
    lyr.CreateField(ogr.FieldDefn("id", ogr.OFTInteger))
    lyr.CreateField(ogr.FieldDefn("elev", ogr.OFTReal))
    src = gdal.Open(p["dtm_smooth"])
    gdal.ContourGenerate(src.GetRasterBand(1), ci, 0, [], 1, NODATA, lyr, 0, 1)
    src = None
    fr = ogr.FieldDefn("rank", ogr.OFTString)
    fr.SetWidth(8)
    lyr.CreateField(fr)
    majors = sorted(float(m) for m in T["contour_major_m"])
    out.StartTransaction()
    n = 0
    for f in lyr:
        e = f.GetField("elev")
        rank = "minor"
        for m in majors:
            if abs(e / m - round(e / m)) < 1e-6:
                rank = f"{m:g}m"
        f.SetField("rank", rank)
        lyr.SetFeature(f)
        n += 1
    out.CommitTransaction()
    w = out.CreateLayer("analysis_window", srs, ogr.wkbPolygon)
    ring = ogr.Geometry(ogr.wkbLinearRing)
    for x, y in [(xmin, ymin), (xmax, ymin), (xmax, ymax), (xmin, ymax), (xmin, ymin)]:
        ring.AddPoint_2D(x, y)
    poly = ogr.Geometry(ogr.wkbPolygon)
    poly.AddGeometry(ring)
    ft = ogr.Feature(w.GetLayerDefn())
    ft.SetGeometry(poly)
    w.CreateFeature(ft)
    out = None
    os.replace(tmp, p["gpkg"])
    st.output(p["gpkg"], f"Contours {ci:g} m", GROUP, style="contours", layer="contours", visible=True, z=5)
    st.output(p["gpkg"], "Analysis window", GROUP, style="window", layer="analysis_window", visible=True, z=6)
    st.log(f"  {n} contour lines")

    st.step("quick-look image", 0.9)
    quicklook(p, hs, cls, gt, z.shape)
    st.step("terrain finished", 1.0)


def quicklook(p, hs, cls, gt, shape):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.colors import ListedColormap

    os.makedirs(os.path.dirname(p["quicklook"]), exist_ok=True)
    h, w = shape
    ext = (gt[0], gt[0] + w * gt[1], gt[3] + h * gt[5], gt[3])
    fig, ax = plt.subplots(figsize=(8, 8 * h / w), dpi=150)
    ax.imshow(hs, cmap="gray", extent=ext, interpolation="bilinear")
    cmap = ListedColormap([(0, 0, 0, 0), "#f4f1de", "#e9e3bf", "#d9c79a", "#c9a26b", "#b5714a", "#8c3b2e"])
    ax.imshow(cls, cmap=cmap, vmin=0, vmax=6, alpha=0.45, extent=ext, interpolation="nearest")
    ax.set_title("Terrain: hillshade and slope classes", fontsize=9)
    ax.tick_params(labelsize=6)
    fig.tight_layout()
    tmp = p["quicklook"] + ".tmp.png"
    fig.savefig(tmp)
    plt.close(fig)
    os.replace(tmp, p["quicklook"])
