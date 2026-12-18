"""Which ImControl panels exist, and which can be added while ImSwitch runs.

One entry per panel key -- the key a setup file lists in
``availableWidgets``. The dock tables in ``view/ImConMainView.py``, the lazy
widget and controller tables and the Config Studio's widget catalog each list
panels for their own purpose; this registry does not repeat what they say
(classes, dock titles and positions are looked up there) but adds what none
of them knows: whether a panel can be built while ImSwitch runs, and if not,
why. ``test_panel_registry.py`` fails when a panel appears in one of those
tables and not here, or when a group or display name here disagrees.

Kinds:

``CORE``
    Built at startup from the setup file and assumed by the rest of ImControl
    (shortcuts, recording, the viewer). Not offered at run time.
``LOADABLE``
    Can be added as it is: building it touches no hardware and needs nothing
    that only exists when the setup file listed it.
``CONFIGURED``
    Can be added once the setup file section it reads is configured; adding
    it asks for that section (the Config Studio's form for it) when it is
    missing.
``STARTUP``
    Only built at startup; ``reason`` says why, in words the Add panel dialog
    shows.

Default placement
    Every panel also says where it goes when nothing else decides it -- a
    fresh profile without ``widgetLayout``, a panel the setup's
    ``widgetLayout`` or the user's saved layout does not mention, a panel
    added with *View > Add panel...*: its ``stack`` (``STACKS``), a named
    tab group in one ``DockZone`` (the column left or right of the viewer,
    or the strip under it), and its ``size`` (``SizeClass``). Panels of one
    stack are tabs of one dock, in ``tabRank`` order; the first tab is the
    one used most. The rule that turns this into docks is
    ``imswitch.imcommon.model.dock_placement``; ``view/panel_docks.py``
    applies it.

Adding a panel the registry does not know yet takes one ``PanelSpec`` entry
here, beside its lazy widget/controller and dock-table entries.

Qt-free on purpose: the registry is read by the view, the controller and the
tests alike.
"""

from dataclasses import dataclass
from enum import Enum
from typing import Callable, Dict, Iterable, Optional, Tuple

from imswitch.imcommon.model.dock_placement import (
    DEFAULT_TAB_RANK, DockStack, DockZone, Placement, SizeClass,
)


class PanelDependencyError(ImportError):
    """An optional panel cannot load a dependency; message includes user guidance."""


class PanelKind(str, Enum):
    CORE = 'core'
    LOADABLE = 'loadable'
    CONFIGURED = 'configured'
    STARTUP = 'startup'


#: The tab groups of the default layout, top to bottom in each zone.
STACKS: Dict[str, DockStack] = {stack.name: stack for stack in (
    DockStack('detector', DockZone.LEFT, 0, 'Detector settings'),
    DockStack('live', DockZone.LEFT, 1, 'Live view and what it acquires with'),
    DockStack('light', DockZone.LEFT, 2, 'Lasers and what shapes or measures the light'),
    DockStack('stage', DockZone.LEFT, 3, 'Stages, stand and anything else that moves'),
    DockStack('focus', DockZone.LEFT, 4, 'Holding and finding focus'),
    DockStack('acquisition', DockZone.RIGHT, 0, 'Recording and the workflows that drive it'),
    DockStack('monitor', DockZone.RIGHT, 1, 'Live measurements shown as plots'),
    DockStack('viewer', DockZone.RIGHT, 2, 'Drawing on and measuring the image'),
    DockStack('tools', DockZone.RIGHT, 3, 'Alignment, calibration and event-triggered tools'),
    DockStack('text', DockZone.BOTTOM, 0, 'Console'),
    DockStack('log', DockZone.BOTTOM, 1, 'Log'),
    DockStack('image', DockZone.CENTRE, 0, 'The image viewer'),
)}

#: Where a panel the registry does not know goes (a plugin's, a key from a
#: newer setup file): a tab in a side column, never a row under everything.
FALLBACK_STACK = 'tools'


@dataclass(frozen=True)
class PanelSpec:
    key: str
    """ The ``availableWidgets`` key. """

    displayName: str
    """ The dock title (``_DOCK_DISPLAY_NAMES`` / the dock tables). """

    group: str
    """ The Config Studio's widget group (``Core``, ``Control``, ...). """

    kind: PanelKind

    reason: str = ''
    """ Why a CORE or STARTUP panel cannot be added at run time. """

    requiresPanels: Tuple[str, ...] = ()
    """ Panels that must already be docked (the viewer, for overlays). """

    wiredPeers: Tuple[str, ...] = ()
    """ Panels handed to this one when they exist; build them first. """

    section: Optional[str] = None
    """ The setup-file section this panel reads (``tiling``, ...). """

    silentWithoutSection: bool = False
    """ Its controller does nothing at all without ``section``; ImControl
    shows a message in its dock instead of an empty panel. """

    stack: str = ''
    """ The tab group of the default layout (``STACKS``) it is a tab of. """

    size: SizeClass = SizeClass.FORM
    """ The shape its content asks for. """

    tabRank: int = DEFAULT_TAB_RANK
    """ Its place among the tabs of its stack, lowest first: the first tab
    is the one used most. Ties keep the order of this table. """

    layoutOnly: bool = False
    """ Built only where the setup's ``widgetLayout`` places it. """

    experimental: str = ''
    """ What does not work yet, for a panel that ships unfinished; empty for
    every other panel. The Config Studio's widget picker shows it, and
    ImControl logs it at startup when a setup lists the panel. """

    @property
    def zone(self) -> DockZone:
        return STACKS[self.stack].zone

    @property
    def runtimeLoadable(self) -> bool:
        return self.kind in (PanelKind.LOADABLE, PanelKind.CONFIGURED)


_CORE = 'Core panel: built at startup from the setup file.'
_HARDWARE = ('Hardware panel: its devices are set up when ImSwitch starts. '
             'Add it to the setup file and restart.')
_SCAN = 'Decided at startup by the scan type in the setup file. Restart required.'


def _spec(key, displayName, group, kind, reason='', **kwargs):
    return PanelSpec(key=key, displayName=displayName, group=group, kind=kind,
                     reason=reason, **kwargs)


_C, _L, _F, _S = PanelKind.CORE, PanelKind.LOADABLE, PanelKind.CONFIGURED, PanelKind.STARTUP
_SC, _P, _W, _V = SizeClass.COMPACT, SizeClass.PLOT, SizeClass.WIDE, SizeClass.VIEWER

PANELS: Dict[str, PanelSpec] = {spec.key: spec for spec in (
    # -- Core ---------------------------------------------------------------
    _spec('Image', 'Image Display', 'Core', _C, _CORE,
          stack='image', size=_V),
    _spec('Settings', 'Detector Settings', 'Core', _C, _CORE,
          stack='detector', tabRank=0),
    _spec('View', 'Image Controls', 'Core', _C, _CORE,
          stack='live', size=_SC, tabRank=0),
    _spec('Recording', 'Recording', 'Core', _C, _CORE,
          stack='acquisition', tabRank=0),
    _spec('Log', 'Log', 'Core', _C, 'Always there: shown and hidden with View > Log.',
          stack='log', size=_W),
    _spec('Console', 'Console', 'Core', _L,
          stack='text', size=_W, tabRank=0),
    _spec('LineProfile', 'Line Profile', 'Core', _L,
          stack='viewer', size=_P, tabRank=1),
    # Its drawing buttons select the Line Profile panel's modes when there is
    # one, so that one is built first.
    _spec('ViewerTools', 'Viewer Tools', 'Core', _L,
          requiresPanels=('Image',), wiredPeers=('LineProfile',),
          stack='viewer', tabRank=0),
    # -- Analysis -------------------------------------------------------------
    # The alignment tools and uLenses draw overlays on the viewer.
    _spec('AlignAverage', 'Axial Alignment Tool', 'Analysis', _L, requiresPanels=('Image',),
          stack='tools'),
    _spec('AlignXY', 'Rotational Alignment Tool', 'Analysis', _L, requiresPanels=('Image',),
          stack='tools'),
    _spec('AlignmentLine', 'Alignment Tool', 'Analysis', _L, requiresPanels=('Image',),
          stack='tools'),
    _spec('ULenses', 'uLenses Tool', 'Analysis', _L, requiresPanels=('Image',),
          stack='tools'),
    # Fits a transform between two images or recordings (snapped live,
    # loaded from files, or two bead recordings for the camera -> scan
    # calibration; beads, foci grids or clicked point pairs) and can show a
    # live layer through it. Without the Image panel the file-based methods
    # still work (no live snap, no Apply). Its uLens strategy reads the
    # uLenses panel when there is one. Touches no hardware: loadable.
    _spec('TransformCalibration', 'Transform Calibration', 'Analysis', _L,
          wiredPeers=('ULenses',),
          stack='tools'),
    _spec('FFT', 'FFT Tool', 'Analysis', _L,
          stack='tools'),
    # Lifetime 2.0 (dev): the FLIM histogram became the Lifetime widget (a
    # widgetLayout naming FLIMHist builds it). It is built on the setup's one
    # Time Tagger card and the scan coordinator at startup.
    _spec('Lifetime', 'Lifetime (FLIM / STED)', 'Analysis', _S, _HARDWARE,
          stack='monitor', size=_P, tabRank=0),
    # Live reconstruction in ImControl. Building it lists the detectors and
    # ImProcess's reconstructors and subscribes to the scan lifecycle; the
    # detector is leased and its frame queue armed only when a run starts
    # (the next scan boundary, or Live in free-running mode). Its result
    # layer reaches the viewer over the module channel. Loadable as it is.
    _spec('LiveRecon', 'Live Reconstruction', 'Analysis', _L,
          stack='tools'),
    # Like LiveRecon, it takes its detector lease and frame queue at a scan
    # start and nothing when it is built; its ROI reaches the viewer over
    # the communication channel when the ROI button is pressed.
    _spec('BeadRec', 'Bead Rec', 'Analysis', _L,
          stack='tools'),
    _spec('BFTimelapse', 'BFTimelapse', 'Analysis', _S, _HARDWARE,
          stack='acquisition', layoutOnly=True,
          experimental='It takes no images: each tick fails on a shutter call '
                       'the stand manager does not provide.'),
    # -- Advanced -------------------------------------------------------------
    _spec('Watcher', 'File Watcher', 'Advanced', _L,
          stack='acquisition', tabRank=6),
    # Repeats an acquisition from the panels that exist: loadable as it is
    # (its timelapse section only holds defaults).
    _spec('Timelapse', 'Timelapse', 'Advanced', _L,
          stack='acquisition', tabRank=5),
    # Runs scans and drives stages from a pipeline file -- once armed.
    # Building it reads the panel's saved state and checks the pipeline file
    # it names against the setup's device names; nothing is commanded. The
    # smart microscopy mode service is handed to it as at startup
    # (PanelService._inject).
    _spec('SmartPipeline', 'Smart Pipeline', 'Advanced', _L,
          stack='acquisition', tabRank=3),
    # Proposes ROIs on a camera's live frames and learns from the user's
    # answers; its advisor only suggests. Building it lists the detectors
    # and draws nothing until its switch is on; it commands no device.
    _spec('AutoRoi', 'Auto ROI', 'Advanced', _L, requiresPanels=('Image',),
          stack='tools'),
    # Runs a script file through the Scripting module: loadable as it is.
    _spec('ScriptRunner', 'Script Runner', 'Advanced', _L,
          stack='tools'),
    _spec('Tiling', 'Tiling', 'Advanced', _F,
          section='tiling', silentWithoutSection=True,
          stack='acquisition', tabRank=4),
    _spec('SLMs', 'SLMs', 'Advanced', _S, _HARDWARE, section='slms',
          stack='light'),
    _spec('EtSTED', 'EtSTED', 'Advanced', _S, _HARDWARE, section='etSTED',
          stack='tools', tabRank=0),
    _spec('EtMonalisa', 'EtMonalisa', 'Advanced', _S, _HARDWARE,
          stack='tools', tabRank=0),
    # -- Microscope -----------------------------------------------------------
    _spec('Autofocus', 'Autofocus', 'Microscope', _F,
          section='autofocus', silentWithoutSection=True,
          stack='focus', size=_P, tabRank=1),
    _spec('FocusLock', 'Focus Lock', 'Microscope', _S, _HARDWARE,
          section='focusLock', silentWithoutSection=True,
          stack='focus', size=_P, tabRank=0),
    _spec('LeicaStand', 'Stand', 'Microscope', _S, _HARDWARE,
          stack='stage'),
    # -- Control --------------------------------------------------------------
    _spec('Laser', 'Laser Control', 'Control', _S, _HARDWARE,
          stack='light', tabRank=0),
    _spec('Positioner', 'Positioner', 'Control', _S, _HARDWARE,
          stack='stage', tabRank=0),
    _spec('Rotator', 'Rotator', 'Control', _S, _HARDWARE,
          stack='stage', size=_SC),
    _spec('RotationScan', 'RotationScan', 'Control', _S, _HARDWARE,
          stack='acquisition',
          experimental='A new polarization calibration cannot be recorded (the first '
                       'step fails), and disarming does not stop the per-frame stepping.'),
    _spec('MotCorr', 'Motorized Correction Collar', 'Control', _S, _HARDWARE,
          section='microscopeStand',
          stack='stage', size=_SC,
          experimental='The panel fails to build and is left out.'),
    _spec('Scan', 'Scan', 'Control', _S, _SCAN, section='scan',
          stack='acquisition', tabRank=1),
    # -- Other ----------------------------------------------------------------
    _spec('SetupModes', 'Setup Modes', 'Other', _L,
          stack='tools', size=_SC),
    _spec('BSC203', 'BSC203 Stage', 'Other', _S, _HARDWARE,
          stack='stage', size=_SC),
    _spec('FlipMirror', 'Flip Mirrors', 'Other', _S, _HARDWARE,
          stack='light', size=_SC),
    _spec('Instruments', 'Instruments', 'Other', _S,
          'Shown whenever the setup file has instruments.',
          stack='light'),
    _spec('LightSheetMulticolor', 'Light-Sheet Multicolor', 'Other', _S, _HARDWARE,
          stack='acquisition'),
    _spec('EtSnouty', 'EtSnouty', 'Other', _S, _HARDWARE,
          stack='tools'),
    _spec('SetupStatus', 'Setup Status', 'Other', _S,
          'Opens its flip mirrors on serial ports when it is built. '
          'Add it to the setup file and restart.',
          stack='tools', size=_SC),
    _spec('TriggerScopeRaster', 'TriggerScope Raster Scan', 'Other', _S, _HARDWARE,
          stack='acquisition'),
    _spec('TriggerScopePLSR', 'TriggerScope pLS-RESOLFT', 'Other', _S, _HARDWARE,
          stack='acquisition'),
    _spec('TriggerScopeGalvoDetection', 'TriggerScope Galvo Detection', 'Other', _S, _HARDWARE,
          stack='acquisition'),
    _spec('TriggerScopePLSRMulticolor', 'TriggerScope pLS-RESOLFT Multicolor', 'Other', _S, _HARDWARE,
          stack='acquisition'),
    _spec('TriggerScopeScan', 'TriggerScope Scan', 'Other', _S, _HARDWARE,
          stack='acquisition'),
    _spec('TriggerScopeLSXYR', 'TriggerScope LS-XY-RESOLFT', 'Other', _S, _HARDWARE,
          stack='acquisition'),
)}

#: Panels whose failure to build at startup stops ImControl, as it always
#: did: the rest of the application assumes them. Any other panel that fails
#: is reported and left out.
FATAL_AT_STARTUP = frozenset(key for key, spec in PANELS.items() if spec.kind is PanelKind.CORE)

#: The order the Add panel dialog lists groups in (the Config Studio's).
GROUP_ORDER = ('Core', 'Control', 'Microscope', 'Analysis', 'Advanced', 'Other')


def panelSpec(key: str) -> Optional[PanelSpec]:
    return PANELS.get(key)


_TABLE_ORDER = {key: index for index, key in enumerate(PANELS)}


def defaultPlacement(key: str) -> Placement:
    """Where ``key`` goes by default; a key the registry does not know goes
    to ``FALLBACK_STACK``, as a tab."""
    spec = PANELS.get(key)
    stack = STACKS[spec.stack if spec is not None else FALLBACK_STACK]
    return Placement(zone=stack.zone, stack=stack.name, position=stack.position,
                     tabRank=spec.tabRank if spec is not None else DEFAULT_TAB_RANK,
                     order=_TABLE_ORDER.get(key, len(_TABLE_ORDER)), related=stack.name)


def experimentalNote(key: str) -> str:
    """What does not work yet in an experimental panel, as one sentence
    naming it; ``''`` for every other panel and for unknown keys."""
    spec = PANELS.get(key)
    if spec is None or not spec.experimental:
        return ''
    return f'{spec.displayName} ({key}) is experimental. {spec.experimental}'


def isFatalAtStartup(key: str) -> bool:
    """Whether a panel that fails to build at startup must stop ImControl.
    Unknown keys are not: they are as optional as a panel can be."""
    return key in FATAL_AT_STARTUP


@dataclass(frozen=True)
class Availability:
    """What the Add panel dialog may do with one panel right now."""

    action: Optional[str]
    """ ``'show'`` (already docked), ``'add'``, ``'configure'`` (add after
    asking for its section) or ``None`` (not possible; see ``reason``). """

    reason: str = ''

    @property
    def possible(self) -> bool:
        return self.action is not None


def availability(spec: PanelSpec, *, docked: Iterable[str], setupInfo,
                 prerequisiteProblem: Callable[[PanelSpec], Optional[str]] = None
                 ) -> Availability:
    """Whether ``spec`` can be shown or added now, and if not, why.

    ``docked`` is the set of panel keys with a dock (a panel waiting for its
    configuration has one too). ``prerequisiteProblem(spec)`` reports what
    the running hardware lacks for a CONFIGURED panel (an XY stage, ...).
    """
    docked = set(docked)
    if spec.key in docked:
        return Availability('show', 'Already open: shows it.')
    if not spec.runtimeLoadable:
        return Availability(None, spec.reason)
    missing = [peer for peer in spec.requiresPanels if peer not in docked]
    if missing:
        names = ', '.join(PANELS[peer].displayName if peer in PANELS else peer
                          for peer in missing)
        return Availability(None, f'Needs the {names} panel, which this setup does not have.')
    if spec.kind is PanelKind.CONFIGURED:
        problem = prerequisiteProblem(spec) if prerequisiteProblem is not None else None
        if problem:
            return Availability(None, problem)
        if getattr(setupInfo, spec.section, None) is None:
            return Availability(
                'configure', f'Needs a {spec.section} configuration: asks for it first.')
    return Availability('add', '')


def buildOrder(keys: Iterable[str]) -> list:
    """``keys`` in an order that builds each panel's wired peers before it
    (Line Profile before Viewer Tools), otherwise as given."""
    keys = list(keys)
    ordered = []
    for key in keys:
        spec = PANELS.get(key)
        for peer in (spec.wiredPeers if spec else ()):
            if peer in keys and peer not in ordered:
                ordered.append(peer)
        if key not in ordered:
            ordered.append(key)
    return ordered
