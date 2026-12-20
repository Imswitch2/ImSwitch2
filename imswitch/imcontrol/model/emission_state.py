"""Which lasers the software has switched on (Qt-free).

The main window's emission indicator shows this. It follows the shared
attributes the Laser panel's controller writes, ``('Laser', <name>,
'Enabled')``, so it covers every way a laser is switched: the panel, a
script, a preset, a scan that arms a laser, and a refused switch that the
controller puts back. It is the commanded state, not a reading from the
hardware.
"""

LASER_CATEGORY = 'Laser'
ENABLED_ATTR = 'Enabled'


class EmissionState:
    """The commanded on/off state of each laser of a setup.

    ``lasers`` is ``[(name, colourHex), ...]`` in setup order; that order is
    the order of :meth:`onLasers`. Lasers not listed are still followed (a
    device added later), after the listed ones.
    """

    def __init__(self, lasers=()):
        self._order = [name for name, _ in lasers]
        self._colours = dict(lasers)
        self._on = {}

    def update(self, key, value):
        """Take one shared-attribute change; return whether the set of
        lasers that are on changed."""
        if not (isinstance(key, tuple) and len(key) == 3):
            return False
        category, name, attr = key
        if category != LASER_CATEGORY or attr != ENABLED_ATTR:
            return False
        on = bool(value)
        if self._on.get(name, False) == on:
            self._on[name] = on
            return False
        self._on[name] = on
        if name not in self._order:
            self._order.append(name)
        return True

    def load(self, attributes):
        """Take every laser of a ``{key: value}`` snapshot; return whether
        anything changed."""
        changed = False
        for key, value in attributes.items():
            changed = self.update(key, value) or changed
        return changed

    def onLasers(self):
        """``[(name, colourHex or None), ...]`` of the lasers that are on."""
        return [(name, self._colours.get(name)) for name in self._order
                if self._on.get(name, False)]

    def summary(self):
        """One line for the indicator."""
        on = [name for name, _ in self.onLasers()]
        if not on:
            return 'Lasers off'
        if len(on) <= 3:
            return 'On: ' + ', '.join(on)
        return f'{len(on)} lasers on'


__all__ = ['EmissionState', 'LASER_CATEGORY', 'ENABLED_ATTR']
