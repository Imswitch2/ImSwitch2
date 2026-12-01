# useq-schema acquisitions and OME writers

Status: DRAFT rev 2, 2026-11-30, nothing implemented. Rev 1 had one independent
review the same day (code fact check + design critique); §8 lists what it changed.
Branch: `feat/useq-schema` (worktree `../Imswitch2-useq`, off origin/main
7ee07fab7), one branch for the whole effort.
Scope asked by Lenny (2026-11-30): "I would want to follow that standard if
possible", check whether pymmcore-plus's OME writers are better than ours, and
look at the upcoming smart-microscopy standard.

## 1. Goal

In priority order:

1. **ImSwitch2 speaks useq-schema.** An ImSwitch2 rig executes any
   `Iterable[useq.MDAEvent]`, including a queue that is fed while the run is
   going. That is the contract useq-schema sets for control software
   ("Downstream libraries that aim to support useq-schema should support driving
   hardware based on an `Iterable[MDAEvent]`"). ImSwitch2's own camera
   acquisitions (time-lapse, positions, tiles, channels, z) can also be saved
   and loaded as an `MDASequence`.
2. **External smart-microscopy drivers can run an ImSwitch2 rig** without
   Micro-Manager in between. faro (Pertz lab, §3.4) is the first concrete
   client because its whole microscope contract is `run_mda(event_iter)` plus a
   frame callback.
3. **Recordings made this way are plain OME-Zarr / OME-TIFF** that pymmcore-plus
   users' tools open without ImSwitch2 code. ome-writers is used where it
   measurably earns its place (§4.5), not wholesale.

Non-goals: replacing ImSwitch2's scan engines, the Recording widget's HDF5
path or the Qt GUI; turning every module's internal model into useq in one go;
Bluesky.

## 2. What was decided before this document

- 2026-10-03, Micro-Manager comparison essay: proposed "useq-schema/OME
  alignment" as common ground with pymmcore-plus.
- 2026-10-10, open-source survey: pymmcore-plus "absolutely yes"; useq-schema
  noted "for interchange".
- 2026-10-17, smart-microscopy literature review: found the Hinderling et al.
  roadmap paper (§3.3).
- 2026-10-24, Micro-Manager bridge plan: useq-schema explicitly out of scope;
  listed as a stretch (interchange, an ImSwitch2 MDA engine, reverse bridge).
- 2026-11-12, acquisition-backbone review: "an acquisition is a chain of
  signals, not a plan". Recommended describing acquisitions as data (useq-schema
  extended for scans) executed by one Qt-free executor that owns the leases, the
  scan coordinator and the writer, publishes a run record, and talks to the GUI
  through one Qt bridge. useq-schema chosen over Bluesky as the first step.
- History: upstream ImSwitch added `useq-schema` to setup.cfg in Jan 2022
  (402fdba39) and removed the functionality in Nov 2022 (db8f39b4c). The
  `useqEvents` signal group left in `CommunicationChannel.py` is that leftover.

## 3. Facts (verified 2026-11-30 unless marked)

### 3.1 useq-schema

| Fact | Value | Source |
|---|---|---|
| Release | 0.9.2, 2026-04-01, BSD-3, latest on PyPI | PyPI JSON |
| Python | released wheels: `>=3.10` (0.8.2 onward); their unreleased main says `>=3.11` | PyPI JSON; GitHub pyproject |
| Installs into the ImSwitch2 env | yes: py 3.10.20, numpy 2.2.6, pydantic 2.13.4, zarr 2.18.3; adds shapely only | `pip install --dry-run` in `envs/Imswitch2` |
| Axes | `Axis` = t, p, g, c, z only. `axis_order="tpgczs"` raises `ValidationError` | probe |
| Plans | grid: rows/columns, width/height, from edges, from polygon, random points, well plate; z: range-around, top-bottom, above-below, relative, absolute; time: interval/loops/duration, multi-phase; per-position sub-sequences (`Position.sequence`) | probe (`useq` exports) |
| Event fields | `index, channel, exposure, min_start_time, pos_name, x_pos, y_pos, z_pos, slm_image, sequence, properties, roi, metadata, action, keep_shutter_open, reset_event_timer` | probe |
| Actions | `AcquireImage`, `HardwareAutofocus`, `CustomAction(name, data)` (data must be JSON-serialisable) | probe, docs |
| Serialisation | pydantic: YAML/JSON round trip; `MDASequence.model_json_schema()` gives a JSON Schema (33 `$defs`) | probe |
| Scan concepts | none: no waveform, line, dwell, trigger or hardware-sequencing field | docs |
| Engine | schema only; pymmcore-plus is the reference engine | docs |

### 3.2 ome-writers

| Fact | Value | Source |
|---|---|---|
| Release | 0.3.2, 2026-04-13, BSD-3, "Development Status :: 4 - Beta", Talley Lambert; breaking refactors in 0.1-0.3 | PyPI, releases |
| Python | base `>=3.10`; tensorstore and zarrs extras need 3.11; acquire-zarr 0.11.0 and tifffile extras resolve on 3.10 | PyPI JSON, dry run |
| **zarr floor** | zarr 3.0-3.1 need Python ≥ 3.11, zarr ≥ 3.2.0 needs ≥ 3.12. On Python 3.10 pip resolves zarr 2.18 | PyPI JSON |
| **Readable from the ImSwitch2 env?** | **No.** zarr 2.18.3 (py 3.10.20) cannot open an ome-writers store: `open_group` raises `GroupNotFoundError`. The same holds for anything pymmcore-plus or faro write | probe |
| pymmcore-plus | 0.18.1 depends on `ome-writers[tensorstore]>=0.3.2` | bridge plan §3, redSTED install log 2026-11-03 |
| Formats | OME-Zarr (NGFF 0.5, Zarr v3 only), OME-TIFF (tifffile + ome-types), in-memory "scratch". **No HDF5.** No pyramids yet | docs, probe |
| Layout | ≤5-D: one image at the root, array path `0`, `dimension_names` set. Positions or >5 non-position dims: bioformats2raw-style root, one image per position. Plates: HCS layout | docs, probe |
| Shape rules | fixed frame shape; only the FIRST dimension may be unbounded; jagged sequences, mixed camera sizes and event-driven layouts are explicit non-goals ("flat F axis + frame metadata" is the advice) | docs |
| Per-frame metadata | `append(frame, frame_metadata={delta_t, exposure_time, position_x/y/z, ...})`. Zarr: one list in the ROOT `zarr.json` under `ome_writers.frame_metadata`, written at close. TIFF: OME `Plane` DeltaT/ExposureTime | probe |
| useq bridge | `useq_to_acquisition_settings(seq, image_width, image_height, *, units, pixel_size_um, chunk_shapes, shard_shapes)`. Grid tiles flatten into the position axis (2 positions × 1×2 grid → `p`=4). A channel with `do_stack=False` or per-position sub-sequences of different shape raise `NotImplementedError`; `append()` takes a 2-D frame at the implicit next index | probe, `ome_writers/_useq.py` |

Probe results (scratch venv, Python 3.12, macOS arm64; script names below are in the
session scratchpad and are not part of the repo):

| Probe | Result |
|---|---|
| Append from a worker thread (not the creating thread) | works on tensorstore, acquire-zarr, zarr-python |
| Wrong-shaped frame | **accepted by `append()`**, fails only at `close()` (tensorstore `ValueError` from finalize). The caller must check the shape itself |
| Process killed without `close()` | Zarr: all 20 frames readable on every backend, but **all per-frame metadata lost** (written at close). OME-TIFF: 1 of 20 pages readable |
| OME-TIFF | BigTIFF, `is_ome`, `PhysicalSizeX/Y`, per-plane `DeltaT` and `ExposureTime` written |
| Our current layout under `yaozarrs.validate_zarr_store` | detector group with `ome` 0.5 attrs + `data` array: valid on Zarr v2 and v3 (missing `dimension_names` warns). The root group is not an OME image (expected; readers open the detector group) |

Throughput on the laptop (200 frames 2048×2048 uint16, uncompressed, local SSD
through the page cache; medians of 3; **indicative only, the rig decides**):

| Writer | fps | GB/s |
|---|---|---|
| ImSwitch2 pattern: zarr-python 3, `(1,H,W)` chunks, resize per frame | 160 | 1.34 |
| ImSwitch2 pattern: plain BigTIFF stream | 121 | 1.01 |
| ome-writers tensorstore, chunk = 1 frame | 124-291 (two runs) | 1.0-2.4 |
| ome-writers acquire-zarr, chunk = 1 frame | 86-240 | 0.7-2.0 |
| ome-writers zarr-python, chunk = 1 frame | 84 | 0.70 |
| ome-writers OME-TIFF | 106 | 0.89 |
| ome-writers tensorstore, **shard = 16 frames** | **9-19** | 0.08-0.16 |
| ome-writers acquire-zarr, shard = 16 frames | 72-100 | 0.6-0.8 |

Reading: on this machine our own write path is not the bottleneck, and
ome-writers is not a speed win by itself. Sharding (the real fix for the
file-count problem our flat chunk keys work around) is pathologically slow on
the tensorstore backend at this frame size and usable on acquire-zarr. That
needs a rig measurement and probably an upstream report.

### 3.3 The smart-microscopy "standard"

- There is **no named, versioned specification yet.** The Euro-BioImaging Smart
  Microscopy Working Group (smartmicroscopy.github.io) says "we are working to
  establish such a standard specification". No draft repo is public.
- The reference paper is Hinderling et al., "Smart microscopy: current
  implementations and a roadmap for interoperability", *Methods in Microscopy*
  3(1):71-91, Feb 2026, doi 10.1515/mim-2025-0029 (preprint bioRxiv
  10.1101/2025.08.18.670881). Its roadmap is event-based standardisation:
  hardware-independent acquisition events in useq-schema, data in OME-Zarr.
  Co-authors include Talley Lambert and Benedict Diederich (openUC2).
- Companion review: Rates, Passmore, Norlin, Kapitein, "Smart microscopy:
  adaptive microscope control to improve the way we see life", *npj Imaging*
  4:14 (2026).
- Michael Abanto (head of the DBM microscopy core facility, University of
  Basel) is not an author on either paper and not on the working group's pages.
  If Lenny has a different paper in mind, §7 Q1.
- The working group's implementations table lists openUC2's ImSwitch, not
  ImSwitch2.

**Consequence for this plan:** the useq `Iterable[MDAEvent]` contract plus
OME-Zarr output is the conformance target until the working group publishes a
specification. Nothing here should be built so that it conflicts with that
target.

### 3.4 faro (pertzlab/faro, formerly rtm-pymmcore)

- MIT, version 1.1.0 (commit 2026-11-30), **Python `>=3.12`**, depends on
  `pymmcore-plus>=0.17.3`, `napari[PyQt6]`, `ome-writers`, `zarr>=3`. Install from
  git; PyPI status unverified.
- Microscope contract (`faro/microscope/base.py`, plain class, no ABC):
  `init_scope()`, `run_mda(event_iter: Iterator[MDAEvent]) -> Thread`,
  `connect_frame(callback(img, event))`, `disconnect_frame(...)`,
  `cancel_mda()`; optional `connect_sequence_canceled`, `resolve_group`,
  `resolve_power(channel) -> (device, property, power) | None`,
  `validate_hardware(events)`, `dmd` (stimulation masks travel as
  `MDAEvent.slm_image`).
- Every concrete backend is a `PyMMCoreMicroscope`; frame callbacks must run on
  the engine thread (it refuses the Qt signal backend); a proxy backend over
  pymmcore-remote exists.
- **Consequence:** faro cannot run inside the ImSwitch2 process (PyQt6 vs
  PyQt5, Python 3.12). The integration is an `ImSwitch2Microscope` backend on
  the faro side that talks to an ImSwitch2 process over a remote API (§4.6).

### 3.5 ImSwitch2 recording path today (origin/main 7ee07fab7)

Code survey, `RecordingManager.py` = RM. These are the contracts any new writer
meets or the readers break.

- **Storer contract** (RM:335-650): `snap`, `openStream(...,
  singleMultiDetectorFile, singleLapseFile, saveMode)`, `writeFrames(det,
  frames)` (dataset created lazily on the first call, because **the frame shape
  is not known at open**: it comes from the first frames, and scan-driven frames
  can be rank ≥ 3), `finalizeStream`, `streamPayloadInfo`, `abortStream`, plus
  duck-typed `writeFrameAuxiliary` and `noteDiscardedFrames`. Storers are
  injectable (`RecordingManager(..., storerMap=...)`, RM:2214).
- **Writer thread** (RM:3351-4006): one `threading.Thread` owns all storer I/O,
  queue bounded by bytes (`writerQueueMB`, memory-budgets.md), batches flush at
  `WRITE_BATCH_FRAMES` = 32 or after `WRITE_FLUSH_MAX_LATENCY_S` = 0.5 s. Each
  flush is a resize + append of a variable number of frames.
- **Live-reader lifecycle:** after every batch the Zarr array gets
  `recording:frames_committed`; `writing` flips at finalize; HDF5 uses SWMR and
  sibling `frames_committed` / `stream_complete` datasets.
  acquisition-layout-contract.md §3.4 forbids adding another liveness flag and
  §5.3 requires the decoded layout to be equal across HDF5, batch Zarr, live Zarr
  and OME-TIFF.
- **Layout:** `[scan{N}/]<det>/data` + `<det>/metadata/<Category>`; several
  detectors can share one file; single-lapse files reopen the store and add a
  `scan{N}` group per timepoint. The array is deliberately named `data`, not
  `0` (recording_ome_standardization_plan.md §5b). The generic NGFF resolver
  (`image_sources.resolve_image`, used by DataObj and ZarrLiveSource) already
  accepts `0`; the hard-coded `data` readers are ZarrLapseSource, every HDF5
  source, lapse_source `_group_detectors`, tile_mosaic, the RAM/HDF5 consumers
  and the tutorial scripts.
- **Modes:** SpecFrames, ScanOnce, ScanLapse and CameraLapse know their frame
  count before open (it reaches the storer only as `recording:planned_frames`);
  SpecTime and UntilStop do not. Every lapse timepoint is its own
  open/finalize session.
- **No per-frame timestamps or stage read-backs in recordings.** The only
  per-frame rows are auxiliary streams (`writeFrameAuxiliary`, used by the
  trajectory detectors' `measurements`). Stage positions are a start snapshot (`Positioner:*`), tile snaps carry
  `stage_position_um`, and scan positions are derived from
  `AcquisitionLayout:json` (commanded, not read back). `build_ome_xml` can
  already write per-plane `DeltaT`; only ImProcess results use it.
- **HDF5 is the default format** and the only one with SWMR live reading and
  RAM mode.
- **Bug found in passing (pre-existing, by code reading, not reproduced):**
  `ZarrStorer.abortStream` (RM:1143) `rmtree`s every destination, including a
  single-lapse store that already holds earlier timepoints. `HDF5Storer` keeps
  such files (RM:1813). It fires on a user abort and on **any writer failure**
  (RM:3734 → RM:3420) or finish timeout, so a disk error at timepoint k deletes
  timepoints 0..k-1. Only the HDF5 path is tested
  (test_acquisition_layout_recording_seam.py:611). Fix belongs on its own branch
  off main, not here.

What this means for ome-writers: its "frame shape fixed at open", "metadata
at close", "one stream per camera", "array `0`" and "no HDF5" rules collide
with the live-reader barrier, lazy shape discovery, shared multi-detector
files, single-lapse reopen and the HDF5 default. Swapping it in as a
`Storer` would break the layout contract for every existing mode.

### 3.6 ImSwitch2 acquisition side today (origin/main 7ee07fab7)

What an engine executing `MDAEvent`s would call, and where it does not fit:

- **No common exposure API.** Hamamatsu `'Set exposure time'` in s, Photometrics
  `'Set exposure time'` in ms, TIS/PiCam/AV `'exposure'` in ms, ThorCamTSI
  `'Exposure'` in µs. `RecordingManager` already resolves exposure names and
  units for its own metadata (`_parameter_seconds`,
  `_declaredFrameIntervalSeconds`, RM:3200-3238). `SettingsController
  .setDetectorParameterExact` is not an API export and rewrites the Settings
  widget, so it is GUI-thread only.
- **Positioners have no settle contract and no common frame.** `move` /
  `setPosition` "return the new position"; some block, some return after the
  serial command; only PI has `isMovementFinished`. `PIStageManager.setPosition`
  takes mm while `move` takes µm. Tiling moves relatively because a manager's
  tracked origin need not match the stage frame (Marzhauser).
  `measurement/adapters.py` audits only `MockPositionerManager` for automated
  runs. useq positions are absolute µm.
- **No "channel" that matches useq `Channel{group, config}`.** Nearest: setup
  modes (`loadSetupMode` is the export; `applySetupMode` is not exported),
  untyped `laserPresets`, and the unmerged illumination-channel model (behind
  `serviceArming=False`).
- **Threading.** Lasers are switched through the widget, i.e. on the GUI thread.
  `@APIExport(runOnUIThread=True)` called through the API object blocks the worker
  until the GUI thread ran it, has **no deadline**, and honours the calling
  thread's current cancel token. Tiling already calls positioner and detector
  managers directly from its worker.
- **Exclusivity.** `AcquisitionGate` only separates acquisitions from device
  maintenance; tickets do not exclude each other, and Tiling, Autofocus and
  Timelapse do not admit at all. Reservations (`ResourceRegistry`) guard laser
  and positioner setters with an `owner=` token, but the API exports pass none,
  and detectors are not reservable.
- **Frames.** WORKFLOW leases are not polled into the display, so nothing drains
  a WORKFLOW-only camera between events. `grab_fresh_frame` waits for 2 frames
  past a boundary with a literal 5.0 s timeout and silently returns the latest
  buffered frame (`was_fresh=False`) on timeout; its default consumer kind is
  DISPLAY, which is wrong for scan detectors whose RAW output is the measurement.
- **Focus.** `waitForFocusReacquired` returns True at once when no lock is wanted,
  when no focus lock exists, and on any exception. Software autofocus has no
  completion handle.
- **Scans.** `WorkflowFacadeController.runScan(source)` returns a `ScanRunHandle`
  but runs whatever the Scan widget currently shows; settings have to be applied
  first (`setScanParameters`). In separated power mode, laser edits raise while
  a scan runs.
- **Remote.** `ImSwitchServer` (off by default) **exposes nothing usable over
  Pyro5**: every wrapper is assigned to the same `self.func` instance attribute
  and no class member is exposed. REST GET routes exist on port+1000, but as
  `async` wrappers around blocking, GUI-marshalled calls; ndarrays travel as
  same-host shared memory; no auth. Already flagged in
  `docs/design/audit-2026-06/13-remote-server-api.md`.
- **Worker-thread precedents** to copy: `MeasurementRunner` (reserve devices,
  per-command deadlines, quarantine on timeout, per-point journal); Timelapse's
  worker, `CadenceClock` and `_callOnGui` (origin/feat/timelapse);
  `SchedulerEngine` + `Executor` (feat/jit-target-scheduler).
- **Branch state:** Timelapse, N-position switches and the Micro-Manager bridge
  are on origin/dev, not main; `StageFrame` only on the smart-microscopy
  branches; the dead `useqEvents` signals are deleted on `chore/codebase-cleanup`
  9b1f1173a (not merged). This branch is cut from main.

## 4. Design

### 4.1 What "following useq-schema" means here

| Level | ImSwitch2 can… | Phase |
|---|---|---|
| U0 Describe | save and load its camera-type acquisitions (tiling grids, camera lapses, later the Timelapse module) as `MDASequence` YAML/JSON, with an explicit list of anything that does not convert | P1 |
| U1 Execute | run any `Iterable[MDAEvent]` on its own hardware, finite or queue-fed, with useq's ordering, timing, `keep_shutter_open` and cancel semantics | P2-P4 |
| U2 Be driven | accept events from another process and stream frames back; a faro backend proves it | P5 |
| U3 Drive itself | ImSwitch2's own smart modules emit `MDAEvent`s into the same runner | P6 |

U1 with queue feeding is the conformance target from §3.3.

### 4.2 Event → ImSwitch2 mapping

What the hardware does not declare comes from a new optional setup section
`useq`. Every `useq.*` number is a required key with **no default**, or is
derived as stated; nothing is guessed.

| useq | ImSwitch2 | Rule |
|---|---|---|
| `channel.config` (+`group`) | `useq.channels[<config>]`: lasers `{name: value}` in each laser's own units, switch states, per-laser `illuminationSettleMs`, optional detector subset | Unknown config → refused (§4.4 validation). Moves to the illumination-channel model when that merges (§7 Q4) |
| `exposure` / `channel.exposure` (ms) | the detector's exposure parameter, resolved with RM's existing name/unit resolver (or a manager-declared capability), set on the worker; the applied ("real") value is read back and recorded | Unresolvable → refused |
| `x_pos`, `y_pos`, `z_pos` (absolute µm) | `useq.stage.xy` / `useq.stage.z` = positioner + axes, absolute move with the run's owner token | Positioner must be declared `absoluteFrame: true`; PI's mm `setPosition` is fixed in the manager first (§3.6, own branch), not worked around. Raw events are always absolute; relative plans exist only inside an `MDASequence` and are resolved there |
| settle after a move | `useq.stage.*.settleMs`, required for every positioner (explicit 0 allowed); `isMovementFinished` used where it exists; read-back compared to target within `useq.stage.*.toleranceUm` | The run record marks whether a position is a read-back or only the commanded value |
| `AcquireImage` | per detector: frame that provably started after the last hardware change. Frames needed = 2 for global-reset readout, derived from the readout-mode capability otherwise; timeout derived from the declared frame interval | `was_fresh=False` → event failure, never a silent stale frame. RAW consumer for scan detectors |
| `min_start_time`, `reset_event_timer` | useq semantics: due time relative to sequence start or the last `reset_event_timer`; an overdue event starts immediately; lateness recorded as slip | Not `CadenceClock` (that anchors to the previous start); `CadenceClock` stays for ImSwitch2's own Timelapse |
| `keep_shutter_open` | lasers stay on into the next event; otherwise off between events. (`keep_shutter_open_across` is a sequence field, already resolved into events by useq) | An idle timeout (`useq.safety.idleOffS`) switches lasers off when the queue stays empty |
| `HardwareAutofocus` | FocusLockController directly: lock must be configured and engaged; apply `autofocus_motor_offset`; retry up to `max_retries`; success only when the lock reports locked; wait bounded by `useq.autofocus.timeoutS` | Not `waitForFocusReacquired` (returns True when there is no lock). Software autofocus unsupported |
| `properties` `[(device, prop, value)]` | `useq.properties` whitelist mapping each pair to one manager call | Unmapped → refused |
| `roi` | detector ROI on the worker | Refused at binning ≠ 1 until the ROI/binning double-multiply bug is fixed. A shape change opens a new writer stream (§4.5) |
| `slm_image` | — | Refused in this plan |
| `CustomAction("imswitch.scan", data)` | §4.3 | — |
| `CustomAction("imswitch.setupMode", {"name"})` | `loadSetupMode` / an exported `applySetupMode` returning `ApplyOutcome` | Envelope re-validated afterwards |
| `metadata`, `pos_name`, `index` | run record + per-frame metadata | — |

Hardware-sequenced runs (pymmcore-plus merging consecutive events into one
triggered sequence) are out of scope; in ImSwitch2 that is the scan engines'
and TriggerScope's job.

### 4.3 Scans in a useq world

useq has no scan axis and no custom axes (`tpgczs` is refused). A confocal or
STED frame is **one event**: `CustomAction("imswitch.scan", data={"source": ...,
"parameters": {...}, "detectors": [...]})`. The action carries its own scan
settings and participant list, because `runScan` otherwise runs whatever the
Scan widget shows. The runner applies and verifies the settings under its
reservation, opens RAW consumers before the scan starts, runs it, waits on the
`ScanRunHandle`, and hands each detector's assembled frame to the sinks. Lasers
are never toggled across a scan event (separated power mode refuses edits mid-scan
and uses the SCAN power context). Scan-internal dimensions stay inside the
frame; a z-stack via useq `z_plan` moves the stage per event instead. Asking
useq-schema for a scan action or custom axes is a P6 conversation, not a
dependency.

### 4.4 Runner architecture (Qt-free)

```
imswitch/imcontrol/model/useq/
  setup.py      UseqSetup parsed from the setup file's "useq" section
  envelope.py   declared run envelope + per-event check
  rig.py        RigPort protocol + ImSwitchRigPort (managers on the worker, owner
                token, one batched GUI sync per event) + MockRigPort
  runner.py     UseqRunner: worker thread, Iterable[MDAEvent] or queue, own
                CancelToken + watchdog, run record, frame callbacks (img, event)
  sinks.py      FrameSink protocol, OmeWritersSink, CallbackSink (own writer thread)
  interop.py    MDASequence <-> Tiling / camera-lapse / Timelapse settings
controller/controllers/UseqController.py   API exports
```

- **Hardware on the worker, GUI as a mirror.** The RigPort calls managers
  directly with the run's reservation token (the Tiling precedent) and sends one
  batched `_callOnGui`-style update per event so widgets and shared attributes
  follow. This avoids per-laser GUI round trips and the API wrapper's missing
  deadline.
- **Exclusivity.** The run holds an exclusive `AcquisitionGate` ticket (new
  mode); its own scans are admitted as children. Recording, Tiling, Timelapse
  and Autofocus must admit too (today only Recording and scans do). While a
  queue-fed run waits for events, the ticket is released so a device reconnect
  can happen, and re-admitted before the next event. Detectors get a resource key
  (setParameter, ROI, binning) so the GUI cannot change them mid-run.
- **Validation in two levels.** At start: a declared envelope (channels,
  detectors, positioners, actions, exposure range, ROIs) is checked against the
  setup. At dequeue: each event is checked against the envelope, with a
  client-chosen policy (`stop` or `skip-and-record`). The iterator is never
  materialised, because feedback clients generate events from frames. A finite
  `MDASequence` can additionally be checked in full before start.
- **Run record** (the per-event journal the 2026-11-12 review asked for): event
  index, requested vs applied state, read-back or commanded positions, start/end,
  slip, frames written (stream, storage index), outcome. JSON lines beside the
  data, flushed per event and fsynced every `useq.record.fsyncEvents` events
  (required key), so it survives a crash.
- **Safety.** Cancel and every failure path switch lasers off through the
  managers with the owner token, not through the GUI. A remote client must renew
  a heartbeat (`useq.remote.heartbeatS`); when it lapses the run cancels.
- **Inherited literals to replace with `useq.*` keys or derivations:**
  `FRESH_FRAME_TIMEOUT_S` 5.0, MeasurementRunner's 30/5/5/10/30 s defaults,
  the CancelToken cleanup budget 30 s, the focus wait 10.0 s.
- The GUI is a client: a small dock (load YAML, preview events, run, progress)
  comes after the API works.

### 4.5 Writers

1. **The Recording widget keeps its storers.** §3.5: ome-writers cannot be a
   drop-in `Storer`; §3.2: no speed reason to force it.
2. **The runner writes through ome-writers in two shapes:**
   - a **dimensioned stream** (`useq_to_acquisition_settings`) only for a
     finite, uniform `MDASequence` where every event in the stream uses the same
     detector and frame shape;
   - otherwise a **flat stream per (detector, frame shape)**, opened lazily on
     its first frame, with the frame axis as the only unbounded dimension and the
     useq index in the frame metadata and run record. This covers queue-fed
     runs, per-channel detector subsets (no zero frames from `skip()`), scan
     frames sized at scan build, and ROI/binning changes.
   The sink runs on its own writer thread with a byte budget, the same pattern
   as `writerQueueMB`, and checks the frame shape before `append()`.
3. **Format and Python floor.** OME-Zarr needs zarr 3 (Python ≥ 3.11, ≥ 3.12
   for current zarr); a zarr-2 install cannot open the result. ome-writers'
   OME-TIFF on 3.10 is not acceptable for long runs (1 of 20 pages survived a
   kill in the probe). So **Python 3.12 is a prerequisite of P3** (§7 Q2); there
   is no 3.10 fallback writer.
4. **ImProcess must open the output** (single image, flat stream, multi-position
   bioformats2raw root, plate). `resolve_image` already accepts NGFF path `0`;
   gaps from P0 are fixed in the reader, not by bending the writer.
5. **Optional, separate from the runner (§7 Q5):** per-frame `DeltaT` and stage
   positions in the existing recorder, and acquire-zarr sharding if a rig shows a
   file-count problem.

### 4.6 Remote clients (faro)

faro cannot share ImSwitch2's process (§3.4), and the current server cannot
carry a run (§3.6). So U2 starts with a server rewrite:

- an explicitly exposed service (one Pyro5 class or one REST router), POST for
  side effects, auth or at least a bind to localhost by default;
- run-control exports that are plain `@APIExport()` (never `runOnUIThread`):
  `useqStart(envelope, policy) -> runId`, `useqPush(runId, events)`,
  `useqFrames(runId, timeoutS) -> [(event, frame bytes, shape, dtype)]`,
  `useqCancel(runId)`, `useqStatus(runId)`, `useqHeartbeat(runId)`;
- frames as bytes over the wire (not same-host shared memory), queued under a
  required `useq.remote.frameQueueMB` budget; when it is full, dispatch pauses.
- A faro backend `ImSwitch2Microscope(AbstractMicroscope)` implements `run_mda`
  as a thread that pushes one event at a time and pulls its frames, calling
  faro's callbacks on that thread (faro needs a serial stream and callbacks on
  the engine thread). Where it lives is §7 Q6.

## 5. Phases

One branch for the whole effort, one commit series. Implementation by briefed
agents, reviewed here.

**P0 — Decisions and measurements (no product code).**
- §7 answered.
- Rig benchmark per rig configuration actually in use (camera, ROI, binning and
  the camera's declared maximum frame rate listed in the table): current
  `ZarrStorer`, HDF5, ome-writers (acquire-zarr with and without sharding;
  tensorstore once on 3.12). Pass: sustains the declared maximum frame rate.
- ImProcess opens ome-writers output (dimensioned, flat, multi-position, plate)
  in a zarr-3 environment; gaps listed.
- faro contract confirmed with its authors.

**P1 — useq as data (U0).**
- Dependency per Q3; `useq` setup section in `SetupInfo` + schema regeneration
  (`tools/extract_manager_schemas.py --write`) + Config Studio form.
- `interop.py`: Tiling ↔ grid plan, Recording camera lapse ↔ time plan;
  Timelapse once `feat/timelapse` merges. Every converter returns `(sequence,
  unsupported: list[str])`.
- Tests: round trips, refusal reports, JSON-schema validity.

**P2 — Runner core (U1, cameras).**
- Prerequisites in this phase: exclusive `AcquisitionGate` mode + admission for
  Tiling/Timelapse/Autofocus; detector resource key.
- `setup.py`, `envelope.py`, `rig.py`, `runner.py`, run record, cancel, safety.
- Mock end-to-end with `MockPositionerManager`: positions × channels × z × t give
  one frame per event with the right indices, lasers end off, cancel mid-run
  releases leases and the gate, a queue-fed run with a refused event follows the
  chosen policy.
- Pass mark (derived): with live view on, on a rig, the runner's per-event
  overhead fits inside the sequence's own event spacing; otherwise slip is
  recorded and reported, never hidden.

**P3 — Runner output** (needs the 3.12 move).
- `sinks.py`: dimensioned + flat streams, shape guard, own writer thread and
  budget, run-record JSON lines.
- ImProcess reader fixes from P0.
- Tests: `yaozarrs.validate_zarr_store` on the output; ImProcess opens it; a
  killed run keeps frames and the run record.

**P4 — Scans as events.** `imswitch.scan` with settings + participants, RAW
consumers, laser rule; mock scan e2e (`mock_scan_setup.json`).

**P5 — Remote + faro (U2).** Server rewrite (§4.6) first, then the run-control
exports, then the faro backend. Acceptance: faro's demo pipeline (segment, no
stimulation) runs against the ImSwitch2 mock over localhost, then on a rig.

**P6 — Docs, community, own producers.** `docs/useq.rst`, setupinfo-reference,
changelog; ImSwitch2 entry for the SMWG implementations table; upstream reports
(tensorstore sharding slowdown, frame metadata lost on crash, ragged layouts,
custom axes / scan action in useq); U3 once the smart-microscopy merge decisions
are made.

**Found in passing, not in this effort (own branches off main):**
- `ZarrStorer.abortStream` deletes earlier single-lapse timepoints on abort or
  writer failure (§3.5).
- `PIStageManager.setPosition` takes mm while the API's `setPositioner` and
  Tiling's click-to-move pass µm: a silent no-op or a ×1000 move (by code
  reading).
- `ImSwitchServer` Pyro5 exposes nothing (known: audit 13).
- Dead `useqEvents` signals (already removed on `chore/codebase-cleanup`).

## 6. Risks

1. **Two recording paths** (Recording storers vs runner sinks) can drift. Both
   describe images with the same OME vocabulary and ImProcess reads both; one
   executor under the Recording modes too is a later decision, not assumed here.
2. **ome-writers is beta** (breaking refactors 0.1-0.3): pin below the next minor,
   keep it behind `FrameSink`.
3. **Exclusivity changes touch existing modules** (gate admission for Tiling,
   Timelapse, Autofocus); they need their own tests and a rig check.
4. **Camera readout modes** decide whether "2 frames past the boundary" proves
   anything; the readout-mode capability must exist per camera before P2 passes.
5. **The Python 3.12 move** touches CI, installers and PyPI; the `storm` extra
   pins `zarr<3` and would pull an environment back to zarr 2.
6. **faro assumes pymmcore-plus** (DMD via an MMCore SLM device); stimulation is
   out of scope until ImSwitch2 has a DMD path.

## 7. Open questions for Lenny

1. Which paper did you mean by the Abanto/Geneva smart-microscopy standard? The
   searches found only the SMWG roadmap (Hinderling et al. 2026) and the npj
   Imaging review, with no Abanto or Geneva author.
2. **Move ImSwitch2 to Python 3.12** (CI lanes, installer bundle, PyPI)? It
   unlocks zarr 3 (OME-Zarr 0.5 interop), faro, tensorstore and pymmcore 12.5;
   ImSwitch2 0.3.0 already ran with the bridge in a 3.12 env on redSTED
   (comet_312, 2026-11-03). Recommendation: yes, as its own PR before P3.
3. useq-schema as a **core dependency** (pure Python + shapely, installs on 3.10)
   or an **optional extra** like COMET?
4. Channels: an explicit `useq.channels` map in the setup now (recommended), wait
   for the illumination-channel model, or point configs at setup modes?
5. Should the existing recorder also adopt per-frame `DeltaT` and stage positions
   (and later sharding), on this branch?
6. faro backend: talk to the Pertz lab / Lucien Hinderling first? Backend in faro
   or in a small ImSwitch2 package?
7. First converter for P1: Tiling, the Recording camera lapse, or the Timelapse
   module (needs `feat/timelapse` merged first)?

## 8. Review log

**Rev 1 → rev 2 (2026-11-30, one independent review: 43 code claims checked,
12 design issues).** Corrected facts: `ImSwitchServer` exposes nothing over
Pyro5 (rev 1 said every export); useq `min_start_time` is anchored to the
sequence start, not `CadenceClock`'s previous start; the recorder does write
per-frame auxiliary rows (no timestamps). Design changes: hardware calls on the
worker with an owner token plus one GUI sync per event; exclusive gate mode and
detector reservations; two-level validation for queue-fed streams; flat writer
streams for anything non-uniform; Python 3.12 made a prerequisite of P3 (no
3.10 OME-TIFF fallback); fresh-frame, autofocus, settle and safety rules made
explicit; inherited literals listed for replacement; server rewrite first in P5.
