"""The 3D presets as a small control: rendering, slice plane, perspective,
axes, scale bar and focus mode (the model is :class:`napari_camera.Preset3D`)."""
from qtpy import QtCore, QtWidgets

from . import napari_camera
from .napari_camera import Preset3D
from .naparitools import NapariBaseWidget


class Napari3DControls(NapariBaseWidget):
    """A combo for the rendering and a checkbox each for the slice plane, the
    perspective, the axes overlay and the scale bar.

    The choice applies to the image layers while the viewer is in 3D (see
    :class:`napari_camera.Viewer3D`); it can be made in 2D too and is then
    applied on entering 3D. ``sigPresetChanged`` carries the new
    :class:`Preset3D` when the *user* changed something; :meth:`setPreset`
    shows a preset without announcing it.
    """

    sigPresetChanged = QtCore.Signal(object)

    @property
    def name(self):
        return '3D view'

    def __init__(self, napariViewer, preset=None):
        super().__init__(napariViewer)
        self._setting = False
        self.renderingCombo = QtWidgets.QComboBox()
        for label, value in napari_camera.RENDERINGS:
            self.renderingCombo.addItem(label, value)
        self.renderingCombo.setToolTip(
            'How a 3D stack is drawn in the 3D view. Attenuated MIP shows the '
            'brightest voxel along each ray with depth cueing; MIP the plain '
            'maximum projection; Iso a surface; Translucent and Average blend '
            'the voxels. Only the 3D view is affected.')
        self.planeBox = QtWidgets.QCheckBox('Slice plane')
        self.planeBox.setToolTip(
            'Show one movable plane of the volume, perpendicular to the view '
            '(shift-drag it in the 3D view).')
        self.perspectiveBox = QtWidgets.QCheckBox('Perspective')
        self.perspectiveBox.setToolTip('Perspective camera (45 degrees); off is orthographic.')
        self.axesBox = QtWidgets.QCheckBox('Axes')
        self.axesBox.setToolTip('Draw the axes overlay in the 3D view.')
        self.scaleBarBox = QtWidgets.QCheckBox('Scale bar')
        self.scaleBarBox.setToolTip('Draw the scale bar in the 3D view.')
        self.focusBox = QtWidgets.QCheckBox('Focus')
        self.focusBox.setToolTip(
            'Focus mode: fade what lies further than the radius from the centre '
            'of the 3D view (where it rotates). Pan to move the centre, or '
            'double-click a structure to make it the centre. Only the 3D view '
            'changes; the data does not.')
        self.focusRadiusSpin = QtWidgets.QDoubleSpinBox()
        self.focusRadiusSpin.setRange(0.0, 1e9)
        self.focusRadiusSpin.setDecimals(2)
        self.focusRadiusSpin.setSpecialValueText('auto')
        self.focusRadiusSpin.setPrefix('r ')
        self.focusRadiusSpin.setToolTip(
            'Focus radius, in the units of the view (the scale bar\'s). '
            'auto: 15 % of the largest side of the data in view.')
        self.focusOutsideSpin = QtWidgets.QSpinBox()
        self.focusOutsideSpin.setRange(0, 100)
        self.focusOutsideSpin.setSuffix(' %')
        self.focusOutsideSpin.setToolTip('What is left of a structure far outside the radius.')

        layout = QtWidgets.QGridLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addWidget(QtWidgets.QLabel('3D rendering'), 0, 0)
        layout.addWidget(self.renderingCombo, 0, 1, 1, 2)
        layout.addWidget(self.planeBox, 1, 0)
        layout.addWidget(self.perspectiveBox, 1, 1)
        layout.addWidget(self.axesBox, 2, 0)
        layout.addWidget(self.scaleBarBox, 2, 1)
        layout.addWidget(self.focusBox, 3, 0)
        layout.addWidget(self.focusRadiusSpin, 3, 1)
        layout.addWidget(self.focusOutsideSpin, 3, 2)
        self.setSizePolicy(QtWidgets.QSizePolicy(QtWidgets.QSizePolicy.Expanding,
                                                 QtWidgets.QSizePolicy.Maximum))
        self.setPreset(preset or Preset3D())
        self.renderingCombo.currentIndexChanged.connect(self._onChanged)
        for box in (self.planeBox, self.perspectiveBox, self.axesBox, self.scaleBarBox,
                    self.focusBox):
            box.toggled.connect(self._onChanged)
        self.focusRadiusSpin.valueChanged.connect(self._onChanged)
        self.focusOutsideSpin.valueChanged.connect(self._onChanged)

    def preset(self) -> Preset3D:
        return Preset3D(
            rendering=self.renderingCombo.currentData(),
            slice_plane=self.planeBox.isChecked(),
            perspective=self.perspectiveBox.isChecked(),
            axes=self.axesBox.isChecked(),
            scale_bar=self.scaleBarBox.isChecked(),
            focus=self.focusBox.isChecked(),
            focus_radius=float(self.focusRadiusSpin.value()),
            focus_outside=self.focusOutsideSpin.value() / 100.0,
        )

    def setPreset(self, preset: Preset3D) -> None:
        self._setting = True
        try:
            index = self.renderingCombo.findData(preset.rendering)
            self.renderingCombo.setCurrentIndex(max(0, index))
            self.planeBox.setChecked(preset.slice_plane)
            self.perspectiveBox.setChecked(preset.perspective)
            self.axesBox.setChecked(preset.axes)
            self.scaleBarBox.setChecked(preset.scale_bar)
            self.focusBox.setChecked(preset.focus)
            self.focusRadiusSpin.setValue(float(preset.focus_radius))
            self.focusOutsideSpin.setValue(int(round(preset.focus_outside * 100)))
            self.focusRadiusSpin.setEnabled(preset.focus)
            self.focusOutsideSpin.setEnabled(preset.focus)
        finally:
            self._setting = False

    def _onChanged(self, *_args) -> None:
        self.focusRadiusSpin.setEnabled(self.focusBox.isChecked())
        self.focusOutsideSpin.setEnabled(self.focusBox.isChecked())
        if not self._setting:
            self.sigPresetChanged.emit(self.preset())

    def bind(self, viewer3d) -> None:
        """Keep this control and ``viewer3d`` (a :class:`napari_camera.Viewer3D`)
        showing the same preset, whichever side changes it."""
        self.setPreset(viewer3d.preset)
        self.sigPresetChanged.connect(viewer3d.set_preset)
        viewer3d.onPresetChanged.append(self.setPreset)
