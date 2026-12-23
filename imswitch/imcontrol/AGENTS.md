# imswitch/imcontrol — agent notes

Root rules, red zone and "to add X" checklists: `AGENTS.md` (repository root).
Developer prose: `docs/architecture.rst`, `docs/scan-lifecycle.rst`,
`docs/state-persistence.rst`, `docs/adding-device-support.rst`.
Paths below are relative to this package.

## Map

| Path | What |
|---|---|
| `__init__.py` | `getMainViewAndController`: options, setup picker, `ViewSetupInfo`, view, controller |
| `model/SetupInfo.py` | setup-file dataclasses (`dataclasses_json`); unknown top-level keys -> `_catchAll` |
| `model/setup_migration.py` | setup format versions: format 1 files and entries upgraded on load (`DEVICE_RULES`); a device's `simulate` via `simulationOf` (`docs/setup-format.rst`) |
| `view/guitools/ViewSetupInfo.py` | view fields: `availableWidgets`, `widgetLayout` |
| `model/Options.py` | per-computer options (`~/ImSwitchConfig/config/imcontrol_options.json`): setup file, recordings folder, memory |
| `controller/MasterController.py` | builds every manager from the setup; low-level managers first; finalize order in `closeEvent` |
| `model/managers/MultiManager.py` | per-device instantiation by `managerName` |
| `model/managers/<family>/` | `detectors`, `lasers`, `positioners`, `rotators`, `rs232`, `slms`, `stands`, `flipMirrors`, `instruments`, `pulsegen`; base class per family beside the concrete ones |
| `model/plugins/` | `DevicePluginRegistry` (`registry.py`), `builtins.py`, entry-point discovery, `manifest.py` kinds, `validate-setup` CLI (`__main__.py`) |
| `model/plugins/store_catalog.py`, `view/DeviceStoreDialog.py` | the device store (Hardware > Install device packages…): what it offers and its dialog; the installing is `imswitch/imcommon/model/packagestore.py`, Qt-free; lists that must agree are pinned by `_test/unit/test_device_store.py` |
| `model/interfaces/`, `model/lantzdrivers/` | vendor drivers and their `*_mock.py` |
| `model/devices/` | device status, graph, lifecycle (reconnect), acquisition gate |
| `model/resources.py` | `ResourceRegistry`: reservations and command admission |
| `model/measurement/` | instruments, run controls, run engine (shared types in `imswitch/imcommon/model/measurement_run/`) |
| `model/signaldesigners/` | scan waveforms (`ScanDesigner`) and TTL patterns (`TTLCycleDesigner`) |
| `model/managers/ScanManager*.py` | one scan family each (`Base`, `Advanced`, `TriggerScope`) |
| `model/managers/_scan_execution.py` | `ScanExecutionCoordinator`: run/iteration tokens, SCAN lease, finish barrier |
| `model/managers/_acquisition_leases.py` | per-detector lease refcounts, FAULTED quarantine |
| `model/managers/mockscan/` | software NI-DAQ scan simulation (`nidaq.simulation: true`) |
| `model/scan_cloak.py` | `SCAN_CLOAKS`, `resolve_scan_info`: backend vs simpler frontend |
| `model/managers/RecordingManager.py` | recording worker, writer thread, storers (Zarr/HDF5/TIFF) |
| `model/storage_profiles.py` | `StorageProfile`: codec, level, shuffle and chunking of a recording's image data; built-ins, user file, `availability`, `chunk_size_problem` (1 GiB chunk cap) (Qt-free) |
| `model/storage_profile_editor.py` | what the Storage combo and Preferences > Storage profiles… need: `profile_choices`, `ProfileEditor` (Qt-free) |
| `model/metadata_template.py` | the lab's metadata template (a JSON file in the user config folder): fields under Session notes, written as `notes:<key>`; `refusal` for empty required fields (Qt-free) |
| `model/recording_actions.py`, `model/recording_copy.py`, `model/recording_action_runner.py`, `controller/controllers/AfterRecordingController.py` | after-recording actions (Preferences > After recording…), Qt-free: the action list in the user config folder (after_recording_actions.json), verified copy worker, runner (scripts, copies and opening held while anything acquires, merged per action), and the API-only controller that follows `RecordingManager.sigFilesWritten`; dialog `view/AfterRecordingDialog.py` |
| `model/emission_state.py`, `view/emission_indicator.py`, `controller/emission_indicator.py` | the menu bar's laser emission indicator: shared `('Laser', name, 'Enabled')` attributes plus `sigScanStarting`/`sigScanEnded` (scans switch lasers without publishing `Enabled`); a laser with no `Enabled` yet is unknown, never off; switches nothing; Qt-free state, passive view, GUI-thread bridge |
| `model/configeditor/` | schema extraction, catalogs, checked-in `schemas/`; `disk_merge.py`: a Config Studio save keeps what ImControl saved into the open setup |
| `model/roi_presets.py` | Image frame's saved frame modes: register camera_roi_presets.json in the user config folder, plus the setup's own `rois`; read by `SettingsController` and `FocusLockController` |
| `view/configeditor/editor.py` | the Config Studio (standalone-capable PyQt5 script) |
| `model/autoroi/` | Auto ROI panel's Qt-free core: proposer, tracker, learner (scikit-learn optional), teacher (questions, agreement, auto-accept gate), profiles, advisor (suggestions only), session; design in `docs/auto-roi.rst` |
| `controller/CommunicationChannel.py` | intra-module signal bus + `scanWorkflow` service; `signals()` is the script contract |
| `controller/basecontrollers.py` | `ImConWidgetController`, `LiveUpdatedController`, `SuperScanController`, `StatefulComponentMixin`, `ImConWidgetControllerFactory` |
| `controller/controllers/`, `view/widgets/` | one `<Key>Controller` per `<Key>Widget`; lazy maps `_CONTROLLER_MODULES`, `_WIDGET_MODULES` |
| `controller/ImConMainController.py` | builds controllers, API-only controllers (`WorkflowFacadeController`, `ReservationController`, `InstrumentsController`), the API |
| `controller/server/ImSwitchServer.py` | REST + Pyro5 server when `pyroServerInfo.active` |
| `_test/unit/`, `controller/_test/` | unit lane; `_test/ui/` needs a display |

## How panels are built

`ImConMainView` creates a dock + widget for each key of `availableWidgets` that is
in `_DEFAULT_RIGHT_DOCK_INFOS` / `_DEFAULT_LEFT_DOCK_INFOS` (or in the setup's
`widgetLayout`); `Image` and `Log` are built explicitly. `ImConMainController`
then makes `<Key>Controller` for each built widget. Exception `Scan`: classes are
`ScanWidget` / `ScanController` + `resolve_scan_info(scan).frontend_type`, i.e.
the cloak if `scan.cloak` is set, else `scanWidgetType`. The scan *manager* follows
the backend `scanWidgetType`. The API exists only for the widgets a setup loads.

## Device status and lifecycle (`model/devices/`)

- `DeviceManagerStatusMixin` (`status.py`): passive, cached status; reading it
  never touches hardware. Managers record `_setConnected`, `_setMockActive`,
  `_setAbsent`, `_setConnectionError`.
- New managers open hardware with `_installBackend(open_real, make_mock, ...)` ->
  `BackendHolder`: configured mock; transient (absent until connected); real;
  on failure an *absent* backend (`DeviceNotConnectedError` on every use) or,
  only with `simulate: "onFailure"` (`simulationOf`), a mock with the error recorded. Declare the
  backend attribute with `backend_attribute` so a reconnect needs no bookkeeping.
- Panels grey out rows with `device_usable` / `not_connected_reason`.
- `DeviceSupervisor` (`supervisor.py`): read-only device graph and status.
  `DeviceLifecycleService` (`lifecycle_service.py`): connect/disconnect/reconnect,
  serialized per device, via `_lifecycleSafeState` / `_lifecycleReinitialise`.
- `acquisition_gate.py`: scans and recordings hold an acquisition ticket for
  their whole duration; a reconnect is refused while one is held, and vice versa.
- Design notes: `docs/design/plans/device-reconnect-2.0.md`.

## Scan and acquisition invariants

- Only the coordinator calls the NI-DAQ manager's `runScan`. New scan entry
  points arm through `getSharedScanExecutionCoordinator(...)`: `arm` for NI-DAQ,
  `armWithStarter` for autonomous firmware such as TriggerScope.
- Completion runs once per iteration; `scanDone` is published after the finish
  barrier (`finishScan` acknowledgements, 5 s deadline). Details and the
  contract for new scan controllers: `docs/scan-lifecycle.rst`.
- Detectors join acquisition only by holding a lease (`LeasePurpose`); a detector
  whose stop failed is quarantined (`DetectorFaultedError`).
- Mutating commands on reservable devices pass `ResourceRegistry.admit`;
  scripts reserve through `api.imcontrol.reserve(...)`.

## Widget state

Controllers that persist settings mix in `StatefulComponentMixin` and implement
`getComponentState`, `applyComponentState`, `describeComponentState`,
`getComponentStateHazards`. Contract: `docs/state-persistence.rst`.

## Tests here

- Real stacks are cheap: `MasterController(setupInfo, CommunicationChannel(main, setupInfo), moduleCommChannel)`
  on a shipped mock setup, controllers via `ImConWidgetControllerFactory`, widgets
  with `optionsBasic` (`_test/__init__.py`). Skip `ImageWidget` (no GL headless).
- Config-editor guards: `test_configeditor_schemas_match_source.py`,
  `test_configeditor_extraction_tree.py`, `test_config_editor_plugin_fallback.py`,
  `test_devices_docs_drift.py`, `test_setup_metadata.py`.
- Bundled setups: `test_example_setups_schema.py` (every widget key resolves to both lazy maps).
