"""How a result gets written: planned, staged, published, receipted.

A save used to be "call ``imwrite`` and hope". Two things were wrong with
that. A writer that produces several files (a TIFF and its drift vectors, a
Picasso HDF5 and its YAML) could crash between them and leave half; and
nothing said afterwards *which* files had been written, so a result could
not describe its own artifact in its provenance.

The protocol here is the same for every result type:

1. **plan** -- the result names every file it will produce
   (:meth:`ProcessingResult.plan_save`), before anything is written;
2. **preflight** -- none of them may exist unless overwriting was asked for;
3. **stage** -- the writer writes all of them into a staging directory
   beside the target, embedding the provenance *document* (graph plus the
   artifact record derived from the plan) wherever the container allows;
4. **publish** -- companions first, the primary last, each by an atomic
   rename, so a reader that sees the primary sees the companions too;
5. **receipt** -- what was actually published, kept on the result.

Any failure removes the staging directory and whatever this save had
already published; the target directory is left as it was found.
"""

from __future__ import annotations

import json
import errno
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from imswitch.imcommon.algorithms.spatial_frame import mint_uid
from imswitch.improcess.model.footprint import HISTORY_KEY, history_of
from imswitch.improcess.model.provenance import PROVENANCE_KEY, graph_of, output_of

#: User-facing format names -> canonical ids.
FORMAT_ALIASES = {
    "tif": "tiff", "tiff": "tiff", "ome.tif": "tiff", "ome.tiff": "tiff", "ome-tiff": "tiff",
    "h5": "hdf5", "hdf": "hdf5", "hdf5": "hdf5",
    "zarr": "zarr", "ome.zarr": "zarr", "ome-zarr": "zarr",
    "csv": "csv", "txt": "csv",
    "json": "json",
    "picasso": "picasso", "napari-storm": "picasso",
    "thunderstorm": "thunderstorm", "thunderstorm-csv": "thunderstorm",
    "imagej": "imagej", "imagej-tiff": "imagej",
}

#: Suffix a format gets when the caller's path has none that fits.
DEFAULT_SUFFIX = {
    "tiff": ".ome.tif", "hdf5": ".h5", "zarr": ".ome.zarr", "csv": ".csv",
    "json": ".json", "picasso": ".hdf5", "imagej": ".tif", "thunderstorm": ".csv",
}

#: Companion carrying the document for containers with no metadata slot.
COMPANION_SUFFIX = ".provenance.json"


class SaveError(RuntimeError):
    """The save could not be completed; nothing was left half-written."""


class UnsupportedSaveFormat(ValueError):
    """The result cannot be written in the requested format."""


def normalize_format(fmt: str | None, path: Path | None = None) -> str:
    """Canonical format id for ``fmt`` (or for ``path``'s suffix)."""
    if fmt:
        key = str(fmt).lower().lstrip(".")
        if key in FORMAT_ALIASES:
            return FORMAT_ALIASES[key]
        raise UnsupportedSaveFormat(f"unknown save format {fmt!r}")
    if path is not None:
        name = Path(path).name.lower()
        for suffix, canonical in sorted(FORMAT_ALIASES.items(), key=lambda kv: -len(kv[0])):
            if name.endswith("." + suffix):
                return canonical
    raise UnsupportedSaveFormat("no format given and none recognisable from the path")


# --------------------------------------------------------------------------
# what a save dialog offers
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class SaveChoice:
    """One entry of a save dialog: a label, the format it writes, its suffix.

    The *entry* decides the format, not the suffix of the name typed: two
    entries may share a suffix (a plain CSV and a ThunderSTORM CSV), and
    ``.hdf5`` alone does not say whose layout is inside. ``also`` lists the
    other suffixes a typed name may end in without the default one being
    appended (``.tif`` for an OME-TIFF).
    """

    label: str
    fmt: str
    suffix: str
    also: tuple[str, ...] = ()

    @property
    def suffixes(self) -> tuple[str, ...]:
        return (self.suffix, *self.also)

    @property
    def name_filter(self) -> str:
        """The Qt name filter of this entry, e.g. ``OME-TIFF (*.ome.tif)``."""
        return f"{self.label} (*{self.suffix})"

    def accepts(self, path) -> bool:
        """Whether ``path`` already ends in a suffix of this entry."""
        name = Path(path).name.lower()
        return any(name.endswith(suffix) for suffix in self.suffixes)

    def with_suffix(self, path) -> Path:
        """``path``, with the default suffix appended when it has none that fits.

        Appended, never substituted: ``sample.v1`` becomes ``sample.v1.csv``.
        """
        path = Path(path)
        return path if self.accepts(path) else path.with_name(path.name + self.suffix)


#: The dialog entry of each canonical format, for a result that does not say
#: otherwise (:meth:`ProcessingResult.save_choices`).
FORMAT_CHOICES: dict[str, SaveChoice] = {
    "tiff": SaveChoice("OME-TIFF", "tiff", ".ome.tif", (".ome.tiff", ".tif", ".tiff")),
    "hdf5": SaveChoice("HDF5", "hdf5", ".h5", (".hdf5", ".hdf")),
    "zarr": SaveChoice("OME-Zarr", "zarr", ".ome.zarr", (".zarr",)),
    "csv": SaveChoice("CSV", "csv", ".csv", (".txt",)),
    "json": SaveChoice("JSON", "json", ".json"),
    "imagej": SaveChoice("ImageJ TIFF", "imagej", ".tif", (".tiff",)),
    "picasso": SaveChoice("Picasso HDF5", "picasso", ".hdf5"),
    "thunderstorm": SaveChoice("ThunderSTORM CSV", "thunderstorm", ".csv"),
}

#: What a result with no ``supported_formats`` of its own is offered: the
#: three image containers, OME-TIFF first because every other program reads it.
IMAGE_FORMATS = ("tiff", "hdf5", "zarr")


def choices_for_formats(formats) -> tuple[SaveChoice, ...]:
    """The dialog entries for ``formats``, in that order, duplicates dropped."""
    choices: list[SaveChoice] = []
    for fmt in formats:
        canonical = normalize_format(fmt)
        if all(choice.fmt != canonical for choice in choices):
            choices.append(FORMAT_CHOICES[canonical])
    return tuple(choices)


def save_choices_for(result) -> tuple[SaveChoice, ...]:
    """What a save dialog offers for ``result``, the default first.

    A result answers through ``save_choices()``; one that predates it (or is
    only result-shaped) is offered its ``supported_formats`` in the order it
    declares them, and the three image containers when it declares none.
    Never empty, and never a format the result would refuse.
    """
    own = getattr(result, "save_choices", None)
    if callable(own):
        choices = tuple(own())
        if choices:
            return choices
    formats = tuple(getattr(result, "supported_formats", None) or IMAGE_FORMATS)
    return choices_for_formats(formats)


def dialog_filter(choices) -> str:
    """The Qt name-filter string listing ``choices``, in order."""
    return ";;".join(choice.name_filter for choice in choices)


def choice_for_filter(choices, selected_filter) -> SaveChoice | None:
    """The entry whose name filter the dialog reports as selected, if any."""
    wanted = " ".join(str(selected_filter or "").split())
    if not wanted:
        return None
    for choice in choices:
        if choice.name_filter == wanted:
            return choice
    return None


def choice_for_path(choices, path) -> SaveChoice | None:
    """The entry a typed name points at when the dialog named no filter.

    The first entry (in dialog order) one of whose suffixes the name ends in;
    ``None`` when no entry fits.
    """
    for choice in choices:
        if choice.accepts(path):
            return choice
    return None


def resolve_save_target(result, path, selected_filter=None) -> tuple[Path, str]:
    """``(path, format)`` for a name picked in a save dialog for ``result``.

    The selected filter decides; the suffix of the name is only consulted
    when the dialog reported no filter this result offers. A name with no
    suffix that fits gets the entry's default one.
    """
    choices = save_choices_for(result)
    choice = (choice_for_filter(choices, selected_filter)
              or choice_for_path(choices, path)
              or choices[0])
    return choice.with_suffix(path), choice.fmt


def supported_formats(result) -> tuple[str, ...]:
    """Canonical ids of the formats ``result`` saves in, in its own order."""
    return tuple(normalize_format(f) for f in getattr(result, "supported_formats", ()) or ())


def is_image_result(result) -> bool:
    """Whether ``result`` is written as an image (it can be a TIFF)."""
    return "tiff" in supported_formats(result)


def save_suffix(result, fmt: str) -> str:
    """The suffix a file of ``result`` in ``fmt`` gets.

    ``.ome.zarr`` promises an OME-NGFF image, so a table or a set of points
    in Zarr is a plain ``.zarr``.
    """
    if fmt == "zarr" and not is_image_result(result):
        return ".zarr"
    return DEFAULT_SUFFIX[fmt]


def format_for_result(result, wanted: str | None = None,
                      among: tuple[str, ...] | None = None) -> str:
    """The format to save ``result`` in when ``wanted`` is only a preference.

    ``wanted`` when the result supports it. Otherwise the nearest thing that
    keeps everything: HDF5 or Zarr (Zarr first when Zarr was asked for), then
    whatever the result lists first. ``among`` restricts the choice, for a
    caller that can only use some formats. Raises
    :class:`UnsupportedSaveFormat` when nothing fits.
    """
    supported = supported_formats(result) or ("tiff", "hdf5", "zarr")
    if among is not None:
        supported = tuple(fmt for fmt in supported if fmt in among)
    wanted = normalize_format(wanted) if wanted else None
    if wanted in supported:
        return wanted
    containers = ("zarr", "hdf5") if wanted == "zarr" else ("hdf5", "zarr")
    for fmt in (*containers, *supported):
        if fmt in supported:
            return fmt
    raise UnsupportedSaveFormat(
        f"{type(result).__name__} cannot be written in any of "
        f"{', '.join(among or ()) or 'the available formats'}"
    )


def choices_for_result(result) -> tuple:
    """Dialog entries for ``result``'s formats, in the order it declares them.

    As :func:`choices_for_formats`, except that Zarr is offered as a plain
    ``.zarr`` for a result that is not an image (see :func:`save_suffix`).
    """
    choices = choices_for_formats(supported_formats(result) or IMAGE_FORMATS)
    if is_image_result(result) or not supported_formats(result):
        return choices
    return tuple(
        SaveChoice("Zarr", "zarr", ".zarr") if choice.fmt == "zarr" else choice
        for choice in choices
    )


# --------------------------------------------------------------------------
# plan, document, receipt
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class SavePlan:
    """Every file a save will produce, known before writing starts."""

    primary: Path
    fmt: str
    companions: tuple[Path, ...] = ()

    def __post_init__(self):
        object.__setattr__(self, "primary", Path(self.primary))
        object.__setattr__(self, "companions", tuple(Path(p) for p in self.companions))
        for companion in self.companions:
            if companion.parent != self.primary.parent:
                raise SaveError(
                    f"companion {companion} must live beside the primary {self.primary}"
                )

    @property
    def files(self) -> tuple[Path, ...]:
        return (self.primary, *self.companions)

    @property
    def directory(self) -> Path:
        return self.primary.parent

    def relative_names(self) -> list[str]:
        return [path.name for path in self.files]

    def staged(self, stage_dir: Path) -> "SavePlan":
        """The same plan with every file moved into ``stage_dir``."""
        stage_dir = Path(stage_dir)
        return SavePlan(
            stage_dir / self.primary.name, self.fmt,
            tuple(stage_dir / companion.name for companion in self.companions),
        )

    def companion(self, suffix: str) -> Path:
        """``primary`` with its suffix replaced, for naming companions."""
        return self.primary.with_name(self.primary.stem.split(".")[0] + suffix)


@dataclass(frozen=True)
class SaveReceipt:
    """What a save actually published."""

    primary: Path
    files: tuple[Path, ...]
    fmt: str
    node: str = ""
    port: str = ""
    #: Scaffolding (staging/backup directories) that could not be removed
    #: after a successful publish, each with the reason. Empty normally.
    leftovers: tuple[str, ...] = ()


@dataclass
class ProvenanceDocument:
    """What a file carries: the graph and the artifact that is the file itself.

    ``graph`` is the computational provenance (may be ``None`` for a result
    that has none, or for a file written before the graph existed). ``artifact``
    describes this very file: which node/port it materialises, the format, and
    every file the save produced. ``history`` is the schema-0 linear list, kept
    so old files and old readers meet in the middle.
    """

    graph: dict | None = None
    artifact: dict | None = None
    history: list = field(default_factory=list)

    @property
    def schema(self) -> int:
        if isinstance(self.graph, dict):
            return int(self.graph.get("schema", 1) or 1)
        return 0

    @property
    def node(self) -> str:
        return str((self.artifact or {}).get("node") or "")

    @property
    def port(self) -> str:
        return str((self.artifact or {}).get("port") or "")

    def to_dict(self) -> dict:
        payload: dict[str, Any] = {"schema": self.schema}
        if self.graph is not None:
            payload["graph"] = self.graph
        if self.artifact is not None:
            payload["artifact"] = self.artifact
        if self.history:
            payload[HISTORY_KEY] = list(self.history)
        return payload

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, default=str)

    @classmethod
    def from_dict(cls, payload: Any, *, strict: bool = False) -> "ProvenanceDocument":
        """The document in ``payload``.

        With ``strict`` the payload was *declared* to be a provenance
        document, so a field that is present with the wrong type is corrupt
        provenance, not an absent one: ``schema`` must be an integer,
        ``graph`` and ``artifact`` objects, the history a list.
        """
        if not isinstance(payload, dict):
            if strict:
                raise ValueError("the declared provenance is not a JSON object")
            return cls()
        if strict:
            for key, expected, name in (
                ("schema", int, "an integer"), ("graph", dict, "an object"),
                ("artifact", dict, "an object"), (HISTORY_KEY, list, "a list"),
            ):
                if key in payload and payload[key] is not None and (
                    not isinstance(payload[key], expected) or isinstance(payload[key], bool)
                ):
                    raise ValueError(f"the declared provenance's {key!r} is not {name}")
        graph = payload.get("graph")
        if graph is None and isinstance(payload.get("nodes"), dict):
            graph = payload                       # a bare graph
        history = payload.get(HISTORY_KEY) or []
        return cls(
            graph=graph if isinstance(graph, dict) else None,
            artifact=payload.get("artifact") if isinstance(payload.get("artifact"), dict) else None,
            history=list(history) if isinstance(history, list) else [],
        )

    @classmethod
    def from_json(cls, text: str, *, strict: bool = False) -> "ProvenanceDocument":
        """The document in ``text``.

        Tolerant by default (a description that is not JSON is simply not
        provenance). With ``strict`` the text was *declared* to be a
        provenance document, and anything but a well-formed JSON object is
        an error (see :meth:`from_dict`).
        """
        try:
            payload = json.loads(text)
        except (TypeError, ValueError) as exc:
            if strict:
                raise ValueError(f"the declared provenance is not valid JSON: {exc}") from exc
            return cls()
        if not isinstance(payload, dict) and not strict:
            return cls()
        return cls.from_dict(payload, strict=strict)


def artifact_record(plan: SavePlan, result) -> dict:
    """The ``artifact`` entry for a file written from ``plan``."""
    graph = graph_of(result)
    node, port = output_of(graph) if graph else ("", "")
    artifact = {
        "node": node,
        "port": port,
        "fmt": plan.fmt,
        "primary": plan.primary.name,
        "files": plan.relative_names(),
        "result_uid": str(getattr(result, "result_uid", "") or ""),
        # Preserve the exact user-facing reconstruction-object name separately
        # from the producing plugin label. Session may use a concise provenance
        # summary (for example ``MoNaLISA - Fast``), while reopening the saved
        # result should restore the same name it originally had in the
        # Reconstruction objects list.
        "result_name": str(getattr(result, "name", "") or ""),
    }
    # Keep the actual completed T coverage with saved provenance. Requested
    # scope alone would mislabel a saved result from an interrupted live run.
    assembly = (getattr(result, "metadata", None) or {}).get("result_assembly")
    if isinstance(assembly, dict) and assembly.get("relation") == "timepoint":
        artifact["result_assembly"] = assembly
    return artifact


def document_for(result, plan: SavePlan) -> ProvenanceDocument:
    graph = graph_of(result)
    return ProvenanceDocument(
        graph=graph,
        artifact=artifact_record(plan, result),
        history=history_of(result),
    )


# --------------------------------------------------------------------------
# embedding helpers for writers
# --------------------------------------------------------------------------

def embed_hdf5(handle, document: ProvenanceDocument) -> None:
    """Root attribute on an open h5py file/group (JSON text).

    The linear ``processing_history`` attribute is left to the writer that
    already produces it, as JSON text, so existing readers keep working.
    """
    handle.attrs[PROVENANCE_KEY] = document.to_json()
    if HISTORY_KEY not in handle.attrs:
        handle.attrs[HISTORY_KEY] = json.dumps(document.history, ensure_ascii=False, default=str)


def embed_hdf5_path(path: Path, document: ProvenanceDocument) -> None:
    """Embed into an HDF5 file a writer has already closed."""
    import h5py

    with h5py.File(str(path), "a") as handle:
        embed_hdf5(handle, document)


def embed_zarr(root, document: ProvenanceDocument) -> None:
    """Group attribute (JSON text, as in HDF5).

    Text, not an object: Zarr indents its attribute JSON, and a provenance
    that holds the provenance of a result it was reloaded from would be
    indented one level deeper on every save-and-reload cycle, so the file
    would grow faster with every cycle. Readers accept both forms.
    """
    attributes = dict(root.attrs)
    attributes[PROVENANCE_KEY] = document.to_json()
    if HISTORY_KEY not in attributes:
        attributes[HISTORY_KEY] = json.dumps(document.history, ensure_ascii=False, default=str)
    root.attrs.update(attributes)


def description_payload(document: ProvenanceDocument, extra: dict | None = None) -> dict:
    """The JSON object a TIFF ``Description`` carries."""
    payload: dict[str, Any] = dict(extra or {})
    payload[PROVENANCE_KEY] = document.to_dict()
    if document.history:
        payload[HISTORY_KEY] = list(document.history)
    return payload


def strip_format_suffix(name: str) -> str:
    """``name`` without its recognised format suffix, and nothing else.

    ``sample.v1.csv`` -> ``sample.v1``: only the format suffix goes, so two
    files that differ before it keep distinct companions.
    """
    lowered = name.lower()
    for suffix in sorted(FORMAT_ALIASES, key=len, reverse=True):
        if lowered.endswith("." + suffix):
            return name[: -(len(suffix) + 1)]
    return Path(name).stem if "." in name else name


def companion_json_path(primary: Path) -> Path:
    primary = Path(primary)
    return primary.with_name(strip_format_suffix(primary.name) + COMPANION_SUFFIX)


def write_companion_json(primary: Path, document: ProvenanceDocument) -> Path:
    """The document as a listed sidecar, for containers with no metadata slot (CSV)."""
    path = companion_json_path(primary)
    path.write_text(document.to_json(), encoding="utf-8")
    return path


# --------------------------------------------------------------------------
# the protocol
# --------------------------------------------------------------------------

def save_result(result, path, fmt: str | None = None, *, overwrite: bool = False) -> SaveReceipt:
    """Write ``result`` to ``path`` through the staged protocol; returns the receipt."""
    path = Path(path)
    fmt = normalize_format(fmt, path)
    supported = supported_formats(result)
    if supported and fmt not in supported:
        raise UnsupportedSaveFormat(
            f"{type(result).__name__} cannot be written as {fmt!r}; "
            f"it supports {', '.join(supported)}"
        )
    plan = result.plan_save(path, fmt)
    if not isinstance(plan, SavePlan):
        raise SaveError(f"{type(result).__name__}.plan_save did not return a SavePlan")

    # 2. preflight (the final no-clobber guarantee is the publish step's
    #    link-based rename; this check is for a readable error before work)
    if not overwrite:
        existing = [str(p) for p in plan.files if p.exists()]
        if existing:
            raise FileExistsError(f"refusing to overwrite: {', '.join(existing)}")
    plan.directory.mkdir(parents=True, exist_ok=True)

    # 3. stage
    token = mint_uid('save')[-8:]
    stage_dir = plan.directory / f".{plan.primary.name}.staging-{token}"
    stage_dir.mkdir()
    backup_dir = plan.directory / f".{plan.primary.name}.backup-{token}"
    staged = plan.staged(stage_dir)
    document = document_for(result, plan)
    published: list[Path] = []
    backups: list[tuple[Path, Path]] = []      # (original target, where it was moved)
    try:
        result.write_files(staged, document)
        missing = [p.name for p in staged.files if not p.exists()]
        if missing:
            raise SaveError(
                f"{type(result).__name__} planned {missing} but did not write them"
            )
        unplanned = sorted(p.name for p in stage_dir.iterdir() if p not in staged.files)
        if unplanned:
            raise SaveError(
                f"{type(result).__name__} wrote files it did not plan: {unplanned}"
            )
        # 4a. overwrite: move what exists aside first, so a failure below can
        #     put it back exactly as it was
        if overwrite:
            for target in plan.files:
                if target.exists() or target.is_symlink():
                    backup_dir.mkdir(exist_ok=True)
                    moved = backup_dir / target.name
                    os.replace(target, moved)
                    backups.append((target, moved))
        # 4b. publish: companions first, primary last. ``_publish`` records
        #     the target in ``published`` the moment it exists, so a failure
        #     anywhere after that point (even inside the publish itself) is
        #     rolled back rather than left as a half-published result.
        for staged_file, target in zip(staged.files[1:], plan.files[1:]):
            _publish(staged_file, target, published)
        _publish(staged.primary, plan.primary, published)
    except Exception as exc:
        # Rollback. Every step of it can fail too, and a rollback that
        # fails silently is how a "failed" save leaves files behind: each
        # problem is collected and every leftover path is named.
        leftovers = []
        for target in published:
            problem = _remove(target)
            if problem:
                leftovers.append(f"{target} (published, not removed: {problem})")
        not_restored = []
        for target, moved in backups:
            try:
                os.replace(moved, target)
            except OSError as restore_exc:
                not_restored.append(f"{target} (kept at {moved}: {restore_exc})")
        problem = _remove(stage_dir)
        if problem:
            leftovers.append(f"{stage_dir} (staging, not removed: {problem})")
        if not not_restored:
            problem = _remove(backup_dir) if backup_dir.exists() else ""
            if problem:
                leftovers.append(f"{backup_dir} (backup, not removed: {problem})")
        if not_restored or leftovers:
            # Keep the backup directory when the previous files could not be
            # put back (it holds the only copy) and say exactly what is left
            # on disk, instead of reporting just the original error.
            parts = [str(exc)]
            if not_restored:
                parts.append("the previous file(s) could not be restored: " + "; ".join(not_restored))
            if leftovers:
                parts.append("left behind: " + "; ".join(leftovers))
            raise SaveError("; ".join(parts)) from exc
        raise
    # The publish succeeded; the scaffolding goes. If it cannot, the save
    # is still a save, but a hidden backup or staging directory left beside
    # the result is reported on the receipt and logged, never hidden.
    leftovers: tuple[str, ...] = tuple(
        f"{directory} ({label}, not removed: {problem})"
        for directory, label in ((stage_dir, "staging"), (backup_dir, "backup"))
        if directory.exists() for problem in [_remove(directory)] if problem
    )
    if leftovers:
        _log().warning("Saved %s, but could not clean up: %s", plan.primary, "; ".join(leftovers))

    graph = graph_of(result)
    node, port = output_of(graph) if graph else ("", "")
    receipt = SaveReceipt(primary=plan.primary, files=plan.files, fmt=fmt, node=node, port=port,
                          leftovers=leftovers)
    artifacts = getattr(result, "artifacts", None)
    if isinstance(artifacts, list):
        artifacts.append(receipt)
    return receipt


def _publish(staged: Path, target: Path, published: list[Path]) -> None:
    """Move a staged file to its name without ever replacing an existing one.

    A hard link fails atomically when the target exists, which closes the
    gap between the preflight check and the rename that a plain
    ``os.replace`` leaves open. Directories (Zarr groups) cannot be
    hard-linked; for those an existence check followed by a rename is the
    best POSIX offers, and the window is documented rather than hidden.

    ``target`` is appended to ``published`` as soon as it exists, *before*
    any further step, so the caller's rollback covers a failure inside this
    function too. A target that already existed is never appended: it is
    not ours to remove.
    """
    if staged.is_dir() and not staged.is_symlink():
        if target.exists() or target.is_symlink():
            raise FileExistsError(f"refusing to overwrite: {target}")
        os.rename(staged, target)
        published.append(target)
        return
    try:
        os.link(staged, target)          # atomic no-clobber
    except FileExistsError:
        raise FileExistsError(f"refusing to overwrite: {target}") from None
    except OSError as exc:
        if _same_file(staged, target):
            # The link was made and the error came after: the target is
            # ours, and the caller's rollback must know that.
            published.append(target)
            raise
        if (exc.errno not in _NO_HARDLINK_ERRNOS
                and getattr(exc, "winerror", None) not in _NO_HARDLINK_WINERRORS):
            raise
        # A filesystem without hard links: fall back to the guarded rename.
        if target.exists() or target.is_symlink():
            raise FileExistsError(f"refusing to overwrite: {target}") from None
        os.rename(staged, target)
        published.append(target)
        return
    published.append(target)
    try:
        os.unlink(staged)
    except OSError:
        # The link *is* the published file; the staged name goes with the
        # staging directory. Not a failure of the save.
        pass


#: ``os.link`` errors that mean "this filesystem cannot", not "this failed".
_NO_HARDLINK_ERRNOS = frozenset(
    code for code in (
        getattr(errno, "EPERM", None), getattr(errno, "EOPNOTSUPP", None),
        getattr(errno, "ENOTSUP", None), getattr(errno, "EXDEV", None),
        getattr(errno, "EMLINK", None), getattr(errno, "EACCES", None),
    ) if code is not None
)

#: The same on Windows, where a network share or an exFAT/FAT32 drive refuses
#: hard links with ERROR_INVALID_FUNCTION (1) or ERROR_NOT_SUPPORTED (50).
#: Python maps both to EINVAL, too broad to match by errno.
_NO_HARDLINK_WINERRORS = frozenset({1, 50})


def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _log():
    from imswitch.imcommon.model import initLogger

    return initLogger("ImProcessSave", tryInheritParent=False)


def _remove(target: Path) -> str:
    """Remove ``target``; returns why it could not be, or ``""`` when it is gone."""
    problems: list[str] = []

    def note(_fn, path, exc_info):        # ``onerror``: works on every supported Python
        problems.append(f"{path}: {exc_info[1]}")

    try:
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target, onerror=note)
        elif target.exists() or target.is_symlink():
            # ``os.unlink`` directly, as ``_publish`` does: on Python 3.10
            # pathlib binds the function at import time, which is one
            # behaviour for the two call sites instead of two.
            os.unlink(target)
    except OSError as exc:
        problems.append(str(exc))
    if target.exists() or target.is_symlink():
        return "; ".join(problems) or "still exists"
    return ""


__all__ = [
    "COMPANION_SUFFIX",
    "DEFAULT_SUFFIX",
    "FORMAT_ALIASES",
    "FORMAT_CHOICES",
    "IMAGE_FORMATS",
    "SaveChoice",
    "choice_for_filter",
    "choice_for_path",
    "choices_for_formats",
    "dialog_filter",
    "resolve_save_target",
    "save_choices_for",
    "ProvenanceDocument",
    "SaveError",
    "SavePlan",
    "SaveReceipt",
    "UnsupportedSaveFormat",
    "artifact_record",
    "companion_json_path",
    "description_payload",
    "choices_for_result",
    "document_for",
    "format_for_result",
    "is_image_result",
    "save_suffix",
    "supported_formats",
    "embed_hdf5",
    "embed_hdf5_path",
    "embed_zarr",
    "normalize_format",
    "save_result",
    "write_companion_json",
]


# Copyright (C) 2020-2026 ImSwitch developers
# This file is part of ImSwitch.
#
# ImSwitch is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# ImSwitch is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
