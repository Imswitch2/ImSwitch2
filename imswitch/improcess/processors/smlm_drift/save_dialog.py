"""**Save drift…**: ask for a file and write a drift-corrected result's drift.

Shared by the panels that offer the button (COMET, *Apply drift from…*).
The writing itself is
:meth:`~imswitch.improcess.processors.smlm_drift.result.DriftCorrectedLocalizationResult.save_drift`.
"""

from __future__ import annotations

from pathlib import Path

from qtpy import QtWidgets

#: File-dialog filters, by the suffix each one stands for.
DRIFT_FILTERS: dict[str, str] = {
    "napari-storm drift (*.h5 *.hdf5)": ".h5",
    "Picasso drift (*.txt)": ".txt",
}


def default_drift_filename(result) -> str:
    """A file name for ``result``'s drift, from its name."""
    stem = "".join(
        ch if ch.isalnum() or ch in "-_." else "_" for ch in str(getattr(result, "name", "drift"))
    ).strip("_")
    return f"{stem or 'drift'}_drift.h5"


def ask_and_save_drift(parent, result, get_save_file_name=None) -> str:
    """Ask where to, write, and return a line for the panel's status (``""`` if dismissed).

    A failure (no pixel size for a Picasso file, a folder that cannot be
    written) is the line, not an exception: nothing else depends on it.
    ``get_save_file_name`` stands in for the file dialog in a test.
    """
    ask = get_save_file_name or QtWidgets.QFileDialog.getSaveFileName
    path, chosen = ask(
        parent, "Save drift", default_drift_filename(result), ";;".join(DRIFT_FILTERS)
    )
    if not path:
        return ""
    path = Path(path)
    if not path.suffix:
        path = path.with_suffix(DRIFT_FILTERS.get(chosen, ".h5"))
    try:
        written = result.save_drift(path)
    except Exception as exc:  # noqa: BLE001 - said in the panel
        return f"Drift not saved: {exc}"
    return f"Drift saved to {written}"


__all__ = ["DRIFT_FILTERS", "ask_and_save_drift", "default_drift_filename"]
