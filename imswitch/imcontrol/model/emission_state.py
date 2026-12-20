"""What the menu bar's emission indicator says (Qt-free).

It follows the shared attributes the Laser panel's controller writes,
``('Laser', <name>, 'Enabled')``: the panel, presets, scripts. It is the
commanded state, not a reading from the hardware, and it is incomplete in
two known ways, which it shows instead of hiding:

* A scan switches its lasers through the managers without publishing
  ``Enabled`` (and the separated power mode publishes ``False`` for them just
  before arming), so while a scan runs the indicator says so, in amber,
  whatever ``Enabled`` says.
* A laser that has published no ``Enabled`` yet (its start-up switch-off
  failed, or no Laser panel is built) is *unknown*, never "off".

"Lasers off" therefore means: no scan is running and every laser of the
setup has published ``Enabled = False``.
"""

LASER_CATEGORY = 'Laser'
ENABLED_ATTR = 'Enabled'

OFF, ON, UNKNOWN, SCAN = 'off', 'on', 'unknown', 'scan'


class EmissionState:
    """``lasers`` is ``[(name, colourHex or None), ...]`` in setup order."""

    def __init__(self, lasers=()):
        self._order = [name for name, _ in lasers]
        self._colours = {name: colour for name, colour in lasers}
        self._enabled = {name: None for name in self._order}  # None = unknown
        self._scanRunning = False

    # -- inputs -------------------------------------------------------------

    def update(self, key, value):
        """Take one shared-attribute change; return whether the display
        changes."""
        if not (isinstance(key, tuple) and len(key) == 3):
            return False
        category, name, attr = key
        if category != LASER_CATEGORY or attr != ENABLED_ATTR:
            return False
        if name not in self._enabled:
            self._order.append(name)
            self._enabled[name] = None
        new = bool(value)
        if self._enabled[name] is new:
            return False
        self._enabled[name] = new
        return True

    def load(self, attributes):
        changed = False
        for key, value in attributes.items():
            changed = self.update(key, value) or changed
        return changed

    def setScanRunning(self, running):
        running = bool(running)
        if running == self._scanRunning:
            return False
        self._scanRunning = running
        return True

    # -- outputs ------------------------------------------------------------

    def onLasers(self):
        return [(n, self._colours.get(n)) for n in self._order if self._enabled[n] is True]

    def unknownLasers(self):
        return [(n, self._colours.get(n)) for n in self._order if self._enabled[n] is None]

    def scanRunning(self):
        return self._scanRunning

    def kind(self):
        if self._scanRunning:
            return SCAN
        if self.onLasers():
            return ON
        if self.unknownLasers():
            return UNKNOWN
        return OFF

    def summary(self):
        """The short line shown (the menu bar corner has little room)."""
        on = [n for n, _ in self.onLasers()]
        unknown = [n for n, _ in self.unknownLasers()]
        kind = self.kind()
        if kind == SCAN:
            return 'Scan running'
        if kind == ON:
            return (('Laser on: ' if len(on) == 1 else 'Lasers on: ') + ', '.join(on)
                    + (' (+ unknown)' if unknown else ''))
        if kind == UNKNOWN:
            return 'Laser state unknown: ' + ', '.join(unknown)
        return 'Lasers off'

    def details(self):
        """The full sentence, for the tooltip and screen readers."""
        on = [n for n, _ in self.onLasers()]
        unknown = [n for n, _ in self.unknownLasers()]
        parts = []
        if self._scanRunning:
            parts.append('A scan is running: it switches its own lasers, which '
                         'are not listed here.')
        if on:
            parts.append('Switched on: ' + ', '.join(on) + '.')
        if unknown:
            parts.append('No state reported yet: ' + ', '.join(unknown) + '.')
        if not parts:
            parts.append('Every laser of the setup reports off.')
        return ' '.join(parts)


__all__ = ['EmissionState', 'LASER_CATEGORY', 'ENABLED_ATTR', 'OFF', 'ON', 'UNKNOWN', 'SCAN']
