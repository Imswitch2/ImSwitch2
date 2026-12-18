import dataclasses
import warnings
import weakref
from abc import abstractmethod

import napari
import numpy as np
from napari.utils.translations import trans
from qtpy import QtCore, QtGui, QtWidgets
from vispy.color import Color
from vispy.scene.visuals import Compound, Line, Markers
from vispy.visuals.transforms import STTransform

import matplotlib
try:
    # Selects the interactive Qt backend for standalone pyplot windows when a
    # display is available. In headless environments (CI / QT_QPA_PLATFORM=
    # offscreen) this raises, so it is best-effort: embedding FigureCanvasQTAgg
    # below works regardless of the global backend, so importing this module
    # must not crash where no display exists.
    matplotlib.use('Qt5Agg')
except Exception:
    pass
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.figure import Figure

import matplotlib.pyplot as plt

from imswitch.imcommon.view.brand import instrumentIcon
from .imagetools import minmaxLevels


#: Floor for overlay edge widths, as a fraction of ONE DATA PIXEL.
#: Only ever reached at pathological zoom levels; its job is to keep
#: edge_width strictly positive, not to set a visible thickness.
_MIN_EDGE_WIDTH_DATA_PIXELS = 0.1


def dataPixelWorldSize(viewer) -> float:
    """World-unit size of one image pixel in ``viewer`` (µm/px), or 1.0.

    Image layers carry the detector's pixel size as their ``scale``; the
    overlay Shapes layers are scale-(1, 1) and must be excluded, or the answer
    is always 1.0 -- which is the whole bug this exists to avoid.
    """
    sizes = []
    try:
        for layer in viewer.layers:
            if not isinstance(layer, napari.layers.Image):
                continue
            scale = getattr(layer, 'scale', None)
            if scale is None:
                continue
            sizes.extend(
                abs(float(value)) for value in tuple(scale)[-2:] if value
            )
    except Exception:
        return 1.0
    return min(sizes) if sizes else 1.0


def worldEdgeWidth(viewer, screenPixels: float) -> float:
    """Edge width in world units that renders ~``screenPixels`` px thick.

    ``camera.zoom`` is screen pixels per world unit, so ``screenPixels / zoom``
    is already independent of the detector's µm/px pitch. The FLOOR is not:
    a fixed 0.5 world-unit (µm) minimum is a third of a data pixel on a
    0.5 µm/px camera but nearly EIGHT data pixels on a 65 nm/px one, so
    fine-pitch detectors drew visibly coarse crosshairs, grids and profile
    lines that no amount of zooming would thin out. Scale the floor to the
    data instead.

    napari's own edge-width slider cannot be used to correct this by hand: as
    of 0.7.1 it is an integer ``QLabeledSlider`` clamped to 0-40 that does
    ``int(value)`` on the way in and ``np.clip(int(value), 0, 40)`` on the way
    back, so every sub-micron width collapses to 0 or 1.
    """
    zoom = getattr(getattr(viewer, 'camera', None), 'zoom', 1.0) or 1.0
    try:
        width = float(screenPixels) / float(zoom)
    except (TypeError, ValueError, ZeroDivisionError):
        width = float(screenPixels)
    floor = _MIN_EDGE_WIDTH_DATA_PIXELS * dataPixelWorldSize(viewer)
    return max(floor, width)


#: On-screen diameter of a marker point, in screen pixels.
MARKER_SCREEN_PIXELS = 8


def screenPointSize(viewer, layer, screenPixels=MARKER_SCREEN_PIXELS) -> float:
    """The ``size`` (in ``layer``'s data units) that draws a point about
    ``screenPixels`` across at the viewer's current zoom.

    napari sizes points in data units, so a layer at scale 1 in a µm world
    drew napari's default size 10 as 10 µm -- a third of a typical field of
    view -- and a layer at the camera's 0.065 µm/px drew it as 0.65 µm.
    """
    world = worldEdgeWidth(viewer, screenPixels)
    try:
        scale = abs(float(tuple(layer.scale)[-1])) or 1.0
    except (AttributeError, IndexError, TypeError, ValueError):
        scale = 1.0
    return world / scale


class _UnitScale:
    scale = (1.0, 1.0)


class ScreenSizedPoints:
    """Keeps the points of registered Points layers a fixed number of screen
    pixels across, whatever the zoom: markers are pointers, not objects of a
    physical size. Holds the layers weakly; a layer removed from the viewer
    is simply no longer resized."""

    def __init__(self, viewer, screenPixels=MARKER_SCREEN_PIXELS):
        self._viewer = viewer
        self._screenPixels = screenPixels
        self._layers = []
        try:
            viewer.camera.events.zoom.connect(self._resize)
        except Exception:
            pass

    def add(self, layer):
        if not any(ref() is layer for ref in self._layers):
            self._layers.append(weakref.ref(layer))
        self._apply(layer)

    def _apply(self, layer):
        size = screenPointSize(self._viewer, layer, self._screenPixels)
        try:
            layer.current_size = size
            if len(layer.data):
                layer.size = size
        except Exception:
            pass

    def _resize(self, event=None):
        alive = []
        for ref in self._layers:
            layer = ref()
            if layer is None:
                continue
            alive.append(ref)
            self._apply(layer)
        self._layers = alive


def _addNapariCustomColormaps():
    """Register the maps defined in ``imcommon.model.colormaps`` with napari."""
    from imswitch.imcommon.model.colormaps import CUSTOM_COLORMAP_POINTS, colormap_table
    for name in CUSTOM_COLORMAP_POINTS:
        if name in napari.utils.colormaps.AVAILABLE_COLORMAPS:
            continue
        try:
            napari.utils.colormaps.AVAILABLE_COLORMAPS[name] = napari.utils.Colormap(
                name=name, colors=[list(rgb) for rgb in colormap_table(name)]
            )
        except (AttributeError, TypeError, KeyError):
            pass  # same reasons as for grayclip below


def _addNapariNanColormaps():
    """Register the maps that are another map with a colour for NaN."""
    from imswitch.imcommon.model.colormaps import NAN_COLORMAPS, NOT_SCANNED_COLOR
    for name, base in NAN_COLORMAPS.items():
        if name in napari.utils.colormaps.AVAILABLE_COLORMAPS:
            continue
        try:
            baseMap = napari.utils.colormaps.ensure_colormap(base)
            napari.utils.colormaps.AVAILABLE_COLORMAPS[name] = napari.utils.Colormap(
                name=name, colors=baseMap.colors, controls=baseMap.controls,
                interpolation=baseMap.interpolation, nan_color=NOT_SCANNED_COLOR)
        except (AttributeError, TypeError, KeyError, ValueError):
            pass  # a napari without nan_color: the map is then simply missing


def addNapariGrayclipColormap():
    """Register ``grayclip`` and ImSwitch's other colormaps with napari."""
    _addNapariCustomColormaps()
    _addNapariNanColormaps()
    if 'grayclip' in napari.utils.colormaps.AVAILABLE_COLORMAPS:
        return
    try:
        # Membership, not hasattr: AVAILABLE_COLORMAPS is a dict, so hasattr
        # asked whether it had an *attribute* called 'grayclip' and was always
        # False. The guard therefore never fired, and registering a second
        # time raises -- which meant a second viewer could not be built in a
        # process that had already made one.
        if 'grayclip' in napari.utils.colormaps.AVAILABLE_COLORMAPS:
            return

        grayclip = []
        for i in range(255):
            grayclip.append([i / 255, i / 255, i / 255])
        grayclip.append([1, 0, 0])
        napari.utils.colormaps.AVAILABLE_COLORMAPS['grayclip'] = napari.utils.Colormap(
            name='grayclip', colors=grayclip
        )
    except (AttributeError, TypeError, KeyError):
        # AVAILABLE_COLORMAPS API changed / not a dict / already registered by a
        # concurrent caller - skip silently.
        pass


def removeUnprotectedLayers(layers):
    """Remove every layer from ``layers`` that is not marked ``protected``.

    What ``clear()`` has to mean on a layer list that refuses to delete some
    of its members. ``MutableSequence.clear`` is a ``pop()`` loop that runs
    until the list raises ``IndexError`` -- and a list that silently keeps a
    protected layer never does, so the loop spins forever at full CPU. Walking
    a snapshot and removing by identity terminates whatever the list declines.
    """
    for layer in list(layers):
        if not getattr(layer, 'protected', False):
            layers.remove(layer)


class ProtectedLayersMixin:
    """Layers added with ``add_image(..., protected=True)`` cannot be removed
    from the layer list by the user (napari's delete button, ``del``,
    ``clear()``); ImSwitch removes them by clearing the flag first.

    A mixin rather than part of :class:`EmbeddedNapari` so that a canvas-less
    ``napari.components.ViewerModel`` -- what the headless tests drive the
    image viewer with -- protects layers exactly as the real viewer does.
    """

    def _installLayerProtection(self):
        oldDelitemIndices = self.layers._delitem_indices

        def newDelitemIndices(key):
            indices = oldDelitemIndices(key)
            for index in indices[:]:
                layer = index[0][index[1]]
                if hasattr(layer, 'protected') and layer.protected:
                    indices.remove(index)
            return indices

        self.layers._delitem_indices = newDelitemIndices

        # clear() cannot be left to MutableSequence once deletion can decline:
        # it pops until IndexError, which a protected layer never lets happen.
        def newClear():
            batched = getattr(self.layers, 'batched_update', None)
            if batched is None:
                removeUnprotectedLayers(self.layers)
                return
            with batched():
                removeUnprotectedLayers(self.layers)

        self.layers.clear = newClear

    # napari 0.7's new points/shapes buttons pass the viewer's units (one
    # per viewer dimension) with the *selected* layer's ndim; with a 2-D layer
    # selected beside a 3-D one the layer refuses them and the button fails
    # (ValueError: units must have length ndim). The trailing units are the
    # selected layer's own axes.
    @staticmethod
    def _fitUnits(kwargs):
        units, ndim = kwargs.get('units'), kwargs.get('ndim')
        if units is None or ndim is None or isinstance(units, str):
            return kwargs
        try:
            if len(units) > int(ndim):
                kwargs = dict(kwargs, units=tuple(units)[-int(ndim):])
        except TypeError:
            pass
        return kwargs

    def add_points(self, *args, **kwargs):
        return super().add_points(*args, **self._fitUnits(kwargs))

    def add_shapes(self, *args, **kwargs):
        return super().add_shapes(*args, **self._fitUnits(kwargs))

    def add_image(self, *args, protected=False, **kwargs):
        result = super().add_image(*args, **kwargs)

        if isinstance(result, list):
            for layer in result:
                layer.protected = protected
        else:
            result.protected = protected

        return result


class _ShrinkableDockContent(QtWidgets.QScrollArea):
    """What a dock of the embedded viewer holds: its widget, scrolled when
    the dock is given less height than the widget needs.

    napari's docks (layer controls, layer list, the tools ImSwitch adds) each
    insist on their full height, and the viewer window adds them up: about
    740 px with an image layer selected. A viewer that cannot be made
    smaller than that pushes the panels under it off a laptop screen, and
    where the window is forced smaller the docks are drawn over each other.
    """

    #: The least height a dock keeps (a row of controls); the rest scrolls.
    MIN_HEIGHT = 36

    def __init__(self, content, parent=None):
        super().__init__(parent)
        self.setObjectName('imswitchShrinkableDockContent')
        self.setWidgetResizable(True)
        self.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAsNeeded)
        self.viewport().setAutoFillBackground(False)
        self.setStyleSheet('#imswitchShrinkableDockContent { background: transparent; }')
        self.setWidget(content)
        content.setAutoFillBackground(False)

    def eventFilter(self, watched, event):
        # What the content needs changed (the layer controls gained rows):
        # the dock has to hear of it, or it keeps the old height.
        if event.type() == QtCore.QEvent.LayoutRequest and watched is self.widget():
            self.updateGeometry()
        return super().eventFilter(watched, event)

    def sizeHint(self):
        content = self.widget()
        return content.sizeHint() if content is not None else super().sizeHint()

    def minimumSizeHint(self):
        content = self.widget()
        width = content.minimumSizeHint().width() if content is not None else 0
        return QtCore.QSize(max(width, 0), self.MIN_HEIGHT)


class _DockHeightBalancer(QtCore.QObject):
    """Shares the viewer's height between the docks beside its canvas by
    what each needs, whenever one of them would otherwise scroll.

    Qt keeps the proportions the docks happened to get in a smaller window
    and takes a squeeze from the first docks until they are at their
    minimum: the layer controls end up one row high, scrolling, while the
    layer list keeps room for a dozen layers. Here the controls get what
    they need first and the layer list the rest, down to ``LIST_HEIGHT``;
    with less than that, all share the squeeze. While nothing scrolls, Qt's
    layout (and whatever the user dragged) is left alone.
    """

    #: Enough of the layer list for its buttons and three layers.
    LIST_HEIGHT = 150
    LIST_NAME = 'layer list'

    def __init__(self, qtWindow):
        super().__init__(qtWindow)
        self._window = qtWindow
        self._pending = False
        self._resized = False
        self._balancedFor = {}
        qtWindow.installEventFilter(self)

    def eventFilter(self, watched, event):
        # LayoutRequest: a dock's content may have changed what it needs (a
        # layer was selected, so the layer controls have rows now).
        if watched is self._window and event.type() in (
                QtCore.QEvent.Resize, QtCore.QEvent.LayoutRequest):
            self._resized = self._resized or event.type() == QtCore.QEvent.Resize
            if not self._pending:
                self._pending = True
                QtCore.QTimer.singleShot(0, self.balance)
        return False

    def balance(self):
        self._pending = False
        resized, self._resized = self._resized, False
        try:
            window = self._window
            for side in (QtCore.Qt.LeftDockWidgetArea, QtCore.Qt.RightDockWidgetArea):
                docks = [dock for dock in window.findChildren(QtWidgets.QDockWidget)
                         if not dock.isHidden() and not dock.isFloating()
                         and window.dockWidgetArea(dock) == side
                         and not window.tabifiedDockWidgets(dock)]
                # One column only (docks can also sit side by side).
                if len(docks) < 2 or len({dock.x() for dock in docks}) != 1:
                    continue
                docks.sort(key=lambda dock: dock.y())
                current = [dock.height() for dock in docks]
                needed = [max(dock.sizeHint().height(), 1) for dock in docks]
                # Only when the window changed size or a dock needs another
                # height than last time: a separator the user dragged since
                # stays where they put it.
                reason = (tuple(dock.objectName() for dock in docks), tuple(needed))
                if not resized and self._balancedFor.get(side) == reason:
                    continue
                self._balancedFor[side] = reason
                if sum(current) <= 0 or all(h >= n for h, n in zip(current, needed)):
                    continue
                heights = self.heightsFor(
                    sum(current), needed,
                    [dock.minimumSizeHint().height() for dock in docks],
                    [dock.objectName() == self.LIST_NAME for dock in docks])
                if any(abs(h - c) > 2 for h, c in zip(heights, current)):
                    window.resizeDocks(docks, heights, QtCore.Qt.Vertical)
        except Exception:  # noqa: BLE001 -- cosmetic; Qt's own division stays
            pass

    @classmethod
    def heightsFor(cls, available, needed, minimums, isList) -> list:
        """Heights for the docks of one column, top to bottom."""
        needed = list(needed)
        if True not in isList:
            isList = [False] * (len(needed) - 1) + [True]
        index = isList.index(True)
        listNeed = min(needed[index], cls.LIST_HEIGHT)
        others = sum(needed) - needed[index]
        if available >= others + listNeed:
            heights = list(needed)
            heights[index] = available - others
            return heights
        needed[index] = listNeed
        return dividedHeights(available, needed, minimums)


def dividedHeights(available: int, needed, minimums) -> list:
    """``available`` pixels shared between panes in proportion to what each
    needs (``needed``), none below its minimum where that can be had."""
    count = len(needed)
    minimums = [max(0, int(m)) for m in minimums]
    if sum(minimums) >= available:
        return [max(1, available * m // max(1, sum(minimums))) for m in minimums]
    spare = available - sum(minimums)
    wants = [max(0, n - m) for n, m in zip(needed, minimums)]
    total = sum(wants) or 1
    heights = [m + spare * w // total for m, w in zip(minimums, wants)]
    heights[max(range(count), key=lambda i: wants[i])] += available - sum(heights)
    return heights


def makeViewerDocksShrinkable(qtWindow) -> int:
    """Let every dock of the embedded napari window ``qtWindow`` be squeezed
    vertically (its content scrolls); returns how many were changed. Safe to
    call again after a dock is added. Never raises: on a napari that builds
    its docks differently the viewer stays as napari made it."""
    changed = 0
    try:
        docks = qtWindow.findChildren(QtWidgets.QDockWidget)
    except Exception:  # noqa: BLE001
        return 0
    for dock in docks:
        try:
            content = dock.widget()
            if content is None or isinstance(content, _ShrinkableDockContent):
                continue
            area = qtWindow.dockWidgetArea(dock)
            if area not in (QtCore.Qt.LeftDockWidgetArea, QtCore.Qt.RightDockWidgetArea):
                # A dock above or under the canvas (the console) is a row:
                # it is the width that is short there, not the height.
                continue
            # QDockWidget.setWidget, not napari's override: that one makes
            # the new widget the dock's focus proxy and its `_parent`.
            QtWidgets.QDockWidget.setWidget(dock, _ShrinkableDockContent(content))
            dock.setMinimumHeight(0)
            changed += 1
        except Exception:  # noqa: BLE001 -- cosmetic; leave this dock as it is
            continue
    try:
        if changed and qtWindow.findChild(_DockHeightBalancer) is None:
            _DockHeightBalancer(qtWindow)
    except Exception:  # noqa: BLE001
        pass
    return changed


class EmbeddedNapari(ProtectedLayersMixin, napari.Viewer):
    """ Napari viewer to be embedded in non-napari windows. Also includes a
    feature to protect certain layers from being removed when added using
    the add_image method. """

    @staticmethod
    def _keepApplicationIcon():
        """Put the ImSwitch icon back: napari's window made its own logo the
        application icon while it was built (see applyApplicationIcon)."""
        from .stylesheet import applyApplicationIcon
        applyApplicationIcon()

    def __init__(self, *args, show=False, setupSummary=None, **kwargs):
        super().__init__(*args, show=show, **kwargs)

        from .viewer_theme import midnightViewerTheme, styleViewerWelcome
        self.theme = midnightViewerTheme()
        styleViewerWelcome(self.window, setupSummary)
        self._keepApplicationIcon()

        # Monkeypatch layer removal methods
        self._installLayerProtection()

        # Make menu bar not native
        self.window._qt_window.menuBar().setNativeMenuBar(False)

        # Remove unwanted menu bar items
        menuChildren = self.window._qt_window.findChildren(QtWidgets.QAction)
        for menuChild in menuChildren:
            try:
                if menuChild.text() in [trans._('Close Window'), trans._('Exit')]:
                    self.window.file_menu.removeAction(menuChild)
            except Exception:
                pass
        
        self.scale_bar.visible = True
        self.scale_bar.unit = 'µm'

        self.makeDocksShrinkable()

    def makeDocksShrinkable(self):
        """ Let the viewer be squeezed vertically: the docks beside its
        canvas scroll instead of insisting on their full height. Called
        again whenever a dock is added (``NapariBaseWidget.addToViewer``). """
        return makeViewerDocksShrinkable(self.window._qt_window)

    def setStartupMessages(self, rows, onOpen=None):
        """Show ``rows`` (``(level, title, text, detail)``) under the setup
        summary on the empty viewer; returns whether this napari could
        (see :func:`viewer_theme.setViewerStartupMessages`). Never raises."""
        from .viewer_theme import setViewerStartupMessages
        return setViewerStartupMessages(self.window, rows, onOpen)

    def get_widget(self):
        return self.window._qt_window


class NapariBaseWidget(QtWidgets.QWidget):
    """ Base class for Napari widgets. """

    @property
    @abstractmethod
    def name(self):
        pass

    def __init__(self, napariViewer):
        super().__init__()
        self.viewer = napariViewer

    @classmethod
    def addToViewer(cls, napariViewer, position='left'):
        """ Adds this widget to the specified Napari viewer. """

        # Add dock for this widget
        widget = cls(napariViewer)
        napariViewer.window.add_dock_widget(widget, name=widget.name, area=position)

        # Move layer list to bottom. This reaches into private napari API
        # (window.qt_viewer / window._qt_window) which raises a FutureWarning
        # in recent napari versions — purely cosmetic so we silence the
        # warnings while keeping the repositioning. Guarded with try/except
        # so future API removal degrades gracefully.
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('ignore', FutureWarning)
                warnings.simplefilter('ignore', DeprecationWarning)
                qt_window = napariViewer.window._qt_window
                dock_layer_list = napariViewer.window.qt_viewer.dockLayerList
                qt_window.removeDockWidget(dock_layer_list)
                qt_window.addDockWidget(dock_layer_list.qt_area, dock_layer_list)
                dock_layer_list.show()
        except AttributeError:
            pass
        shrink = getattr(napariViewer, 'makeDocksShrinkable', None)
        if callable(shrink):
            shrink()
        return widget

    def addItemToViewer(self, item):
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('ignore', FutureWarning)
                warnings.simplefilter('ignore', DeprecationWarning)
                _canvas = self.viewer.window.qt_viewer.canvas
                _view = (getattr(_canvas, 'view', None)
                         or getattr(self.viewer.window.qt_viewer, 'view', None))
            item.attach(self.viewer,
                        canvas=_canvas,
                        view=_view,
                        parent=_view.scene,
                        order=1e6 + 8000)
        except AttributeError:
            pass


class NapariUpdateLevelsWidget(NapariBaseWidget):
    """ Napari widget for auto-levelling the currently selected layer.
    Includes both one-click auto-levels and manual min/max range input. """

    @property
    def name(self):
        return 'update levels widget'

    def __init__(self, napariViewer):
        super().__init__(napariViewer)

        # Auto levels button
        self.updateLevelsButton = QtWidgets.QPushButton('Auto levels', icon=instrumentIcon('contrast-range'))
        self.updateLevelsButton.clicked.connect(self._on_update_levels)

        # Manual min/max inputs
        self._minInput = QtWidgets.QLineEdit('0.0')
        self._maxInput = QtWidgets.QLineEdit('1.0')
        self._minInput.setPlaceholderText('Min')
        self._maxInput.setPlaceholderText('Max')
        self._minInput.setFixedWidth(80)
        self._maxInput.setFixedWidth(80)
        self._applyButton = QtWidgets.QPushButton('Set range', icon=instrumentIcon('contrast-range'))
        self._applyButton.clicked.connect(self._on_apply_range)
        # Enter in either box applies, as the button does.
        self._minInput.returnPressed.connect(self._on_apply_range)
        self._maxInput.returnPressed.connect(self._on_apply_range)

        minMaxRow = QtWidgets.QHBoxLayout()
        minMaxRow.addWidget(QtWidgets.QLabel('Min:'))
        minMaxRow.addWidget(self._minInput)
        minMaxRow.addWidget(QtWidgets.QLabel('Max:'))
        minMaxRow.addWidget(self._maxInput)

        # Layout
        self.setLayout(QtWidgets.QVBoxLayout())
        self.layout().addWidget(self.updateLevelsButton)
        self.layout().addLayout(minMaxRow)
        self.layout().addWidget(self._applyButton)

        # Make sure widget isn't too big
        self.setSizePolicy(QtWidgets.QSizePolicy(QtWidgets.QSizePolicy.Expanding,
                                                 QtWidgets.QSizePolicy.Maximum))

        # The boxes show the limits of the layer the buttons act on, whoever
        # set them (a new run's levels, napari's own slider): left at their
        # initial 0 and 1, *Set range* blanked the image.
        self._shownLayer = None
        try:
            self.viewer.layers.selection.events.changed.connect(self._followLayer)
            self.viewer.layers.events.inserted.connect(self._followLayer)
            self.viewer.layers.events.removed.connect(self._followLayer)
        except AttributeError:
            pass                      # a viewer without these events
        self._followLayer()

    def _targetLayers(self):
        """The layers the buttons act on: the selected layers that have an
        intensity range, or, when none of the selected has one (the ROI
        overlay is the selected layer after drawing a ROI), every visible
        layer that has."""
        selected = [layer for layer in self.viewer.layers.selection
                    if hasattr(layer, 'contrast_limits')]
        if selected:
            return selected
        try:
            layers = list(self.viewer.layers)
        except TypeError:
            return []
        return [layer for layer in layers
                if hasattr(layer, 'contrast_limits') and getattr(layer, 'visible', True)]

    def _followLayer(self, event=None):
        """Show the limits of the first target layer, and keep showing them
        as they change."""
        targets = self._targetLayers()
        layer = targets[0] if targets else None
        previous = self._shownLayer
        if layer is not previous:
            if previous is not None:
                try:
                    previous.events.contrast_limits.disconnect(self._showLimits)
                except Exception:
                    pass
            self._shownLayer = layer
            if layer is not None:
                try:
                    layer.events.contrast_limits.connect(self._showLimits)
                except AttributeError:
                    pass
        self._showLimits()

    def _showLimits(self, event=None):
        layer = self._shownLayer
        if layer is None:
            return
        try:
            lo, hi = layer.contrast_limits
        except Exception:
            return
        for box, value in ((self._minInput, lo), (self._maxInput, hi)):
            if not box.hasFocus():            # not while the user types in it
                box.setText(f'{value:.6g}')

    def _set_layer_range(self, layer, lo, hi):
        """Apply [lo, hi] contrast range to layer, guarding against zero-width ranges."""
        if lo == hi:
            hi = lo + 1.0
        layer.contrast_limits_range = (lo, hi)
        layer.contrast_limits = (lo, hi)

    @staticmethod
    def _intensityArray(layer):
        """The layer's intensity array, or None if it has no such thing.

        Not every napari layer stores an image in ``data``. A point-cloud
        layer holds a tuple of geometry arrays, and asking it for ``.max()``
        raised ``AttributeError`` straight out of the button handler. Layers
        without contrast limits are skipped for the same reason: there is
        nothing for this widget to set on them.
        """
        if not hasattr(layer, 'contrast_limits'):
            return None
        data = getattr(layer, 'data', None)
        if not isinstance(data, np.ndarray) or data.size == 0:
            return None
        return data

    def _on_update_levels(self):
        for layer in self._targetLayers():
            data = self._intensityArray(layer)
            if data is None:
                continue
            mn, mx = minmaxLevels(data)
            self._set_layer_range(layer, mn, mx)
            # Populate manual inputs so the user can fine-tune from here
            self._minInput.setText(f'{mn:.6g}')
            self._maxInput.setText(f'{mx:.6g}')

    def _on_apply_range(self):
        try:
            lo = float(self._minInput.text())
            hi = float(self._maxInput.text())
        except ValueError:
            return
        lo, hi = min(lo, hi), max(lo, hi)
        for layer in self._targetLayers():
            self._set_layer_range(layer, lo, hi)


class NapariResetViewWidget(NapariBaseWidget):
    """ Napari widget for resetting the dimensional view of the currently
    selected layer with a single click. """

    @property
    def name(self):
        return 'reset view widget'

    def __init__(self, napariViewer):
        super().__init__(napariViewer)

        # Reset buttons and line edit
        self.resetViewButton = QtWidgets.QPushButton('Reset view', icon=instrumentIcon('reset-view'))
        self.resetViewButton.clicked.connect(self._on_reset_view)
        self.resetOrderButton = QtWidgets.QPushButton('Reset axis order', icon=instrumentIcon('reset'))
        self.resetOrderButton.clicked.connect(self._on_reset_axis_order)
        self.setOrderButton = QtWidgets.QPushButton('Set axis order', icon=instrumentIcon('workflow'))
        self.setOrderButton.clicked.connect(self._on_set_axis_order)
        self.setOrderLineEdit = QtWidgets.QLineEdit('0,1')

        # Layout
        self.setLayout(QtWidgets.QVBoxLayout())
        self.layout().addWidget(self.resetViewButton)
        self.layout().addWidget(self.resetOrderButton)
        self.layout().addWidget(self.setOrderLineEdit)
        self.layout().addWidget(self.setOrderButton)

        # Make sure widget isn't too big
        self.setSizePolicy(QtWidgets.QSizePolicy(QtWidgets.QSizePolicy.Expanding,
                                                 QtWidgets.QSizePolicy.Maximum))

    def _on_reset_view(self):
        self.viewer.reset_view()

    def _on_reset_axis_order(self):
        order_curr = self.viewer.dims.order
        self.viewer.dims.order = tuple(sorted(order_curr))
        step_curr = self.viewer.dims.current_step
        step_curr = [0 for _ in step_curr]
        self.viewer.dims.current_step = tuple(step_curr)

    def _on_set_axis_order(self):
        order_new = [int(c) for c in self.setOrderLineEdit.text().split(',')]
        self.viewer.dims.order = tuple(order_new)


class MplCanvas(FigureCanvas):
    """ Canvas for matplotlib figures in a qt gui layout.
    Source code: https://www.pythonguis.com/tutorials/plotting-matplotlib/."""

    def __init__(self, parent=None, width=5, height=4, dpi=100):
        fig = Figure(figsize=(width, height), dpi=dpi)
        self.axes = fig.add_subplot(111)
        super(MplCanvas, self).__init__(fig)


class NapariSumAxesWidget(NapariBaseWidget):
    """A "Sum" checkbox per dimension the live frames have beyond their image
    (line steps, z, t), shown only while some live frame has one: checked,
    every live layer with that dimension shows the sum over it instead of
    one slice at a time. Display only -- the controller that owns the
    frames does the reduction. It tells this widget which dimensions each
    source's frames have (``setAxes``) and hears which are summed, by name
    (``sigSumAxesChanged``)."""

    sigSumAxesChanged = QtCore.Signal(tuple)
    #: The user ticked or unticked *Follow acquisition* (True: follow).
    sigFollowToggled = QtCore.Signal(bool)

    @property
    def name(self):
        return 'sum over dimensions'

    @classmethod
    def addToViewer(cls, napariViewer, position='left'):
        widget = super().addToViewer(napariViewer, position)
        dock = widget._dock()
        if dock is not None:
            # Closing the dock destroyed it for the session, leaving a ticked
            # sum on with no box to untick (review 2026-10-16): it can be
            # hidden, not closed, and hiding it by hand unticks every sum.
            closer = getattr(getattr(dock, 'title', None), 'close_button', None)
            if closer is not None:
                closer.hide()
            dock.visibilityChanged.connect(widget._onDockVisibility)
        widget._showIfOffered()            # docked now: hidden until a frame has a dimension
        return widget

    def __init__(self, napariViewer):
        super().__init__(napariViewer)
        self._axes = {}            # source -> [name per extra dimension, outermost first]
        self._summed = set()       # the summed dimensions, by name
        self._boxes = {}           # dimension name -> its checkbox
        self._hidingDock = False   # this widget hides its dock, not the user
        self.setLayout(QtWidgets.QVBoxLayout())
        self.layout().setContentsMargins(4, 4, 4, 4)
        self.setSizePolicy(QtWidgets.QSizePolicy(QtWidgets.QSizePolicy.Expanding,
                                                 QtWidgets.QSizePolicy.Maximum))
        # Shown with the Sum boxes: it matters exactly when a live frame has
        # a dimension beyond its image. The image widget owns the state.
        self.followCheck = QtWidgets.QCheckBox('Follow acquisition')
        self.followCheck.setChecked(True)
        self.followCheck.setToolTip(
            'During a scan, keep the sliders on the plane being written. Moving '
            'a slider turns this off until the next scan starts; unticked by '
            'hand, it stays off.'
        )
        self.followCheck.toggled.connect(self.sigFollowToggled)
        self.layout().addWidget(self.followCheck)

    def setFollowChecked(self, on):
        """Show the follow state without reporting it as the user's choice."""
        if self.followCheck.isChecked() != bool(on):
            self.followCheck.blockSignals(True)
            self.followCheck.setChecked(bool(on))
            self.followCheck.blockSignals(False)

    def setAxes(self, source, labels, summed=None):
        """The dimensions ``source``'s frames have beyond their image,
        outermost first (none: the source offers nothing to sum); ``summed``,
        when given, replaces which dimensions are summed, by name."""
        labels = [str(label) for label in labels]
        changed = self._axes.get(source, []) != labels
        if labels:
            self._axes[source] = labels
        else:
            self._axes.pop(source, None)
        if summed is not None and {str(name) for name in summed} != self._summed:
            self._summed = {str(name) for name in summed}
            changed = True
        if changed:
            self._rebuild()

    def dimensions(self):
        """Every dimension some source offers, in the order first offered."""
        seen = []
        for labels in self._axes.values():
            seen.extend(label for label in labels if label not in seen)
        return seen

    def summedAxes(self):
        """The summed dimensions, by name -- also those no frame has just now,
        so a choice outlasts the scans in between."""
        return tuple(sorted(self._summed))

    def isOffered(self):
        return bool(self._boxes)

    def _rebuild(self):
        dimensions = self.dimensions()
        if list(self._boxes) != dimensions:
            for box in self._boxes.values():
                self.layout().removeWidget(box)
                box.deleteLater()
            self._boxes = {}
            for label in dimensions:
                box = QtWidgets.QCheckBox(f'Sum {label}')
                box.setToolTip(f'Show the sum over all {label} instead of one at a time. '
                               'The recording keeps them all.')
                box.toggled.connect(lambda on, label=label: self._toggled(label, on))
                self.layout().addWidget(box)
                self._boxes[label] = box
        for label, box in self._boxes.items():
            if box.isChecked() != (label in self._summed):
                box.blockSignals(True)
                box.setChecked(label in self._summed)
                box.blockSignals(False)
        self._showIfOffered()

    def _dock(self):
        parent = self.parentWidget()
        while parent is not None and not isinstance(parent, QtWidgets.QDockWidget):
            parent = parent.parentWidget()
        return parent

    def _showIfOffered(self):
        dock = self._dock()
        if dock is not None:
            self._hidingDock = True
            try:
                dock.setVisible(self.isOffered())
            finally:
                self._hidingDock = False

    def _onDockVisibility(self, visible):
        """The user hid the panel (its title bar's hide button): every sum is
        unticked, so no image stays summed with its box out of reach. A dock
        merely out of view -- a minimized window, a tab behind another -- is
        not hidden and keeps its sums."""
        dock = self._dock()
        if visible or self._hidingDock or dock is None or not dock.isHidden():
            return
        if self._summed:
            self._summed = set()
            for box in self._boxes.values():
                box.blockSignals(True)
                box.setChecked(False)
                box.blockSignals(False)
            self.sigSumAxesChanged.emit(self.summedAxes())

    def _toggled(self, label, on):
        if on:
            self._summed.add(label)
        else:
            self._summed.discard(label)
        self.sigSumAxesChanged.emit(self.summedAxes())


class NapariSumImageWidget(NapariBaseWidget):
    """ Napari widget for plotting the sum of individual frames in a stack. """

    @property
    def name(self):
        return 'sum image widget'

    def __init__(self, napariViewer):
        super().__init__(napariViewer)

        # Add matplotlib canvas
        self.canvas = MplCanvas(self, width=5, height=4, dpi=100)

        # Add buttons and edit fields
        self.detector = QtWidgets.QLineEdit('Live: APDred')
        self.step_deg = QtWidgets.QLineEdit('10')
        self.resetPlotButton = QtWidgets.QPushButton('Reset plot', icon=instrumentIcon('reset'))
        self.updatePlotButton = QtWidgets.QPushButton('Update plot', icon=instrumentIcon('graph'))
        self.updatePlotButton.clicked.connect(self._plot_sum)
        self.resetPlotButton.clicked.connect(self._reset_plot)

        # Layout
        self.setLayout(QtWidgets.QVBoxLayout())
        self.layout().addWidget(self.detector)
        self.layout().addWidget(self.step_deg)
        self.layout().addWidget(self.resetPlotButton)
        self.layout().addWidget(self.updatePlotButton)
        self.layout().addWidget(self.canvas)

        # Make sure widget isn't too big
        self.setSizePolicy(QtWidgets.QSizePolicy(QtWidgets.QSizePolicy.Expanding,
                                                 QtWidgets.QSizePolicy.Maximum))
        
        self.__plot_num = 0

    def _reset_plot(self):
        self.canvas.axes.cla()
        self.canvas.draw()
        self.__plot_num = 0

    def _plot_sum(self):
        if self.detector.text() not in self.viewer.layers:
            return                 # no such layer (yet): a live layer appears with its first frame
        self.ydata = np.sum(self.viewer.layers[self.detector.text()].data[0],(-1,-2))
        if self.ydata.ndim > 1:
            self.ydata = np.swapaxes(self.ydata, 0, 1)
        self.xdata = np.arange(len(self.ydata))*float(self.step_deg.text())
        self.canvas.axes.plot(self.xdata, self.ydata, label=self.__plot_num)
        if np.ndim(self.ydata) > 1:
            ydata_mean = np.mean(self.ydata,axis=1)
            self.canvas.axes.plot(self.xdata, ydata_mean, label=f'Mean {self.__plot_num}')
        self.canvas.axes.legend(loc='lower right')
        self.canvas.axes.autoscale(True)
        self.canvas.draw()
        self.__plot_num += 1

    def _on_reset_view(self):
        self.viewer.reset_view()

    def _on_reset_axis_order(self):
        order_curr = self.viewer.dims.order
        self.viewer.dims.order = tuple(sorted(order_curr))
        step_curr = self.viewer.dims.current_step
        step_curr = [0 for _ in step_curr]
        self.viewer.dims.current_step = tuple(step_curr)

    def _on_set_axis_order(self):
        order_new = [int(c) for c in self.setOrderLineEdit.text().split(',')]
        self.viewer.dims.order = tuple(order_new)


class NapariROIOverlay(QtCore.QObject):
    """Napari Shapes-layer based draggable ROI rectangle.

    Drop-in replacement for VispyROIVisual — uses only public napari API.
    attach() is called automatically by ImageWidget.addItem().
    position / size use (x, y) = (col, row) convention to match detector
    x0/y0/width/height parameters.
    """

    sigROIChanged = QtCore.Signal()

    def __init__(self):
        super().__init__()
        self._viewer = None
        self._layer = None
        self._position = np.array([0.0, 0.0])   # (col, row) = (x, y)
        self._size = np.array([64.0, 64.0])      # (width, height)
        self._visible = False
        self._updating = False

    def attach(self, viewer, canvas=None, view=None, parent=None, order=0):
        """Called by ImageWidget.addItem(); canvas/view/parent are ignored."""
        self._viewer = viewer
        self._layer = viewer.add_shapes(
            name='_det_roi',
            edge_color='yellow',
            face_color=[1, 1, 0, 0.08],
            edge_width=2,
        )
        self._layer.visible = False
        self._layer.events.data.connect(self._on_data_changed)

    def setPixelScale(self, scale):
        """Render in data-pixel units by scaling the shapes layer to the image
        layer's pixel size, so position/size/bounds stay in detector pixels
        (what the subarray crop expects). `scale` is (x, y) world-units/pixel;
        a napari layer's scale is (row, col) = (y, x)."""
        if self._layer is None or scale is None or len(scale) < 2:
            return
        sx, sy = float(scale[0]), float(scale[1])
        if not (sx > 0 and sy > 0):
            return
        try:
            self._layer.scale = (sy, sx)
        except Exception:
            pass

    def detach(self):
        if self._layer is not None and self._viewer is not None:
            try:
                self._viewer.layers.remove(self._layer)
            except Exception:
                pass
        self._layer = None
        self._viewer = None

    @property
    def position(self):
        return self._position.copy()

    @position.setter
    def position(self, value):
        self._position = np.array(value, dtype=float)
        self._update_layer()

    @property
    def size(self):
        return self._size.copy()

    @size.setter
    def size(self, value):
        self._size = np.array(value, dtype=float)
        self._update_layer()

    @property
    def bounds(self):
        c0, r0 = self._position
        c1, r1 = c0 + self._size[0], r0 + self._size[1]
        return int(c0), int(r0), int(c1), int(r1)

    def _update_layer(self):
        if self._layer is None or self._updating:
            return
        c0, r0 = float(self._position[0]), float(self._position[1])
        c1 = c0 + float(self._size[0])
        r1 = r0 + float(self._size[1])
        self._updating = True
        try:
            self._layer.data = []
            self._layer.add_rectangles(
                [[[r0, c0], [r1, c1]]],
                edge_color='yellow',
                face_color=[1, 1, 0, 0.08],
                edge_width=2,
            )
        finally:
            self._updating = False

    def _on_data_changed(self, event):
        if self._updating or self._layer is None or not self._layer.data:
            return
        coords = np.array(self._layer.data[0])  # (4, 2) in (row, col)
        r_min = coords[:, 0].min()
        c_min = coords[:, 1].min()
        r_max = coords[:, 0].max()
        c_max = coords[:, 1].max()
        self._position = np.array([c_min, r_min])
        self._size = np.array([c_max - c_min, r_max - r_min])
        self.sigROIChanged.emit()

    def show(self):
        self._visible = True
        if self._layer is not None:
            self._layer.visible = True
            self._update_layer()
            try:
                self._layer.mode = 'select'
            except Exception:
                pass

    def hide(self):
        self._visible = False
        if self._layer is not None:
            self._layer.visible = False


class VispyBaseVisual(QtCore.QObject):
    def __init__(self):
        super().__init__()
        self._viewer = None
        self._view = None
        self._canvas = None
        self._nodes = []
        self._visible = True
        self._attached = False

    def attach(self, viewer, view, canvas, parent=None, order=0):
        self._viewer = viewer
        self._view = view
        self._canvas = canvas
        self._attached = True

    def detach(self):
        for node in self._nodes:
            node.parent = None

        self._viewer = None
        self._view = None
        self._canvas = None
        self._attached = False

    def setVisible(self, value):
        for node in self._nodes:
            node.visible = value

        self._visible = value

    def show(self):
        self.setVisible(True)

    def hide(self):
        self.setVisible(False)

    def _showOnlyInTwoDims(self):
        """Hide the nodes while the viewer displays three dims; True when it shows two.

        These overlays are flat scene nodes with nothing to say in 3D. They
        used to raise from the ``ndisplay`` callback instead, which aborted
        the callbacks queued after them -- napari's own layer update among
        them -- so switching the viewer to 3D with a grid, crosshair or ROI
        showing left it half-switched. Now the overlay steps aside and comes
        back when the viewer returns to 2D.
        """
        flat = len(self._viewer.dims.displayed) == 2
        for node in self._nodes:
            node.visible = flat and self._visible
        return flat

    def _get_center_line_p1(self, pos, line_length, vertical):
        if vertical:
            return [pos[0], pos[1] - line_length / 2, 0]
        else:
            return [pos[0] - line_length / 2, pos[1], 0]

    def _get_center_line_p2(self, pos, line_length, vertical):
        if vertical:
            return [pos[0], pos[1] + line_length / 2, 0]
        else:
            return [pos[0] + line_length / 2, pos[1], 0]


class VispyROIVisual(VispyBaseVisual):
    sigROIChanged = QtCore.Signal(object, object)

    @property
    def position(self):
        return self._position

    @position.setter
    def position(self, value):
        self._position = np.array(value, dtype=int)
        self._update_position()
        self.sigROIChanged.emit(self.position, self.size)

    @property
    def size(self):
        return self._size

    @size.setter
    def size(self, value):
        self._size = np.array(value, dtype=int)
        self._update_size()
        self.sigROIChanged.emit(self.position, self.size)

    @property
    def bounds(self):
        pos = self.position
        size = self.size
        x0 = int(pos[0])
        y0 = int(pos[1])
        x1 = int(x0 + size[0])
        y1 = int(y0 + size[1])
        return x0, y0, x1, y1

    def __init__(self, rect_color='yellow', handle_color='orange'):
        super().__init__()
        self._drag_mode = None
        self._world_scale = 1

        # World units (µm) per data pixel for (x, y). The napari image layer is
        # drawn scaled by the detector pixel size, so to render the ROI aligned
        # to the image while keeping position/size/bounds in DATA-PIXEL units
        # (what consumers crop with), every node transform multiplies by this.
        # Updated live via setPixelScale() as the current detector changes.
        self._pixel_scale = np.array([1.0, 1.0])

        self._position = [0, 0]
        self._size = [64, 64]

        self._rect_color = Color(rect_color)
        self._handle_color = Color(handle_color)

        # note order is x, y, z for VisPy
        self._rect_line_data2D = np.array(
            [[0, 0, 0], [1, 0, 0], [1, 0, 0], [1, 1, 0],
             [1, 1, 0], [0, 1, 0], [0, 1, 0], [0, 0, 0]]
        )
        self._handle_line_data2D = np.array(
            [[0, 0, 0], [1, 0, 0], [1, 0, 0], [1, 1, 0],
             [1, 1, 0], [0, 1, 0], [0, 1, 0], [0, 0, 0]]
        )
        self._handle_side_length = 16

    def attach(self, viewer, view, canvas, parent=None, order=0):
        super().attach(viewer, view, canvas, parent, order)

        self.rect_node = Compound(
            [Line(connect='segments', method='gl', width=4)],
            parent=parent,
        )
        self.rect_node.transform = STTransform()
        self.rect_node.order = order

        self.handle_node = Compound(
            [Line(connect='segments', method='gl', width=2)],
            parent=parent,
        )
        self.handle_node.transform = STTransform()
        self.handle_node.order = order

        self._nodes = [self.rect_node, self.handle_node]

        canvas.events.mouse_press.connect(self.on_mouse_press)
        canvas.events.mouse_move.connect(self.on_mouse_move)
        canvas.events.mouse_release.connect(self.on_mouse_release)
        self._viewer.camera.events.zoom.connect(self._on_zoom_change)
        self._viewer.dims.events.ndisplay.connect(self._on_data_change)

        self._on_zoom_change(None)
        self._on_data_change(None)
        self._update_position()
        self._update_size()

    def setVisible(self, value):
        super().setVisible(value)
        self._on_data_change(None)

    def setPixelScale(self, scale):
        """Set the world-units-per-data-pixel for (x, y) and re-render.

        Lets the ROI stay in data-pixel units while aligning to an image layer
        that napari draws scaled by the detector pixel size. Ignores invalid
        scales so a bad value can never collapse the ROI to zero size.
        """
        scale = np.asarray(scale, dtype=float)
        if scale.shape != (2,) or not np.all(np.isfinite(scale)) or np.any(scale <= 0):
            return
        if np.array_equal(scale, self._pixel_scale):
            return
        self._pixel_scale = scale
        self._update_position()
        self._update_size()

    def _update_position(self):
        if not self._attached:
            return

        sx, sy = self._pixel_scale
        self.rect_node.transform.translate = [(self._position[0] - 0.5) * sx,
                                              (self._position[1] - 0.5) * sy,
                                              0, 0]
        self._update_handle()

    def _update_size(self):
        if not self._attached:
            return

        sx, sy = self._pixel_scale
        self.rect_node.transform.scale = [self._size[0] * sx, self._size[1] * sy, 1, 1]
        self._update_handle()

    def _update_handle(self):
        if not self._attached:
            return

        sx, sy = self._pixel_scale
        self.handle_node.transform.translate = [(self._position[0] - 0.5 + self._size[0]) * sx,
                                                (self._position[1] - 0.5 + self._size[1]) * sy,
                                                0, 0]

    def _on_data_change(self, event):
        if not self._attached or not self._visible:
            return

        if not self._showOnlyInTwoDims():
            return

        self.rect_node._subvisuals[0].set_data(self._rect_line_data2D, self._rect_color)
        self.handle_node._subvisuals[0].set_data(self._handle_line_data2D, self._handle_color)

    def _on_zoom_change(self, event):
        if not self._attached:
            return

        self._world_scale = 1 / self._viewer.camera.zoom
        self.handle_node.transform.scale = [self._handle_side_length * self._world_scale,
                                            self._handle_side_length * self._world_scale,
                                            1, 1]

    def on_mouse_press(self, event):
        if not self._visible or event.button != 1:
            return

        # Determine whether the line was clicked. imap() returns scene/world
        # coords; convert to data pixels (the ROI's own units) so the hit-test
        # stays correct under a non-unity pixel scale.
        mouse_pos = self._mouse_pos_in_pixels(event)

        pos_start = self.position
        pos_end = self.position + self._size

        # The grab handle is drawn at a fixed on-screen size (world units); its
        # extent in data pixels is that size divided by the pixel scale.
        sx, sy = self._pixel_scale
        handle_x = self._world_scale * self._handle_side_length / sx
        handle_y = self._world_scale * self._handle_side_length / sy

        if (pos_end[0] <= mouse_pos[0] < pos_end[0] + handle_x and
            pos_end[1] <= mouse_pos[1] < pos_end[1] + handle_y):
            self._drag_mode = 'scale'
        elif (pos_start[0] <= mouse_pos[0] < pos_end[0] and
              pos_start[1] <= mouse_pos[1] < pos_end[1]):
            self._drag_mode = 'move'
        else:
            return

        # Prepare for dragging
        self._view.interactive = False
        self._start_move_visual_pos = self.position
        self._start_move_visual_size = self.size
        self._start_move_mouse_pos = mouse_pos

    def _mouse_pos_in_pixels(self, event):
        """Mouse position mapped from canvas to ROI data-pixel coordinates."""
        world = self._view.scene.node_transform(self._view).imap(event.pos)[0:2]
        sx, sy = self._pixel_scale
        return np.array([world[0] / sx, world[1] / sy])

    def on_mouse_move(self, event):
        if not self._visible or self._drag_mode is None:
            return

        mouse_pos = self._mouse_pos_in_pixels(event)
        if self._drag_mode == 'move':
            self.position = np.rint(
                self._start_move_visual_pos + mouse_pos - self._start_move_mouse_pos
            )
        elif self._drag_mode == 'scale':
            self.size = np.rint(
                np.clip(self._start_move_visual_size + mouse_pos - self._start_move_mouse_pos,
                        1, None)
            )

    def on_mouse_release(self, event):
        if not self._visible or event.button != 1:
            return

        self._view.interactive = True
        self._drag_mode = None


class VispyLineVisual(VispyBaseVisual):
    sigPositionChanged = QtCore.Signal(np.ndarray, int)

    @property
    def position(self):
        return self._position

    @position.setter
    def position(self, value):
        self._position = np.array(value, dtype=int)
        self._update_position()

    @property
    def angle(self):
        return self._angle

    @angle.setter
    def angle(self, value):
        self._angle = value
        self._update_angle()

    def __init__(self, color='yellow', movable=False):
        super().__init__()
        self._drag_mode = None
        self._world_scale = 1

        self._position = [0, 0]
        self._angle = 0.0

        self._color = Color(color)
        self._movable = movable
        self._click_sensitivity = 16

        # note order is x, y, z for VisPy
        self._line_data2D = np.array(
            [[0, 0, 0], [1, 0, 0]]
        )
        self._line_length = 4096

    def attach(self, viewer, view, canvas, parent=None, order=0):
        super().attach(viewer, view, canvas, parent, order)

        self.node = Compound(
            [Line(connect='segments', method='gl', width=4)],
            parent=parent,
        )
        self.node.transform = STTransform()
        self.node.order = order

        self._nodes = [self.node]

        canvas.events.mouse_press.connect(self.on_mouse_press)
        canvas.events.mouse_move.connect(self.on_mouse_move)
        canvas.events.mouse_release.connect(self.on_mouse_release)
        self._viewer.camera.events.zoom.connect(self._on_zoom_change)
        self._viewer.dims.events.ndisplay.connect(self._on_data_change)

        self._on_zoom_change(None)
        self._on_data_change(None)
        self._update_position()

    def setVisible(self, value):
        super().setVisible(value)
        self._on_data_change(None)

    def _update_position(self):
        if not self._attached:
            return

        angleRad = np.deg2rad(self._angle)
        self.node.transform.translate = [
            self._position[0] - self._line_length / 2 * self._world_scale * (np.cos(angleRad)),
            self._position[1] - self._line_length / 2 * self._world_scale * (np.sin(angleRad)),
            0, 0
        ]

    def _update_angle(self):
        if not self._attached:
            return

        self._line_data2D = np.array(
            [
                [0, 0, 0],
                [self._world_scale * self._line_length * np.cos(np.deg2rad(self._angle)),
                 self._world_scale * self._line_length * np.sin(np.deg2rad(self._angle)),
                 0]
            ]
        )
        self._on_data_change(None)
        self._update_position()

    def _on_data_change(self, event):
        if not self._attached or not self._visible:
            return

        if not self._showOnlyInTwoDims():
            return

        self.node._subvisuals[0].set_data(self._line_data2D, self._color)

    def _on_zoom_change(self, event):
        if not self._attached:
            return

        self._world_scale = 1 / self._viewer.camera.zoom
        self._update_angle()

    def on_mouse_press(self, event):
        if not self._visible or not self._movable or event.button != 1:
            return

        # Determine whether the line was clicked
        mouse_pos = np.array(self._view.scene.node_transform(self._view).imap(event.pos)[0:2])

        s = np.sin(np.deg2rad(-self.angle))
        c = np.cos(np.deg2rad(-self.angle))

        center = np.array(self.position)

        mouse_pos_rot = mouse_pos - center
        mouse_pos_rot = np.array([mouse_pos_rot[0] * c - mouse_pos_rot[1] * s,
                                  mouse_pos_rot[0] * s + mouse_pos_rot[1] * c])
        mouse_pos_rot = mouse_pos_rot + center

        x_start = self.position[0] - self._line_length / 2
        x_end = self.position[0] + self._line_length / 2
        y_start = self.position[1] - self._click_sensitivity * self._world_scale
        y_end = self.position[1] + self._click_sensitivity * self._world_scale

        if x_start <= mouse_pos_rot[0] <= x_end and y_start <= mouse_pos_rot[1] <= y_end:
            self._drag_mode = 'move'
        else:
            return

        # Prepare for dragging
        self._view.interactive = False
        self._start_move_visual_pos = self.position
        self._start_move_mouse_pos = mouse_pos

    def on_mouse_move(self, event):
        if not self._visible or not self._movable or self._drag_mode is None:
            return

        mouse_pos = self._view.scene.node_transform(self._view).imap(event.pos)[0:2]
        if self._drag_mode == 'move':
            self.position = np.rint(
                self._start_move_visual_pos + mouse_pos - self._start_move_mouse_pos
            )

    def on_mouse_release(self, event):
        if not self._visible or not self._movable or event.button != 1:
            return

        self._view.interactive = True
        self._drag_mode = None


class VispyGridVisual(VispyBaseVisual):
    def __init__(self, color='yellow'):
        super().__init__()
        self._color = Color(color).rgba
        self._shape = np.array([0, 0])
        self._line_data2D = None
        self._line_length = 4096

    def attach(self, viewer, view, canvas, parent=None, order=0):
        super().attach(viewer, view, canvas, parent, order)

        self._update_line_data()

        self.node = Compound(
            [Line(connect='segments', method='gl', width=4)],
            parent=parent,
        )
        self.node.transform = STTransform()
        self.node.order = order

        self._nodes = [self.node]

        self._viewer.camera.events.zoom.connect(self._on_zoom_change)
        self._viewer.dims.events.ndisplay.connect(self._on_data_change)

        self._on_data_change(None)

    def setVisible(self, value):
        super().setVisible(value)
        self._on_data_change(None)

    def update(self, shape):
        self._shape = np.array(shape)
        self._update_line_data()

    def _update_line_data(self):
        scaled_line_length = self._line_length / self._viewer.camera.zoom
        self._line_data2D = np.array(
            [
                self._get_center_line_p1(0.25 * self._shape, scaled_line_length, True),
                self._get_center_line_p2(0.25 * self._shape, scaled_line_length, True),
                self._get_center_line_p1(0.375 * self._shape, scaled_line_length, True),
                self._get_center_line_p2(0.375 * self._shape, scaled_line_length, True),
                self._get_center_line_p1(0.50 * self._shape, scaled_line_length, True),
                self._get_center_line_p2(0.50 * self._shape, scaled_line_length, True),
                self._get_center_line_p1(0.625 * self._shape, scaled_line_length, True),
                self._get_center_line_p2(0.625 * self._shape, scaled_line_length, True),
                self._get_center_line_p1(0.75 * self._shape, scaled_line_length, True),
                self._get_center_line_p2(0.75 * self._shape, scaled_line_length, True),

                self._get_center_line_p1(0.25 * self._shape, scaled_line_length, False),
                self._get_center_line_p2(0.25 * self._shape, scaled_line_length, False),
                self._get_center_line_p1(0.375 * self._shape, scaled_line_length, False),
                self._get_center_line_p2(0.375 * self._shape, scaled_line_length, False),
                self._get_center_line_p1(0.50 * self._shape, scaled_line_length, False),
                self._get_center_line_p2(0.50 * self._shape, scaled_line_length, False),
                self._get_center_line_p1(0.625 * self._shape, scaled_line_length, False),
                self._get_center_line_p2(0.625 * self._shape, scaled_line_length, False),
                self._get_center_line_p1(0.75 * self._shape, scaled_line_length, False),
                self._get_center_line_p2(0.75 * self._shape, scaled_line_length, False)
            ]
        )
        self._on_data_change(None)

    def _on_data_change(self, event):
        if not self._attached or not self._visible or self._line_data2D is None:
            return

        if not self._showOnlyInTwoDims():
            return

        self.node._subvisuals[0].set_data(self._line_data2D, self._color)

    def _on_zoom_change(self, event):
        if not self._attached:
            return

        self._update_line_data()


class VispyCrosshairVisual(VispyBaseVisual):
    def __init__(self, color='yellow'):
        super().__init__()
        self._paused = False
        self._mouse_moved_since_press = False
        self._color = Color(color).rgba
        self._line_positions = [0, 0]
        self._line_data2D = None
        self._line_length = 4096

    def attach(self, viewer, view, canvas, parent=None, order=0):
        super().attach(viewer, view, canvas, parent, order)

        self._update_line_data()

        self.node = Compound(
            [Line(connect='segments', method='gl', width=4)],
            parent=parent,
        )
        self.node.transform = STTransform()
        self.node.order = order

        self._nodes = [self.node]

        canvas.events.mouse_press.connect(self.on_mouse_press)
        canvas.events.mouse_move.connect(self.on_mouse_move)
        canvas.events.mouse_release.connect(self.on_mouse_release)
        self._viewer.camera.events.zoom.connect(self._on_zoom_change)
        self._viewer.dims.events.ndisplay.connect(self._on_data_change)

        self._on_data_change(None)

    def setVisible(self, value):
        super().setVisible(value)
        self._on_data_change(None)

    def _update_line_data(self):
        scaled_line_length = self._line_length / self._viewer.camera.zoom
        self._line_data2D = np.array(
            [
                self._get_center_line_p1(self._line_positions, scaled_line_length, True),
                self._get_center_line_p2(self._line_positions, scaled_line_length, True),
                self._get_center_line_p1(self._line_positions, scaled_line_length, False),
                self._get_center_line_p2(self._line_positions, scaled_line_length, False)
            ]
        )
        self._on_data_change(None)

    def _on_data_change(self, event):
        if not self._attached or not self._visible or self._line_data2D is None:
            return

        if not self._showOnlyInTwoDims():
            return

        self.node._subvisuals[0].set_data(self._line_data2D, self._color)

    def _on_zoom_change(self, event):
        if not self._attached:
            return

        self._update_line_data()

    def on_mouse_press(self, event):
        if event.button != 1 or not self._visible:
            return

        self._mouse_moved_since_press = False

    def on_mouse_move(self, event):
        self._mouse_moved_since_press = True

        if not self._visible or self._paused:
            return

        mouse_pos = self._view.scene.node_transform(self._view).imap(event.pos)[0:2]
        self._line_positions = [mouse_pos[0], mouse_pos[1]]
        self._update_line_data()

    def on_mouse_release(self, event):
        if event.button != 1 or not self._visible or self._mouse_moved_since_press:
            return

        self._paused = not self._paused
        if not self._paused:
            self.on_mouse_move(event)


class VispyScatterVisual(VispyBaseVisual):
    def __init__(self, color='red', symbol='x'):
        super().__init__()
        self._color = Color(color)
        self._symbol = symbol
        self._markers_data = -1e8 * np.ones((1, 2))
        self._pixel_scale = (1.0, 1.0)
        self._world_coordinates = False

    def attach(self, viewer, view, canvas, parent=None, order=0):
        super().attach(viewer, view, canvas, parent, order)

        self.node = Markers(pos=self._markers_data, parent=parent)
        self.node.transform = STTransform()
        self.node.transform.scale = [self._pixel_scale[0], self._pixel_scale[1], 1, 1]
        self.node.order = order

        self._nodes = [self.node]

        self._viewer.dims.events.ndisplay.connect(self._on_data_change)

        self._on_data_change(None)

    def setPixelScale(self, scale):
        """Scale the scatter to the image layer's detector pixel size so the grid
        (computed in data-pixel units) stays aligned when napari draws the image
        scaled by the pixel size -- matching the ROI overlays. ``scale`` is
        (x, y) world-units/pixel. Ignores invalid values."""
        if scale is None or len(scale) < 2:
            return
        sx, sy = float(scale[0]), float(scale[1])
        if not (sx > 0 and sy > 0):
            return
        self._pixel_scale = (sx, sy)
        node = getattr(self, 'node', None)
        if node is not None and not self._world_coordinates:
            node.transform.scale = [sx, sy, 1, 1]

    def setVisible(self, value):
        super().setVisible(value)
        self._on_data_change(None)

    def setData(self, x, y):
        """Show positions in data pixels (normal detector-overlay mode)."""
        self._world_coordinates = False
        node = getattr(self, 'node', None)
        if node is not None:
            sx, sy = self._pixel_scale
            node.transform.scale = [sx, sy, 1, 1]
        self._markers_data = np.column_stack((x, y))
        self._on_data_change(None)

    def setWorldData(self, x, y):
        """Show already-transformed world positions, ignoring pixel-scale updates."""
        self._world_coordinates = True
        node = getattr(self, 'node', None)
        if node is not None:
            node.transform.scale = [1.0, 1.0, 1, 1]
        self._markers_data = np.column_stack((x, y))
        self._on_data_change(None)

    def _on_data_change(self, event):
        if not self._attached or not self._visible:
            return

        if not self._showOnlyInTwoDims():
            return

        self.node.set_data(self._markers_data, edge_color=self._color, face_color=self._color,
                           symbol=self._symbol)


class ViewerToolManager(QtCore.QObject):
    """
    Manages napari Shapes layer for interactive viewer tools (ROI, line, etc.).
    
    Provides a unified interface for mode switching and shape data access,
    while maintaining backward compatibility with existing Vispy overlay system.
    
    Examples
    --------
    >>> manager = ViewerToolManager(napari_viewer)
    >>> manager.set_mode('rectangle')  # Enable rectangle drawing
    >>> manager.set_mode('line')       # Switch to line drawing
    >>> manager.set_mode('pan')        # Return to pan/zoom
    >>> 
    >>> # Access shape data
    >>> bounds = manager.get_rectangle_bounds(0)
    >>> endpoints = manager.get_line_endpoints(0)
    """
    
    sigShapesChanged = QtCore.Signal()  # Emitted when shapes data changes
    sigModeChanged = QtCore.Signal(str)  # Emitted when mode changes (mode_name)

    _PIXEL_WIDTH = 2  # desired line width in screen pixels

    def __init__(self, napari_viewer, enforce_single=True):
        """
        Initialize the ViewerToolManager.

        Parameters
        ----------
        napari_viewer : napari.Viewer
            The napari viewer instance to manage tools for.
        enforce_single : bool
            Keep at most one rectangle and one line in the layer, discarding
            older ones as new shapes are drawn.  This is the historical
            behaviour and stays the default for single-panel callers such as
            imcontrol's ImageWidget.  ``ViewerToolService`` turns it off,
            because on a layer shared between panels a global "last one wins"
            rule makes one panel's drawing delete another's; the service
            applies the same limit per owner instead.
        """
        super().__init__()
        self._viewer = napari_viewer
        self._shapes_layer = None
        # Points need a layer of their own; created on first use (C-08).
        self._points_layer = None
        self._current_mode = 'pan'
        self._processing_data_change = False
        self._enforce_single = bool(enforce_single)

        # Recompute edge width whenever the camera zoom changes so user-drawn
        # shapes stay ~PIXEL_WIDTH screen pixels thick regardless of which
        # detector is active.  The Shapes layer is scale-(1,1), so edge_width
        # is in world units (µm) — without this handler, a hardcoded value
        # gives wildly different screen thickness between detectors with
        # different µm/px pitch (a 0.1 µm/px camera at fit-to-view zooms ~5×
        # tighter than a 0.5 µm/px camera, so the same edge_width looks 5×
        # thicker on the small-pitch detector).
        try:
            self._viewer.camera.events.zoom.connect(self._on_zoom_changed)
        except Exception:
            pass
        # A tools layer the user deletes is forgotten at once, so the next
        # tool adopts or creates a layer in the viewer instead of drawing
        # into the deleted one (see _ensure_shapes_layer).
        try:
            self._viewer.layers.events.removed.connect(self._on_layer_removed)
        except Exception:
            pass

    def _on_layer_removed(self, event):
        layer = getattr(event, 'value', None)
        if layer is None:
            return
        if layer is self._shapes_layer:
            self._release_layer(layer, (
                ('data', self._on_shapes_data_changed),
                ('mode', self._on_mode_changed),
            ))
            self._shapes_layer = None
            self.sigShapesChanged.emit()
        elif layer is getattr(self, '_points_layer', None):
            self._release_layer(layer, (
                ('data', getattr(self, '_points_data_slot', None)),
            ))
            self._points_layer = None
            self.sigShapesChanged.emit()

    def _get_edge_width(self):
        """Edge width in world units that renders to ~PIXEL_WIDTH screen pixels."""
        return worldEdgeWidth(self._viewer, self._PIXEL_WIDTH)

    def _on_zoom_changed(self, event):
        """Rescale existing shapes' edge widths to match the new zoom."""
        if self._shapes_layer is None:
            return
        if self._shapes_layer not in self._viewer.layers:
            return
        ew = self._get_edge_width()
        # current_edge_width feeds newly-drawn shapes; setting edge_width on
        # the layer rescales every existing shape's edge.  Both are needed:
        # one for shapes already on the canvas, one for the next click.
        try:
            self._shapes_layer.current_edge_width = ew
        except Exception:
            pass
        try:
            if len(self._shapes_layer.data) > 0:
                self._shapes_layer.edge_width = ew
        except Exception:
            pass

    LAYER_NAME = 'Viewer Tools'

    def _ensure_shapes_layer(self):
        """Lazily create the Shapes layer, adopting an existing one if present.

        Several panels can manage tools on the same viewer.  Creating a layer
        unconditionally gave each of them its own ('Viewer Tools',
        'Viewer Tools [1]', ...), so a shape drawn for one panel was invisible
        to the others and the layer list filled up with duplicates.  Adopting
        the layer this viewer already has keeps them on one.
        """
        if self._shapes_layer is not None:
            if self._inViewer(self._shapes_layer):
                return
            # Deleted from the layer list by the user: drawing into the
            # orphan showed nothing and reported nothing. Let it go and
            # adopt or create one again.
            self._release_layer(self._shapes_layer, (
                ('data', self._on_shapes_data_changed),
                ('mode', self._on_mode_changed),
            ))
            self._shapes_layer = None

        adopted = None
        try:
            for layer in self._viewer.layers:
                if getattr(layer, 'name', None) == self.LAYER_NAME:
                    adopted = layer
                    break
        except Exception:
            adopted = None

        if adopted is not None:
            self._shapes_layer = adopted
        else:
            self._shapes_layer = self._viewer.add_shapes(
                name=self.LAYER_NAME,
                edge_color='yellow',
                face_color=[0, 0, 0, 0],  # Transparent fill
                edge_width=self._get_edge_width(),
                ndim=2
            )
        # Connect to data change events (also for an adopted layer: each
        # manager needs its own notifications).
        self._shapes_layer.events.data.connect(self._on_shapes_data_changed)
        self._shapes_layer.events.mode.connect(self._on_mode_changed)
    
    def _on_shapes_data_changed(self, event):
        """Handle shapes data change events and enforce single rectangle/line constraint."""
        # Prevent recursion when we modify data ourselves
        if self._processing_data_change:
            return
        
        if self._shapes_layer is None or not self._enforce_single:
            self.sigShapesChanged.emit()
            return

        try:
            self._processing_data_change = True
            
            # Get current data and shape types
            data = list(self._shapes_layer.data)
            shape_types = list(self._shapes_layer.shape_type)
            
            if len(data) != len(shape_types):
                self.sigShapesChanged.emit()
                return
            
            # Find all rectangles and lines
            rectangle_indices = [i for i, stype in enumerate(shape_types) if stype == 'rectangle']
            line_indices = [i for i, stype in enumerate(shape_types) if stype == 'line']
            
            # Determine which shapes to remove (keep only the last of each type)
            indices_to_remove = set()
            
            if len(rectangle_indices) > 1:
                indices_to_remove.update(rectangle_indices[:-1])
            
            if len(line_indices) > 1:
                indices_to_remove.update(line_indices[:-1])
            
            # Remove shapes if needed
            if indices_to_remove:
                indices_to_keep = [i for i in range(len(data)) if i not in indices_to_remove]
                new_data = [data[i] for i in indices_to_keep]
                self._shapes_layer.data = new_data
        
        finally:
            self._processing_data_change = False
        
        self.sigShapesChanged.emit()
    
    def _on_mode_changed(self, event):
        """Handle mode change events."""
        mode = event.value if hasattr(event, 'value') else event
        # napari 0.4.18+ uses Mode enum; coerce to string
        if hasattr(mode, 'value'):
            mode = mode.value
        mode = str(mode)
        if mode.startswith('add_'):
            self._current_mode = mode.replace('add_', '')
        elif mode == 'select':
            self._current_mode = 'select'
        elif mode == 'pan_zoom':
            self._current_mode = 'pan'
        self.sigModeChanged.emit(self._current_mode)
    
    #: Points live on a layer of their own — napari's Shapes layer has no
    #: point type — so the tool has two layers and a mode decides which one is
    #: being drawn on (C-08).
    POINTS_LAYER_NAME = 'Viewer Tool Points'

    def _ensure_points_layer(self):
        """Lazily create the Points layer, adopting an existing one.

        The same discipline as the Shapes layer, for the same reason: several
        panels manage tools on one viewer, and creating unconditionally gave
        each of them its own duplicate.
        """
        if getattr(self, '_points_layer', None) is not None:
            if self._inViewer(self._points_layer):
                return
            self._release_layer(self._points_layer, (
                ('data', getattr(self, '_points_data_slot', None)),
            ))
            self._points_layer = None

        adopted = None
        try:
            for layer in self._viewer.layers:
                if getattr(layer, 'name', None) == self.POINTS_LAYER_NAME:
                    adopted = layer
                    break
        except Exception:
            adopted = None

        if adopted is not None:
            self._points_layer = adopted
        else:
            # napari renamed Points' `edge_color` to `border_color` in 0.5;
            # the kwarg is built rather than passed as None, because passing
            # an unknown keyword is a TypeError whatever its value.
            # World coordinates (scale 1), like the tools' Shapes layer: the
            # panels read the points as world positions. Their size is kept
            # a few screen pixels across (ScreenSizedPoints) -- a fixed 8
            # here was 8 µm.
            options = {
                'name': self.POINTS_LAYER_NAME,
                'face_color': 'yellow',
                'size': screenPointSize(self._viewer, _UnitScale),
                'ndim': 2,
            }
            options[
                'border_color' if self._supports_border_color() else 'edge_color'
            ] = 'black'
            self._points_layer = self._viewer.add_points(**options)
        if getattr(self, '_screenSizedPoints', None) is None:
            self._screenSizedPoints = ScreenSizedPoints(self._viewer)
        self._screenSizedPoints.add(self._points_layer)
        self._points_data_slot = lambda _event=None: self.sigShapesChanged.emit()
        try:
            self._points_layer.events.data.connect(self._points_data_slot)
        except Exception:
            pass

    def _inViewer(self, layer):
        try:
            return any(item is layer for item in self._viewer.layers)
        except Exception:
            return True       # cannot tell: keep using it, as before

    @staticmethod
    def _release_layer(layer, connections):
        for event_name, slot in connections:
            if slot is None:
                continue
            try:
                getattr(layer.events, event_name).disconnect(slot)
            except Exception:
                pass

    def _select(self, layer):
        """Make ``layer`` napari's active layer: napari sends mouse events to
        the active layer only, so a layer in an add mode that is not active
        draws nothing -- what switching rectangle -> line on an existing tools
        layer did while another layer was selected."""
        try:
            self._viewer.layers.selection.active = layer
        except Exception:
            pass

    @staticmethod
    def _supports_border_color() -> bool:
        """napari renamed `edge_color` to `border_color` for Points in 0.5."""
        try:
            import inspect

            import napari

            return 'border_color' in inspect.signature(
                napari.layers.Points.__init__
            ).parameters
        except Exception:
            return False

    def get_points_data(self):
        """Every point currently on the tool's Points layer, as (row, col)."""
        layer = getattr(self, '_points_layer', None)
        if layer is None:
            return []
        try:
            return [tuple(float(v) for v in point[-2:]) for point in layer.data]
        except Exception:
            return []

    def clear_points(self):
        layer = getattr(self, '_points_layer', None)
        if layer is None:
            return
        try:
            layer.data = []
        except Exception:
            pass

    def set_mode(self, mode):
        """
        Set the interaction mode.
        
        Parameters
        ----------
        mode : str
            One of: 'pan', 'select', 'rectangle', 'line', 'ellipse', 'polygon',
            'path', 'point'
        """
        if mode == 'point':
            # Drawing points means the Points layer is the one taking clicks,
            # and the Shapes layer must stop taking them — two layers both in
            # an add mode is how a click lands on whichever napari happens to
            # consider active.
            self._ensure_points_layer()
            if self._shapes_layer is not None:
                self._shapes_layer.mode = 'pan_zoom'
            self._points_layer.mode = 'add'
            self._select(self._points_layer)
            self._current_mode = mode
            self.sigModeChanged.emit(mode)
            return

        self._ensure_shapes_layer()
        points_layer = getattr(self, '_points_layer', None)
        if points_layer is not None:
            points_layer.mode = 'pan_zoom'

        # Map simplified mode names to napari Shape layer modes
        mode_map = {
            'pan': 'pan_zoom',
            'select': 'select',
            'rectangle': 'add_rectangle',
            'line': 'add_line',
            'ellipse': 'add_ellipse',
            'polygon': 'add_polygon',
            'path': 'add_path'
        }
        
        napari_mode = mode_map.get(mode, mode)
        self._shapes_layer.mode = napari_mode
        if mode != 'pan':
            # Every drawing (and the select) mode acts on this layer only
            # while it is the active one. Pan leaves the selection alone:
            # it is how the user goes back to working on an image layer.
            self._select(self._shapes_layer)
        self._current_mode = mode
        self.sigModeChanged.emit(mode)
    
    def get_mode(self):
        """Get the current interaction mode."""
        return self._current_mode
    
    def get_shapes_data(self):
        """
        Get all shapes data.
        
        Returns
        -------
        list of np.ndarray
            List of shape vertex arrays. Each shape is an Nx2 array of (x, y) coordinates.
        """
        if self._shapes_layer is None:
            return []
        return list(self._shapes_layer.data)
    
    def get_shape_count(self):
        """Get the number of shapes."""
        if self._shapes_layer is None:
            return 0
        return len(self._shapes_layer.data)
    
    def get_shape_types(self):
        """
        Get the shape types for all shapes in the layer.
        
        Returns
        -------
        list of str
            List of shape types ('line', 'rectangle', etc.), empty list if no layer.
        """
        if self._shapes_layer is None:
            return []
        return list(self._shapes_layer.shape_type)
    
    def get_rectangle_bounds(self, shape_index):
        """
        Get bounds of a rectangle shape.
        
        Parameters
        ----------
        shape_index : int
            Index of the shape in the shapes list.
        
        Returns
        -------
        tuple or None
            (x0, y0, x1, y1) bounds of the rectangle, or None if invalid index.
        """
        if self._shapes_layer is None or shape_index >= len(self._shapes_layer.data):
            return None
        
        shape_data = self._shapes_layer.data[shape_index]
        # Rectangle is stored as 4 vertices
        x_coords = shape_data[:, 0]
        y_coords = shape_data[:, 1]
        
        x0, x1 = x_coords.min(), x_coords.max()
        y0, y1 = y_coords.min(), y_coords.max()
        
        return (x0, y0, x1, y1)
    
    def get_line_endpoints(self, shape_index):
        """
        Get endpoints of a line shape.
        
        Parameters
        ----------
        shape_index : int
            Index of the shape in the shapes list.
        
        Returns
        -------
        tuple or None
            ((x0, y0), (x1, y1)) endpoints of the line, or None if invalid index.
        """
        if self._shapes_layer is None or shape_index >= len(self._shapes_layer.data):
            return None
        
        shape_data = self._shapes_layer.data[shape_index]
        # Line is stored as 2 vertices
        if len(shape_data) >= 2:
            p0 = tuple(shape_data[0])
            p1 = tuple(shape_data[1])
            return (p0, p1)
        return None
    
    def clear_shapes(self):
        """Remove all shapes from the layer."""
        if self._shapes_layer is not None:
            self._shapes_layer.data = []

    # Large enough that the lines always extend well beyond any viewport, even
    # at extreme zoom-in.  1e6 image pixels is ~500× a typical 2048-px sensor.
    _CROSSHAIR_SPAN = 1e6
    _GRID_FRACTIONS = [0.25, 0.375, 0.50, 0.625, 0.75]

    def place_crosshair(self, row, col):
        """Draw a full-extent crosshair centred at (row, col) in the Shapes layer."""
        self._ensure_shapes_layer()
        s = self._CROSSHAIR_SPAN
        # Suppress the single-shape enforcement callback while we add two lines.
        self._processing_data_change = True
        try:
            self._shapes_layer.data = []
            self._shapes_layer.add_lines(
                [[[row - s, col], [row + s, col]],
                 [[row, col - s], [row, col + s]]],
                edge_color='yellow', edge_width=self._get_edge_width(),
            )
        finally:
            self._processing_data_change = False

    def draw_grid(self, H, W):
        """Draw a reference grid spanning an H×W region in the Shapes layer.

        H and W are in the Shapes layer's coordinates (world units), so callers
        must pass the image's *world* extent (pixels x scale), not its raw pixel
        shape — otherwise the grid is misplaced over a scaled image layer.
        """
        self._ensure_shapes_layer()
        s = self._CROSSHAIR_SPAN
        lines = []
        for f in self._GRID_FRACTIONS:
            lines.append([[f * H, -s],        [f * H, W + s]])   # horizontal
            lines.append([[-s,    f * W],      [H + s, f * W]])   # vertical
        self._processing_data_change = True
        try:
            self._shapes_layer.data = []
            self._shapes_layer.add_lines(
                lines, edge_color='yellow', edge_width=self._get_edge_width())
        finally:
            self._processing_data_change = False
    
    def remove_shape(self, shape_index):
        """
        Remove a specific shape.
        
        Parameters
        ----------
        shape_index : int
            Index of the shape to remove.
        """
        if self._shapes_layer is not None and shape_index < len(self._shapes_layer.data):
            data = list(self._shapes_layer.data)
            data.pop(shape_index)
            self._shapes_layer.data = data
    
    def set_visible(self, visible):
        """
        Show or hide the shapes layer.
        
        Parameters
        ----------
        visible : bool
            True to show, False to hide.
        """
        if self._shapes_layer is not None:
            self._shapes_layer.visible = visible
    
    def get_layer(self):
        """
        Get the underlying napari Shapes layer.
        
        Returns
        -------
        napari.layers.Shapes
            The shapes layer (created if it doesn't exist).
        """
        self._ensure_shapes_layer()
        return self._shapes_layer


class NapariCrosshairOverlay:
    """Crosshair overlay using a dedicated napari Shapes layer.

    Drop-in replacement for VispyCrosshairVisual without private napari APIs.
    Position is set via place_at(row, col) on each click; defaults to image centre.
    """

    _PIXEL_WIDTH = 2  # desired line width in screen pixels

    def __init__(self, viewer, color='yellow'):
        self._viewer = viewer
        self._layer = None
        self._color = color
        self._shape = np.array([1.0, 1.0])
        self._cy = None  # None → centred on image
        self._cx = None
        try:
            self._viewer.camera.events.zoom.connect(self._on_zoom_changed)
        except Exception:
            pass

    def _get_edge_width(self):
        """Convert PIXEL_WIDTH to data-unit edge_width for the current zoom."""
        return worldEdgeWidth(self._viewer, self._PIXEL_WIDTH)

    def _on_zoom_changed(self, event):
        if self._layer is not None and self._layer in self._viewer.layers \
                and self._layer.visible:
            self._redraw()

    def _ensure_layer(self):
        if self._layer is not None and self._layer in self._viewer.layers:
            return
        self._layer = self._viewer.add_shapes(
            name='_crosshair_overlay', edge_color=self._color,
            face_color=[0, 0, 0, 0], edge_width=self._get_edge_width())
        self._layer.mode = 'pan_zoom'

    def _redraw(self):
        H, W = float(self._shape[0]), float(self._shape[1])
        cy = self._cy if self._cy is not None else H / 2.0
        cx = self._cx if self._cx is not None else W / 2.0
        span = max(H, W) * 10.0
        ew = self._get_edge_width()
        self._layer.data = []
        self._layer.add_lines(
            [[[cy - span, cx], [cy + span, cx]],
             [[cy, cx - span], [cy, cx + span]]],
            edge_color=self._color, edge_width=ew)

    def place_at(self, row, col):
        """Position the crosshair at (row, col) in image data coordinates."""
        self._cy = float(row)
        self._cx = float(col)
        if self._layer is not None and self._layer in self._viewer.layers \
                and self._layer.visible:
            self._redraw()

    def update(self, shape):
        """Update the known image shape (used to compute span); redraws if visible."""
        self._shape = np.array(shape, dtype=float)
        if self._layer is not None and self._layer in self._viewer.layers \
                and self._layer.visible:
            self._redraw()

    def setVisible(self, value):
        if value:
            self._ensure_layer()
            self._redraw()
        if self._layer is not None and self._layer in self._viewer.layers:
            self._layer.visible = value

    def hide(self):
        self.setVisible(False)

    def show(self):
        self.setVisible(True)


class NapariGridOverlay:
    """Grid overlay using a dedicated napari Shapes layer.

    Drop-in replacement for VispyGridVisual without private napari APIs.
    """

    _FRACTIONS = [0.25, 0.375, 0.50, 0.625, 0.75]
    _PIXEL_WIDTH = 2  # desired line width in screen pixels

    def __init__(self, viewer, color='yellow'):
        self._viewer = viewer
        self._layer = None
        self._color = color
        self._shape = np.array([1.0, 1.0])
        try:
            self._viewer.camera.events.zoom.connect(self._on_zoom_changed)
        except Exception:
            pass

    def _get_edge_width(self):
        """Convert PIXEL_WIDTH to data-unit edge_width for the current zoom."""
        return worldEdgeWidth(self._viewer, self._PIXEL_WIDTH)

    def _on_zoom_changed(self, event):
        if self._layer is not None and self._layer in self._viewer.layers \
                and self._layer.visible:
            self._redraw()

    def _ensure_layer(self):
        if self._layer is not None and self._layer in self._viewer.layers:
            return
        self._layer = self._viewer.add_shapes(
            name='_grid_overlay', edge_color=self._color,
            face_color=[0, 0, 0, 0], edge_width=self._get_edge_width())
        self._layer.mode = 'pan_zoom'

    def _redraw(self):
        H, W = float(self._shape[0]), float(self._shape[1])
        lines = []
        for f in self._FRACTIONS:
            lines.append([[f * H, 0], [f * H, W]])
            lines.append([[0, f * W], [H, f * W]])
        ew = self._get_edge_width()
        self._layer.data = []
        self._layer.add_lines(lines, edge_color=self._color, edge_width=ew)

    def update(self, shape):
        self._shape = np.array(shape, dtype=float)
        if self._layer is not None and self._layer in self._viewer.layers \
                and self._layer.visible:
            self._redraw()

    def setVisible(self, value):
        if value:
            self._ensure_layer()
            self._redraw()
        if self._layer is not None and self._layer in self._viewer.layers:
            self._layer.visible = value

    def hide(self):
        self.setVisible(False)

    def show(self):
        self.setVisible(True)


class NapariROISetOverlay:
    """Draws a managed ROI *set* into the viewer, read-only.

    Named for the set rather than "ROI" because ``NapariROIOverlay`` above is
    already taken by imcontrol's single detector-ROI rectangle — a different
    thing entirely, and one this must not shadow.

    Separate from ``ViewerToolManager``'s scratch layer: that one is where the
    user draws, this one is what has been committed.  Keeping them apart is
    what makes "draw, then Add" work the way ImageJ's does, and it is why
    clearing a scratch shape after capture no longer makes the ROI disappear.

    Three properties are load-bearing:

    * **multipart.**  An ROI is a *list* of polygons, not one: a composite can
      be disconnected, and a region with a hole has an inner boundary as well
      as an outer one.  Every part carries the ROI's uid, so clicking any of
      them selects the one ROI.
    * **read-only.**  The layer is not editable and re-renders from the model
      if anything mutates it.  Dragging a vertex here would desynchronise the
      overlay from the records with no undo; editing an ROI is a command.
    * **target-aligned.**  Shape coordinates are the ROI's own pixel
      coordinates, and the layer carries the target image layer's transform.
      There is therefore one coordinate representation, not two kept in step.
    """

    LAYER_NAME = 'ROI Manager'
    _PIXEL_WIDTH = 2

    #: Distinct, colour-blind-safe defaults cycled by ROI index.
    _COLOR_CYCLE = (
        '#ffcc00', '#00b7eb', '#ff6f61', '#7ac74f',
        '#c77dff', '#ff9f1c', '#4cc9f0', '#f72585',
    )
    _SELECTED_COLOR = '#ffffff'

    def __init__(self, viewer):
        self._viewer = viewer
        self._layer = None
        self._rois = []
        self._selected = set()
        self._show_labels = False
        self._visible = True
        self._target_layer = None
        self._default_style = None
        self._failures: list[str] = []
        self._suppress_resync = False
        self._click_handler = None
        #: Requested width per drawn shape, in *screen* pixels. Kept so a zoom
        #: change can recompute data-unit widths without re-rendering, and
        #: without collapsing per-ROI widths into one.
        self._screen_widths: list[float] = []
        # Remembered so remove() can undo them: an overlay that leaves its
        # viewer callbacks connected keeps being driven after its panel is gone.
        self._zoom_signal = None
        try:
            self._zoom_signal = self._viewer.camera.events.zoom
            self._zoom_signal.connect(self._on_zoom_changed)
        except Exception:
            self._zoom_signal = None

    # -- appearance ---------------------------------------------------------

    def _target_scale(self) -> float:
        """The overlay's pixel size in world units, along the displayed plane.

        Read from the layer if it has been aligned already, else from the
        target: `_ensure_layer` needs a width before `_align_to_target` has
        run.
        """
        for source in (self._layer, self._target_layer):
            scale = getattr(source, 'scale', None)
            if scale is None:
                continue
            try:
                values = [abs(float(v)) for v in tuple(scale)[-2:] if float(v)]
            except (TypeError, ValueError):
                continue
            if values:
                return sum(values) / len(values)
        return 1.0

    def _edge_width_for(self, screen_pixels: float) -> float:
        """A width in the layer's data units that renders ``screen_pixels`` thick.

        napari measures ``edge_width`` in **data** units and multiplies it by
        the layer's scale and the camera zoom to get screen pixels. This
        overlay copies the target image's scale (see `_align_to_target`), so
        both terms are in play and both have to be divided out.

        Dividing by the zoom alone — which is what this did — makes the two
        zoom terms cancel, leaving an on-screen width of exactly
        ``screen_pixels x scale`` at every zoom level. On uncalibrated data
        that is right by accident; on a 100 nm/px result calibrated in nm it
        is two hundred screen pixels of outline, and on a 0.1 um/px camera it
        is a fifth of one.
        """
        zoom = getattr(self._viewer.camera, 'zoom', 1.0) or 1.0
        scale = self._target_scale() or 1.0
        return max(0.05, float(screen_pixels) / (zoom * scale))

    def _get_edge_width(self):
        return self._edge_width_for(self._PIXEL_WIDTH)

    def _on_zoom_changed(self, _event=None):
        if self._layer is None or not self._rois:
            return
        try:
            # Per shape, because an ROI with an explicit stroke width keeps it:
            # rescaling the whole layer to one value would silently discard
            # every per-ROI width the moment the user zoomed.
            self._layer.edge_width = [
                self._edge_width_for(width) for width in self._screen_widths
            ] or self._get_edge_width()
        except Exception:
            pass

    def _style_for(self, index, roi):
        """The ROI's own style over the set's default, with a colour fallback."""
        from imswitch.imcommon.algorithms.roi_style import ROIStyle

        style = getattr(roi, 'style', None) or ROIStyle()
        style = style.merged_with(self._default_style)
        if not style.stroke_color:
            # Group members share a colour so a group reads as one thing.
            key = roi.group if getattr(roi, 'group', 0) else index
            style = dataclasses.replace(
                style, stroke_color=self._COLOR_CYCLE[key % len(self._COLOR_CYCLE)]
            )
        if roi.uid in self._selected:
            style = dataclasses.replace(style, stroke_color=self._SELECTED_COLOR)
        return style

    @staticmethod
    def _rgba(color, opacity):
        """A colour with an alpha, for the fill napari expects as RGBA."""
        if not color:
            return [0.0, 0.0, 0.0, 0.0]
        try:
            from napari.utils.colormaps.standardize_color import transform_color

            rgba = np.asarray(transform_color(color)[0], dtype=float)
        except Exception:
            return [0.0, 0.0, 0.0, float(opacity or 0.0)]
        rgba[3] = float(opacity or 0.0)
        return rgba.tolist()

    # -- layer lifecycle ----------------------------------------------------

    def _ensure_layer(self):
        if self._layer is not None and self._layer in getattr(self._viewer, 'layers', []):
            return self._layer
        self._layer = self._viewer.add_shapes(
            name=self.LAYER_NAME,
            edge_color=self._COLOR_CYCLE[0],
            face_color=[0, 0, 0, 0],
            edge_width=self._get_edge_width(),
            ndim=2,
        )
        try:
            # editable=False also forces mode to pan_zoom, so the user cannot
            # drag the overlay out of step with the model.
            self._layer.editable = False
        except Exception:
            pass
        try:
            self._layer.mode = 'pan_zoom'
        except Exception:
            pass
        try:
            self._layer.events.data.connect(self._on_layer_data_changed)
        except Exception:
            pass
        return self._layer

    def _on_layer_data_changed(self, _event=None):
        """Re-render from the model if anything edited the layer.

        The overlay is a view of the records; anything that changed it did not
        change them, so the records win.
        """
        if self._suppress_resync:
            return
        self.refresh()

    def remove(self):
        """Take the overlay out of the viewer and undo every connection.

        Removing the layer is not enough on its own: the camera-zoom handler
        and the click handler are connected to objects that outlive the panel,
        so leaving them attached keeps a dead overlay being driven.
        """
        self.remove_click_handler()
        if self._zoom_signal is not None:
            try:
                self._zoom_signal.disconnect(self._on_zoom_changed)
            except Exception:
                # Teardown runs while things are being dismantled; a signal
                # that cannot be disconnected must not stop the rest of it.
                pass
            self._zoom_signal = None
        if self._layer is not None:
            try:
                self._layer.events.data.disconnect(self._on_layer_data_changed)
            except Exception:
                pass
            try:
                self._viewer.layers.remove(self._layer)
            except Exception:
                pass
        self._layer = None

    # -- state --------------------------------------------------------------

    def set_target_layer(self, layer):
        """Align the overlay with the image being measured."""
        self._target_layer = layer
        self.refresh()

    def set_rois(self, rois, *, selected_uids=(), default_style=None):
        self._rois = list(rois)
        self._selected = set(selected_uids or ())
        if default_style is not None:
            self._default_style = default_style
        self.refresh()

    def set_selection(self, uids):
        self._selected = set(uids or ())
        self.refresh()

    def set_labels_visible(self, show: bool):
        self._show_labels = bool(show)
        self.refresh()

    def set_visible(self, visible: bool):
        """Show All. Hiding keeps the ROI list; it only stops drawing it."""
        self._visible = bool(visible)
        if self._layer is not None:
            try:
                self._layer.visible = self._visible
            except Exception:
                pass
        self.refresh()

    # -- rendering ----------------------------------------------------------

    def refresh(self):
        from imswitch.imcommon.algorithms.roi_geometry import roi_outline

        drawn = [roi for roi in self._rois if getattr(roi, 'visible', True)]
        if not self._visible or not drawn:
            if self._layer is not None:
                self._set_layer_data([], [], [], [], [], [], labels=[])
            return

        layer = self._ensure_layer()
        self._align_to_target(layer)

        shapes, edges, fills, widths, uids, parts, labels = [], [], [], [], [], [], []
        screen_widths: list[float] = []
        for index, roi in enumerate(drawn):
            try:
                outline = roi_outline(roi)
            except Exception:
                # An ROI whose geometry cannot be traced is skipped rather
                # than taking the whole overlay down with it.
                continue
            if not outline:
                continue
            style = self._style_for(index, roi)
            # One label per ROI, on its largest part. napari's text is
            # per-shape, so the other parts carry an empty string rather than
            # repeating the name once per fragment — a disconnected ROI would
            # otherwise be labelled three times.
            biggest = max(range(len(outline)), key=lambda i: len(outline[i]))
            show_label = self._show_labels and style.label_visible
            # ROIStyle.stroke_width is documented as *screen* pixels, so it
            # goes through the same conversion as the default rather than
            # being passed through as a data-unit width.
            screen_width = float(style.stroke_width or self._PIXEL_WIDTH)
            for part_index, part in enumerate(outline):
                shapes.append(np.asarray(part, dtype=float))
                edges.append(style.stroke_color)
                fills.append(self._rgba(style.fill_color, style.fill_opacity))
                screen_widths.append(screen_width)
                widths.append(self._edge_width_for(screen_width))
                uids.append(roi.uid)
                parts.append(part_index)
                labels.append(
                    roi.name if (show_label and part_index == biggest) else ""
                )

        self._screen_widths = screen_widths
        self._set_layer_data(shapes, edges, fills, widths, uids, parts, labels=labels)

    def _align_to_target(self, layer):
        """Copy the target image layer's *displayed-plane* transform.

        The overlay is 2D — ROI records are 2D — so an nD target's transform
        cannot be copied wholesale: assigning a 4-element scale to a 2D layer
        fails, and swallowing that failure left the overlay at identity while
        the image sat at 0.1 µm/px, putting every drawn ROI in the wrong place.
        Only the last two components, which are the plane the ROIs live on, are
        taken, and a failure is recorded rather than ignored.

        The alternative — pre-transforming every vertex into world space —
        means keeping two representations of the same coordinates in step, and
        they drift the moment the target's scale changes.
        """
        target = self._target_layer
        if target is None or layer is None:
            return
        for attribute in ('scale', 'translate'):
            value = getattr(target, attribute, None)
            if value is None:
                continue
            try:
                trimmed = tuple(float(v) for v in value)[-2:]
            except TypeError:
                continue
            if len(trimmed) == 2:
                self._apply(layer, attribute, trimmed)

        # A rotation or shear on the displayed plane is carried as the 2x2
        # spatial block of the target's affine.
        affine = getattr(target, 'affine', None)
        matrix = None
        for name in ('affine_matrix', 'matrix'):
            candidate = getattr(affine, name, None)
            if candidate is not None:
                matrix = np.asarray(candidate, dtype=float)
                break
        if matrix is not None and matrix.ndim == 2 and matrix.shape[0] >= 3:
            plane = np.eye(3)
            plane[:2, :2] = matrix[-3:-1, -3:-1]
            plane[:2, 2] = matrix[-3:-1, -1]
            if not np.allclose(plane, np.eye(3)):
                self._apply(layer, 'affine', plane)

    def _set_layer_data(self, shapes, edges, fills, widths, uids, parts, labels=None):
        layer = self._layer
        if layer is None:
            if not shapes:
                return
            layer = self._ensure_layer()
        self._suppress_resync = True
        try:
            layer.data = list(shapes)
            if shapes:
                for attribute, value in (
                    ('shape_type', ['polygon'] * len(shapes)),
                    ('edge_color', list(edges)),
                    ('face_color', list(fills)),
                    # Per shape, so one ROI's width does not set everyone's.
                    ('edge_width', list(widths)),
                ):
                    self._apply(layer, attribute, value)
                self._apply(
                    layer, 'features',
                    {'roi_uid': list(uids), 'part_index': list(parts)},
                )
                self._apply(
                    layer, 'text',
                    {'string': list(labels), 'anchor': 'center'} if any(labels or [])
                    else None,
                )
        finally:
            self._suppress_resync = False

    def _apply(self, layer, attribute, value):
        """Set one layer attribute, reporting rather than swallowing failure.

        Silently ignoring these left the overlay looking fine while sitting at
        the wrong transform or without its ROI ids — the sort of failure that
        only shows up as measurements landing in the wrong place.
        """
        try:
            setattr(layer, attribute, value)
            return True
        except Exception as exc:
            self._failures.append(f'{attribute}: {exc}')
            return False

    @property
    def failures(self) -> list[str]:
        """Layer attributes that could not be applied, for diagnosis."""
        return list(self._failures)

    # -- hit testing --------------------------------------------------------

    def roi_at(self, data_position, *, tolerance=None):
        """The uid of the ROI under a point, or None.

        Ours rather than napari's: ``Shapes.get_value`` returns only the
        topmost shape by draw order, which cannot pick the smallest of several
        overlapping ROIs and cannot fall through the hole in an annulus.
        """
        from imswitch.imcommon.algorithms.roi_geometry import roi_hit_test, roi_mask_local

        if tolerance is None:
            zoom = getattr(self._viewer.camera, 'zoom', 1.0) or 1.0
            tolerance = max(self._PIXEL_WIDTH / zoom, 0.5)

        hits = []
        for roi in self._rois:
            if not getattr(roi, 'visible', True):
                continue
            try:
                if not roi_hit_test(roi, data_position, tolerance=tolerance):
                    continue
                local, _slices = roi_mask_local(roi, (10 ** 6, 10 ** 6))
                area = int(local.sum())
            except Exception:
                continue
            hits.append((area, roi.uid))
        if not hits:
            return None
        # Smallest wins: a small ROI inside a big one is the one you meant.
        return min(hits, key=lambda item: item[0])[1]

    def world_to_data(self, world_position):
        """Map a world-space event position into ROI pixel coordinates."""
        layer = self._layer
        if layer is None:
            return tuple(float(v) for v in world_position[-2:])
        try:
            return tuple(
                float(v) for v in np.asarray(layer.world_to_data(world_position))[-2:]
            )
        except Exception:
            return tuple(float(v) for v in world_position[-2:])

    def install_click_handler(self, on_roi_clicked):
        """Call ``on_roi_clicked(uid, modifiers)`` when a drawn ROI is clicked.

        A plain mouse callback plus our own hit test: napari's ``get_value``
        would only ever report the topmost shape, which cannot express
        "smallest of the overlapping ones" or "the hole is not part of it".
        """
        layer = self._ensure_layer()

        def _handler(_layer, event):
            try:
                data_point = self.world_to_data(event.position)
                uid = self.roi_at(data_point)
            except Exception:
                return
            if uid is not None:
                on_roi_clicked(uid, getattr(event, "modifiers", ()))

        try:
            layer.mouse_drag_callbacks.append(_handler)
        except Exception:
            return None
        self._click_handler = _handler
        return _handler

    def remove_click_handler(self):
        handler = getattr(self, "_click_handler", None)
        if handler is None or self._layer is None:
            return
        try:
            self._layer.mouse_drag_callbacks.remove(handler)
        except Exception:
            pass
        self._click_handler = None

    @property
    def layer(self):
        return self._layer
