"""Small GDAL helpers: read a grid, write cloud-optimised GeoTIFFs atomically."""
import os

import numpy as np
from osgeo import gdal, osr

gdal.UseExceptions()
NODATA = -9999.0


def read(path):
    ds = gdal.Open(path)
    b = ds.GetRasterBand(1)
    a = b.ReadAsArray().astype("float64")
    nd = b.GetNoDataValue()
    mask = np.zeros(a.shape, bool) if nd is None else (a == nd)
    mask |= ~np.isfinite(a)
    return a, mask, ds.GetGeoTransform(), ds.GetProjection()


def write_cog(path, arr, gt, wkt, nodata=NODATA, dtype=gdal.GDT_Float32, mask=None):
    """Write via an in-memory dataset to COG; replace the target in one step so viewers never see half a file."""
    a = np.array(arr, copy=True)
    if mask is not None:
        a[mask] = nodata
    h, w = a.shape
    mem = gdal.GetDriverByName("MEM").Create("", w, h, 1, dtype)
    mem.SetGeoTransform(gt)
    mem.SetProjection(wkt)
    b = mem.GetRasterBand(1)
    if nodata is not None:
        b.SetNoDataValue(nodata)
    b.WriteArray(a)
    pred = "FLOATING_POINT" if dtype in (gdal.GDT_Float32, gdal.GDT_Float64) else "YES"
    tmp = path + ".tmp.tif"
    gdal.Translate(tmp, mem, format="COG",
                   creationOptions=["COMPRESS=DEFLATE", f"PREDICTOR={pred}", "BLOCKSIZE=256", "OVERVIEWS=AUTO"])
    os.replace(tmp, path)
    for side in (path + ".aux.xml",):
        if os.path.exists(side):
            os.remove(side)
    return path


def srs_wkt(crs):
    s = osr.SpatialReference()
    s.SetFromUserInput(crs)
    return s.ExportToWkt()
