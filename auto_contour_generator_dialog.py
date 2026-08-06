# -*- coding: utf-8 -*-
"""
auto_contour_generator_dialog.py
---------------------------------
Dialog for the Auto Contour Generator plugin.

Loads the .ui file created in Qt Designer, wires up dynamic behaviour
(raster vs point layer, colour pickers, output format handling) and
exposes a small, clean "get_settings()" API that the main plugin class
reads once the user clicks "Generate Contours". No processing logic
lives in this file - it is a pure UI layer.
"""

import os

from qgis.PyQt import uic
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import QDialog, QColorDialog, QFileDialog, QMessageBox
from qgis.core import QgsMapLayerProxyModel, QgsWkbTypes, QgsField, QgsMapLayer
from qgis.PyQt.QtCore import QVariant

FORM_CLASS, _ = uic.loadUiType(
    os.path.join(os.path.dirname(__file__), "auto_contour_generator_dialog_base.ui")
)


class AutoContourGeneratorDialog(QDialog, FORM_CLASS):
    """Main plugin dialog."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setupUi(self)

        # --- store chosen colours as QColor, buttons only show a swatch/label ---
        self._major_color = QColor(92, 51, 23)     # dark brown
        self._minor_color = QColor(181, 122, 75)   # light brown
        self._label_color = QColor(92, 51, 23)     # dark brown

        self._apply_button_color(self.btnMajorColor, self._major_color)
        self._apply_button_color(self.btnMinorColor, self._minor_color)
        self._apply_button_color(self.btnLabelColor, self._label_color)

        # Only rasters and point vector layers are valid inputs.
        self.cmbInputLayer.setFilters(
            QgsMapLayerProxyModel.Filter.RasterLayer | QgsMapLayerProxyModel.Filter.PointLayer
        )

        # Field combo only lists numeric fields, and follows the layer combo.
        self.cmbElevationField.setFilters(QgsFieldProxyModelNumericFilter())
        self.cmbElevationField.setLayer(self.cmbInputLayer.currentLayer())

        # --- signal wiring ---
        self.cmbInputLayer.layerChanged.connect(self._on_input_layer_changed)
        self.cmbSaveAs.currentIndexChanged.connect(self._on_save_as_changed)
        self.btnMajorColor.clicked.connect(lambda: self._pick_color("major"))
        self.btnMinorColor.clicked.connect(lambda: self._pick_color("minor"))
        self.btnLabelColor.clicked.connect(lambda: self._pick_color("label"))
        self.btnBrowseOutput.clicked.connect(self._browse_output)

        # sensible initial UI state
        self._on_input_layer_changed(self.cmbInputLayer.currentLayer())
        self._on_save_as_changed(self.cmbSaveAs.currentIndex())

    # ------------------------------------------------------------------
    # UI reactions
    # ------------------------------------------------------------------
    def _on_input_layer_changed(self, layer):
        """Show interpolation controls only for point vector layers."""
        is_point = bool(
            layer is not None
            and hasattr(layer, "geometryType")
            and layer.type() == QgsMapLayer.LayerType.VectorLayer
            and layer.geometryType() == QgsWkbTypes.GeometryType.PointGeometry
        )

        for widget in (
            self.labelElevField, self.cmbElevationField,
            self.labelInterpMethod, self.cmbInterpMethod,
            self.labelCellSize, self.spinCellSize,
        ):
            widget.setVisible(is_point)

        if is_point:
            self.cmbElevationField.setLayer(layer)

    def _on_save_as_changed(self, index):
        save_as = self.cmbSaveAs.currentText()
        needs_path = save_as in ("GeoPackage", "Shapefile")
        self.txtOutputPath.setVisible(needs_path)
        self.btnBrowseOutput.setVisible(needs_path)
        self.labelOutputPath.setVisible(needs_path)

    def _pick_color(self, which):
        current = {
            "major": self._major_color,
            "minor": self._minor_color,
            "label": self._label_color,
        }[which]
        color = QColorDialog.getColor(current, self, "Choose colour")
        if not color.isValid():
            return
        if which == "major":
            self._major_color = color
            self._apply_button_color(self.btnMajorColor, color)
        elif which == "minor":
            self._minor_color = color
            self._apply_button_color(self.btnMinorColor, color)
        else:
            self._label_color = color
            self._apply_button_color(self.btnLabelColor, color)

    def _browse_output(self):
        save_as = self.cmbSaveAs.currentText()
        if save_as == "GeoPackage":
            path, _ = QFileDialog.getSaveFileName(
                self, "Save contours as", self.txtOutputName.text() + ".gpkg",
                "GeoPackage (*.gpkg)"
            )
        elif save_as == "Shapefile":
            path, _ = QFileDialog.getSaveFileName(
                self, "Save contours as", self.txtOutputName.text() + ".shp",
                "Shapefile (*.shp)"
            )
        else:
            return
        if path:
            self.txtOutputPath.setText(path)

    @staticmethod
    def _apply_button_color(button, color):
        button.setStyleSheet(
            f"background-color: {color.name()}; "
            f"color: {'white' if color.lightness() < 140 else 'black'};"
        )
        button.setText(color.name())

    # ------------------------------------------------------------------
    # Validation + settings extraction
    # ------------------------------------------------------------------
    def validate(self):
        """Return an error string, or None if the form is valid."""
        layer = self.cmbInputLayer.currentLayer()
        if layer is None:
            return "Please choose an input raster or point layer."

        is_point = (
            layer.type() == QgsMapLayer.LayerType.VectorLayer
            and layer.geometryType() == QgsWkbTypes.GeometryType.PointGeometry
        )
        if is_point and self.cmbElevationField.currentField() == "":
            return "Please choose a numeric elevation field."

        if self.spinContourInterval.value() <= 0:
            return "Contour interval must be greater than zero."

        if not self.txtOutputName.text().strip():
            return "Please provide an output layer name."

        save_as = self.cmbSaveAs.currentText()
        if save_as in ("GeoPackage", "Shapefile") and not self.txtOutputPath.text().strip():
            return f"Please choose a file path to save the {save_as}."

        return None

    def get_settings(self):
        """Collect all dialog values into a plain dict for the processing task."""
        layer = self.cmbInputLayer.currentLayer()
        is_point = (
            layer.type() == QgsMapLayer.LayerType.VectorLayer
            and layer.geometryType() == QgsWkbTypes.GeometryType.PointGeometry
        )

        return {
            "input_layer": layer,
            "is_point_layer": is_point,
            "elevation_field": self.cmbElevationField.currentField() if is_point else None,
            "interp_method": self.cmbInterpMethod.currentText(),   # "TIN" / "IDW"
            "cell_size": self.spinCellSize.value(),

            "contour_interval": self.spinContourInterval.value(),
            "major_interval": self.spinMajorInterval.value(),

            "major_color": self._major_color,
            "minor_color": self._minor_color,
            "major_width_mm": self.spinMajorWidth.value(),
            "minor_width_mm": self.spinMinorWidth.value(),
            "major_style": self.cmbMajorStyle.currentText(),
            "minor_style": self.cmbMinorStyle.currentText(),

            "label_major_only": self.chkLabelMajorOnly.isChecked(),
            "label_font_family": self.cmbLabelFont.currentFont().family(),
            "label_font_size": self.spinFontSize.value(),
            "label_color": self._label_color,
            "label_halo": self.chkLabelHalo.isChecked(),

            "smooth": self.chkSmooth.isChecked(),
            "hillshade": self.chkHillshade.isChecked(),
            "color_relief": self.chkColorRelief.isChecked(),
            "slope": self.chkSlope.isChecked(),
            "aspect": self.chkAspect.isChecked(),

            "output_name": self.txtOutputName.text().strip(),
            "save_as": self.cmbSaveAs.currentText(),      # Temporary / GeoPackage / Shapefile
            "output_path": self.txtOutputPath.text().strip(),
        }

    # ------------------------------------------------------------------
    # Progress reporting helpers (called from the main plugin class)
    # ------------------------------------------------------------------
    def set_progress(self, value, status_text=None):
        self.progressBar.setValue(int(value))
        if status_text:
            self.labelStatus.setText(status_text)

    def show_error(self, message):
        QMessageBox.critical(self, "Auto Contour Generator - Error", message)

    def show_success(self, message):
        QMessageBox.information(self, "Auto Contour Generator", message)


class QgsFieldProxyModelNumericFilter:
    """
    Tiny helper so QgsFieldComboBox.setFilters() reads clearly at the call
    site above. QgsFieldComboBox expects a QgsFieldProxyModel.Filter flag;
    importing it directly keeps this readable without a stray import at
    the top for something used exactly once.
    """

    def __new__(cls):
        from qgis.core import QgsFieldProxyModel
        return QgsFieldProxyModel.Filter.Numeric
