# Auto Contour Generator

A QGIS 3.34+ / Qt6 / Python 3.12 plugin that turns a raster DEM or an
elevation point layer into a styled, labelled, publication-ready
contour map in a single click — plus optional hillshade, slope,
aspect and colour relief rasters.

![icon](icon.png)

## Features

- **Two input types**: pick any already-loaded raster DEM, or any
  point vector layer with a numeric elevation field.
- **Point layer interpolation**: TIN or IDW, with a configurable cell
  size, run via the QGIS Processing framework before contouring.
- **Contour generation**: GDAL Contour under the hood, with a
  configurable interval.
- **Automatic Major/Minor classification** into a new `ContourType`
  field, based on `elevation MOD (interval * major_interval)`.
- **Rule-based symbology** applied automatically — no manual styling:
  - Major: dark brown, thicker line (default 0.7 mm)
  - Minor: light brown, thinner line (default 0.2 mm)
  - Line style (solid/dash/dot/dash-dot) and colours are all
    customisable from the dialog.
- **Rule-based labelling** of Major contours only (font, size, colour
  and halo are configurable). Minor contours are never labelled.
- **Optional smoothing** via the native Smooth Geometry algorithm.
- **Optional derivatives**: Hillshade, Colour Relief, Slope, Aspect —
  each generated from the same DEM and auto-loaded into the project.
- **Output formats**: Temporary (scratch) layer, GeoPackage, or
  Shapefile.
- **Non-blocking**: all processing runs on a background `QgsTask`, so
  QGIS stays responsive on DEMs larger than 2 GB and point layers with
  over a million features. A progress bar and status messages track
  the run; errors are caught and reported without crashing QGIS.

## Installation

1. Locate your QGIS profile's plugin folder:
   - **Windows**: `C:\Users\<you>\AppData\Roaming\QGIS\QGIS3\profiles\default\python\plugins`
   - **macOS**: `~/Library/Application Support/QGIS/QGIS3/profiles/default/python/plugins`
   - **Linux**: `~/.local/share/QGIS/QGIS3/profiles/default/python/plugins`
2. Copy the entire `auto_contour_generator` folder into that
   directory (so you end up with
   `.../plugins/auto_contour_generator/metadata.txt`, etc.).
3. Restart QGIS, then open **Plugins ▸ Manage and Install Plugins ▸
   Installed** and tick **Auto Contour Generator** to enable it.
4. The plugin appears as a toolbar icon and under
   **Plugins ▸ Auto Contour Generator**.

No compilation step is required — the plugin loads `icon.png`
directly from disk rather than from a compiled Qt resource file, so
it works even without `pyrcc5`/`pyside6-rcc` installed.

## Usage

1. Load a DEM raster (or a point layer with an elevation field) into
   your QGIS project.
2. Click the **Auto Contour Generator** toolbar icon.
3. Choose the input layer:
   - **Raster**: contours are generated directly.
   - **Point layer**: choose the elevation field, an interpolation
     method (TIN or IDW) and a cell size — a DEM is interpolated
     first, then contoured.
4. Set the **Contour Interval** (e.g. `1` m) and **Major Contour
   Interval** (e.g. `5`, meaning every 5th contour — 0, 5, 10, 15…
   — is Major).
5. Adjust styling, labels, and any optional derivatives (Smooth,
   Hillshade, Colour Relief, Slope, Aspect) as needed.
6. Choose an output name and format, then click **Generate
   Contours**. Progress is shown live; the finished, styled and
   labelled contour layer (and any derivative rasters) are added to
   your project automatically.

## Sample test data

`test_data/sample_dem.tif` — a synthetic 200×200, 5 m-resolution
raster DEM (EPSG:32737) with two overlapping hills, useful for
exercising the raster-input path directly.

`test_data/sample_elevation_points.gpkg` — 400 randomly-sampled
points (layer `elevation_points`, field `elevation`) drawn from the
same surface with a little noise added, useful for exercising the
TIN/IDW interpolation path.

## Plugin structure

```
auto_contour_generator/
├── __init__.py                          # classFactory entry point
├── metadata.txt                         # plugin metadata
├── resources.qrc                        # Qt resource manifest (icon.png)
├── resources.py                         # disk-based icon loading (see file)
├── auto_contour_generator.py            # main plugin class + QgsTask pipeline
├── auto_contour_generator_dialog.py     # dialog logic
├── auto_contour_generator_dialog_base.ui# Qt Designer UI
├── icon.png                             # toolbar/menu icon
├── test_data/                           # sample DEM + point layer
├── README.md
└── LICENSE
```

## Requirements

- QGIS 3.34 or newer (Qt6 builds supported)
- GDAL Processing algorithms (bundled with QGIS)
- Python 3.12 (as bundled with QGIS 3.34+)

## License

MIT see [LICENSE](LICENSE).
