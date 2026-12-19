"""Camera frame presets ("frame modes"), kept in a register of their own.

A frame preset is a named camera frame (``x``, ``y``, ``w``, ``h`` in the
frame fields' pixels, as Image frame shows them). They used to live in the
setup file (``rois``), so saving one changed the setup -- its hash, which
Replay and the bead calibration compare, and, for a shipped demo, whether it
is ever updated again. Now they live in ``config/camera_roi_presets.json``
on this computer; a setup still offers the presets it holds inline, under
the same names, so saved bindings keep resolving.

Which presets a camera is offered:

- a preset saved from a camera is for that camera (``detectors``); one
  without ``detectors`` (every inline one) is for any camera;
- only where it fits the chip (``x + w`` and ``y + h`` within the full
  frame): a 2048-pixel preset is not offered for a 512-pixel camera;
- ``Full chip`` and ``Custom`` name the built-in modes and are no preset's
  name.

Qt-free. The register is read when ImControl starts and written whole, in
one step, when a preset is saved or deleted.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple

from imswitch.imcommon.model import dirtools

FILENAME = 'camera_roi_presets.json'
FORMAT = 'imswitch-camera-roi-presets'
VERSION = 1
#: The modes every camera has; no preset may take their names.
RESERVED = ('Full chip', 'Custom')


def presetsFilePath() -> str:
    return os.path.join(dirtools.UserFileDirs.Config, FILENAME)


@dataclass(frozen=True)
class Preset:
    x: int
    y: int
    w: int
    h: int
    #: The cameras it is for; empty: any camera it fits.
    detectors: Tuple[str, ...] = ()
    #: Where it comes from: 'register' or 'setup'.
    source: str = 'register'

    def fits(self, fullShape) -> bool:
        if fullShape is None:
            return True
        width, height = (int(v) for v in fullShape[:2])
        return self.x >= 0 and self.y >= 0 and self.w > 0 and self.h > 0 and \
            self.x + self.w <= width and self.y + self.h <= height

    def isFor(self, detector: str, fullShape=None) -> bool:
        return (not self.detectors or detector in self.detectors) and self.fits(fullShape)

    def toDict(self) -> dict:
        out = {'x': self.x, 'y': self.y, 'w': self.w, 'h': self.h}
        if self.detectors:
            out['detectors'] = list(self.detectors)
        return out


def _preset(value, source) -> Preset:
    get = value.get if isinstance(value, Mapping) else (lambda key: getattr(value, key))
    numbers = []
    for key in ('x', 'y', 'w', 'h'):
        number = get(key)
        if isinstance(number, bool) or not isinstance(number, (int, float)) or int(number) != number:
            raise ValueError(f'{key} must be a whole number of pixels, not {number!r}')
        numbers.append(int(number))
    detectors = get('detectors') if isinstance(value, Mapping) else ()
    if detectors is None:
        detectors = ()
    if isinstance(detectors, str) or not all(isinstance(d, str) for d in detectors):
        raise ValueError(f'detectors must be a list of camera names, not {detectors!r}')
    return Preset(*numbers, detectors=tuple(detectors), source=source)


@dataclass
class RoiPresetStore:
    """The register's presets and the setup's inline ones; a register preset
    wins over an inline one of the same name."""

    path: Optional[str]
    register: Dict[str, Preset] = field(default_factory=dict)
    #: The setup's own ``rois`` (a mapping), or the setup itself, whose
    #: ``rois`` are read as they are now: they may change while it runs.
    setupRois: Any = None
    #: What could not be read, for the log (name: reason).
    skipped: Dict[str, str] = field(default_factory=dict)
    #: Why the register file is not used (None: it is, or there is none).
    readError: Optional[str] = None

    @property
    def inline(self) -> Dict[str, Preset]:
        presets = {}
        for name, value in self._setupMapping().items():
            name = str(name)
            if name in RESERVED:
                continue
            try:
                presets[name] = _preset(value, 'setup')
            except (TypeError, ValueError, AttributeError):
                continue
        return presets

    def _setupMapping(self) -> Mapping:
        source = self.setupRois
        if source is not None and not isinstance(source, Mapping):
            source = getattr(source, 'rois', None)
        return source if isinstance(source, Mapping) else {}

    @classmethod
    def load(cls, setupRois: Any = None, path: Optional[str] = None,
             logger=None) -> 'RoiPresetStore':
        store = cls(path=presetsFilePath() if path is None else path, setupRois=setupRois)
        store.register = store._readRegister()
        for name, value in store._setupMapping().items():
            name = str(name)
            if name in RESERVED:
                store.skipped[name] = f'"{name}" is a built-in mode'
                continue
            try:
                _preset(value, 'setup')
            except (TypeError, ValueError, AttributeError) as error:
                store.skipped[name] = str(error)
        if logger is not None:
            for name, reason in store.skipped.items():
                logger.warning(f'Frame preset "{name}" is not offered: {reason}.')
        return store

    def _readRegister(self) -> Dict[str, Preset]:
        """The register's presets; on a file that cannot be read (or is of a
        newer version), none, and :attr:`readError` says why -- the store
        then refuses to write it, so the file is not replaced."""
        self.readError = None
        if not self.path or not os.path.isfile(self.path):
            return {}
        try:
            with open(self.path, encoding='utf-8') as handle:
                document = json.load(handle)
        except (OSError, ValueError) as error:
            self.readError = f'it could not be read ({error})'
        else:
            if not isinstance(document, dict) or document.get('format') != FORMAT:
                self.readError = f'it is not a {FORMAT} file'
            else:
                try:
                    version = int(document.get('version', 0))
                except (TypeError, ValueError):
                    version = None
                if version is None or version > VERSION:
                    self.readError = (f'it is version {document.get("version")!r}; this '
                                      f'ImSwitch reads version {VERSION}')
        if self.readError:
            self.skipped[self.path] = f'the frame-mode register is not used: {self.readError}'
            return {}
        presets = {}
        entries = document.get('presets') or {}
        for name, value in (entries.items() if isinstance(entries, Mapping) else ()):
            name = str(name).strip()
            if name in RESERVED:
                self.skipped[name] = f'"{name}" is a built-in mode'
                continue
            try:
                presets[name] = _preset(value, 'register')
            except (TypeError, ValueError, AttributeError) as error:
                self.skipped[name] = str(error) or 'it is not {x, y, w, h}'
        return presets

    # -- reading -------------------------------------------------------------

    def all(self) -> Dict[str, Preset]:
        return {**self.inline, **self.register}

    def get(self, name: str) -> Optional[Preset]:
        return self.register.get(name) or self.inline.get(name)

    def getFor(self, name: str, detector: str, fullShape=None) -> Optional[Preset]:
        """``name`` as ``detector`` sees it: the register's, if it is for
        this camera and fits; else the setup's, if it fits; else None."""
        for preset in (self.register.get(name), self.inline.get(name)):
            if preset is not None and preset.isFor(detector, fullShape):
                return preset
        return None

    def namesFor(self, detector: str, fullShape=None) -> list:
        """The presets offered for ``detector``, sorted by name."""
        return sorted(name for name in self.all()
                      if self.getFor(name, detector, fullShape) is not None)

    def __contains__(self, name) -> bool:
        return self.get(name) is not None

    # -- writing -------------------------------------------------------------

    @staticmethod
    def refusal(name: str) -> Optional[str]:
        """Why ``name`` cannot name a preset, or None."""
        if not name or not name.strip():
            return 'A frame preset needs a name.'
        if name.strip() in RESERVED:
            return f'"{name.strip()}" is a built-in mode; choose another name.'
        return None

    def save(self, name: str, x: int, y: int, w: int, h: int,
             detectors: Iterable[str] = ()) -> Preset:
        """Save ``name`` in the register (replacing one of that name) and
        write it, re-read first so that what another ImSwitch saved
        meanwhile is kept."""
        refusal = self.refusal(name)
        if refusal:
            raise ValueError(refusal)
        preset = _preset({'x': x, 'y': y, 'w': w, 'h': h,
                          'detectors': sorted(set(detectors))}, 'register')
        register = self._fresh()
        register[name.strip()] = preset
        self._write(register)
        self.register = register
        return preset

    def remove(self, name: str) -> Tuple[bool, bool]:
        """Remove ``name`` from the register, if it is there (written);
        otherwise report whether the setup holds it. Returns
        ``(fromRegister, inSetup)``: a register preset is removed alone (one
        of the setup of the same name is offered again); the caller removes
        a setup-only one from the setup."""
        register = self._fresh() if name in self.register else None
        if register is not None and name in register:
            del register[name]
            self._write(register)
            self.register = register
            return True, False
        if register is not None:
            self.register = register            # removed meanwhile by another ImSwitch
            return True, False
        return False, name in self.inline

    def _fresh(self) -> Dict[str, Preset]:
        """The register as it is on disk now; refuses when it cannot be
        read, so that a file this ImSwitch does not understand is never
        replaced."""
        register = self._readRegister()
        if self.readError:
            raise RuntimeError(f'The frame-mode register {self.path} is not changed: '
                               f'{self.readError}. Fix or move the file, then try again.')
        return register

    def _write(self, register: Mapping[str, Preset]) -> None:
        if not self.path:
            raise RuntimeError('The frame-preset register has no file.')
        from imswitch.imcontrol.model import setup_patch
        document = {
            'format': FORMAT, 'version': VERSION,
            'convention': 'x, y: top-left corner; w, h: size; in the pixels of the '
                          'Image frame fields',
            'presets': {name: preset.toDict() for name, preset in sorted(register.items())},
        }
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        setup_patch.writeTextAtomically(self.path, json.dumps(document, indent=2) + '\n')

