"""View > Layouts for any main window: save, switch, delete named layouts.

One implementation for ImControl and ImProcess. ``view`` is the main view; it
provides ``setNamedLayouts(names)``, ``askLayoutName(message)``,
``askToReplaceLayout(name)``, ``askLayoutToDelete(names)`` and
``showStatusLine(text, error=False)``. The state saved and restored is
``getState()``/``setState(state)`` -- the view's ``getLayoutState`` and
``setLayoutState`` unless given. ``setup`` is the key the layouts are kept
under (:func:`~imswitch.imcommon.model.named_layouts.setupKey`); ``path`` the
layouts file (ImControl's by default). Layouts are passive: nothing here
touches hardware.
"""
from __future__ import annotations

from imswitch.imcommon.model import named_layouts


def refresh(view, setup, path=None):
    view.setNamedLayouts(named_layouts.listLayouts(setup, path))


def saveAs(view, setup, logger, path=None, getState=None):
    """Keep the present arrangement under a name the user chooses (replacing
    a layout of that name when they agree)."""
    message = ''
    while True:
        name = view.askLayoutName(message)
        if name is None:
            return None
        try:
            name = named_layouts.checkedName(name)
        except ValueError as e:
            message = str(e)
            continue
        if name in named_layouts.listLayouts(setup, path) and not view.askToReplaceLayout(name):
            message = ''
            continue
        break
    kept = []
    state = (getState or view.getLayoutState)()
    try:
        named_layouts.saveLayout(setup, name, state, path=path, onKeptUnreadable=kept.append)
    except (OSError, ValueError, TypeError) as e:
        logger.error(f'Could not save the layout {name!r}: {e}', exc_info=True)
        view.showStatusLine(f'Could not save the layout “{name}”: {e}', error=True)
        return None
    logger.info(f'Layout {name!r} saved for {setup}')
    refresh(view, setup, path)
    if kept:
        logger.warning(f'The layouts file could not be read; kept as {kept[0]}')
        view.showStatusLine(
            f'Layout “{name}” saved. The old layouts file could not be read and was kept '
            f'as {kept[0]}; the layouts in it are not in the menu.', error=True)
        return name
    view.showStatusLine(f'Layout “{name}” saved.')
    return name


def switch(view, setup, name, path=None, setState=None):
    """Arrange the panels as the saved layout ``name`` has them; False when
    it could not be read."""
    state = named_layouts.loadLayout(setup, name, path)
    if state is None:
        refresh(view, setup, path)
        view.showStatusLine(f'The layout “{name}” could not be read.', error=True)
        return False
    (setState or view.setLayoutState)(state)
    return True


def delete(view, setup, logger, path=None):
    names = named_layouts.listLayouts(setup, path)
    if not names:
        return None
    name = view.askLayoutToDelete(names)
    if name is None:
        return None
    try:
        named_layouts.deleteLayout(setup, name, path)
    except OSError as e:
        logger.error(f'Could not delete the layout {name!r}: {e}', exc_info=True)
        view.showStatusLine(f'Could not delete the layout “{name}”: {e}', error=True)
        return None
    refresh(view, setup, path)
    view.showStatusLine(f'Layout “{name}” deleted.')
    return name
