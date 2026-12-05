"""Folder projection of the flat Session catalog; no image IO or UI state."""
from pathlib import Path


def dataset_directory(session, dataset) -> Path:
    """The organizational owner, not the physical manifest/container directory."""
    root = Path(session.raw_root)
    folder = getattr(dataset, "folder_path", None)
    if folder is None:
        primary = getattr(dataset, "primary_path", None)
        folder = Path(primary).parent if primary else root
    folder = Path(folder)
    # Retained legacy/deleted source records may refer to a relocated source.
    return folder if folder.is_relative_to(root) else root


def session_directories(session) -> set[Path]:
    root = Path(session.raw_root)
    folders = {root, *getattr(session, "organizational_folders", ())}
    # Keep retained (raw-deleted) datasets reachable even if their directory
    # no longer exists on disk. Such a folder is navigation only, not an
    # admissible Auto target.
    for dataset in session.datasets:
        folder = dataset_directory(session, dataset)
        while folder != root and folder.is_relative_to(root):
            folders.add(folder)
            folder = folder.parent
    return {folder for folder in folders if folder.is_relative_to(root)}


def nearest_directory(root: Path, directory: Path, folders: set[Path]) -> Path:
    """Recover from removal of the browsed folder, without leaving Session."""
    if not directory.is_relative_to(root):
        return root
    while directory not in folders and directory != root:
        directory = directory.parent
    return directory


def direct_children(directory: Path, folders: set[Path]) -> list[Path]:
    return sorted((folder for folder in folders if folder != directory
                   and folder.parent == directory), key=lambda p: (p.name.casefold(), p.name))


def relative_display(root: Path, directory: Path) -> str:
    relative = directory.relative_to(root)
    return "/" if relative == Path(".") else "/ " + relative.as_posix()


def matches_auto_directory(session, dataset, directory: Path | None) -> bool:
    return directory is not None and dataset_directory(session, dataset) == directory
