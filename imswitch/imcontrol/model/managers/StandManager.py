from imswitch.imcommon.model import initLogger
from imswitch.imcommon.model import pythontools
from abc import ABC
import importlib

from imswitch.imcontrol.model.plugins.registry import get_default_registry
from imswitch.imcontrol.model.setup_migration import (
    SIMULATE_ALWAYS, SIMULATE_ON_FAILURE, simulationOf)


class StandManager(ABC):
    """ StandManager interface for dealing with microscope stand managers.

    ``simulate`` (device setting of the ``microscopeStand`` entry): ``"off"``
    (default) makes a stand class that cannot be loaded an error that names
    it; ``"onFailure"`` loads the ``_mock`` twin then (reported as a
    fallback); ``"always"`` loads the ``_mock`` twin without trying the real
    class (reported as a configured mock). """
    def __init__(self, deviceInfo, **lowLevelManagers):
        self.__logger = initLogger(self)
        self.mocker = True
        self._subManager = None
        currentPackage = '.'.join(__name__.split('.')[:-1])
        if deviceInfo:
            simulate = simulationOf(deviceInfo)
            # The keywords are passed only when set, so a resolver that
            # predates them (a test double, a plugin subclass) keeps working.
            options = {}
            if simulate == SIMULATE_ON_FAILURE:
                options['useMockOnFailure'] = True
            elif simulate == SIMULATE_ALWAYS:
                options['alwaysMock'] = True
            manager, is_mock = self._resolveStandManagerClass(
                currentPackage,
                deviceInfo.managerName,
                self.__logger,
                **options,
            )
            self._subManager = manager(deviceInfo, **lowLevelManagers)
            self.mocker = is_mock
            if is_mock and simulate != SIMULATE_ALWAYS:
                # The supervisor reports the sub-manager, not this wrapper:
                # mark the fallback there, or it looks like a configured mock.
                reason = (f"Stand manager '{deviceInfo.managerName}' unavailable; "
                          f"mock manager loaded")
                setError = getattr(self._subManager, '_setConnectionError', None)
                if callable(setError):
                    setError(reason, mock_active=True)
                else:
                    self._subManager._mock_fallback = True

    @classmethod
    def _resolveStandManagerClass(cls, currentPackage, managerName, logger,
                                  useMockOnFailure=False, alwaysMock=False):
        """Resolve a stand manager class. A class that cannot be loaded is an
        error that names it (the stand is then reported as failed), unless
        ``useMockOnFailure`` (``simulate: onFailure``) opts in to the ``_mock``
        twin. ``alwaysMock`` (``simulate: always``) takes the twin without
        loading the real class."""
        registry = get_default_registry()

        if alwaysMock:
            manager = registry.load_manager_class("stand", managerName)
            if manager is not None and cls._managerNameLooksMock(managerName, manager):
                return manager, True
            mockName = f'{managerName}_mock'
            manager = registry.load_manager_class("stand", mockName)
            if manager is not None:
                return manager, True
            try:
                return cls._resolveLegacyMockManagerClass(
                    currentPackage, managerName
                ), True
            except (ImportError, AttributeError, ValueError) as mock_error:
                raise ImportError(
                    registry.format_resolution_error("stand", managerName)
                ) from mock_error

        manager = registry.load_manager_class("stand", managerName)
        if manager is not None:
            return manager, cls._managerNameLooksMock(managerName, manager)

        try:
            return cls._resolveLegacyManagerClass(
                currentPackage, managerName
            ), False
        # ValueError: a namespaced plugin id such as "vendor.stand-x" is not a
        # legal module path, so joinModulePath rejects it. That means "there is
        # no in-tree stand manager by this name" — it must not escape, or an
        # uninstalled plugin surfaces "invalid characters" instead of the
        # actionable diagnostic below, which is what carries the external-plugin
        # install hint. Mirrors MultiManager._importLegacyManagerClass.
        except (ImportError, AttributeError, ValueError) as legacy_error:
            if not useMockOnFailure:
                raise ImportError(
                    registry.format_resolution_error("stand", managerName)
                    + " Set simulate to \"onFailure\" to run a "
                      "mock stand instead.") from legacy_error
            mockName = f'{managerName}_mock'
            manager = registry.load_manager_class("stand", mockName)
            if manager is not None:
                logger.warning(
                    f"Stand manager '{managerName}' is unavailable "
                    f"({legacy_error}). Loading mock manager '{mockName}'."
                )
                return manager, True

            try:
                return cls._resolveLegacyMockManagerClass(
                    currentPackage, managerName
                ), True
            except (ImportError, AttributeError, ValueError) as mock_error:
                raise ImportError(
                    registry.format_resolution_error("stand", managerName)
                ) from mock_error

    @staticmethod
    def _resolveLegacyManagerClass(currentPackage, managerName):
        package = importlib.import_module(
            pythontools.joinModulePath(f'{currentPackage}.{"stands"}', managerName)
        )
        return getattr(package, managerName)

    @staticmethod
    def _resolveLegacyMockManagerClass(currentPackage, managerName):
        package = importlib.import_module(
            pythontools.joinModulePath(
                f'{currentPackage}.{"stands"}', f'{managerName}_mock'
            )
        )
        return getattr(package, f'Mock{managerName}')

    @staticmethod
    def _managerNameLooksMock(managerName, manager):
        return (
            "mock" in managerName.lower()
            or manager.__name__.startswith("Mock")
        )

    @property
    def isUsable(self) -> bool:
        """Whether there is a stand to command: a stand that failed to start
        is replaced by one that does nothing, and says so here."""
        from imswitch.imcontrol.model.devices.status import device_usable
        return self._subManager is not None and device_usable(self._subManager)

    def motCorrPos(self, position):
        if self._subManager is not None:
            self._subManager.motCorrPos(position)

    # Public capability passthroughs — controllers should call these instead of
    # reaching into ``standManager._subManager`` (driver-specific, may be a mock).
    # Each is a no-op when no sub-manager is loaded.

    def setFLUO(self) -> None:
        """ Switch the stand to fluorescence (widefield) mode. """
        if self._subManager is not None:
            self._subManager.setFLUO()

    def setCS(self) -> None:
        """ Switch the stand to confocal-scanning mode. """
        if self._subManager is not None:
            self._subManager.setCS()

    def setILshutter(self, value) -> None:
        """ Set the incident/illumination-light shutter state. """
        if self._subManager is not None:
            self._subManager.setILshutter(value)

    def isConnected(self) -> bool:
        """Return cached/driver connection state for the active stand."""
        if self._subManager is None:
            return False
        checker = getattr(self._subManager, "isConnected", None)
        return bool(checker()) if callable(checker) else True

    def getAvailableCubes(self):
        if self._subManager is None:
            return {}
        getter = getattr(self._subManager, "getAvailableCubes", None)
        return getter() if callable(getter) else {}

    def getILshutter(self):
        """Read the shutter if supported; None means the state is unknown."""
        getter = getattr(self._subManager, 'getILshutter', None)
        if not callable(getter):
            return None
        return getter()

    def setCube(self, slot):
        if self._subManager is not None:
            return self._subManager.setCube(slot)

    def setCameraPort(self):
        if self._subManager is not None:
            return self._subManager.setCameraPort()

    def setMagn1(self):
        if self._subManager is not None:
            return self._subManager.setMagn1()

    def setMagnScan(self):
        if self._subManager is not None:
            return self._subManager.setMagnScan()

    def setILFieldDiaphragm(self, value):
        if self._subManager is not None:
            return self._subManager.setILFieldDiaphragm(value)


# Copyright (C) 2020-2023 ImSwitch developers
# This file is part of ImSwitch.
#
# ImSwitch is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# ImSwitch is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
