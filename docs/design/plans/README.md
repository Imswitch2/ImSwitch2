# Plans

Integration plans, feature rollouts, and historical "what we were going
to do" documents.  Some are active, most are historical — kept here so
the rationale behind the current code stays discoverable.

What is deferred or not yet scheduled, one line each, is in
[`../BACKLOG.md`](../BACKLOG.md).

## Index

| File | Status | Topic |
|---|---|---|
| [ws-integration.md](ws-integration.md) | Active — Phase 5 landed 2026-05-24, hardware verification pending | Porting device managers from WidefieldStarss + Teensy pulse generator |
| [communication-backbone-cleanup.md](communication-backbone-cleanup.md) | Active — Phase 4 started 2026-05-24 | CommunicationChannel and controller backbone cleanup |
| [widget-usability-improvements.md](widget-usability-improvements.md) | Active — scrollability baseline started 2026-05-25 | Widget responsiveness and UI cleanup |
| [time-resolved-detector-workflows.md](time-resolved-detector-workflows.md) | Implementation in progress — software foundation complete, hardware validation pending | Photon-arrival cubes, gated-STED, and tau-STED workflows |
| [improcess-graph-and-wfs-analysis.md](improcess-graph-and-wfs-analysis.md) | Active — graph/WFS first slice shipped; FRC + ROI panels added | General ImProcess plotting surface, WidefieldSTARSS analysis, and generic analysis widgets |
| [improcess-analysis-widgets.md](improcess-analysis-widgets.md) | Active — Phases 1-5 generic analysis widgets implemented | ImProcess projections, ROI manager, segmentation, PSF/bead resolution, and colocalization |
| [improcess-fiji-like-toolbar.md](improcess-fiji-like-toolbar.md) | Proposed | Fiji-like persistent image toolbar, brightness/contrast dialog, stack and channel operations |
| [beadrec-2.0.md](beadrec-2.0.md) | Active — Phase 1 started 2026-05-25 | Bead reconstruction controller/widget rewrite |
| [etsted-2-0.md](etsted-2-0.md) | Active | EtSTED scan controller rewrite |
| [etmonalisa-2-0.md](etmonalisa-2-0.md) | Active | EtMonalisa rewrite |
| [smart-microscopy-pipeline-designer.md](smart-microscopy-pipeline-designer.md) | Accepted 2026-11-02, revised 2026-11-03 after review — Phases 0 to 4 and the triggered-scan half of 5 implemented | Live control loops (detector → processing → coordinate → hardware action) as workflow-editor graphs that ImControl arms and runs; transform slot; actions from the scripting API |
| [smart-microscopy-mode-switching.md](smart-microscopy-mode-switching.md) | Active — Phases 1-6 implemented in-repo, external Snouty validation pending | Role-based setup-mode switching for event-triggered smart microscopy |
| [tiled-target-timelapse-smart-events.md](tiled-target-timelapse-smart-events.md) | Active — T1-T4 workflow foundations implemented, T5 target-list UI done in the tiling widget (2026-11-03), workflow/event controls pending | Tiled target timelapse, smart modes, and event-gated acquisition |
| [config-editor-discovery-and-schema.md](config-editor-discovery-and-schema.md) | Proposed | Registry-backed config editor discovery, plugin templates, and shared setup validation |
| [improcess-workflow-editor.md](improcess-workflow-editor.md) | Active — Phases 0–3 implemented 2026-09-30; Phase 4 (kinds, source probing, graph view) open | GUI editor for ImProcess workflows on the config-editor principle: plugin catalogue, declarative `param_spec()` contract, Qt-free document model, editor window |
| [improcess-workflow-editor-2.md](improcess-workflow-editor-2.md) | Approved 2026-10-24 after three independent review rounds; Phases 0–3 implemented 2026-10-25, Phase 4 to decide; Phases 0–3 need no file-format change | Workflow editor 2.0: patcher-style canvas with typed ports, list mode, interactive runs with cached partial re-runs and previews, start page |
| [improcess-workflow-schema-2.md](improcess-workflow-schema-2.md) | Implemented 2026-11-02 (S1 format, preparation, CLI and batch; S2 editor; S3 ImProcess run dialog); draft 2 confirmed, all twelve decisions settled (section 14) | Workflow file schema 2: exposed controls (parameters set at run time by name) and bypass; the first two items of the editor 2.0 Phase 4 |
| [improcess-python-step.md](improcess-python-step.md) | Implemented 2026-09-30 — Phases A–D (step, panel, `code` field, block-style YAML, shared editor, snippets, run notice, console, worker-thread runs with cancel and live output); Multicolor panel still synchronous | Freeform Python processing as a workflow step: code as a recorded, replayable parameter; console as a second stage |
| [acquisition-layout-contract.md](acquisition-layout-contract.md) | Active — all seven PRs implemented (schema through every reconstructor); direction audit 2026-09-03 sets 7 conditions before rig validation | Versioned frame-layout metadata from scan producers through recording and reconstruction |
| [magic-number-audit.md](magic-number-audit.md) | Reference — 2026-09-10/12; 32 verified, 10 refuted, 12 unchallenged leads; ALL 44 fixed on the branch | Constants and defaults that are right for the case they were written for and silently wrong for a neighbour; the shape, and where else the tree has it |
| [magic-number-audit-fixes.md](magic-number-audit-fixes.md) | Review — 2026-09-12; every audit finding: defect, fix, where, test; plus the behaviour changes to look at on a rig | Companion to the audit: what was done about each finding |
| [memory-budgets.md](memory-budgets.md) | IMPLEMENTED 2026-09-21 on feat/memory-limits (stacked on PR #29): three named limits, diagnostics, safer automatic work, four-shape stall suite; Phase A regression fix d648967d on PR #29 itself; Open keeps materialising (deviation recorded) | One declared memory budget per module with derived shares, instead of a preference per byte constant; why VRAM waits |
| [acquisition-layout-direction-audit.md](acquisition-layout-direction-audit.md) | Reference — 2026-09-03; conditions 1–7 done + pre-rig probe (11 verified defects fixed) 2026-09-04, cleared for rig validation | Verdict on whether the layout contract is the final answer to scan geometry/order: direction right, five verified defects, ordered conditions checklist |
| [scan-acquisition-order-spec.md](scan-acquisition-order-spec.md) | Draft 4 for review — review #2 (8 findings) resolved | Portable description of how a scan was performed, complementing OME |
| [acquisition-metadata-channel-retirement.md](acquisition-metadata-channel-retirement.md) | Active — P1/P2 implemented, P3/P4 release-gated | Retiring the duplicate acquisition-metadata channels the layout contract superseded |
| [scan-engines-and-expert-scan.md](scan-engines-and-expert-scan.md) | Plan — draft 7, review closed; **M0 to M6 implemented** 2026-10-09 on feat/scan-engines (model, interpreter, timing policies and the Advanced adapter; the engine seam with the NI-DAQ and simulated step engines; serpentine and interleaved orders, intra-pixel moves and strict timing on the Advanced panel; the pulse-generator engine and the Expert panel; trajectories gridded with coverage; the step-engine protocol IMSWITCH_STEP/1, its simulated board and the protocol engine; a trajectory's raw measurements, event-started programs, several engines stepped by a leader's pulses); the TriggerScope firmware is the lab's | One hardware-agnostic scan model (loops vs devices, interleave, composite axes, phases, step timeline with generalised intra-pixel moves, trajectories), a reference interpreter, engines as a device-plugin kind with capabilities and a feasibility report, exact-by-default timing with versioned policies, Simple/Advanced/Expert panels, a step-engine protocol the TriggerScope firmware is later rewritten to |
| [scanner-calibration-widget.md](scanner-calibration-widget.md) | Proposed — revision 3, awaiting second review; P-0 (manual per-axis voltage entry + actuator reservation) is the first deliverable | Manual scanner DAC control and camera-based measurement of scanner calibration constants |
| [micromanager-bridge.md](micromanager-bridge.md) | Active — P0–P2 implemented + reviewed 2026-10-24 (620 tests); rig (P3) and publish (P4) open | Micro-Manager device adapters as ImSwitch2 devices through one pymmcore-plus plugin (`imswitch-device-micromanager`): shared MMCore hub, `.cfg` or inline loading, demo adapters as the hardware-free path |
| [micromanager-bridge-rig-test.md](micromanager-bridge-rig-test.md) | Active — written 2026-10-24, rig session pending | P3 of the Micro-Manager bridge: a Hamamatsu camera driven by the native `HamamatsuManager` and by Micro-Manager's `HamamatsuHam` through the bridge, compared 1:1 (rig rows, comparison template, headless `compare_cameras.py`) |
| [tis-camera-ic4-migration.md](tis-camera-ic4-migration.md) | Active — shipped as the `imswitch-device-tis` plugin (mock-complete), rig validation pending | Replacing the vendored `pyicic`/IC3 wrapper with the IC4 Python library for per-trigger TIS frame capture |
| [dynamic-layer-lifecycle.md](dynamic-layer-lifecycle.md) | Historical | Napari layer lifecycle redesign |
| [widget-state-persistence.md](widget-state-persistence.md) | Historical (shipped 2026-05-14) | Save/load of widget controller states |
| [manager-audit-todo.md](manager-audit-todo.md) | Reference | Per-manager audit notes |

When a plan is done and its content is fully reflected elsewhere (e.g.
in `ARCHITECTURE.md` or a how-to), mark it Historical here rather than
deleting — the rationale is often more useful than the outcome.
