# -*- coding: utf-8 -*-
"""
auto_contour_generator.py
--------------------------
Main plugin class for Auto Contour Generator.

Responsibilities:
  * Register the plugin's menu entry / toolbar icon (initGui / unload).
  * Show the dialog and read the user's settings.
  * Run the full contour pipeline on a background QgsTask so QGIS never
    freezes, even on large DEMs (2 GB+) or dense point clouds (1M+ pts):
        1. (point layer only) interpolate a DEM via TIN or IDW
        2. generate contours with GDAL Contour
        3. classify each contour into Major / Minor via the Processing
           field calculator (no manual edit-buffer work off the main
           thread - see note below)
        4. (optional) smooth geometries
        5. save to the requested format
        6. build + apply a rule-based renderer with major/minor styling
        7. rule-based labelling of major contours only
        8. (optional) hillshade / colour relief / slope / aspect
  * Report progress back to the dialog and load results into the project.

Threading note
--------------
Every intermediate step below writes to an explicit temp file path
(via QgsProcessingUtils.generateTempFilename) instead of relying on the
string "TEMPORARY_OUTPUT". That string's actual destination depends on
the user's Processing > "default output for vector layers" setting; on
many QGIS installs it resolves to an in-memory scratch layer rather
than a file, which then cannot be reopened with the "ogr" provider on
the main thread. Forcing a real temp file at every step keeps the
pipeline deterministic and avoids "Generated contours could not be
loaded into the project" failures. It also means no QgsVectorLayer
edit buffer / undo stack is touched from the worker thread - attribute
classification runs through the "native:fieldcalculator" Processing
algorithm instead, which is safe to call from a QgsTask.
"""

import os
import time
import traceback

from qgis.PyQt.QtCore import QVariant, Qt
from qgis.PyQt.QtGui import QIcon, QColor
from qgis.PyQt.QtWidgets import QAction

from qgis.core import (
    Qgis,
    QgsProject,
    QgsTask,
    QgsApplication,
    QgsProcessingFeedback,
    QgsProcessingUtils,
    QgsUnitTypes,
    QgsVectorLayer,
    QgsRasterLayer,
    QgsRuleBasedRenderer,
    QgsLineSymbol,
    QgsPalLayerSettings,
    QgsTextFormat,
    QgsTextBufferSettings,
    QgsRuleBasedLabeling,
    QgsMessageLog,
)

import processing


PLUGIN_NAME = "Auto Contour Generator"
LOG_TAG = "AutoContourGenerator"

# UI combo text -> Qt.PenStyle enum value expected by
# QgsSimpleLineSymbolLayer.setPenStyle(). (A plain string here raises
# "argument 1 has unexpected type 'str'" - that string-keyword form is
# only accepted by QgsSymbolLayerUtils.decodePenStyle(), not this setter.)
LINE_STYLE_MAP = {
    "Solid Line": Qt.PenStyle.SolidLine,
    "Dash Line": Qt.PenStyle.DashLine,
    "Dot Line": Qt.PenStyle.DotLine,
    "Dash Dot Line": Qt.PenStyle.DashDotLine,
}


class AutoContourGeneratorError(Exception):
    """Raised for any expected/handled failure in the processing pipeline."""


def _temp_path(filename):
    """
    Return a guaranteed-unique, guaranteed-file-based temp path inside
    QGIS's own processing temp folder. Used for every intermediate
    OUTPUT instead of the ambiguous "TEMPORARY_OUTPUT" string so the
    pipeline never has to guess whether a result is a file or a memory
    layer.
    """
    return QgsProcessingUtils.generateTempFilename(filename)


# ==========================================================================
# Background processing task
# ==========================================================================
class ContourGenerationTask(QgsTask):
    """
    Runs the full DEM/point -> styled contour pipeline off the main thread.

    QgsTask.run() must not touch the GUI. All heavy lifting (processing
    algorithms, file writing) happens here; the result is picked up in
    the plugin's _on_task_finished() slot, which QGIS guarantees to call
    back on the main thread - that is where the result layer is opened
    and added to the project.
    """

    def __init__(self, settings, description="Generating contours"):
        super().__init__(description, QgsTask.Flag.CanCancel)
        self.settings = settings
        self.exception = None
        self.error_details = None
        self.result_layer_path = None
        self.derivative_paths = {}  # e.g. {"hillshade": "/tmp/xyz_hillshade.tif"}
        self.dem_path = None  # populated so derivatives can reuse the same DEM

    # ------------------------------------------------------------------
    def run(self):
        """Executed on a worker thread. Return True on success."""
        try:
            feedback = _TaskFeedback(self)
            s = self.settings
            self.setProgress(2)

            # ---- Step 1: get / build a DEM ----
            if s["is_point_layer"]:
                dem_path = self._build_dem_from_points(s, feedback)
            else:
                dem_path = s["input_layer"].source()
            self.dem_path = dem_path

            if self.isCanceled():
                return False
            self.setProgress(35)

            # ---- Step 2: contour generation ----
            contour_path = self._generate_contours(dem_path, s, feedback)

            if self.isCanceled():
                return False
            self.setProgress(55)

            # ---- Step 3: classify Major / Minor (field calculator) ----
            classified_path = self._classify_contours(contour_path, s, feedback)

            if self.isCanceled():
                return False
            self.setProgress(72)

            # ---- Step 4: optional smoothing ----
            working_path = classified_path
            if s["smooth"]:
                working_path = self._smooth(working_path, feedback)

            if self.isCanceled():
                return False
            self.setProgress(82)

            # ---- Step 5: save to requested format ----
            self.result_layer_path = self._save_output(working_path, s, feedback)

            self.setProgress(90)

            # ---- Step 6: optional derivative rasters ----
            self._generate_derivatives(dem_path, s, feedback)

            self.setProgress(100)
            return True

        except Exception as exc:  # noqa: BLE001 - surfaced to the user via finished()
            self.exception = exc
            self.error_details = traceback.format_exc()
            QgsMessageLog.logMessage(self.error_details, LOG_TAG, level=Qgis.MessageLevel.Critical)
            return False

    # ------------------------------------------------------------------
    def _build_dem_from_points(self, s, feedback):
        """Interpolate a temporary DEM from the point layer via TIN or IDW."""
        layer = s["input_layer"]
        field = s["elevation_field"]
        cell_size = s["cell_size"]
        extent = layer.extent()
        extent_str = (
            f"{extent.xMinimum()},{extent.xMaximum()},"
            f"{extent.yMinimum()},{extent.yMaximum()} [{layer.crs().authid()}]"
        )
        field_index = layer.fields().indexOf(field)
        if field_index < 0:
            raise AutoContourGeneratorError(
                f"Elevation field '{field}' was not found on the input layer."
            )

        # INTERPOLATION_DATA format: "<source>::~::<layer_type=0/vector>::~::<field index>::~::<interpolation type: 0=points>"
        interpolation_data = f"{layer.source()}::~::0::~::{field_index}::~::0"
        out_path = _temp_path("acg_interpolated_dem.tif")

        alg_id = "qgis:tininterpolation" if s["interp_method"] == "TIN" else "qgis:idwinterpolation"
        params = {
            "INTERPOLATION_DATA": interpolation_data,
            "EXTENT": extent_str,
            "PIXEL_SIZE": cell_size,
            "OUTPUT": out_path,
        }
        if alg_id == "qgis:tininterpolation":
            params["METHOD"] = 0  # linear
        else:
            params["DISTANCE_COEFFICIENT"] = 2

        result = processing.run(alg_id, params, feedback=feedback)
        output = result.get("OUTPUT")
        if not output or not os.path.exists(output):
            raise AutoContourGeneratorError(
                "Interpolation did not produce a DEM. Check that the elevation "
                "field contains numeric values and the layer has enough points."
            )
        return output

    # ------------------------------------------------------------------
    def _generate_contours(self, dem_path, s, feedback):
        out_path = _temp_path("acg_contours.gpkg")
        result = processing.run(
            "gdal:contour",
            {
                "INPUT": dem_path,
                "BAND": 1,
                "INTERVAL": s["contour_interval"],
                "FIELD_NAME": "ELEV",
                "CREATE_3D": False,
                "IGNORE_NODATA": False,
                "NODATA": None,
                "OFFSET": 0,
                "EXTRA": "",
                "OUTPUT": out_path,
            },
            feedback=feedback,
        )
        output = result.get("OUTPUT")
        if not output or not os.path.exists(output):
            raise AutoContourGeneratorError(
                "GDAL Contour did not produce an output layer. Check the DEM "
                "has a valid, non-empty elevation band."
            )

        check_layer = QgsVectorLayer(output, "contour_check", "ogr")
        if not check_layer.isValid() or check_layer.featureCount() == 0:
            raise AutoContourGeneratorError(
                "No contours were generated. Try a smaller contour interval "
                "or check the DEM's elevation range."
            )
        return output

    # ------------------------------------------------------------------
    def _classify_contours(self, contour_path, s, feedback):
        """
        Add a ContourType field (Major/Minor) using the Processing field
        calculator so classification runs entirely inside the Processing
        framework - safe to call from a background QgsTask, unlike
        manual QgsVectorLayer editing (startEditing/commitChanges rely on
        an undo stack that is not meant to be driven off the main thread).

        Major when elevation is a whole multiple of
        (contour_interval * major_interval), reproducing the "every Nth
        contour is Major" behaviour (interval=1, major_interval=5 ->
        0, 5, 10, 15... are Major).
        """
        major_step = s["contour_interval"] * s["major_interval"]
        if major_step <= 0:
            major_step = s["contour_interval"] or 1

        # abs(round(ELEV / step) - ELEV / step) < tolerance  ==>  Major
        formula = (
            f'CASE WHEN abs(("ELEV" / {major_step}) - round("ELEV" / {major_step})) '
            f'< 0.0001 THEN \'Major\' ELSE \'Minor\' END'
        )

        out_path = _temp_path("acg_contours_classified.gpkg")
        result = processing.run(
            "native:fieldcalculator",
            {
                "INPUT": contour_path,
                "FIELD_NAME": "ContourType",
                "FIELD_TYPE": 2,          # String
                "FIELD_LENGTH": 10,
                "FIELD_PRECISION": 0,
                "FORMULA": formula,
                "OUTPUT": out_path,
            },
            feedback=feedback,
        )
        output = result.get("OUTPUT")
        if not output or not os.path.exists(output):
            raise AutoContourGeneratorError(
                "Failed to classify contours into Major/Minor."
            )
        return output

    # ------------------------------------------------------------------
    def _smooth(self, path, feedback):
        out_path = _temp_path("acg_contours_smoothed.gpkg")
        result = processing.run(
            "native:smoothgeometry",
            {
                "INPUT": path,
                "ITERATIONS": 2,
                "OFFSET": 0.25,
                "MAX_ANGLE": 180,
                "OUTPUT": out_path,
            },
            feedback=feedback,
        )
        output = result.get("OUTPUT")
        if not output or not os.path.exists(output):
            raise AutoContourGeneratorError("Smoothing step failed to produce output.")
        return output

    # ------------------------------------------------------------------
    def _save_output(self, path, s, feedback):
        """
        Persist to the requested format. `path` is already a real file
        (gpkg) produced by the previous step, so "Temporary Layer" simply
        keeps using it as-is; GeoPackage/Shapefile re-save it to the
        user-chosen destination.
        """
        save_as = s["save_as"]

        if save_as == "Temporary Layer":
            return path

        if save_as == "GeoPackage":
            out_path = s["output_path"]
            if not out_path.lower().endswith(".gpkg"):
                out_path += ".gpkg"
        elif save_as == "Shapefile":
            out_path = s["output_path"]
            if not out_path.lower().endswith(".shp"):
                out_path += ".shp"
        else:
            raise AutoContourGeneratorError(f"Unknown output format: {save_as}")

        result = processing.run(
            "native:savefeatures",
            {"INPUT": path, "OUTPUT": out_path},
            feedback=feedback,
        )
        output = result.get("OUTPUT", out_path)
        if not output or not os.path.exists(output):
            raise AutoContourGeneratorError(f"Failed to save output to {out_path}.")
        return output

    # ------------------------------------------------------------------
    def _generate_derivatives(self, dem_path, s, feedback):
        """Optional hillshade / colour relief / slope / aspect rasters."""
        if s["hillshade"]:
            r = processing.run(
                "gdal:hillshade",
                {"INPUT": dem_path, "BAND": 1, "Z_FACTOR": 1, "AZIMUTH": 315,
                 "ALTITUDE": 45, "OUTPUT": _temp_path("acg_hillshade.tif")},
                feedback=feedback,
            )
            self.derivative_paths["hillshade"] = r["OUTPUT"]

        if s["slope"]:
            r = processing.run(
                "gdal:slope",
                {"INPUT": dem_path, "BAND": 1, "SCALE": 1,
                 "OUTPUT": _temp_path("acg_slope.tif")},
                feedback=feedback,
            )
            self.derivative_paths["slope"] = r["OUTPUT"]

        if s["aspect"]:
            r = processing.run(
                "gdal:aspect",
                {"INPUT": dem_path, "BAND": 1, "OUTPUT": _temp_path("acg_aspect.tif")},
                feedback=feedback,
            )
            self.derivative_paths["aspect"] = r["OUTPUT"]

        if s["color_relief"]:
            r = processing.run(
                "gdal:colorrelief",
                {"INPUT": dem_path, "BAND": 1, "COLOR_TABLE": None,
                 "OUTPUT": _temp_path("acg_colorrelief.tif")},
                feedback=feedback,
            )
            self.derivative_paths["color_relief"] = r["OUTPUT"]

    # ------------------------------------------------------------------
    def finished(self, result):
        """
        Called on the main thread once run() completes (result True/False).
        Delegates to the plugin instance so all GUI/project work happens
        safely on the main thread.
        """
        if getattr(self, "on_finished_callback", None):
            self.on_finished_callback(self, result)


class _TaskFeedback(QgsProcessingFeedback):
    """Forwards processing-algorithm progress into the parent QgsTask."""

    def __init__(self, task):
        super().__init__()
        self._task = task

    def setProgress(self, progress):
        # Squeeze algorithm-internal 0-100 progress into a mid band so the
        # dialog's overall bar still moves smoothly across all pipeline steps.
        if not self._task.isCanceled():
            self._task.setProgress(min(88, 5 + progress * 0.8))
        super().setProgress(progress)


# ==========================================================================
# Main plugin class
# ==========================================================================
class AutoContourGenerator:
    """QGIS Plugin Implementation."""

    def __init__(self, iface):
        self.iface = iface
        self.plugin_dir = os.path.dirname(__file__)
        self.actions = []
        self.toolbar = None
        self.menu = f"&{PLUGIN_NAME}"
        self.dlg = None
        self.task = None

    # ------------------------------------------------------------------
    def initGui(self):
        icon_path = os.path.join(self.plugin_dir, "icon.png")
        icon = QIcon(icon_path) if os.path.exists(icon_path) else QIcon()

        action = QAction(icon, PLUGIN_NAME, self.iface.mainWindow())
        action.triggered.connect(self.run)
        action.setEnabled(True)
        action.setStatusTip(PLUGIN_NAME)
        action.setWhatsThis(PLUGIN_NAME)

        # Use a dedicated toolbar rather than relying only on the generic
        # add-ins toolbar - some QGIS themes/layouts hide icons added to
        # iface.addToolBarIcon() until the toolbar is explicitly shown.
        self.toolbar = self.iface.addToolBar(PLUGIN_NAME)
        self.toolbar.setObjectName(f"{PLUGIN_NAME}Toolbar")
        self.toolbar.addAction(action)
        self.toolbar.setVisible(True)

        self.iface.addPluginToMenu(self.menu, action)
        self.actions.append(action)

    def unload(self):
        for action in self.actions:
            self.iface.removePluginMenu(self.menu, action)
        self.actions = []
        if self.toolbar is not None:
            del self.toolbar
            self.toolbar = None

    # ------------------------------------------------------------------
    def run(self):
        from .auto_contour_generator_dialog import AutoContourGeneratorDialog

        self.dlg = AutoContourGeneratorDialog(self.iface.mainWindow())
        self.dlg.btnRun.clicked.connect(self._on_generate_clicked)
        self.dlg.buttonBox.rejected.connect(self.dlg.close)
        self.dlg.show()

    # ------------------------------------------------------------------
    def _on_generate_clicked(self):
        error = self.dlg.validate()
        if error:
            self.dlg.show_error(error)
            return

        settings = self.dlg.get_settings()
        self.dlg.btnRun.setEnabled(False)
        self.dlg.set_progress(0, "Starting...")

        self.task = ContourGenerationTask(settings)
        self.task.on_finished_callback = self._on_task_finished
        self.task.progressChanged.connect(
            lambda p: self.dlg.set_progress(p, f"Processing... {int(p)}%")
        )
        QgsApplication.taskManager().addTask(self.task)

    # ------------------------------------------------------------------
    def _on_task_finished(self, task, ok):
        self.dlg.btnRun.setEnabled(True)

        if not ok or task.exception is not None:
            if task.isCanceled():
                message = "Processing was cancelled."
            elif task.exception is not None:
                message = str(task.exception)
            else:
                message = "Contour generation failed for an unknown reason."
            if task.error_details:
                QgsMessageLog.logMessage(task.error_details, LOG_TAG, level=Qgis.MessageLevel.Critical)
            self.dlg.set_progress(0, "Failed.")
            self.dlg.show_error(
                message + "\n\nFull details were written to the QGIS Log "
                "Messages panel (View \u25b8 Panels \u25b8 Log Messages, "
                f"'{LOG_TAG}' tab)."
            )
            return

        start = time.time()
        try:
            settings = task.settings

            if not task.result_layer_path or not os.path.exists(task.result_layer_path):
                raise AutoContourGeneratorError(
                    "The contour output file was not found on disk after "
                    "processing finished - it may have been cleaned up before "
                    "it could be loaded."
                )

            layer = QgsVectorLayer(
                task.result_layer_path, settings["output_name"], "ogr"
            )
            if not layer.isValid():
                provider_error = layer.error().summary() if layer.error() else "unknown error"
                raise AutoContourGeneratorError(
                    "Generated contours could not be loaded into the project "
                    f"({provider_error}). Path: {task.result_layer_path}"
                )

            self._apply_symbology(layer, settings)
            self._apply_labelling(layer, settings)

            QgsProject.instance().addMapLayer(layer)

            for key, path in task.derivative_paths.items():
                raster = QgsRasterLayer(path, f"{settings['output_name']}_{key}")
                if raster.isValid():
                    QgsProject.instance().addMapLayer(raster)

            elapsed = time.time() - start
            self.dlg.set_progress(100, "Done.")
            self.dlg.show_success(
                f"Contours generated successfully ({elapsed:.1f}s post-processing)."
            )

        except Exception as exc:  # noqa: BLE001
            QgsMessageLog.logMessage(traceback.format_exc(), LOG_TAG, level=Qgis.MessageLevel.Critical)
            self.dlg.set_progress(0, "Failed.")
            self.dlg.show_error(str(exc))

    # ------------------------------------------------------------------
    def _apply_symbology(self, layer, s):
        """Rule-based renderer: Major (thick/dark) vs Minor (thin/light)."""
        root_symbol = QgsLineSymbol.createSimple({})
        root_rule = QgsRuleBasedRenderer.Rule(root_symbol)

        major_symbol = QgsLineSymbol.createSimple({})
        major_layer = major_symbol.symbolLayer(0)
        major_layer.setColor(s["major_color"])
        major_layer.setWidth(s["major_width_mm"])
        major_layer.setPenStyle(_pen_style(s["major_style"]))
        major_rule = QgsRuleBasedRenderer.Rule(
            major_symbol, filterExp="\"ContourType\" = 'Major'", label="Major"
        )

        minor_symbol = QgsLineSymbol.createSimple({})
        minor_layer = minor_symbol.symbolLayer(0)
        minor_layer.setColor(s["minor_color"])
        minor_layer.setWidth(s["minor_width_mm"])
        minor_layer.setPenStyle(_pen_style(s["minor_style"]))
        minor_rule = QgsRuleBasedRenderer.Rule(
            minor_symbol, filterExp="\"ContourType\" = 'Minor'", label="Minor"
        )

        root_rule.appendChild(major_rule)
        root_rule.appendChild(minor_rule)

        renderer = QgsRuleBasedRenderer(root_rule)
        layer.setRenderer(renderer)
        layer.triggerRepaint()

    # ------------------------------------------------------------------
    def _apply_labelling(self, layer, s):
        """
        Rule-based labelling so only Major contours are labelled - Minor
        contours never get a child rule, so they are simply never
        labelled, matching the spec.

        Uses "Curved" placement (text follows the contour's curvature)
        rather than straight "Line" placement, which is the standard
        cartographic technique for contour labels and reads far better
        on anything but a dead-straight line. The label text is also a
        rounded, cleanly-formatted expression rather than the raw
        (often long-decimal) ELEV value, and long/looping contours get
        the label repeated periodically so it stays visible as you pan.
        """
        text_format = QgsTextFormat()
        font = text_format.font()
        font.setFamily(s["label_font_family"])
        text_format.setFont(font)
        text_format.setSize(s["label_font_size"])
        text_format.setSizeUnit(QgsUnitTypes.RenderUnit.RenderPoints)
        text_format.setColor(s["label_color"])

        if s["label_halo"]:
            buffer_settings = QgsTextBufferSettings()
            buffer_settings.setEnabled(True)
            buffer_settings.setSize(1.2)
            buffer_settings.setColor(QColor("white"))
            text_format.setBuffer(buffer_settings)

        pal_settings = QgsPalLayerSettings()

        # Rounded, clean elevation text (e.g. "105" instead of "104.9999997")
        pal_settings.fieldName = 'format_number(round("ELEV"), 0)'
        pal_settings.isExpression = True

        pal_settings.setFormat(text_format)
        pal_settings.placement = QgsPalLayerSettings.Placement.Curved

        # Keep text hugging the line and upright regardless of which way
        # a given contour segment happens to be digitised.
        line_settings = pal_settings.lineSettings()
        line_settings.setPlacementFlags(
            Qgis.LabelLinePlacementFlags(Qgis.LabelLinePlacementFlag.OnLine)
            | Qgis.LabelLinePlacementFlag.MapOrientation
        )
        pal_settings.setLineSettings(line_settings)

        # Repeat the label periodically along long/looping contours (every
        # ~80mm of map/print distance) so at least one instance stays on
        # screen. NOTE: repeat distance lives directly on QgsPalLayerSettings,
        # not on QgsLabelLineSettings.
        pal_settings.repeatDistance = 80
        pal_settings.repeatDistanceUnit = QgsUnitTypes.RenderUnit.RenderMillimeters

        # Favour major-contour labels over competing layers, and make
        # sure the (unlabelled) minor contours still act as placement
        # obstacles so labels don't sit directly on top of them.
        pal_settings.priority = 7
        pal_settings.obstacle = True

        major_rule = QgsRuleBasedLabeling.Rule(pal_settings)
        major_rule.setFilterExpression("\"ContourType\" = 'Major'")
        major_rule.setDescription("Major contour labels")

        root_rule = QgsRuleBasedLabeling.Rule(QgsPalLayerSettings())
        root_rule.setActive(False)  # root carries no labels of its own
        root_rule.appendChild(major_rule)

        labeling = QgsRuleBasedLabeling(root_rule)
        layer.setLabeling(labeling)
        layer.setLabelsEnabled(True)


def _pen_style(name):
    """Map the UI's line-style combo text to a Qt.PenStyle enum value."""
    return LINE_STYLE_MAP.get(name, Qt.PenStyle.SolidLine)
