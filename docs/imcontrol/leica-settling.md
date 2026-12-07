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

## Private command definitions

The shared public `LeicaDMIHardware.py` implements the stand and objective-Z
hardware, including the serialized request/reply transaction, response
validation, calibration, position limits and reconnection behavior. Both
managers still share one instance per RS232 manager.

Install the locally maintained `LeicaDMICommands_private.py` next to
`LeicaDMIHardware.py` in `imswitch/imcontrol/model/interfaces/`. The private
module contains a `COMMANDS` dictionary of semantic command names and string
format templates, and `EVENT_PREFIX` for unsolicited event frames. The
required keys and argument names are declared by `_COMMAND_FIELDS` in the
public hardware module. No executable hardware logic belongs in the private
file. It is intentionally ignored by Git and absent from clean public
checkouts. Build public distributions from clean checkouts: Git ignore rules
alone do not exclude local Python modules from package builds.

Migration from an older installation is a one-time replacement of the old
`LeicaDMIHardware_private.py` with the separately supplied private definitions
file. Back up the old file locally; it is no longer imported. Missing or
incomplete definitions leave the stand and Z hardware unavailable without
sending commands. New fixes to communication, calibration or hardware behavior
are now delivered by updating the public repository. Only additions or changes
to the command contract require an update to the private definitions.

The shared hardware tests use synthetic commands and exercise the real public
implementation, rather than importing the private file. Physical stand
validation is still required, especially for completion acknowledgements and
reconnection after a transport failure.
