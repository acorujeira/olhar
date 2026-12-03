"""A global terrain model for land with no local LiDAR: Copernicus DEM GLO-30 (about 30 m).

Read straight from its public bucket (no login), cut to the site and reprojected to a metric CRS.
It is a surface model: tree canopy and buildings are part of it. Under dense trees, slope and
water flow show the canopy as well as the ground, so check them against the land.
"""
import math

from osgeo import gdal

TILE_URL = "/vsicurl/https://copernicus-dem-30m.s3.amazonaws.com/{n}/{n}.tif"
CREDIT = ("Copernicus DEM GLO-30: © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018, "
          "provided under COPERNICUS by the European Union and ESA")
_CURL = {"GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR", "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif",
         "GDAL_HTTP_MAX_RETRY": "3", "GDAL_HTTP_RETRY_DELAY": "1"}


def tile_name(lat, lon):
    ns = "N" if lat >= 0 else "S"
    ew = "E" if lon >= 0 else "W"
    return f"Copernicus_DSM_COG_10_{ns}{abs(lat):02d}_00_{ew}{abs(lon):03d}_00_DEM"


def utm_epsg(lon, lat):
    """EPSG code of the WGS 84 / UTM zone holding this point: a metric CRS that works anywhere."""
    zone = min(60, int((lon + 180) // 6) + 1)
    return (32600 if lat >= 0 else 32700) + zone


def _open(url):
    try:
        return gdal.Open(url)
    except RuntimeError:
        return None


def fetch(west, south, east, north, dst_crs, out_path, res=30.0):
    """Download the GLO-30 tiles covering the lon/lat box and warp them to dst_crs at res metres.

    Returns the number of 1° tiles used. Tiles that don't exist (open sea) are skipped."""
    old = {k: gdal.GetConfigOption(k) for k in _CURL}
    for k, v in _CURL.items():
        gdal.SetConfigOption(k, v)
    try:
        srcs = []
        for lat in range(math.floor(south), math.floor(north) + 1):
            for lon in range(math.floor(west), math.floor(east) + 1):
                url = TILE_URL.format(n=tile_name(lat, lon))
                if _open(url) is not None:
                    srcs.append(url)
        if not srcs:
            raise RuntimeError("No Copernicus terrain tiles cover this area (open sea?), or the download "
                               "failed. Check the internet connection and try again.")
        ds = gdal.Warp(out_path, srcs, dstSRS=dst_crs, outputBounds=(west, south, east, north),
                       outputBoundsSRS="EPSG:4326", xRes=res, yRes=res, resampleAlg="bilinear",
                       dstNodata=-9999, creationOptions=["COMPRESS=DEFLATE", "TILED=YES", "PREDICTOR=3"])
        if ds is None:
            raise RuntimeError("Could not write the terrain model.")
        ds = None
        return len(srcs)
    finally:
        for k, v in old.items():
            gdal.SetConfigOption(k, v)
