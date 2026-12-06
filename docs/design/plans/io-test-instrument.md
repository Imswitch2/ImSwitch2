# I/O test instrument (NI-DAQ test panel)

Status: **Proposed** (2026-12-06). Not started. Target: after release 0.5.0,
as its own pull request. Requested by the maintainer; safety model agreed
(§5).

## 1. Goal

A debug tool for experts: see the inputs and outputs of the acquisition card
and drive or read any of them by hand, like the test panels of NI MAX, without
leaving ImSwitch (and without NI MAX fighting ImSwitch for the card).

- List the card's analog inputs and outputs, digital inputs and outputs, and
  counters, with what the setup uses each for.
- Set a static level on any output; generate a simple waveform on analog or
  digital outputs (at the user's own risk).
- Read any input once, or watch it as a live trace.

It is an **optional instrument**, not a standard panel: it appears only when
the setup lists it under `instruments`, and it never takes part in scans or
recordings.

## 2. What exists

- **Instruments** (`imswitch/imcontrol/model/managers/instruments/`,
  `InstrumentsManager`, `InstrumentsController`): setup section `instruments`,
  usually `transient`, with device lifecycle (connect, disconnect, Hardware
  status), reservations (`api.imcontrol.reserve(instruments=[...])`) and a
  read/settings/actions interface. API-only today; there is no instrument
  panel. Design: `transient-instruments-step-scans.md`.
- **`NidaqManager`**: static `setDigital` / `setAnalog`, finite input reads
  (`readInputTask`), `runContinuous` for digital signals, device enumeration
  (`configuredDeviceNames`, `detectedDeviceNames`), a busy contract
  (`describeBusy`, refusal while a scan holds the card), `resetDaq`, and the
  stop path that writes outputs to their off level (`_writeStoppedOutputs`).
- **Static outputs on other boards**: `TriggerScopeManager.setDigital` /
  `setAnalog`; the pulse generators (`PulseGeneratorManager`: Teensy, Pulse
  Streamer) have `setDigital` / `setAnalog` and capability flags
  (`n_digital_channels`, `supports_analog`).
- **`scanner-calibration-widget.md`** (proposed, P-0 = manual per-axis
  voltage entry) overlaps: its session restore snapshot and actuator
  reservation are the same problem. Build the two on one reservation and
  restore mechanism; decide at implementation time whether P-0 of that plan
  becomes a view of this instrument.

## 3. Design

### 3.1 A generic interface with capability flags

One small interface, implemented per board:

```
IOTestBackend
    channels() -> [IOChannel(id, kind, range, usedBy, offLevel)]
        kind: 'ao' | 'ai' | 'do' | 'di' | 'ctr'
        usedBy: the setup device that owns the line (laser, galvo, shutter,
                detector, clock), or None
    capabilities: {'static_out', 'waveform_out', 'analog_in', 'digital_in',
                   'counter_in'}
    setStatic(channelId, value)
    startWaveform(channelIds, spec)      # only with 'waveform_out'
    stopOutputs()                        # back to the off level
    read(channelIds, nSamples, rateHz)   # only with an input capability
```

| Board | static out | waveform out | analog in | digital in |
|---|---|---|---|---|
| NI-DAQ | yes | yes | yes | yes |
| TriggerScope | yes | no | no | no |
| Teensy / Pulse Streamer | yes | no (their own sequence format) | no | no |

TriggerScope and Teensy run fixed firmware programs; what they can output
beyond static levels is a sequence in their own format, which is a separate,
board-specific tool. Whether their firmware can report inputs has not been
checked in the firmware sources.

### 3.2 The instrument is a facade

`IOTestInstrumentManager` (an `InstrumentManager`) names the board it tests
(`managerProperties.board`: `nidaq`, a TriggerScope or a pulse generator name)
and talks to the manager that already owns the hardware. It never opens the
device a second time. For NI-DAQ the channel list comes from the driver
(`nidaqmx.system`), joined with the setup (`SetupInfo` lines of lasers,
positioners, detectors, clocks) for `usedBy`.

### 3.3 Panel

An instrument panel (the first one), opened from the Hardware status entry of
the instrument or **View → Add panel…**; not in the default layout.

- Channel table: id, kind, range, used by, current level (outputs: last
  written; inputs: last read).
- Outputs: static value field per row; waveform dialog (sine, square, ramp,
  DC; amplitude, offset, frequency, finite count or continuous).
- Inputs: tick rows to watch; one live trace plot, rate and window length.
- One **Stop outputs** button, always enabled while anything is driven.

Phases: **P-0** static out + single reads (NI-DAQ, TriggerScope, pulse
generators). **P-1** live input trace. **P-2** waveform out (NI-DAQ).
**P-3** counters.

## 4. Interlocks

- The instrument reserves the board while it drives or watches anything.
  A scan, recording arm, focus lock or any other holder is refused while the
  test instrument holds the card, with a message naming it; the test
  instrument is refused while any of them holds the card
  (`NidaqManager.describeBusy`).
- Stop outputs, closing the panel, disconnecting the instrument and ImSwitch
  shutdown put every output the instrument touched back to its off level
  (the same writes as the scan stop path; active-low lines high). Galvo and
  other positioner lines return to the value the positioner manager tracks,
  ramped within `vel_max` / `acc_max`.
- A session restore snapshot (as in `scanner-calibration-widget.md` rev. 2):
  the levels before the first write are restored, not assumed zero.

## 5. Safety model (agreed 2026-12-06)

Arbitrary output bypasses every device-level protection (laser range check,
scan voltage limits, safe-state writes), so:

1. **Lines the setup assigns to a device are locked by default.** They are
   shown with the device name and cannot be written until the user unlocks
   that line. Unlocking is explicit, per line, shows what the line drives,
   and lasts for the session only (never persisted, never in a setup mode).
2. **Voltage is limited to the channel's configured range** (`minVolt` /
   `maxVolt` of the owning device, or the instrument's own
   `managerProperties.limits` for unassigned channels), never the card's full
   range, unless the line is unlocked and the user raises the limit in the
   same dialog.
3. Inputs are never locked; reading is refused only while another holder owns
   the card.
4. No scripting API for unlocking in P-0..P-2. Reads and writes to unlocked,
   unassigned channels may be exported later.
5. Every write to an assigned line is logged at WARNING with line, value and
   device.

## 6. Open questions

- Does unlocking a laser line also require the laser's panel to be off, or
  does the instrument take the laser's lease?
- One instrument per board, or one instrument that lists all boards?
- Should the live trace be recordable (a small CSV), or is that scope creep?
- Relation to `scanner-calibration-widget.md` P-0 (merge or keep both).

## 7. Tests (no hardware)

Backend contract tests against the existing stand-in tasks of
`test_nidaq_stop_scan.py`; interlock tests both ways (scan refused while
driving, drive refused while scanning); lock and limit tests; restore on
stop, close and shutdown; panel smoke test with a fake backend.
