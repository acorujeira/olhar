# Setting up Olhar with Claude and QGIS

This guide gets a Mac ready to read a piece of land with Olhar, and to work on it with Claude through QGIS. It takes about 30 minutes. You need QGIS 3.28 or newer (QGIS 4 works too) and an internet connection.

There are three parts:

1. **Olhar**, a QGIS plugin that turns a boundary and a terrain model into maps of the land: slope, contours, valleys and ridges, where water flows and gathers, and the catchments feeding the land.
2. **The QGIS MCP**, a bridge that lets Claude see and work in your open QGIS project.
3. **Claude Desktop**, the app you talk to.

Olhar works without the other two. Claude and the MCP make it much easier to style, explore and print the results.

## 1. Install Olhar

1. On the [Olhar GitHub page](https://github.com/acorujeira/olhar), click **Code > Download ZIP** and unzip it.
2. In QGIS, open **Settings > User Profiles > Open Active Profile Folder**. Go into `python`, then `plugins` (create `plugins` if it isn't there).
3. The download unzips to a folder called `olhar-main`. Copy the `olhar` folder inside it into `plugins`. Copy only that inner folder, not `olhar-main` itself.
4. Restart QGIS. Open **Plugins > Manage and Install Plugins > Installed** and tick **Olhar**. If you can't see it, go to the **Settings** tab there, tick **Show also experimental plugins**, and look again.
5. The Olhar panel appears on the right. If it doesn't, use **View > Panels > Olhar**.

To update later, download the ZIP again and replace the `olhar` folder.

## 2. Read your first piece of land

**Set a metric CRS first.** Olhar works in metres. In **Project > Properties > CRS**, pick the local grid. For Israel that's *Israel 1993 / Israeli TM Grid* (EPSG:2039); for Portugal it's EPSG:3763. If you skip this, Olhar uses the UTM zone for your land.

**Draw the boundary.** Add a satellite basemap (for example via the QuickMapServices plugin or **XYZ Tiles**). Then use **Layer > Create Layer > New Temporary Scratch Layer**, choose *Polygon*, and trace the land. A KML or GeoJSON boundary from Google Earth works too: drag it into QGIS.

**Make a site.** In the Olhar panel, click **New site…**:

- **Name**: a short name for the land.
- **Boundary layer**: the polygon you drew.
- **Terrain model**: if you have a LiDAR DTM, add it to QGIS first and tick it here. If you don't, tick **No terrain model? Download a global 30 m one (Copernicus)**. Olhar downloads it for the land and the hills around it, and sets the analysis grid to 10 m.
- **Site folder**: where the settings and results go.

**Run it.** Tick **Terrain** and **Water** and press **Run**. The first time, Olhar asks to download WhiteboxTools (the free water analysis program, about 25 MB). Say yes. The layers then appear in the project as each stage finishes. The analysis runs outside QGIS, so QGIS stays usable.

**Tune it.** Click **Settings** to open the site's `site.yaml`. Worth changing:

- `rain_mm_yr`: the local yearly rainfall, used for runoff volumes.
- `storm_mm`: the design storm.
- `inflows`: points where water enters from outside, as `- {name: A, x: ..., y: ...}` in the project CRS. Olhar draws the catchment for each.

Press **Run** again after editing. Only the stages whose settings changed run again.

### What the global 30 m model can and can't tell you

It shows the shape of the land, which way it faces, the main valleys and ridges, and how big the catchments above the land are. That is enough to start thinking about where water arrives and leaves.

It can't show terraces, paths, small gullies, or exactly where a swale should go. On flat valley floors the drainage lines come out as long straight runs: read them as "water crosses here somewhere", not as a path. It is a surface model, so tree canopy and buildings are part of it. For design-level detail you need a finer survey: a drone flight, a GNSS survey on site, or national LiDAR where it exists.

## 3. Install the QGIS MCP

1. In QGIS, open **Plugins > Manage and Install Plugins**, search for **QGIS MCP** and install it.
2. Restart QGIS. In the QGIS MCP toolbar button's menu, tick **Auto-start on startup** so the server starts whenever QGIS opens, then click **Start Server** this first time.
3. Install **uv**, which runs the other half of the bridge. Open **Terminal** and paste:

   ```
   curl -LsSf https://astral.sh/uv/install.sh | sh
   ```

4. Still in Terminal, run `echo $HOME/.local/bin/uvx` and keep the path it prints, for example `/Users/trace/.local/bin/uvx`.

## 4. Connect Claude Desktop

1. Install [Claude Desktop](https://claude.ai/download) and sign in.
2. Open **Claude > Settings > Developer > Edit Config**. This opens `claude_desktop_config.json`.
3. Paste this, putting your uvx path from step 3.4 in place of the example path:

   ```json
   {
     "mcpServers": {
       "qgis": {
         "command": "/Users/trace/.local/bin/uvx",
         "args": [
           "--from", "https://github.com/nkarasiak/qgis-mcp/archive/refs/heads/main.zip",
           "qgis-mcp-server"
         ]
       }
     }
   }
   ```

   If the file already has other servers in `mcpServers`, add the `"qgis"` entry alongside them.

4. Quit Claude Desktop fully (Cmd+Q) and open it again.
5. With QGIS open and the server started, ask Claude: *"Can you ping QGIS and tell me which layers are in my project?"*

The full path matters: Claude Desktop doesn't see the Terminal's PATH, so plain `uvx` won't be found.

## 5. Working with Claude

Some things to ask once Olhar has run:

- *"Style the Olhar water layers so the drainage lines stand out over the hillshade."*
- *"Which slopes face south and are under 20%? Make a layer of them."*
- *"How much water could the catchment above my land send down in a 50 mm storm?"*
- *"Make an A3 print layout with the boundary, contours and drainage lines, and export a PDF."*

QGIS freezes while Claude runs code in it, usually for a few seconds. Save the project often. If Claude can't reach QGIS, click **Start Server** in the QGIS MCP panel.

## Troubleshooting

- **Olhar says it can't find a Python with GDAL, numpy, scipy and PyYAML.** Olhar runs its analysis on QGIS's own Python. The official QGIS installer from qgis.org includes all of these. Other builds may not.
- **WhiteboxTools won't download.** Download it yourself from [whiteboxgeo.com](https://www.whiteboxgeo.com) (the macOS Intel or Apple Silicon build, to match the Mac). Unzip it into the `olhar/WBT` folder inside your QGIS profile folder (**Settings > User Profiles > Open Active Profile Folder**). Olhar looks there.
- **The Copernicus download fails.** Check the internet connection and try again. It reads only the parts of the tiles it needs.
- **Layers from another site appear.** Each QGIS project keeps its own site. Open the project the site was made in, or make a new site.

## Credits

Copernicus DEM GLO-30: © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018, provided under COPERNICUS by the European Union and ESA. QGIS MCP by Nicolas Karasiak and contributors. WhiteboxTools by Whitebox Geospatial.
