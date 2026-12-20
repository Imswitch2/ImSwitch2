import gc
import logging
import os
import sys
import traceback

from qtpy import QtCore, QtGui, QtWidgets, sip

from .model import dirtools, ostools, pythontools, initLogger, shutdownState
from .view.guitools.stylesheet import (
    applyApplicationIcon, applyApplicationIdentity, applyApplicationStyle,
)


def prepareApp(scale=None, identity=None):
    """ This function must be called before any views are created.

    Args:
        identity: The application this process presents itself as (a
            ``launchmodes.LaunchIdentity``): its Windows taskbar identity and
            its icon. ImSwitch2's when None.
        scale: Optional factor to scale the entire UI by (e.g. 0.8 for 80%).
            If None, the ``IMSWITCH_UI_SCALE`` environment variable is used
            instead; if that is also unset, an explicitly-set ``QT_SCALE_FACTOR``
            is left untouched and the UI renders at its native size.
    """

    # Initialize exception handling
    pythontools.installExceptHook()

    # Set logging levels
    logging.getLogger('pyvisa').setLevel(logging.WARNING)

    # Apply UI scaling before the QApplication is created (must precede it to take effect).
    # Precedence: explicit `scale` arg > IMSWITCH_UI_SCALE env var > existing QT_SCALE_FACTOR.
    if scale is None:
        scale = os.environ.get('IMSWITCH_UI_SCALE')
    if scale is not None:
        try:
            scaleFactor = float(scale)
        except (TypeError, ValueError):
            initLogger('prepareApp').warning(f'Ignoring invalid UI scale {scale!r}')
        else:
            if scaleFactor > 0:
                os.environ['QT_SCALE_FACTOR'] = repr(scaleFactor)
            else:
                initLogger('prepareApp').warning(f'Ignoring non-positive UI scale {scaleFactor}')

    # Create app
    os.environ['IMSWITCH_FULL_APP'] = '1'  # Indicator that non-plugin version of ImSwitch is used
    os.environ['PYQTGRAPH_QT_LIB'] = 'PyQt5'  # Force Qt to use PyQt5
    os.environ['HDF5_USE_FILE_LOCKING'] = 'FALSE'  # Force HDF5 to not lock files
    os.environ["QT_AUTO_SCREEN_SCALE_FACTOR"] = "1"
    QtWidgets.QApplication.setAttribute(QtCore.Qt.AA_ShareOpenGLContexts)  # Fixes Napari issues
    QtWidgets.QApplication.setAttribute(QtCore.Qt.AA_DisableHighDpiScaling, True) # proper scaling on Mac?
    #QtWidgets.QApplication.setAttribute(QtCore.Qt.AA_UseHighDpiPixmaps, True)
    app = QtWidgets.QApplication([])
    if identity is None:
        from .model.launchmodes import IMSWITCH as identity
    applyApplicationIdentity(identity.appUserModelId)
    applyApplicationIcon(app, identity.iconName)
    applyApplicationStyle(app)
    # Combo-box lists as wide as their longest entry, in every panel.
    from .view.guitools.combo_popup import installComboPopupWidening
    installComboPopupWidening(app)
    return app


def shutdownModules(moduleMainControllers, logger=None):
    """ Shut the modules down in two phases.

    1. ``prepareShutdown()`` on every module that has one, in **reverse**
       creation order (imscripting is created last so that its API scope can
       see every other module; it must therefore stop first). This is where
       threads able to reach hardware are drained and the API gate closes.
    2. ``closeEvent()`` on every module in creation order, as before.

    Exceptions in either phase are logged and do not stop the others. """
    if logger is None:
        logger = initLogger('launchApp')
    controllers = list(moduleMainControllers)

    for controller in reversed(controllers):
        prepare = getattr(controller, 'prepareShutdown', None)
        if not callable(prepare):
            continue
        try:
            prepare()
        except Exception:
            logger.error(f'Error preparing shutdown of {type(controller).__name__}')
            logger.error(traceback.format_exc())

    for controller in controllers:
        try:
            controller.closeEvent()
        except Exception:
            logger.error(f'Error closing {type(controller).__name__}')
            logger.error(traceback.format_exc())


def launchApp(app, mainView, moduleMainControllers):
    """ Launches the app. The program will exit when the app is exited.

    If something asked for a restart while the app was running (see
    ``ostools.requestRestart``), the restart happens here rather than at the
    point of the request -- after the modules have shut down, so that hardware
    is left in a known state instead of whatever it happened to be doing. """

    logger = initLogger('launchApp')

    # Show app
    mainView.showMaximized()
    mainView.show()
    from .model import gui_diagnostics
    gui_diagnostics.armNativeCaptureOnceRunning()
    exitCode = app.exec_()

    # Clean up
    shutdownModules(moduleMainControllers, logger)

    restartModule = ostools.restartRequested()

    if not shutdownState.hardwareFinalizationAllowed():
        # A script thread is still alive: hardware managers were deliberately
        # not finalized (fail closed). Destroying that running QThread during
        # interpreter finalization would make Qt abort the process, so leave
        # without running finalizers at all.
        logger.error(
            'Exiting without finalizers because a script did not stop: '
            + '; '.join(shutdownState.reasons)
        )
        logging.shutdown()
        if restartModule is not None:
            # execv replaces this process image, which drops the stuck thread
            # just as _exit would -- the restart is no less safe than leaving.
            _restart(restartModule, logger)
        os._exit(exitCode or 1)

    if restartModule is not None:
        logger.info('Restarting ImSwitch')
        logging.shutdown()
        _restart(restartModule, logger)

    disownQtObjects(app, logger)

    # Exit
    sys.exit(exitCode)


def disownQtObjects(app, logger=None):
    """ Hand every Python-owned QObject that is still alive over to C++ so that
    nothing deletes it during interpreter finalization.

    PyQt5 registers an atexit hook that walks every live wrapper and calls the
    C++ destructor of each QObject Python still owns -- in hash order, i.e.
    effectively at random. After ``shutdownModules`` the remaining objects
    are the widget tree, pyqtgraph menus and graphics layouts, napari
    delegates, controllers and timers. Destroying those in random order
    segfaults the process (exit code 139) after an otherwise clean shutdown:
    a pyqtgraph ViewBoxMenu is destroyed after the combo boxes its widget
    actions re-parent, a QGraphicsScene is cleared after the layout items it
    owns, and so on. Three different native stacks were seen on origin/main.

    Transferring ownership to C++ (with no owner) makes PyQt5's hook, and
    sip's own dealloc, leave the C++ instances alone. They are reclaimed by
    the operating system when the process ends a moment later, which is
    exactly what happens to every C++-owned Qt object anyway. Hardware was
    already released by ``shutdownModules``; this only concerns Qt objects.
    The QApplication itself is left to PyQt5. """
    if logger is None:
        logger = initLogger('launchApp')
    try:
        gc.collect()
        count = 0
        for obj in gc.get_objects():
            if not isinstance(obj, QtCore.QObject) or obj is app:
                continue
            try:
                if sip.isdeleted(obj) or not sip.ispyowned(obj):
                    continue
                sip.transferto(obj, None)
            except Exception:
                continue
            count += 1
        logger.debug(f'Left {count} Qt objects to the OS instead of destroying them at exit')
    except Exception:
        logger.error('Could not hand Qt objects over to C++ before exit')
        logger.error(traceback.format_exc())


def _restart(module, logger):
    """ Re-exec, or -- if the interpreter cannot be exec'd -- say so and let the
    caller exit normally. A failed execv used to escape as an uncaught
    exception, so ImSwitch neither restarted nor exited cleanly. """
    try:
        ostools.restartSoftware(module)
    except OSError as err:
        logger.error(
            f'Could not restart ImSwitch ({err}); exiting instead. '
            f'Start it again by hand.'
        )


# Copyright (C) 2020-2021 ImSwitch developers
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
