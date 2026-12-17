"""A protocol-speaking stand-in for the Fiji host, with no Java.

Same launch contract as :mod:`imswitch.improcess.fiji.host`: the authkey as one
hex line on stdin, ``IMSWITCH_FIJI_ADDR`` in the environment. It keeps arrays
in a dict keyed by negative ids (ImageJ's own convention) and implements every
request, so the session's process handling, failure paths and the conversion
round trip can be tested without Fiji.

``IMSWITCH_FIJI_FAKE`` holds comma-separated scenarios:

* ``exit_at_start``: print a line to stderr and exit 3 before connecting;
* ``never_connect``: sleep forever;
* ``wrong_protocol``: report another protocol version;
* ``headless``: report a headless Fiji;
* ``connect_after=S``: sleep S seconds before connecting, so a stop can land
  while the session is still starting;
* ``die_on_request=N``: ``os._exit`` on the Nth request received (the start-up
  ping is request 1);
* ``hang_on_request=N``: receive the Nth request and never reply, like a Fiji
  sitting in a modal dialog;
* ``exit_after=S``: ``os._exit`` by itself S seconds after connecting, like a
  user closing Fiji's window;
* ``slow_quit``: acknowledge ``Quit`` but keep running, so the session's kill
  path is exercised;
* ``hang_on_macro``: receive a ``run_macro`` and never reply, like a macro
  that loops forever;
* ``ij1=V``: the ImageJ1 version the ``environment`` reply reports (default
  :data:`FAKE_IJ1`), so a test can make the "software" change between runs.

A host started with ``IMSWITCH_FIJI_MODE=headless`` (what a headless session
sets) reports itself headless, as the real one does. ``run_macro`` interprets
the whitelist of :mod:`fiji_fake_macro` in numpy; ``environment`` returns the
fixed manifest :func:`fake_environment`.
"""

from __future__ import annotations

import os
import sys
import threading
import time
import traceback
from multiprocessing.connection import Client

import numpy as np

from imswitch.improcess._test.fiji_fake_macro import FakeMacroRun
from imswitch.improcess.fiji.protocol import (
    PROTOCOL_VERSION, CloseImage, Environment, Events, Fetch, FetchInfo, FijiImageDescription, ListImages,
    MacroRun, Ping, PingInfo, Quit, Reply, RunCommand, RunMacro, Send, request_from_dict,
)

EXIT_AT_START_CODE = 3
DIED_CODE = 7
#: The ImageJ1 version the fake reports unless ``ij1=`` says otherwise.
FAKE_IJ1 = "1.54f"
FAKE_IJ_JAR_SHA256 = "sha256:" + "0" * 64


def fake_environment(ij1: str = FAKE_IJ1, *, fiji_dir: str = "", headless: bool = False) -> dict:
    """The manifest the fake's ``environment`` reply holds (fixed, apart from ``ij1``)."""
    return {
        "imagej": f"2.16.0/{ij1}",
        "ij1": ij1,
        "fiji_dir": fiji_dir,
        "headless": headless,
        "java": {"vendor": "Fake Corp.", "version": "21.0.7", "runtime": "21.0.7+6", "vm": "Fake VM"},
        "host_python": "3.11.9",
        "host_packages": {"pyimagej": "1.8.0", "scyjava": "1.12.0", "jpype1": "1.5.2", "imglyb": "2.1.0"},
        "update_sites": [{"name": "ImageJ", "url": "https://update.imagej.net/",
                          "timestamp": "20240923172003", "active": "true"}],
        "ij_jar": {"name": f"ij-{ij1}.jar", "sha256": FAKE_IJ_JAR_SHA256},
    }


def scenarios(text: str) -> dict:
    out = {}
    for item in filter(None, (s.strip() for s in text.split(","))):
        name, _, value = item.partition("=")
        out[name] = value
    return out


class FakeFiji:
    def __init__(self, flags: dict):
        self.flags = flags
        self.images: dict[int, dict] = {}
        self.events: list[dict] = []
        self.t0 = time.monotonic()
        self.next_id = -1
        self.current = None
        self.headless = "headless" in flags or os.environ.get("IMSWITCH_FIJI_MODE") == "headless"

    def _event(self, kind, **fields):
        self.events.append({"time": round(time.monotonic() - self.t0, 3), "kind": kind, **fields})

    def _new_id(self) -> int:
        image_id, self.next_id = self.next_id, self.next_id - 1
        return image_id

    def _image(self, image_id):
        if image_id not in self.images:
            raise KeyError(f"no open image with id {image_id}")
        return self.images[image_id]

    def _describe(self, image_id) -> dict:
        img = self.images[image_id]
        t, z, c, y, x = img["data"].shape
        cal = img["calibration"]
        unit = cal.get("unit") or "pixel"
        names = list(img["channel_names"]) + [None] * c
        interval = cal.get("frame_interval_s")
        return FijiImageDescription(
            image_id=image_id, title=img["title"], dims_xyczt=(x, y, c, z, t),
            bit_depth={"uint8": 8, "uint16": 16, "float32": 32}[img["data"].dtype.name],
            pixel_width=cal.get("pixel_width") or 1.0, pixel_height=cal.get("pixel_height") or 1.0,
            pixel_depth=cal.get("pixel_depth") or 1.0, x_unit=unit, y_unit=unit, z_unit=unit,
            x_origin=0.0, y_origin=0.0, z_origin=0.0,
            frame_interval=interval or 0.0, time_unit="s" if interval else "sec",
            properties=dict(img["properties"]), channel_labels=tuple(names[:c]), changes=False,
        ).to_dict()

    def handle(self, request):
        if isinstance(request, Ping):
            return PingInfo(
                protocol=PROTOCOL_VERSION + 1 if "wrong_protocol" in self.flags else PROTOCOL_VERSION,
                imagej="fake", ij1="fake", java="21", headless=self.headless,
                pid=os.getpid(), max_heap_mb=int(os.environ.get("IMSWITCH_FIJI_MAX_HEAP_MB", "0")),
            ).to_dict()
        if isinstance(request, Send):
            data = np.load(request.path)
            if list(data.shape) != list(request.shape_tzcyx) or data.dtype.name != request.dtype:
                raise ValueError("the file does not match the message")
            image_id = self._new_id()
            self.images[image_id] = {
                "data": data, "title": request.title, "calibration": dict(request.calibration),
                "channel_names": list(request.channel_names), "properties": dict(request.properties),
            }
            self.current = image_id
            self._event("opened", id=image_id, title=request.title)
            return {"image_id": image_id}
        if isinstance(request, ListImages):
            return [self._describe(i) for i in self.images]
        if isinstance(request, Fetch):
            img = self._image(request.image_id)
            np.save(request.path, img["data"])
            return FetchInfo(
                image_id=request.image_id, shape_tzcyx=list(img["data"].shape),
                dtype=img["data"].dtype.name, description=self._describe(request.image_id),
            ).to_dict()
        if isinstance(request, RunCommand):
            self._event("command", command=request.command, current_id=self.current, options=request.options or None)
            if request.command == "Duplicate...":
                source = self._image(request.image_id)
                image_id = self._new_id()
                self.images[image_id] = {**source, "data": source["data"].copy(), "title": "dup"}
                self.current = image_id
                self._event("opened", id=image_id, title="dup")
            return {"current_id": self.current}
        if isinstance(request, CloseImage):
            self._image(request.image_id)
            del self.images[request.image_id]
            self._event("closed", id=request.image_id)
            return {}
        if isinstance(request, Events):
            out = list(self.events)
            if request.clear:
                self.events.clear()
            return {"events": out, "recorder": None}
        if isinstance(request, RunMacro):
            if not self.headless:
                raise RuntimeError("run_macro runs on a headless Fiji host only; the GUI host belongs to the user")
            img = self._image(request.image_id)
            before = set(self.images)
            run = FakeMacroRun(img["data"])
            run.run(request.macro)             # raises MacroError on anything it does not model
            img["data"] = run.data
            self.current = request.image_id
            self._event("command", command="macro", current_id=request.image_id, options=None)
            return MacroRun(
                output_id=self.current, new_ids=sorted(set(self.images) - before, reverse=True),
                return_value=None, log="".join(line + "\n" for line in run.log),
            ).to_dict()
        if isinstance(request, Environment):
            return fake_environment(self.flags.get("ij1") or FAKE_IJ1,
                                    fiji_dir=os.environ.get("FIJI_DIR", ""), headless=self.headless)
        if isinstance(request, Quit):
            return None
        raise TypeError(f"unhandled request {request!r}")


def main() -> int:
    flags = scenarios(os.environ.get("IMSWITCH_FIJI_FAKE", ""))
    authkey = bytes.fromhex(sys.stdin.readline().strip())
    if "exit_at_start" in flags:
        print("fake host: refusing to start", file=sys.stderr, flush=True)
        return EXIT_AT_START_CODE
    if "never_connect" in flags:
        while True:
            time.sleep(1)
    if "connect_after" in flags:
        time.sleep(float(flags["connect_after"]))
    host, _, port = os.environ["IMSWITCH_FIJI_ADDR"].rpartition(":")
    conn = Client((host, int(port)), authkey=authkey)
    fiji = FakeFiji(flags)
    if "exit_after" in flags:
        timer = threading.Timer(float(flags["exit_after"]), os._exit, args=(DIED_CODE,))
        timer.daemon = True
        timer.start()
    die_at = int(flags["die_on_request"]) if "die_on_request" in flags else None
    hang_at = int(flags["hang_on_request"]) if "hang_on_request" in flags else None
    hang_on_macro = "hang_on_macro" in flags
    received = 0
    while True:
        try:
            raw = conn.recv()
        except (EOFError, OSError):
            return 0
        received += 1
        if die_at is not None and received == die_at:
            os._exit(DIED_CODE)
        if (hang_at is not None and received == hang_at) or (
                hang_on_macro and isinstance(raw, dict) and raw.get("op") == RunMacro.op):
            while True:
                time.sleep(1)
        try:
            request = request_from_dict(raw)
            reply = Reply(True, fiji.handle(request))
            quitting = isinstance(request, Quit)
        except Exception as exc:  # noqa: BLE001
            reply, quitting = Reply(False, error=f"{type(exc).__name__}: {exc}", trace=traceback.format_exc()), False
        conn.send(reply.to_dict())
        if quitting and "slow_quit" not in flags:
            return 0


if __name__ == "__main__":
    sys.exit(main())
