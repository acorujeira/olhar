# Olhar

A QGIS plugin for reading a piece of land. Give it a boundary and a terrain model, press Run, and it builds maps of how the land works: terrain, where water goes, and (coming) canopy, microclimate and planting opportunity, from public LiDAR and open data.

*Olhar* is Portuguese for a long, careful look. The plugin gives the reading and leaves the design to people: a steward, a permaculture teacher or a hydrologist reads the maps and draws the conclusions.

Made at [A Corujeira](https://lab.acorujeira.pt), an off-grid land project in northern Portugal, where it grew out of a set of water maps.

## How it works

- **In QGIS:** the Olhar panel picks a site (or makes one from a boundary layer and a DTM in your project), runs the stages you tick, and shows progress and layers as they arrive.
- **The analysis runs in a separate process** (`olhar/engine`), on QGIS's own Python. QGIS stays responsive, and a failed or stopped stage cannot crash it.
- **Water analysis uses [WhiteboxTools](https://www.whiteboxgeo.com)**, which the plugin downloads on first use.
- **Each site is a folder** with `site.yaml` (settings), the boundary and an `out/` folder of results. Runs skip stages whose settings and inputs haven't changed.

## Stages

| Stage | Gives |
|---|---|
| Terrain | DTM on the analysis grid, hillshade, slope and slope classes, aspect, contours, valleys and ridges |
| Water | Flow accumulation, spreading flow, drainage lines with the area draining to them, wetness index, height above nearest drainage, depth to water, catchments for inflow points with storm volumes. Known flow paths (roads, levadas) and surveyed springs can be added to guide it |

## Terrain data

Olhar reads any bare-earth terrain model (DTM) you add to QGIS: national LiDAR, a drone survey, a GNSS-derived surface. For land with none, **New site…** can download the free global Copernicus GLO-30 model (about 30 m) for the land and its surroundings, and sets coarser contours and wider windows to suit it. It shows the shape of the land and its catchments, not design-level detail.

## Install

See **[docs/setup.md](docs/setup.md)**: installing Olhar, reading a first piece of land, and connecting Claude to QGIS through the QGIS MCP.

For development, link the `olhar/` folder into your QGIS profile's `python/plugins/` folder instead of copying it. The engine also runs on its own: `pixi run python -m olhar.engine run path/to/site.yaml`.

## Status

Early and experimental (version 0.2). Terrain and Water work; canopy, microclimate and planting stages are planned. Issues and ideas are welcome on GitHub.

## Data

No site data lives in this repository. Public datasets keep their own licences: Portuguese DGT terrain and LiDAR data are CC BY 4.0 (credit "Informação geográfica cedida pela Direção-Geral do Território"); Copernicus DEM GLO-30 is © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018, provided under COPERNICUS by the European Union and ESA.

## Licence

MIT
