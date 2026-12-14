"""Folding the results list by source, or by the Sorter's category.

Most processors add a result of their own, so a list fills quickly with the
steps taken from a handful of recordings. Grouped by source, the list shows
every result of the source being worked on and one entry for each other
source. The source of a result is read from its provenance graph: the source
nodes it descends from (the file where one is recorded, else the node).
A result without a graph, or one made from several sources, is a group of
its own kind: the first never folds with anything, the second only with
results of exactly the same sources.

Grouped by sort category, the groups are the categories a Sorter pass filed
the results under (``metadata["sort_category"]``); a result never sorted
belongs to none and always shows.
"""

from __future__ import annotations

from imswitch.improcess.model.provenance import source_nodes


def source_key(result):
    """What identifies the source(s) ``result`` was made from, or None."""
    try:
        nodes = source_nodes(result)
    except Exception:
        return None
    keys = set()
    for node_id, description in nodes:
        path = description.get("path") if isinstance(description, dict) else None
        keys.add(f"path:{path}" if path else f"node:{node_id}")
    return tuple(sorted(keys)) or None


#: Grouping modes of the list; the empty string shows every entry.
GROUP_NONE = ""
GROUP_SOURCE = "source"
GROUP_CATEGORY = "category"
#: Metadata key the Sorter records a result's category under.
CATEGORY_METADATA_KEY = "sort_category"


def category_key(result):
    """The Sorter category ``result`` was filed under, or None."""
    metadata = getattr(result, "metadata", None)
    category = metadata.get(CATEGORY_METADATA_KEY) if isinstance(metadata, dict) else None
    return str(category) if category not in (None, "") else None


def group_key(result, mode: str):
    """The group of ``result`` under ``mode``, or None when it has none."""
    if mode == GROUP_SOURCE:
        return source_key(result)
    if mode == GROUP_CATEGORY:
        return category_key(result)
    return None


def folded_text(count: int, mode: str, key=None) -> str:
    """What a folded entry says it stands for."""
    if mode == GROUP_CATEGORY and key:
        return f"▸ {count} in {key}"
    return f"▸ {count} from this source"


def fold_plan(keys, current: int | None) -> tuple[list[bool], dict[int, int]]:
    """Which rows show, and how many results each folded row stands for.

    ``keys`` is one :func:`source_key` per row, ``current`` the current row.
    Every row of the current row's group shows. Each other group shows its
    last row only (the newest result), and that row maps to the size of its
    group in the second value. Rows without a key always show.
    """
    members: dict[object, list[int]] = {}
    for row, key in enumerate(keys):
        if key is not None:
            members.setdefault(key, []).append(row)
    open_key = keys[current] if current is not None and 0 <= current < len(keys) else None
    visible = [key is None for key in keys]
    folded: dict[int, int] = {}
    for key, rows in members.items():
        if key == open_key or len(rows) == 1:
            for row in rows:
                visible[row] = True
        else:
            visible[rows[-1]] = True
            folded[rows[-1]] = len(rows)
    return visible, folded


def grouped_order(keys, sequence) -> list[int]:
    """The rows in the order a grouped list shows them.

    ``sequence`` is one number per row saying when the entry joined the list.
    Groups come in the order of their oldest member, each group's members
    together and oldest first; a row without a key stands where its own age
    puts it. Without any key this is simply the order of arrival.
    """
    rows = sorted(range(len(keys)), key=lambda row: sequence[row])
    first: dict[object, int] = {}
    for row in rows:
        key = keys[row]
        if key is not None and key not in first:
            first[key] = sequence[row]
    return sorted(
        rows,
        key=lambda row: (
            first[keys[row]] if keys[row] is not None else sequence[row],
            sequence[row],
        ),
    )


__all__ = [
    "CATEGORY_METADATA_KEY", "GROUP_CATEGORY", "GROUP_NONE", "GROUP_SOURCE",
    "category_key", "fold_plan", "folded_text", "group_key", "grouped_order", "source_key",
]
