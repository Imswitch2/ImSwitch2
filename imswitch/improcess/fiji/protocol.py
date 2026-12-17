"""The message contract with the Fiji host process, and how the host is launched.

Everything that crosses the process boundary is a plain JSON-compatible dict:
the host is a separate Java-bearing process, and the other side of a socket is
never trusted, so every message is validated on arrival and a malformed one
raises :class:`ProtocolError` instead of reaching the rest of the program.

The host process imports this module, so it imports nothing from ``imswitch``
(``convert`` pulls in the whole ImProcess model, h5py included) and numpy at
most; ``tests`` assert that in a subprocess.

This module opens no sockets and starts no process; transport and process
management come later. It holds the messages, the typed replies, and
:func:`resolve_launch_config`, which carries the fixes the P0 prototype
verified (bundled JDK, Fiji's own heap policy, exactly two bridge jars).
"""

from __future__ import annotations

import os
import platform
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Sequence

import numpy as np


#: Bump on any incompatible message change. The host reports its version in
#: ``ping`` and the parent refuses a mismatch. 2: ``run_macro`` and
#: ``environment`` were added, and a host can run headless.
PROTOCOL_VERSION = 2

#: How long the parent waits for the reply to each kind of request, in
#: seconds; an op that is not listed waits as long as it takes (the GUI
#: requests, which may sit behind a dialog the user is answering). A macro is
#: user code that can loop or wait forever, so its reply is bounded; 600 s is
#: far above what a filter macro on a large stack takes and still reports a
#: hung one within ten minutes. A request can pass its own bound.
REQUEST_TIMEOUTS_S = {"run_macro": 600.0}

#: ImageJ1's 8/16/32-bit processors. Anything else would need a cast, which
#: would change the numbers. convert.IMAGEJ_DTYPES is derived from this.
IMAGEJ_DTYPE_NAMES = ("uint8", "uint16", "float32")


class FijiLinkError(RuntimeError):
    """Base of every error the Fiji link raises."""


class ProtocolError(FijiLinkError):
    """A message is malformed, or the two sides do not speak the same protocol."""


class HostError(FijiLinkError):
    """The host ran a request and reported a failure; ``trace`` is its traceback."""

    def __init__(self, message: str, trace: str = ""):
        super().__init__(message)
        self.trace = trace


class MacroError(HostError):
    """An ImageJ macro the host ran failed (a syntax error, an unknown command, an abort).

    The host raises it with ImageJ's own message; the parent turns the
    reply back into this class (:func:`raise_for_reply`), so a caller can tell
    a macro's own failure from a broken link.
    """


#: How the host's reply names a :class:`MacroError` (``"<class>: <message>"``).
MACRO_ERROR_PREFIX = "MacroError: "


class FijiNotFound(FijiLinkError):
    """The chosen folder is not a usable Fiji installation."""


class BridgeJarsMissing(FijiLinkError):
    """The imglib2 bridge jars the host needs were not provided."""


# --------------------------------------------------------------------------
# field validation
# --------------------------------------------------------------------------

def _field(d: dict, key: str, kind, *, optional: bool = False, default=None):
    if not isinstance(d, dict):
        raise ProtocolError(f"a message must be an object, got {type(d).__name__}")
    if key not in d:
        if optional:
            return default
        raise ProtocolError(f"message {d.get('op', '?')!r} is missing field {key!r}")
    value = d[key]
    # bool is an int subclass; a flag is never a valid number here.
    if isinstance(value, bool) and kind is not bool:
        raise ProtocolError(f"field {key!r} must be {kind.__name__}, got bool")
    if not isinstance(value, kind):
        raise ProtocolError(f"field {key!r} must be {kind.__name__}, got {type(value).__name__}")
    return value


def _str_list(d: dict, key: str) -> list:
    values = _field(d, key, list)
    if not all(isinstance(v, str) for v in values):
        raise ProtocolError(f"field {key!r} must be a list of strings")
    return list(values)


# --------------------------------------------------------------------------
# what crosses the process boundary
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class FijiImageDescription:
    """The host's description of one open ImagePlus (plain JSON types only)."""

    image_id: int                              # ImagePlus.getID(): negative, session-unique
    title: str
    dims_xyczt: tuple[int, int, int, int, int]
    bit_depth: int
    pixel_width: float
    pixel_height: float
    pixel_depth: float
    x_unit: str
    y_unit: str
    z_unit: str
    x_origin: float
    y_origin: float
    z_origin: float
    frame_interval: float
    time_unit: str
    properties: dict
    channel_labels: tuple
    changes: bool

    def to_dict(self) -> dict:
        out = dict(self.__dict__)
        out["dims_xyczt"] = [int(v) for v in self.dims_xyczt]
        out["channel_labels"] = list(self.channel_labels)
        out["properties"] = {str(k): str(v) for k, v in self.properties.items()}
        return out

    @classmethod
    def from_dict(cls, d: dict) -> "FijiImageDescription":
        return cls(
            image_id=int(d["image_id"]),
            title=str(d["title"]),
            dims_xyczt=tuple(int(v) for v in d["dims_xyczt"]),
            bit_depth=int(d["bit_depth"]),
            pixel_width=float(d["pixel_width"]),
            pixel_height=float(d["pixel_height"]),
            pixel_depth=float(d["pixel_depth"]),
            x_unit=str(d["x_unit"]), y_unit=str(d["y_unit"]), z_unit=str(d["z_unit"]),
            x_origin=float(d["x_origin"]), y_origin=float(d["y_origin"]), z_origin=float(d["z_origin"]),
            frame_interval=float(d["frame_interval"]),
            time_unit=str(d["time_unit"]),
            properties={str(k): str(v) for k, v in dict(d.get("properties") or {}).items()},
            channel_labels=tuple(None if v is None else str(v) for v in d.get("channel_labels") or ()),
            changes=bool(d["changes"]),
        )


# --------------------------------------------------------------------------
# requests
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Ping:
    op: ClassVar[str] = "ping"

    def to_dict(self) -> dict:
        return {"op": self.op}


@dataclass(frozen=True)
class Send:
    """Open ``path`` (a raw array file of ``shape_tzcyx``/``dtype``) as an ImagePlus."""

    path: str
    title: str
    calibration: dict
    channel_names: list
    properties: dict
    shape_tzcyx: list
    dtype: str
    op: ClassVar[str] = "send"

    @classmethod
    def from_plan(cls, plan, path) -> "Send":
        """``plan`` is a ``convert.SendPlan``, taken duck-typed to avoid importing convert."""
        return cls(
            path=str(path),
            title=plan.title,
            calibration=dict(plan.calibration),
            channel_names=list(plan.channel_names),
            properties={str(k): str(v) for k, v in plan.properties.items()},
            shape_tzcyx=[int(n) for n in plan.data.shape],
            dtype=np.dtype(plan.data.dtype).name,
        )

    def to_dict(self) -> dict:
        return {
            "op": self.op, "path": self.path, "title": self.title,
            "calibration": dict(self.calibration), "channel_names": list(self.channel_names),
            "properties": dict(self.properties), "shape_tzcyx": list(self.shape_tzcyx),
            "dtype": self.dtype,
        }


@dataclass(frozen=True)
class ListImages:
    op: ClassVar[str] = "list_images"

    def to_dict(self) -> dict:
        return {"op": self.op}


@dataclass(frozen=True)
class Fetch:
    """Write image ``image_id``'s pixels to ``path`` as a raw (T,Z,C,Y,X) array."""

    image_id: int
    path: str
    op: ClassVar[str] = "fetch"

    def to_dict(self) -> dict:
        return {"op": self.op, "image_id": self.image_id, "path": self.path}


@dataclass(frozen=True)
class Events:
    clear: bool = False
    op: ClassVar[str] = "events"

    def to_dict(self) -> dict:
        return {"op": self.op, "clear": self.clear}


@dataclass(frozen=True)
class CloseImage:
    image_id: int
    op: ClassVar[str] = "close_image"

    def to_dict(self) -> dict:
        return {"op": self.op, "image_id": self.image_id}


@dataclass(frozen=True)
class RunCommand:
    """Run an ImageJ1 command: ``IJ.run(imp, command, options)``, or ``IJ.run(command, options)``.

    Used by tests and later by scripted workflows; a user's own Fiji work never
    goes through it. The reply is ``{"current_id": int | None}``.
    """

    image_id: int | None
    command: str
    options: str = ""
    op: ClassVar[str] = "run_command"

    def to_dict(self) -> dict:
        return {"op": self.op, "image_id": self.image_id, "command": self.command, "options": self.options}


@dataclass(frozen=True)
class RunMacro:
    """Run an ImageJ1 macro on image ``image_id`` (headless host only).

    The image is made the macro's current image; ``args`` is what the macro
    reads with ``getArgument()``. The reply is :class:`MacroRun`. Unlike
    :class:`RunCommand` this is user code, so it is bounded in time by the
    parent (:data:`REQUEST_TIMEOUTS_S`) and its failure is a :class:`MacroError`.
    """

    image_id: int
    macro: str
    args: str = ""
    op: ClassVar[str] = "run_macro"

    def to_dict(self) -> dict:
        return {"op": self.op, "image_id": self.image_id, "macro": self.macro, "args": self.args}


@dataclass(frozen=True)
class Environment:
    """What the host runs: ImageJ, Java, its Python packages, update sites, ij.jar's sha256.

    Cheap (no hashing beyond the one ij.jar), so the parent asks once per
    session; the reply is a plain JSON dict, see :func:`environment_from_reply`.
    """

    op: ClassVar[str] = "environment"

    def to_dict(self) -> dict:
        return {"op": self.op}


@dataclass(frozen=True)
class Quit:
    op: ClassVar[str] = "quit"

    def to_dict(self) -> dict:
        return {"op": self.op}


def request_from_dict(d: dict):
    """Validate and decode one request; raise :class:`ProtocolError` on anything off."""
    op = _field(d, "op", str)
    if op == Ping.op:
        return Ping()
    if op == ListImages.op:
        return ListImages()
    if op == Quit.op:
        return Quit()
    if op == Events.op:
        return Events(clear=_field(d, "clear", bool, optional=True, default=False))
    if op == RunCommand.op:
        image_id = d.get("image_id")
        if image_id is not None:
            image_id = _field(d, "image_id", int)
        return RunCommand(
            image_id=image_id, command=_field(d, "command", str),
            options=_field(d, "options", str, optional=True, default=""),
        )
    if op == CloseImage.op:
        return CloseImage(image_id=_field(d, "image_id", int))
    if op == RunMacro.op:
        return RunMacro(
            image_id=_field(d, "image_id", int), macro=_field(d, "macro", str),
            args=_field(d, "args", str, optional=True, default=""),
        )
    if op == Environment.op:
        return Environment()
    if op == Fetch.op:
        return Fetch(image_id=_field(d, "image_id", int), path=_field(d, "path", str))
    if op == Send.op:
        shape = _field(d, "shape_tzcyx", list)
        if len(shape) != 5 or not all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in shape):
            raise ProtocolError("field 'shape_tzcyx' must be five positive integers")
        dtype = _field(d, "dtype", str)
        if dtype not in IMAGEJ_DTYPE_NAMES:
            raise ProtocolError(f"dtype {dtype!r} is not one of {IMAGEJ_DTYPE_NAMES}")
        properties = _field(d, "properties", dict)
        if not all(isinstance(k, str) and isinstance(v, str) for k, v in properties.items()):
            raise ProtocolError("field 'properties' must map strings to strings")
        return Send(
            path=_field(d, "path", str), title=_field(d, "title", str),
            calibration=dict(_field(d, "calibration", dict)),
            channel_names=_str_list(d, "channel_names"),
            properties=dict(properties), shape_tzcyx=list(shape), dtype=dtype,
        )
    raise ProtocolError(f"unknown op {op!r}")


# --------------------------------------------------------------------------
# replies
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Reply:
    ok: bool
    value: Any = None
    error: str = ""
    trace: str = ""

    def to_dict(self) -> dict:
        return {"ok": self.ok, "value": self.value, "error": self.error, "trace": self.trace}

    @classmethod
    def from_dict(cls, d: dict) -> "Reply":
        return cls(
            ok=_field(d, "ok", bool),
            value=d.get("value") if isinstance(d, dict) else None,
            error=_field(d, "error", str, optional=True, default=""),
            trace=_field(d, "trace", str, optional=True, default=""),
        )


def reply_value(d: dict):
    """The value of a successful reply; raise :class:`HostError` for a failed one."""
    reply = Reply.from_dict(d)
    if not reply.ok:
        raise HostError(reply.error or "the Fiji host reported an error", reply.trace)
    return reply.value


@dataclass(frozen=True)
class PingInfo:
    protocol: int
    imagej: str
    ij1: str
    java: str
    headless: bool
    pid: int
    max_heap_mb: int

    def to_dict(self) -> dict:
        return dict(self.__dict__)

    @classmethod
    def from_dict(cls, d: dict) -> "PingInfo":
        return cls(
            protocol=_field(d, "protocol", int), imagej=_field(d, "imagej", str),
            ij1=_field(d, "ij1", str), java=_field(d, "java", str),
            headless=_field(d, "headless", bool), pid=_field(d, "pid", int),
            max_heap_mb=_field(d, "max_heap_mb", int),
        )


@dataclass(frozen=True)
class FetchInfo:
    image_id: int
    shape_tzcyx: list
    dtype: str
    description: dict
    #: Change detector over the image's pixels at fetch time (see host.fingerprint); optional.
    fingerprint: str | None = None

    def to_dict(self) -> dict:
        return {"image_id": self.image_id, "shape_tzcyx": list(self.shape_tzcyx),
                "dtype": self.dtype, "description": dict(self.description), "fingerprint": self.fingerprint}

    @classmethod
    def from_dict(cls, d: dict) -> "FetchInfo":
        shape = _field(d, "shape_tzcyx", list)
        if len(shape) != 5 or not all(isinstance(n, int) and not isinstance(n, bool) for n in shape):
            raise ProtocolError("field 'shape_tzcyx' must be five integers")
        return cls(
            image_id=_field(d, "image_id", int), shape_tzcyx=list(shape),
            dtype=_field(d, "dtype", str), description=dict(_field(d, "description", dict)),
            fingerprint=d["fingerprint"] if isinstance(d.get("fingerprint"), str) else None,
        )


@dataclass(frozen=True)
class MacroRun:
    """The reply to :class:`RunMacro`.

    ``output_id`` is the image that was current when the macro ended (the
    input itself for an in-place macro), ``new_ids`` every image the macro
    opened, ``return_value`` what the macro returned (``None`` for nothing),
    ``log`` the text the macro wrote to ImageJ's log during the run.
    """

    output_id: int | None
    new_ids: list
    return_value: str | None
    log: str

    def to_dict(self) -> dict:
        return {"output_id": self.output_id, "new_ids": list(self.new_ids),
                "return_value": self.return_value, "log": self.log}

    @classmethod
    def from_dict(cls, d: dict) -> "MacroRun":
        output_id = d.get("output_id") if isinstance(d, dict) else None
        if output_id is not None:
            output_id = _field(d, "output_id", int)
        new_ids = _field(d, "new_ids", list)
        if not all(isinstance(i, int) and not isinstance(i, bool) for i in new_ids):
            raise ProtocolError("field 'new_ids' must be a list of integers")
        value = d.get("return_value")
        if value is not None and not isinstance(value, str):
            raise ProtocolError("field 'return_value' must be a string or null")
        return cls(output_id=output_id, new_ids=list(new_ids), return_value=value,
                   log=_field(d, "log", str, optional=True, default=""))


def environment_from_reply(value) -> dict:
    """Validate the reply to :class:`Environment`: a JSON object with string keys."""
    if not isinstance(value, dict) or not all(isinstance(k, str) for k in value):
        raise ProtocolError("an environment reply must be an object with string keys")
    return dict(value)


def raise_for_reply(d: dict):
    """:func:`reply_value`, but a failed macro raises :class:`MacroError` with ImageJ's message."""
    try:
        return reply_value(d)
    except HostError as exc:
        text = str(exc)
        if text.startswith(MACRO_ERROR_PREFIX):
            raise MacroError(text[len(MACRO_ERROR_PREFIX):], exc.trace) from None
        raise


def images_from_reply(value) -> list[FijiImageDescription]:
    """Decode the value of a ``list_images`` reply."""
    if not isinstance(value, list):
        raise ProtocolError("a list_images reply must be a list")
    try:
        return [FijiImageDescription.from_dict(item) for item in value]
    except (KeyError, TypeError, ValueError) as exc:
        raise ProtocolError(f"malformed image description: {exc!r}") from exc


def check_ping(info: PingInfo, *, allow_headless: bool = False) -> None:
    """Refuse a host that speaks another protocol or, for the GUI link, cannot enumerate images.

    ``allow_headless`` is for the processors' own host (:mod:`steps`), which
    sends its images itself and never needs to list what a user opened.
    """
    if info.protocol != PROTOCOL_VERSION:
        raise ProtocolError(
            f"the Fiji host speaks protocol {info.protocol}, this ImSwitch speaks {PROTOCOL_VERSION}"
        )
    if info.headless and not allow_headless:
        # Verified in the prototype: WindowManager is empty when headless, so a
        # headless Fiji cannot list the images a user has open.
        raise ProtocolError("the Fiji host runs headless and cannot enumerate open images")


# --------------------------------------------------------------------------
# launching the host
# --------------------------------------------------------------------------

#: pyimagej 1.8.0 crashes with fetch="never" (unbound ``major_version`` in
#: ``imagej._guess_java_version``, verified 2026-10-26). "auto" uses JAVA_HOME
#: when it holds a JDK, which :func:`resolve_launch_config` guarantees.
_JAVA_FETCH = "auto"

_HEAP_LINE = re.compile(r"""^\s*cfg\.max-heap\s*=\s*(['"])(?P<value>[^'"]*)\1""", re.MULTILINE)
_HEAP_VALUE = re.compile(r"^\s*(?P<number>\d+(?:\.\d+)?)\s*(?P<unit>%|[gGmM][bB]?)\s*$")
_BYTES_PER_MB = 2 ** 20
_MB_PER_GB = 1024


@dataclass(frozen=True)
class HostLaunchConfig:
    fiji_dir: Path
    java_home: Path
    max_heap_mb: int | None
    classpath_jars: tuple
    java_fetch: str = _JAVA_FETCH
    notes: tuple = field(default_factory=tuple)

    def java_options(self) -> list[str]:
        # Without -Xmx Java takes 25% of RAM, which ran out of memory on a
        # 2 GB stack in the prototype; Fiji's own launcher policy is used instead.
        return [f"-Xmx{self.max_heap_mb}m"] if self.max_heap_mb is not None else []

    def env(self) -> dict[str, str]:
        env = {
            "FIJI_DIR": str(self.fiji_dir),
            "JAVA_HOME": str(self.java_home),
            "IMSWITCH_FIJI_JAVA_FETCH": self.java_fetch,
            # Exactly these jars, instead of letting jgo resolve imglib2-imglyb:
            # that pulls 38 jars including imglib2 5.12 beside Fiji's 8.0
            # (version skew); the host clears scyjava's endpoints and adds
            # only these (7 s offline start, verified).
            "IMSWITCH_FIJI_CLASSPATH": os.pathsep.join(str(p) for p in self.classpath_jars),
        }
        if self.max_heap_mb is not None:
            env["IMSWITCH_FIJI_MAX_HEAP_MB"] = str(self.max_heap_mb)
        return env


def resolve_launch_config(
    fiji_dir,
    *,
    ram_bytes: int | None,
    bridge_jars: Sequence,
) -> HostLaunchConfig:
    """Work out how to start the host for ``fiji_dir`` (pure; RAM is an argument).

    ``ram_bytes=None`` means the physical memory could not be determined: a
    heap policy given as a percentage then cannot be turned into a size, so no
    ``-Xmx`` is passed (Java's default heap applies) and a note says so.
    """
    notes: list[str] = []
    root = _fiji_root(Path(fiji_dir), notes)
    java_home = _find_java_home(root)
    max_heap_mb = _max_heap_mb(root, ram_bytes, notes)
    return HostLaunchConfig(
        fiji_dir=root,
        java_home=java_home,
        max_heap_mb=max_heap_mb,
        classpath_jars=_bridge_jars(bridge_jars),
        notes=tuple(notes),
    )


def _fiji_root(path: Path, notes: list[str]) -> Path:
    if (path / "jars").is_dir():
        return path
    # Fiji Latest is Fiji/{jars,plugins,java}; the macOS Fiji.app inside it is
    # only the launcher bundle, a natural thing for a user to pick.
    if path.name.lower().endswith(".app") and (path.parent / "jars").is_dir():
        notes.append(f"{path} is the launcher bundle; using its parent {path.parent}")
        return path.parent
    raise FijiNotFound(
        f"{path} has no 'jars' folder; choose the Fiji folder that contains jars, plugins and java "
        "(on macOS the folder holding Fiji.app, not Fiji.app itself)"
    )


#: Fiji's own name for each platform's folder under ``java/``, copied from
#: the bundled-Java search paths in Fiji Latest's launcher configuration
#: (``config/jaunch/jvm.toml``: ``${app-dir}/java/<name>/*``, checked
#: 2026-10-27). Keyed by (sys.platform family, CPU family).
FIJI_PLATFORM_FOLDERS = {
    ("macos", "arm64"): "macos-arm64",
    ("macos", "x64"): "macos64",
    ("windows", "arm64"): "win-arm64",
    ("windows", "x64"): "win64",
    ("linux", "arm64"): "linux-arm64",
    ("linux", "x64"): "linux64",
}

#: The oldest Java the host can run on: scyjava (which pyimagej starts Java
#: through) refuses anything older than Java 11. Fiji Stable bundles Java 8.
MIN_JAVA_MAJOR = 11


def _platform_token() -> str | None:
    """Fiji's java/ folder name for this machine, or None for a platform Fiji does not ship."""
    if sys.platform == "darwin":
        system = "macos"
    elif sys.platform.startswith("win"):
        system = "windows"
    elif sys.platform.startswith("linux"):
        system = "linux"
    else:
        return None
    machine = platform.machine().lower()
    if machine in ("arm64", "aarch64"):
        cpu = "arm64"
    elif machine in ("x86_64", "amd64", "x64"):
        cpu = "x64"
    else:
        return None
    return FIJI_PLATFORM_FOLDERS.get((system, cpu))


def java_major_version(java_home: Path) -> int | None:
    """The major Java version from ``<java_home>/release``, or None when it cannot be read.

    Every JDK and JRE build writes ``JAVA_VERSION="..."`` there: ``"1.8.0_322"``
    is Java 8 (the old ``1.x`` scheme), ``"21.0.7"`` is Java 21.
    """
    try:
        text = (Path(java_home) / "release").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    match = re.search(r'^JAVA_VERSION="(\d+)(?:\.(\d+))?', text, re.MULTILINE)
    if not match:
        return None
    major = int(match.group(1))
    if major == 1 and match.group(2):
        major = int(match.group(2))
    return major


def _find_java_home(root: Path) -> Path:
    # Resolved, because Fiji Latest's macOS JDK folder links its top-level bin
    # into zulu-21.jdk/Contents/Home/bin: one JDK, reachable by two paths.
    java_root = (root / "java").resolve()
    homes = sorted(
        {
            bin_dir.resolve().parent
            for bin_dir in java_root.rglob("bin")
            if bin_dir.is_dir() and ((bin_dir / "java").exists() or (bin_dir / "java.exe").exists())
        }
    )
    if not homes:
        raise FijiNotFound("this Fiji has no bundled Java; install Fiji Latest")
    # Even a lone JDK must be this platform's: an older Fiji ships
    # java/macosx/<x64 Java 8>, which this process cannot load, and accepting
    # it here would only move the failure into the host's startup.
    token = _platform_token()
    # The platform folder is the first component under java/, matched exactly:
    # "win64" must not match a "win-arm64" folder or the other way round.
    matching = [h for h in homes if token and h.relative_to(java_root).parts[0].lower() == token]
    if len(matching) == 1:
        major = java_major_version(matching[0])
        if major is not None and major < MIN_JAVA_MAJOR:
            raise FijiNotFound(
                f"this Fiji bundles Java {major} ({matching[0]}); the Fiji link needs Java "
                f"{MIN_JAVA_MAJOR} or newer, which Fiji Latest bundles. Install Fiji Latest, not Fiji Stable"
            )
        return matching[0]
    if not matching:
        raise FijiNotFound(
            f"this Fiji bundles no Java for this platform ({token or sys.platform}): "
            + ", ".join(str(h) for h in homes)
            + "; install Fiji Latest for this platform"
        )
    raise FijiNotFound(
        "this Fiji bundles several Java installations for this platform: "
        + ", ".join(str(h) for h in matching)
    )


def _max_heap_mb(root: Path, ram_bytes: int | None, notes: list[str]) -> int | None:
    unknown = "Fiji's heap policy not found; Java's default heap applies"
    try:
        text = (root / "config" / "jaunch" / "fiji.toml").read_text(encoding="utf-8")
    except OSError:
        notes.append(unknown)
        return None
    line = _HEAP_LINE.search(text)
    value = _HEAP_VALUE.match(line.group("value")) if line else None
    if value is None:
        notes.append(unknown)
        return None
    number, unit = float(value.group("number")), value.group("unit").lower()
    if unit == "%":
        if ram_bytes is None:
            notes.append(f"physical memory unknown, so Fiji's {value.group('number')}% heap policy "
                         "cannot be applied; Java's default heap applies")
            return None
        return int(ram_bytes * number / 100) // _BYTES_PER_MB
    return int(number * _MB_PER_GB) if unit.startswith("g") else int(number)


def _bridge_jars(bridge_jars: Sequence) -> tuple:
    paths = [Path(p) for p in bridge_jars]
    found, missing = [], []
    for prefix in ("imglib2-imglyb-", "imglib2-unsafe-"):
        match = next((p for p in paths if p.name.startswith(prefix) and p.suffix == ".jar" and p.exists()), None)
        (found if match else missing).append(match or f"{prefix}*.jar")
    if missing:
        raise BridgeJarsMissing(f"missing bridge jars: {', '.join(missing)}")
    return tuple(found)


__all__ = [
    "PROTOCOL_VERSION", "FijiLinkError", "ProtocolError", "HostError", "FijiNotFound",
    "BridgeJarsMissing", "Ping", "Send", "ListImages", "Fetch", "Events", "CloseImage", "RunCommand", "RunMacro", "Environment", "MacroRun",
    "MacroError", "MACRO_ERROR_PREFIX", "REQUEST_TIMEOUTS_S", "environment_from_reply", "raise_for_reply", "Quit", "IMAGEJ_DTYPE_NAMES", "FijiImageDescription",
    "request_from_dict", "Reply", "reply_value", "PingInfo", "FetchInfo", "images_from_reply",
    "check_ping", "HostLaunchConfig", "resolve_launch_config", "FIJI_PLATFORM_FOLDERS", "MIN_JAVA_MAJOR",
    "java_major_version",
]
