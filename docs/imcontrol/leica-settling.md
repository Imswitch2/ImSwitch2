# Leica DMI stand settling and Setup Modes

The Leica Stand widget's gear icon opens **Movement settling**. Changes take effect
for the next move, without restarting ImSwitch. These settings are stored per
hardware setup in the user's `leica_stand_settling.json` and are **not** part of
Setup Mode snapshots.

- **Fixed delay only** (default 800 ms, runtime configurable): restores
  fluorescence illumination after the configured delay. Earlier experimental
  cube-readback settling has been removed following hardware timeouts and
  interference with shared Leica replies. Stored readback preferences are
  migrated on load to their previous fixed-delay value.

Rapid cube/mode/port changes cancel prior pending shutter reopen operations.
If the driver can report current shutter state, a manually closed shutter is
preserved during cube/port changes. Without shutter readback, the controller
can only use its last known illumination intent, not external changes.

## Setup Mode granularity

**Leica Stand → All settings** remains available for existing presets.
Two additional selectable semantic controls are available:

- **Stand mode** — `FLUO` or `CS`. Mode transitions retain Leica's original
  physical side effects (cube selection; `CS` normalizes the port to Left).
- **Fluorescence cube + port** — an inseparable pair. Applying it requires
  the current stand mode to be `FLUO`; otherwise it reports a hard failure.
  A preset may declare `Requires → Imaging path → LED` to establish FLUO first.

For example: `Imaging path → LED` controls Stand mode = FLUO, while
`Observation plane → Intermediate` controls Fluorescence cube + port and
requires `Imaging path → LED`. This avoids saving a redundant whole-stand
snapshot in both groups.

## Hardware validation

Verify the configurable fixed delay for cube switches, manual shutter-off
behavior, reconnects, and CS/FLUO transitions on physical hardware. Choose a
longer delay if the shutter still closes after a movement.
