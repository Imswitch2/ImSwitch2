"""Device plugin validation utilities and setup file validation."""

import importlib.resources
import importlib.util
import json
from dataclasses import dataclass
from pathlib import Path

from .manifest import DeviceManagerContribution
from .registry import DevicePluginRegistry
from .setup_metadata import (
    CORE_MANAGERS_PACKAGE,
    KIND_METADATA,
    daq_device_categories,
    setup_section_to_kind,
)

# Compatibility exports.  Setup-kind metadata owns these mappings.
SETUP_SECTION_TO_KIND: dict[str, str] = setup_section_to_kind()
DAQ_DEVICE_CATEGORIES = list(daq_device_categories())


def legacy_manager_exists(kind: str, manager_name: str) -> bool:
    """Check if a legacy internal manager module exists without importing it.
    
    Args:
        kind: The device kind (e.g., "detector", "laser").
        manager_name: The manager class name to check.
    
    Returns:
        True if the module exists, False otherwise.
    """
    metadata = KIND_METADATA.get(kind)
    if metadata is None:
        return False

    module_path = (
        "imswitch.imcontrol.model.managers."
        f"{metadata.legacy_manager_directory}.{manager_name}"
    )
    
    try:
        spec = importlib.util.find_spec(module_path)
        return spec is not None
    except Exception:
        # If find_spec raises (e.g. missing hardware dep in __init__.py), return False
        return False


def load_jsonschema_validator():
    """Lazily load the jsonschema module, returning None if unavailable.
    
    Returns:
        The jsonschema module if installed, or None.
    """
    try:
        import jsonschema
        return jsonschema
    except ImportError:
        return None


def resolve_schema(contribution: DeviceManagerContribution) -> dict | None:
    """Load and parse a manager properties JSON schema from a contribution.
    
    Args:
        contribution: The device manager contribution.
    
    Returns:
        The parsed schema dict, or None if unavailable or invalid.
    """
    if contribution.source_package is None:
        return None
    if contribution.manager_properties_schema is None:
        return None
    
    try:
        resource = (
            importlib.resources.files(contribution.source_package)
            / contribution.manager_properties_schema
        )
        schema_text = resource.read_text(encoding="utf-8")
        return json.loads(schema_text)
    except Exception:
        # File not found, JSON parse error, etc. - just return None
        return None




def implemented_by_core(contribution: DeviceManagerContribution, schema: dict) -> bool:
    """Whether ``contribution`` runs the core class a generated ``schema`` was extracted from.

    A generated schema describes one class in ``imswitch.imcontrol.model.managers``
    (its first ``x-imswitch-classes`` entry). A plugin that registers the same
    manager *name* but its own class -- a fork, or an unrelated driver that
    happens to reuse a core name -- must not inherit that contract: it would
    be validated against keys its code never reads.
    """
    module, _, class_name = (contribution.python_name or "").partition(":")
    if not (module == CORE_MANAGERS_PACKAGE or module.startswith(CORE_MANAGERS_PACKAGE + ".")):
        return False
    classes = schema.get("x-imswitch-classes") or []
    return bool(classes) and class_name == classes[0]


def schema_for(
    kind: str,
    manager_name: str,
    contribution: DeviceManagerContribution | None,
    *,
    schemas_root: Path | None = None,
    generated: bool = True,
) -> dict | None:
    """The one place a manager's ``managerProperties`` schema is looked up.

    A contribution that ships its own schema wins. Otherwise the generated
    schema from package data: for a contribution, by its id, and only when the
    contribution is implemented by the core class the schema was extracted
    from (:func:`implemented_by_core`); without a contribution, by the manager
    name -- the legacy-scanned core managers, whose module *is* the core one.
    Returns None when nothing describes this manager. The catalog and the
    validator both go through here; ``generated=False`` is the catalog's gate.
    """
    if contribution is not None:
        schema = resolve_schema(contribution)
        if schema is not None:
            return schema
    if not generated:
        return None
    from imswitch.imcontrol.model.configeditor import resources

    if contribution is not None:
        schema = resources.generated_schema_for(contribution.id, schemas_root)
        if schema is not None and implemented_by_core(contribution, schema):
            return schema
        return None
    return resources.generated_schema_for(manager_name, schemas_root) if manager_name else None


def validate_manager_properties(schema: dict, properties: dict) -> list[str]:
    """Validate manager properties against a JSON schema.
    
    Args:
        schema: The JSON schema dictionary.
        properties: The properties to validate.
    
    Returns:
        List of human-readable validation error messages (empty if valid).
        Returns empty list if jsonschema is not installed (graceful degradation).
    """
    jsonschema = load_jsonschema_validator()
    if jsonschema is None:
        # Gracefully degrade - return empty list, not an error
        return []
    
    validator = jsonschema.Draft202012Validator(schema)
    errors = []
    
    for error in validator.iter_errors(properties):
        # Build a readable error message with path and message
        path = ".".join(str(p) for p in error.path) if error.path else "(root)"
        errors.append(f"{path}: {error.message}")
    
    return errors


@dataclass(frozen=True)
class SetupFix:
    """A suggested fix for a diagnostic issue."""
    action: str
    target: str | None = None


@dataclass(frozen=True)
class SetupDiagnostic:
    """A single validation diagnostic for a setup configuration."""
    severity: str
    code: str
    message: str
    path: tuple
    fix: SetupFix | None = None


@dataclass(frozen=True)
class ValidationContext:
    """Optional editor-supplied context for validation checks."""
    widget_requires_section: dict | None = None
    #: The ids of the built-in ImProcess plugins. None: ask ImProcess itself.
    known_reconstructor_ids: tuple | None = None
    known_processor_ids: tuple | None = None
    #: The drop-in plugin ids found on this computer; None or empty: none known.
    dropin_reconstructor_ids: tuple | None = None
    dropin_processor_ids: tuple | None = None


def default_validation_context() -> ValidationContext:
    """The context the Config Studio validates with, built without Qt.

    The widget-to-section requirements come from the section templates'
    ``requires_widget`` field and the ImProcess ids from the plugin
    registries, so ``validate-setup`` reports what the editor reports.
    """
    section_dir = (
        Path(__file__).resolve().parents[2]
        / "view" / "configeditor" / "builtin_templates" / "sections"
    )
    widget_requires_section: dict = {}
    if section_dir.is_dir():
        for file in sorted(section_dir.glob("*.json")):
            try:
                with open(file, encoding="utf-8") as fh:
                    schema = json.load(fh)
            except Exception:
                continue
            widget = schema.get("requires_widget")
            if widget:
                widget_requires_section[widget] = schema.get("key") or file.stem

    reconstructor_ids = processor_ids = None
    try:
        from imswitch.improcess.processors import available_processor_ids
        from imswitch.improcess.reconstructors import available_reconstructor_ids

        reconstructor_ids = tuple(available_reconstructor_ids())
        processor_ids = tuple(available_processor_ids())
    except Exception:
        # Skip the id checks rather than judge against a partial list.
        pass
    return ValidationContext(
        widget_requires_section=widget_requires_section,
        known_reconstructor_ids=reconstructor_ids,
        known_processor_ids=processor_ids,
    )


@dataclass
class ValidationReport:
    """Validation report for an entire setup file."""
    path: str | None
    diagnostics: list[SetupDiagnostic]
    jsonschema_available: bool
    
    @property
    def has_errors(self) -> bool:
        """Check if any diagnostics have error severity."""
        return any(d.severity == "error" for d in self.diagnostics)
    
    def format(self) -> str:
        """Format the report as a multi-line human-readable string."""
        lines = []
        if self.path:
            lines.append(f"Validation report for: {self.path}")
            lines.append("")
        
        if not self.jsonschema_available:
            lines.append("NOTE: jsonschema not installed, schema validation skipped.")
            lines.append("")
        
        if not self.diagnostics:
            lines.append("✓ No issues found.")
            return "\n".join(lines)
        
        # Group by severity
        by_severity = {"error": [], "warning": [], "note": []}
        for diagnostic in self.diagnostics:
            severity = diagnostic.severity
            if severity in by_severity:
                by_severity[severity].append(diagnostic)
        
        # Display errors first, then warnings, then notes
        for severity in ["error", "warning", "note"]:
            items = by_severity[severity]
            if not items:
                continue
            
            if severity == "error":
                lines.append("❌ ERRORS:")
            elif severity == "warning":
                lines.append("⚠️  WARNINGS:")
            else:
                lines.append("ℹ️  NOTES:")
            
            for diag in items:
                path_str = ".".join(str(p) for p in diag.path) if diag.path else "(root)"
                lines.append(f"  [{diag.code}] {path_str}")
                lines.append(f"    {diag.message}")
            lines.append("")
        
        if self.has_errors:
            lines.append("❌ Validation FAILED.")
        else:
            lines.append("✓ Validation passed (warnings/notes may be present).")
        
        return "\n".join(lines)


def validate_setup_data(
    data: dict,
    registry: DevicePluginRegistry,
    *,
    context: ValidationContext | None = None,
    source_path: str | None = None,
) -> ValidationReport:
    """Validate a setup configuration dict.
    
    Args:
        data: The setup configuration dictionary.
        registry: The device plugin registry to resolve managers against.
        context: Optional context with editor-supplied inputs.
        source_path: Optional source file path for reporting.
    
    Returns:
        A ValidationReport with all diagnostics.
    """
    jsonschema = load_jsonschema_validator()
    diagnostics = []
    
    # 1. Manager resolution checks
    diagnostics.extend(_validate_manager_resolution(data, registry, jsonschema))

    # 1b. The top-level keys of each device entry, against its SetupInfo dataclass
    diagnostics.extend(_validate_kind_fields(data, jsonschema))
    
    # 2. DAQ conflict checks
    diagnostics.extend(_validate_daq_channels(data))
    
    # 3. Cross-reference checks, including role rules
    diagnostics.extend(_validate_cross_references(data, context))
    diagnostics.extend(_validate_roles(data))

    # 4. Values ImControl's loader cannot read as their field's type
    diagnostics.extend(_validate_setup_values(data))

    # 5. Category-wide settings nothing reads
    diagnostics.extend(_validate_category_settings(data))
    
    return ValidationReport(
        path=source_path,
        diagnostics=diagnostics,
        jsonschema_available=jsonschema is not None,
    )


def validate_setup_file(
    path: str | Path,
    registry: DevicePluginRegistry,
    *,
    context: ValidationContext | None = None,
) -> ValidationReport:
    """Validate a setup JSON file against the registry.
    
    Args:
        path: Path to the setup JSON file.
        registry: The device plugin registry to resolve managers against.
        context: Optional context with editor-supplied inputs.
    
    Returns:
        A ValidationReport with all diagnostics.
    """
    path = Path(path)
    
    with open(path, "r", encoding="utf-8") as f:
        setup_data = json.load(f)
    
    return validate_setup_data(
        setup_data,
        registry,
        context=context,
        source_path=str(path),
    )


def _validate_manager_resolution(
    data: dict,
    registry: DevicePluginRegistry,
    jsonschema,
) -> list[SetupDiagnostic]:
    """Validate manager resolution and schemas for all devices."""
    diagnostics = []
    
    for section_name, kind in SETUP_SECTION_TO_KIND.items():
        section_data = data.get(section_name)
        
        if section_name == "microscopeStand":
            if isinstance(section_data, dict):
                manager_name = section_data.get("managerName")
                if manager_name is not None:
                    diagnostics.extend(
                        _validate_device_manager(
                            registry=registry,
                            jsonschema=jsonschema,
                            section_name=section_name,
                            kind=kind,
                            device_name=None,
                            manager_name=manager_name,
                            manager_properties=section_data.get("managerProperties", {}),
                        )
                    )
            continue

        if not isinstance(section_data, dict):
            continue

        for device_name, device_entry in section_data.items():
            if not isinstance(device_entry, dict):
                continue
            manager_name = device_entry.get("managerName")
            if manager_name is None:
                continue

            diagnostics.extend(
                _validate_device_manager(
                    registry=registry,
                    jsonschema=jsonschema,
                    section_name=section_name,
                    device_name=device_name,
                    kind=kind,
                    manager_name=manager_name,
                    manager_properties=device_entry.get("managerProperties", {}),
                    simulate=device_entry.get("simulate"),
                )
            )
    
    return diagnostics


def _validate_device_manager(
    *,
    registry: DevicePluginRegistry,
    jsonschema,
    section_name: str,
    kind: str,
    device_name: str | None,
    manager_name: str,
    manager_properties: dict,
    simulate=None,
) -> list[SetupDiagnostic]:
    """Validate a single device's manager resolution and schema.

    A device that always simulates (``"simulate": "always"``) connects to
    nothing, so the schema's top-level ``anyOf`` -- the identity selectors a
    connection needs, as in HamamatsuManager's index/cameraModel/serial -- is
    not required of it.
    """
    diagnostics = []
    contribution = registry.resolve(kind, manager_name)
    resolved_via = None

    if contribution is not None:
        resolved_via = "registry"
    elif legacy_manager_exists(kind, manager_name):
        resolved_via = "legacy"
    elif kind == "stand" and registry.resolve(kind, f"{manager_name}_mock"):
        contribution = registry.resolve(kind, f"{manager_name}_mock")
        resolved_via = "registry-mock"
    elif kind == "stand" and legacy_manager_exists(kind, f"{manager_name}_mock"):
        resolved_via = "legacy-mock"
    else:
        # Unresolved manager
        path = (section_name, device_name, "managerName") if device_name else (section_name, "managerName")
        diagnostics.append(SetupDiagnostic(
            severity="error",
            code="manager.unresolved",
            message=f"Manager '{manager_name}' cannot be resolved for kind '{kind}'.",
            path=path,
        ))
        return diagnostics

    # If resolved via legacy fallback, emit a note
    if resolved_via in ("legacy", "legacy-mock"):
        path = (section_name, device_name, "managerName") if device_name else (section_name, "managerName")
        diagnostics.append(SetupDiagnostic(
            severity="note",
            code="manager.legacy-fallback",
            message=f"Manager '{manager_name}' resolved via legacy fallback.",
            path=path,
        ))

    # Schema validation: the contribution's own schema, else the generated
    # one -- for registered and legacy-scanned managers alike.
    schema = schema_for(kind, manager_name, contribution)
    if schema is not None and "anyOf" in schema:
        from imswitch.imcontrol.model.setup_migration import SIMULATE_ALWAYS, normalizeSimulate

        if normalizeSimulate(simulate) == SIMULATE_ALWAYS:
            schema = {key: value for key, value in schema.items() if key != "anyOf"}
    field_path = (section_name, device_name, "managerProperties") if device_name else (section_name, "managerProperties")
    if schema is not None and jsonschema is not None:
        for error_msg in validate_manager_properties(schema, manager_properties):
            diagnostics.append(SetupDiagnostic(
                severity="warning",
                code="manager.schema",
                message=error_msg,
                path=field_path,
            ))
    if schema is not None and isinstance(manager_properties, dict):
        from imswitch.imcontrol.model.configeditor import resources

        for canonical, spellings in resources.alias_conflicts(schema, manager_properties):
            others = ", ".join(f"'{s}'" for s in spellings if s != canonical)
            diagnostics.append(SetupDiagnostic(
                severity="warning",
                code="manager.alias-conflict",
                message=(f"'{canonical}' is also given as {others}; the manager reads "
                         f"'{canonical}' and ignores the other spelling."),
                path=field_path + (canonical,),
            ))

    return diagnostics


def _validate_kind_fields(data: dict, jsonschema) -> list[SetupDiagnostic]:
    """Each device entry's top-level keys against the generated ``kinds/<kind>.json``.

    The dataclass is the contract: a key of the wrong type, or a required
    key that is missing, loads as something the widgets do not expect
    (``infer_missing`` turns a missing required field into ``None``). A
    warning, because the file still loads.
    """
    if jsonschema is None:
        return []
    from imswitch.imcontrol.model.configeditor import resources

    diagnostics: list[SetupDiagnostic] = []
    for section_name, kind in SETUP_SECTION_TO_KIND.items():
        schema = resources.kind_schema_for(kind)
        section_data = data.get(section_name)
        if schema is None or section_data is None:
            continue
        if section_name == "microscopeStand":
            entries = {None: section_data} if isinstance(section_data, dict) else {}
        elif isinstance(section_data, dict):
            entries = section_data
        else:
            continue
        for device_name, device in entries.items():
            if not isinstance(device, dict):
                continue
            path = (section_name, device_name) if device_name is not None else (section_name,)
            for error_msg in validate_manager_properties(schema, device):
                diagnostics.append(SetupDiagnostic(
                    severity="warning",
                    code="kind.schema",
                    message=error_msg,
                    path=path,
                ))
    return diagnostics


def category_setting_keys() -> dict:
    """The category-wide settings ImSwitch reads (``deviceCategorySettings``),
    per category: the fields of the Config Studio's category schemas."""
    import json
    from pathlib import Path
    base = (Path(__file__).resolve().parents[2] / 'view' / 'configeditor'
            / 'builtin_templates' / 'categories')
    keys = {}
    for path in sorted(base.glob('*.json')) if base.is_dir() else ():
        try:
            schema = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        fields = schema.get('fields') or []
        keys[schema.get('category') or path.stem] = {
            f['key'] for f in fields if isinstance(f, dict) and 'key' in f}
    return keys


def _validate_category_settings(data: dict) -> list[SetupDiagnostic]:
    """A ``deviceCategorySettings`` key no category schema defines is read
    by nothing: say so, rather than let it look like a setting."""
    settings = data.get('deviceCategorySettings')
    if not isinstance(settings, dict):
        return []
    known = category_setting_keys()
    out = []
    for category, values in settings.items():
        if not isinstance(values, dict):
            continue
        read = known.get(category, set())
        for key in values:
            if key in read:
                continue
            where = (f'the only {category} settings ImSwitch reads are '
                     f'{", ".join(sorted(read))}' if read
                     else f'ImSwitch reads no {category}-wide settings')
            out.append(SetupDiagnostic(
                severity='warning', code='category.unread-key',
                message=f'deviceCategorySettings.{category}.{key} does nothing: {where}.',
                path=('deviceCategorySettings', category, key)))
    return out


def _validate_setup_values(data: dict) -> list[SetupDiagnostic]:
    """Every value the loader would drop or read differently, before ImControl does.

    The loader (``configfiletools.loadSetupInfo``) leaves out a value its
    field's type cannot read -- a blank or a word in a number field, a null
    written as the text ``"None"`` -- warns, and uses the default; it reads
    the string ``"false"`` as false. Both are found here with the loader's own
    rules (:func:`~imswitch.imcontrol.model.setup_file_values.findUnreadableSetupValues`),
    so the editor reports exactly what ImControl will do and the two cannot
    drift apart. A dropped value is an error: the file says something that
    will not happen. A quoted boolean is a warning: it is read as meant.
    """
    try:
        from imswitch.imcontrol.model.SetupInfo import SetupInfo
        from imswitch.imcontrol.model.setup_file_values import findUnreadableSetupValues
    except Exception:
        return []
    diagnostics: list[SetupDiagnostic] = []
    for fix in findUnreadableSetupValues(data, SetupInfo):
        if fix.dropped:
            diagnostics.append(SetupDiagnostic(
                severity="error",
                code="value.unreadable",
                message=(
                    f"Unreadable value: {fix.message} Correct it, or remove "
                    "the key to use the default on purpose."
                ),
                path=tuple(fix.path.split(".")),
            ))
        else:
            diagnostics.append(SetupDiagnostic(
                severity="warning",
                code="value.quoted_bool",
                message=f"{fix.message} Write it as true or false, without quotes.",
                path=tuple(fix.path.split(".")),
            ))
    return diagnostics


def _validate_roles(data: dict) -> list[SetupDiagnostic]:
    """Role rules (``schemas/roles/``): properties a consumer other than the manager reads.

    One evaluation serves the CLI and the editor's validation panel. A key
    the consumer requires and the device lacks is an error carrying the
    consumer's own message; an optional read the consumer has a stated
    fallback for is a note.
    """
    from imswitch.imcontrol.model.configeditor import resources, roles as roles_module

    diagnostics: list[SetupDiagnostic] = []
    for role in resources.roles():
        for finding in roles_module.evaluate(role, data):
            path = (finding.section, finding.name, "managerProperties")
            if finding.missing_required:
                diagnostics.append(SetupDiagnostic(
                    severity="error",
                    code="role.missing-required",
                    message=roles_module.message_for(role, finding),
                    path=path,
                ))
            for read in finding.missing_reads:
                if read.fallback:
                    diagnostics.append(SetupDiagnostic(
                        severity="note",
                        code="role.missing-read",
                        message=(f"'{read.key}' is not set for '{finding.name}'; "
                                 f"{role.get('title', role['role'])} assumes {read.fallback}."),
                        path=path + (read.key,),
                    ))
    return diagnostics


def _validate_daq_channels(data: dict) -> list[SetupDiagnostic]:
    """Validate DAQ channel assignments for conflicts."""
    diagnostics = []
    used_channels: dict[str, list[str]] = {}
    
    for category in DAQ_DEVICE_CATEGORIES:
        section_data = data.get(category)
        if not isinstance(section_data, dict):
            continue
        
        for device_name, device_entry in section_data.items():
            if not isinstance(device_entry, dict):
                continue
            
            for key in ("analogChannel", "digitalLine"):
                channel = device_entry.get(key)
                if channel and channel != "null":
                    used_channels.setdefault(channel, []).append(device_name)
    
    for channel, devices in used_channels.items():
        if len(devices) > 1:
            diagnostics.append(SetupDiagnostic(
                severity="error",
                code="daq.conflict",
                message=f"DAQ channel '{channel}' is used by multiple devices: {', '.join(devices)}.",
                path=("<daq>", channel),
            ))
    
    return diagnostics


def _builtin_improcess_ids() -> tuple[set | None, set | None]:
    """The built-in ImProcess reconstructor and processor ids, or ``(None, None)``.

    Read from ImProcess's own tables, built-ins only: drop-in plugins already
    loaded in this process are not built-in. ``None`` means "cannot tell", and
    the id checks are then skipped rather than guessed.
    """
    try:
        from imswitch.improcess.processors import available_processor_specs
        from imswitch.improcess.reconstructors import builtin_reconstructor_ids

        return (
            set(builtin_reconstructor_ids()),
            {spec[0] for spec in available_processor_specs(origin="builtin")},
        )
    except Exception:
        return None, None


#: Built-in ImProcess plugin ids that were retired, with what replaces them.
#: ImProcess skips them with a logged warning, so a setup that still lists one
#: loads; the editor says the same instead of calling the id unknown.
RETIRED_PLUGIN_IDS = {
    "monalisa-lattice": "monalisa",
    "monalisa-legacy": "monalisa",
}


def _plugin_id_diagnostics(
    key: str, noun: str, listed: list, builtin: set | None, dropin: set,
) -> list[SetupDiagnostic]:
    """Diagnostics for the ids listed under ``processing.<key>``.

    A built-in id is fine. A drop-in id is a warning: drop-ins are active
    whenever their file is present, so listing one only makes the setup fail
    to find it on a computer without the file. Any other id is an error:
    ImProcess skips it at startup. Without ``builtin`` an unknown id cannot be
    told from a built-in one, so only drop-in ids are reported.
    """
    builtin_ids = builtin or set()
    dropins = [i for i in listed if i not in builtin_ids and i in dropin]
    retired = [i for i in listed if i not in builtin_ids and i not in dropin
               and i in RETIRED_PLUGIN_IDS]
    unknown = (
        [i for i in listed if i not in builtin_ids and i not in dropin
         and i not in RETIRED_PLUGIN_IDS]
        if builtin_ids else []
    )
    found: list[SetupDiagnostic] = []
    if retired:
        replacements = sorted({RETIRED_PLUGIN_IDS[i] for i in retired})
        found.append(SetupDiagnostic(
            severity="warning",
            code=f"xref.processing.retired-{noun}",
            message=(
                f"processing.{key} lists {retired}, which ImProcess no longer has; "
                f"the setup loads without them. Remove them (use "
                f"{', '.join(repr(r) for r in replacements)} instead)."
            ),
            path=("processing", key),
        ))
    if dropins:
        found.append(SetupDiagnostic(
            severity="warning",
            code=f"xref.processing.dropin-{noun}",
            message=(
                f"processing.{key} lists {dropins}, a drop-in plugin on this computer; "
                f"drop-ins are active whenever their file is present, so listing it "
                f"makes the setup fail to find it on computers without the file."
            ),
            path=("processing", key),
        ))
    if unknown:
        found.append(SetupDiagnostic(
            severity="error",
            code=f"xref.processing.unknown-{noun}",
            message=(
                f"processing.{key} contains unknown plugin ID(s): {unknown}. "
                f"ImProcess skips unknown ids at startup."
            ),
            path=("processing", key),
        ))
    return found


def _validate_cross_references(data: dict, context: ValidationContext | None) -> list[SetupDiagnostic]:
    """Validate cross-references between sections."""
    diagnostics = []
    
    detectors = data.get("detectors") or {}
    positioners = data.get("positioners") or {}
    rs232s = data.get("rs232devices") or {}
    widgets = data.get("availableWidgets") or []
    
    # focusLock ⇄ detector forFocusLock
    focus_dets = [n for n, d in detectors.items() if d.get("forFocusLock")]
    fl = data.get("focusLock")
    
    if focus_dets and not fl:
        diagnostics.append(SetupDiagnostic(
            severity="error",
            code="xref.focuslock.missing-section",
            message=f"Detector(s) flagged forFocusLock={focus_dets} but no focusLock section.",
            path=("focusLock",),
        ))
    
    if fl:
        if not focus_dets:
            diagnostics.append(SetupDiagnostic(
                severity="error",
                code="xref.focuslock.no-detector",
                message="focusLock section present but no detector has forFocusLock=true.",
                path=("focusLock",),
            ))
        
        cam = fl.get("camera")
        pos = fl.get("positioner")
        
        if cam and cam not in detectors:
            diagnostics.append(SetupDiagnostic(
                severity="error",
                code="xref.focuslock.camera-undefined",
                message=f"focusLock.camera='{cam}' is not a defined detector.",
                path=("focusLock", "camera"),
            ))
        elif cam and not detectors.get(cam, {}).get("forFocusLock"):
            diagnostics.append(SetupDiagnostic(
                severity="warning",
                code="xref.focuslock.camera-not-flagged",
                message=f"focusLock.camera='{cam}' exists but does not have forFocusLock=true.",
                path=("focusLock", "camera"),
            ))
        
        if pos and pos not in positioners:
            diagnostics.append(SetupDiagnostic(
                severity="error",
                code="xref.focuslock.positioner-undefined",
                message=f"focusLock.positioner='{pos}' is not a defined positioner.",
                path=("focusLock", "positioner"),
            ))
        elif pos:
            # A scanned positioner carrying the focus axis is assumed to be the
            # same physical actuator, because it usually is -- one piezo
            # addressed as an analog scanner and as a serial positioner. The
            # focus lock then yields for those scans. Say so explicitly with
            # physicalActuator: matching ids confirm it, differing ids declare
            # two genuinely separate stages and keep the lock running.
            focusInfo = positioners.get(pos) or {}
            focusAxes = set(focusInfo.get("axes") or [])
            focusActuator = focusInfo.get("physicalActuator")
            ambiguous = sorted(
                name for name, info in positioners.items()
                if name != pos
                and (info or {}).get("forScanning")
                and focusAxes & set((info or {}).get("axes") or [])
                and not (focusActuator and (info or {}).get("physicalActuator"))
            )
            if ambiguous:
                diagnostics.append(SetupDiagnostic(
                    severity="warning",
                    code="xref.focuslock.shared-actuator",
                    message=(
                        f"focusLock.positioner='{pos}' shares an axis with "
                        f"scanned positioner(s) {ambiguous}. The focus lock "
                        f"will assume they drive the same actuator and pause "
                        f"during those scans. Set 'physicalActuator' on both "
                        f"to state this explicitly -- equal ids to confirm, "
                        f"different ids if they are independent stages."
                    ),
                    path=("focusLock", "positioner"),
                ))

    # autofocus ⇄ devices
    af = data.get("autofocus")
    if af:
        cam = af.get("camera")
        pos = af.get("positioner")
        
        if cam and cam not in detectors:
            diagnostics.append(SetupDiagnostic(
                severity="error",
                code="xref.autofocus.camera-undefined",
                message=f"autofocus.camera='{cam}' is not a defined detector.",
                path=("autofocus", "camera"),
            ))
        
        if pos and pos not in positioners:
            diagnostics.append(SetupDiagnostic(
                severity="error",
                code="xref.autofocus.positioner-undefined",
                message=f"autofocus.positioner='{pos}' is not a defined positioner.",
                path=("autofocus", "positioner"),
            ))
    
    # tiling ⇄ positioners + optional camera
    tl = data.get("tiling")
    if tl:
        xy = tl.get("xyPositioner")
        z = tl.get("zPositioner")
        cam = tl.get("camera")
        
        if xy and xy not in positioners:
            diagnostics.append(SetupDiagnostic(
                severity="error",
                code="xref.tiling.xypositioner-undefined",
                message=f"tiling.xyPositioner='{xy}' is not a defined positioner.",
                path=("tiling", "xyPositioner"),
            ))
        
        if z and z not in positioners:
            diagnostics.append(SetupDiagnostic(
                severity="error",
                code="xref.tiling.zpositioner-undefined",
                message=f"tiling.zPositioner='{z}' is not a defined positioner.",
                path=("tiling", "zPositioner"),
            ))
        
        if cam and cam not in detectors:
            diagnostics.append(SetupDiagnostic(
                severity="error",
                code="xref.tiling.camera-undefined",
                message=f"tiling.camera='{cam}' is not a defined detector.",
                path=("tiling", "camera"),
            ))
    
    # scan ⇄ forScanning positioners
    if data.get("scan"):
        scanning = [n for n, p in positioners.items() if p.get("forScanning")]
        if not scanning:
            diagnostics.append(SetupDiagnostic(
                severity="warning",
                code="xref.scan.no-scanning-positioner",
                message="scan section present but no positioner has forScanning=true.",
                path=("scan",),
            ))
    
    # etSTED ⇄ scan
    if data.get("etSTED") and not data.get("scan"):
        diagnostics.append(SetupDiagnostic(
            severity="warning",
            code="xref.etsted.no-scan",
            message="etSTED present but no scan section.",
            path=("etSTED",),
        ))
    
    # processing ⇄ reconstructor/processor IDs
    processing = data.get("processing")
    if processing:
        # Built-in ids: from the context, else from ImProcess's own tables.
        known_reconstructors = None
        known_processors = None

        if context and context.known_reconstructor_ids:
            known_reconstructors = set(context.known_reconstructor_ids)
        if context and context.known_processor_ids:
            known_processors = set(context.known_processor_ids)
        if known_reconstructors is None or known_processors is None:
            builtin_reconstructors, builtin_processors = _builtin_improcess_ids()
            if known_reconstructors is None:
                known_reconstructors = builtin_reconstructors
            if known_processors is None:
                known_processors = builtin_processors

        dropin_reconstructors = set(getattr(context, "dropin_reconstructor_ids", None) or ())
        dropin_processors = set(getattr(context, "dropin_processor_ids", None) or ())

        reconstructors = processing.get("reconstructors")
        processors = processing.get("processors")

        if reconstructors is not None:
            if not isinstance(reconstructors, list) or not reconstructors:
                diagnostics.append(SetupDiagnostic(
                    severity="error",
                    code="xref.processing.reconstructors-invalid",
                    message="processing.reconstructors must be a non-empty list of ImProcess reconstructor IDs.",
                    path=("processing", "reconstructors"),
                ))
            else:
                diagnostics.extend(_plugin_id_diagnostics(
                    "reconstructors", "reconstructor", reconstructors,
                    known_reconstructors, dropin_reconstructors,
                ))

        if processors is not None:
            if not isinstance(processors, list):
                diagnostics.append(SetupDiagnostic(
                    severity="error",
                    code="xref.processing.processors-invalid",
                    message="processing.processors must be a list of ImProcess processor IDs.",
                    path=("processing", "processors"),
                ))
            else:
                diagnostics.extend(_plugin_id_diagnostics(
                    "processors", "processor", processors,
                    known_processors, dropin_processors,
                ))

    # microscopeStand ⇄ rs232devices
    ms = data.get("microscopeStand")
    if ms:
        port = ms.get("rs232device")
        if port and port not in rs232s:
            diagnostics.append(SetupDiagnostic(
                severity="error",
                code="xref.microscopestand.rs232-undefined",
                message=f"microscopeStand.rs232device='{port}' is not a defined RS232 connection.",
                path=("microscopeStand", "rs232device"),
            ))
    
    # availableWidgets ↔ matching sections
    if context and context.widget_requires_section:
        for widget, section_key in context.widget_requires_section.items():
            if widget in widgets and not data.get(section_key):
                diagnostics.append(SetupDiagnostic(
                    severity="warning",
                    code="widget.missing-section",
                    message=f"Widget '{widget}' is enabled but no '{section_key}' section is configured.",
                    path=("availableWidgets",),
                    fix=SetupFix("configure_section", section_key),
                ))
    
    # Legacy / dormant section notes
    if data.get("pulseStreamer") and (data["pulseStreamer"] or {}).get("ipAddress"):
        diagnostics.append(SetupDiagnostic(
            severity="note",
            code="legacy.pulsestreamer",
            message="pulseStreamer is configured but MasterController no longer constructs PulseStreamerManager. Use teensyPulse instead.",
            path=("pulseStreamer",),
        ))
    
    if data.get("slm"):
        diagnostics.append(SetupDiagnostic(
            severity="note",
            code="legacy.slm-singular",
            message="slm (singular) is no longer read: the single-SLM panel was removed. Configure the SLM in the slms section and use the SLMs panel.",
            path=("slm",),
        ))
    
    return diagnostics
