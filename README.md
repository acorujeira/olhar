# Land reading

Reproducible landscape analysis for regenerative land design. Give it a property boundary (KML, GeoPackage or a Rhino .3dm) and it builds a QGIS project of terrain, water, canopy and planting-opportunity maps from public LiDAR and open data.

Made at [A Corujeira](https://lab.acorujeira.pt), an off-grid land project in northern Portugal, where it grew out of a set of water maps: drainage lines and catchments, road capture, pond and weir tests, keylines, the eucalyptus slope and the power line band.

The maps give the analysis and leave the design to people. A permaculture teacher, a hydrologist or the land's steward reads the sheets and draws the conclusions.

## Status

Early. The scripts in `legacy/` are the working code from the first site, kept as they ran. The plan for turning them into a reusable pipeline and QGIS plugin is in [docs/plan.md](docs/plan.md).

## Data

No site data lives in this repository. Each land keeps its own data folder. Public datasets keep their own licences; check them before redistributing derived maps.

## Licence

MIT
