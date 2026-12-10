"""Sorting results, or the planes of one stack, into categories by key press.

The Sorter panel shows one item at a time -- a result of the list, or one
plane of the current stack -- and the user files it under a category with a
key (Left/Right, 1..9) or a button; the next item follows. Back steps one
item back so its decision can be changed. Nothing is changed until *Apply*:
then the decisions become a plan, which the controller carries out.

- **Results** (the reconstruction list): with "first category removes" on,
  the results of the first category are removed from the list (the session
  only, never a file); the others are labelled with their category.
- **Stack**: every category that received planes becomes a new result
  holding those planes in their original order; with "first category
  removes" on, the first category's planes go nowhere.

Items never decided (an early Apply) go to no category.

Qt-free.
"""

from __future__ import annotations

from dataclasses import dataclass, field

MODE_RESULTS = "results"
MODE_STACK = "stack"
MODES = (MODE_RESULTS, MODE_STACK)

MIN_CATEGORIES = 2
MAX_CATEGORIES = 9

#: The key that steps back one item.
KEY_BACK = "Backspace"


#: The name the last category takes when it stars in the Session.
FAVORITE_NAME = "Favorite"


def default_category_names(count: int) -> list[str]:
    """``["Remove", "Keep"]`` for two categories, ``Category 1..N`` otherwise."""
    count = clamp_category_count(count)
    if count == 2:
        return ["Remove", "Keep"]
    return [f"Category {index + 1}" for index in range(count)]


def clamp_category_count(count) -> int:
    return max(MIN_CATEGORIES, min(MAX_CATEGORIES, int(count)))


def first_removes_default(count: int) -> bool:
    """On for two categories (remove/keep), off for more."""
    return clamp_category_count(count) == 2


def key_bindings(count: int) -> dict[str, int]:
    """Key name -> category index: ``1..N`` for the categories, Left for the
    first and Right for the last."""
    count = clamp_category_count(count)
    keys = {str(index + 1): index for index in range(count)}
    keys["Left"] = 0
    keys["Right"] = count - 1
    return keys


def key_hint(index: int, count: int) -> str:
    """The keys of category ``index`` as a button shows them (``"← 1"``)."""
    count = clamp_category_count(count)
    arrows = []
    if index == 0:
        arrows.append("←")
    if index == count - 1:
        arrows.append("→")
    return " ".join(arrows + [str(index + 1)])


@dataclass
class ResultsPlan:
    """What Apply does to the result list: indices of the sorted items."""

    remove: list[int] = field(default_factory=list)
    #: Item index -> category name, for the items that stay and are labelled.
    label: dict[int, str] = field(default_factory=dict)
    unsorted: list[int] = field(default_factory=list)
    #: Items of the last category when it stars their dataset in the Session.
    favorite: list[int] = field(default_factory=list)


@dataclass
class Substack:
    """One output of a stack sort: the planes of one category, in order."""

    category: int
    name: str
    planes: list[int]


@dataclass
class StackPlan:
    substacks: list[Substack] = field(default_factory=list)
    #: Planes of the first category when it removes (they go nowhere).
    discarded: list[int] = field(default_factory=list)
    unsorted: list[int] = field(default_factory=list)


class SortSession:
    """The decisions of one sorting pass over ``count`` items."""

    def __init__(self, count: int, categories) -> None:
        categories = [str(name) for name in categories]
        if not MIN_CATEGORIES <= len(categories) <= MAX_CATEGORIES:
            raise ValueError(
                f"A sort needs {MIN_CATEGORIES} to {MAX_CATEGORIES} categories, "
                f"not {len(categories)}"
            )
        if int(count) < 1:
            raise ValueError("There is nothing to sort")
        self.categories = categories
        self.count = int(count)
        self.decisions: list[int | None] = [None] * self.count
        #: Index of the item on screen; ``count`` once the last is decided.
        self.position = 0

    @property
    def finished(self) -> bool:
        return self.position >= self.count

    @property
    def current(self) -> int | None:
        """The item on screen, or None once every item is decided."""
        return None if self.finished else self.position

    def decide(self, category: int) -> None:
        """File the item on screen under ``category`` and go to the next."""
        category = int(category)
        if not 0 <= category < len(self.categories):
            raise ValueError(f"No category {category + 1}")
        if self.finished:
            return
        self.decisions[self.position] = category
        self.position += 1

    def back(self) -> bool:
        """Step back one item (its decision stays until it is changed)."""
        if self.position == 0:
            return False
        self.position -= 1
        return True

    def counts(self) -> list[int]:
        counts = [0] * len(self.categories)
        for decision in self.decisions:
            if decision is not None:
                counts[decision] += 1
        return counts

    def unsorted(self) -> list[int]:
        return [index for index, decision in enumerate(self.decisions) if decision is None]

    def progress_text(self) -> str:
        shown = min(self.position + 1, self.count)
        return f"{shown} / {self.count}"

    def counts_text(self) -> str:
        parts = [f"{name}: {count}" for name, count in zip(self.categories, self.counts())]
        missing = len(self.unsorted())
        if missing:
            parts.append(f"not sorted: {missing}")
        return " · ".join(parts)

    def _members(self, category: int) -> list[int]:
        return [index for index, decision in enumerate(self.decisions) if decision == category]

    # -- plans -----------------------------------------------------------------

    def results_plan(self, first_removes: bool, last_favorites: bool = False) -> ResultsPlan:
        plan = ResultsPlan(unsorted=self.unsorted())
        last = len(self.categories) - 1
        # What is left to tell apart by a label once removal and the star
        # have each taken a category.
        named = len(self.categories) - int(bool(first_removes)) - int(bool(last_favorites))
        for index, decision in enumerate(self.decisions):
            if decision is None:
                continue
            if decision == 0 and first_removes:
                plan.remove.append(index)
            elif decision == last and last_favorites:
                # The star in the Session says it; the name stays as it is.
                plan.favorite.append(index)
            elif last_favorites:
                if named > 1:
                    plan.label[index] = self.categories[decision]
            elif not (first_removes and len(self.categories) == 2):
                # Two categories with removal: the rest are simply kept and
                # need no label; otherwise every category is named on its items.
                plan.label[index] = self.categories[decision]
        return plan

    def stack_plan(self, first_removes: bool, source_name: str = "") -> StackPlan:
        plan = StackPlan(unsorted=self.unsorted())
        for category, name in enumerate(self.categories):
            planes = self._members(category)
            if category == 0 and first_removes:
                plan.discarded = planes
                continue
            if planes:
                plan.substacks.append(
                    Substack(category, substack_name(source_name, name), planes)
                )
        return plan


def sortable_axes(shape, axis_labels=None) -> list[tuple[int, str]]:
    """``(index, label)`` of every axis a stack can be sorted along: not the
    image plane's (Y, X), and more than one plane long."""
    from imswitch.improcess.model.plane_navigation import plane_axes

    shape = tuple(int(size) for size in shape)
    labels = [str(label) for label in (axis_labels or [])]
    if len(labels) != len(shape):
        labels = [f"axis {index}" for index in range(len(shape))]
    plane = plane_axes(shape, labels) or ()
    return [
        (index, labels[index])
        for index, size in enumerate(shape)
        if index not in plane and size > 1
    ]


def substack_name(source_name: str, category: str) -> str:
    """``"<source> – <category>"``."""
    return f"{source_name} – {category}" if source_name else str(category)


def labelled_name(name: str, category: str) -> str:
    """A list entry's label with its category: ``"cells.0 [Category 2]"``."""
    return f"{name} [{category}]"


def results_summary(plan: ResultsPlan, total: int) -> str:
    parts = []
    if plan.remove:
        parts.append(f"Removed {len(plan.remove)} of {total} from the list (no file was touched)")
    if plan.label:
        parts.append(f"labelled {len(plan.label)} with their category")
    if not parts and not plan.favorite:
        parts.append("Nothing to change")
    text = "; ".join(parts) + "." if parts else ""
    if plan.unsorted:
        text += f" {len(plan.unsorted)} not sorted, left as they were."
    return text.strip()


def favorite_summary(starred: int, outside: int) -> str:
    """What the starring category did: datasets starred, results of no dataset."""
    parts = []
    if starred:
        parts.append(f"Starred {starred} dataset{'s' if starred != 1 else ''} in the Session.")
    if outside:
        parts.append(
            f"{outside} favorite result{'s' if outside != 1 else ''} belong to no "
            "dataset of the Session and could not be starred."
        )
    return " ".join(parts)


def stack_summary(plan: StackPlan, total: int, axis_label: str = "") -> str:
    plane_word = f"{axis_label} planes" if axis_label else "planes"
    if plan.substacks:
        made = ", ".join(f"{sub.name} ({len(sub.planes)})" for sub in plan.substacks)
        text = f"Made {len(plan.substacks)} substack{'s' if len(plan.substacks) != 1 else ''}: {made}."
    else:
        text = "No substack made."
    if plan.discarded:
        text += f" {len(plan.discarded)} {plane_word} left out."
    if plan.unsorted:
        text += f" {len(plan.unsorted)} of {total} {plane_word} not sorted went to no substack."
    return text


__all__ = [
    "KEY_BACK",
    "MAX_CATEGORIES",
    "MIN_CATEGORIES",
    "MODES",
    "MODE_RESULTS",
    "MODE_STACK",
    "ResultsPlan",
    "SortSession",
    "StackPlan",
    "Substack",
    "clamp_category_count",
    "default_category_names",
    "first_removes_default",
    "key_bindings",
    "key_hint",
    "labelled_name",
    "results_summary",
    "sortable_axes",
    "stack_summary",
    "substack_name",
]
