"""Semantic view geometry shared by the embedded and separate image viewers."""
from dataclasses import replace

from imswitch.improcess.model.result import ViewMode


def display_layer_order(result, labels, mode, *, kind="image"):
    """Permutation of a raster layer, which may omit parent axes."""
    result_labels = list(getattr(result, "axis_labels", ()))
    try:
        ordered_labels = [result_labels[i] for i in mode.transpose]
    except (IndexError, TypeError):
        ordered_labels = result_labels

    order = tuple(range(len(labels)))
    if kind in ("image", "labels") and len(labels) >= 2:
        desired = [label for label in ordered_labels if label in labels]
        extra = [label for label in labels if label not in desired]
        # A display layer may introduce a slider-only axis absent from
        # the canonical result (e.g. the lattice pinhole stack). Keep
        # such axes in front of the final two displayed spatial axes.
        if extra and len(desired) >= 2:
            desired = [*desired[:-2], *extra, *desired[-2:]]
        else:
            desired.extend(extra)
        if (
            len(desired) == len(labels)
            and len(set(labels)) == len(labels)
            and set(desired) == set(labels)
        ):
            order = tuple(labels.index(label) for label in desired)

    return order


def transpose_display_layers(result, layers, mode, *, transpose_data=None):
    """Apply a result view-mode permutation to image display layers.

    Display layers may omit semantic axes from ``result.data`` (MoNaLISA
    removes ``Base``).  Derive the layer permutation by axis label rather
    than assuming the layer rank matches the parent result rank.
    """
    transpose_data = transpose_data or (lambda data, order: data.transpose(*order))
    first_order = None
    transposed = []
    for spec in layers:
        labels = list(getattr(spec, "axis_labels", ()))
        kind = str(getattr(spec, "kind", "image") or "image")
        order = display_layer_order(result, labels, mode, kind=kind)

        if first_order is None:
            first_order = order
        if order == tuple(range(len(labels))):
            transposed.append(spec)
            continue

        data = transpose_data(spec.data, order)
        scales = (
            [spec.axis_scales[i] for i in order]
            if spec.axis_scales is not None else None
        )
        transposed.append(replace(
            spec,
            data=data,
            axis_labels=[labels[i] for i in order],
            axis_scales=scales,
        ))

    return transposed, (first_order or ())

def view_modes_for_result(result):
    """Declared view modes, with orthogonal XYZ views for semantic volumes.

    A few image results (notably the lattice reconstructor and files opened
    through View only) expose only the default identity mode even though
    their axes are explicitly labelled Z/Y/X.  Hiding Bottom/Left for those
    volumes is an implementation accident, not a meaningful limitation.
    Strictly 2-D Y/X results still expose Standard only.
    """
    modes = list(getattr(result, "view_modes", ()) or ())
    labels = list(getattr(result, "axis_labels", ()) or ())
    if (
        len(modes) == 1
        and str(modes[0].name).lower() == "standard"
        and all(axis in labels for axis in ("X", "Y", "Z"))
    ):
        leading = [i for i, label in enumerate(labels) if label not in ("X", "Y", "Z")]
        x, y, z = (labels.index(axis) for axis in ("X", "Y", "Z"))
        return [
            ViewMode("Standard", tuple([*leading, z, y, x])),
            ViewMode("Bottom", tuple([*leading, y, z, x])),
            ViewMode("Left", tuple([*leading, x, z, y])),
        ]
    return modes
