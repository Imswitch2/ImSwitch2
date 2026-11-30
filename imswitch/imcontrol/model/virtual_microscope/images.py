"""Specimens drawn from images: ground truth made elsewhere.

An image specimen is a PNG, TIFF or JPEG read as fluorophore density -- or
several, one per stain -- at a stated pixel size. It is the way to give the
virtual microscope realistic structure: ground-truth maps derived from
published datasets, a segmentation, a rendered model, a generated image.
The image should be the *structure* (sharp, as labelled), not an image of it
through a microscope: the virtual microscope adds the PSF and the noise.

A specimen is named by a JSON **manifest** next to its images::

    {
      "description": "Periodic actin rings along axons (STED-like ground truth).",
      "source": "Synthetic; modelled on published STED images of axonal actin.",
      "pixelSizeUm": 0.02,
      "tile": false,
      "channels": [
        {"name": "actin", "file": "axons_actin.png", "fluorophore": "STAR635P"},
        {"name": "tubulin", "file": "axons_tubulin.png", "fluorophore": "AF488",
         "brightness": 0.6, "blackLevel": 0.05, "gamma": 1.0, "zUm": 0.0}
      ]
    }

``file`` is relative to the manifest; ``component`` picks a colour
(``"red"``, ``"green"``, ``"blue"``, ``"gray"`` -- the luminance, the default
-- or an index) of a colour image, so one RGB image can carry several
stains. ``blackLevel`` (0-1 of full scale) is subtracted and clipped,
``gamma`` applied after it; ``brightness`` scales the channel relative to the
others (each peaks at its brightness under the default PSF); ``zUm`` is the
height of the channel's plane. ``tile`` repeats the specimen periodically, so
a field larger than the image is not empty. ``centerUm`` places its centre
(default the origin).

A bare image without a manifest is one channel at ``pixelSizeUm`` (from the
``mockSample`` block, default 0.02 µm).

Names are looked up in the user's ``virtual_samples`` folder (in the
ImSwitch user files folder) first, then in the ones ImSwitch ships
(``imswitch/_data/virtual_samples``); a path to a manifest or an image works
too.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Mapping, Optional, Sequence

import numpy as np

from .specimen import Specimen, cached_specimen

#: The folder name, in the user files folder and in the shipped data.
SUBDIR = 'virtual_samples'
#: Image file extensions a specimen may use, in lookup order.
IMAGE_SUFFIXES = ('.png', '.tif', '.tiff', '.jpg', '.jpeg')
#: Pixel size of a bare image without a manifest, µm.
DEFAULT_PIXEL_UM = 0.02

_COMPONENTS = {'red': 0, 'r': 0, 'green': 1, 'g': 1, 'blue': 2, 'b': 2}


@dataclass(frozen=True)
class ImageSpecimenInfo:
    """A specimen a folder offers: its name, manifest or image, and what it is."""

    name: str
    path: Path
    description: str = ''
    source: str = ''
    shipped: bool = False


def search_folders() -> List[Path]:
    """The folders names are looked up in: the user's, then the shipped one."""
    folders = []
    try:
        from imswitch.imcommon.model import dirtools
        folders.append(Path(dirtools.UserFileDirs.Root) / SUBDIR)
        folders.append(Path(dirtools.DataFileDirs.Root) / SUBDIR)
    except Exception:  # pragma: no cover - dirtools always imports in ImSwitch
        folders.append(Path(__file__).resolve().parents[3] / '_data' / SUBDIR)
    return folders


def _shipped_folder() -> Path:
    return search_folders()[-1]


def available(folders: Optional[Iterable[Path]] = None) -> List[ImageSpecimenInfo]:
    """Every image specimen the folders offer, by name (the first wins)."""
    seen = {}
    folderList = list(search_folders() if folders is None else folders)
    shipped = _shipped_folder() if folders is None else None
    for folder in folderList:
        folder = Path(folder)
        if not folder.is_dir():
            continue
        described = set()
        for manifest in sorted(folder.glob('*.json')):
            name = manifest.stem
            described.add(name)
            try:
                meta = json.loads(manifest.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            if not isinstance(meta, Mapping) or 'channels' not in meta and 'file' not in meta:
                continue
            for channel in meta.get('channels', ()):
                if isinstance(channel, Mapping) and channel.get('file'):
                    described.add(Path(str(channel['file'])).stem)
            if 'file' in meta:
                described.add(Path(str(meta['file'])).stem)
            seen.setdefault(name, ImageSpecimenInfo(
                name, manifest, str(meta.get('description', '')), str(meta.get('source', '')),
                shipped=shipped is not None and folder == shipped))
        for image in sorted(p for p in folder.iterdir() if p.suffix.lower() in IMAGE_SUFFIXES):
            if image.stem in described:
                continue
            seen.setdefault(image.stem, ImageSpecimenInfo(
                image.stem, image, shipped=shipped is not None and folder == shipped))
    return list(seen.values())


def resolve(name: str, folders: Optional[Iterable[Path]] = None) -> Path:
    """The manifest or image a specimen name (or path) means."""
    text = str(name).strip()
    if not text:
        raise ValueError('mockSample "image" names a specimen or a file')
    direct = Path(os.path.expanduser(text))
    if direct.is_file():
        return direct.resolve()
    for folder in (search_folders() if folders is None else folders):
        folder = Path(folder)
        for suffix in ('.json',) + IMAGE_SUFFIXES:
            candidate = folder / (text + suffix)
            if candidate.is_file():
                return candidate.resolve()
        candidate = folder / text
        if candidate.is_file():
            return candidate.resolve()
    offered = ', '.join(info.name for info in available(folders)) or 'none'
    raise ValueError(f'mockSample "image": no virtual sample {text!r} (looked in '
                     f'{", ".join(str(f) for f in (search_folders() if folders is None else folders))}'
                     f'; offered: {offered})')


def _read_image(path: Path) -> np.ndarray:
    """An image as float in [0, 1] per its dtype's range: (rows, cols[, components])."""
    if path.suffix.lower() in ('.tif', '.tiff'):
        import tifffile
        data = tifffile.imread(str(path))
    else:
        from PIL import Image
        with Image.open(path) as image:
            if image.mode in ('P', 'PA', 'LA', 'RGBA', 'CMYK', 'YCbCr', 'HSV'):
                image = image.convert('RGB')
            elif image.mode == '1':
                image = image.convert('L')
            data = np.asarray(image)
    data = np.asarray(data)
    if data.ndim == 3 and data.shape[0] <= 4 and data.shape[-1] > 4:
        data = np.moveaxis(data, 0, -1)         # channels-first TIFF
    if np.issubdtype(data.dtype, np.integer):
        full = float(np.iinfo(data.dtype).max)
        if data.dtype.itemsize > 1 and data.max() > 0:
            # 16-bit images often use part of the range: scale by the content.
            full = float(data.max())
        data = data.astype(np.float32) / full
    else:
        data = data.astype(np.float32)
        top = float(np.nanmax(data)) if data.size else 0.0
        if top > 0:
            data = data / top
    return np.nan_to_num(data, nan=0.0)


def _component(data: np.ndarray, component, path: Path) -> np.ndarray:
    if data.ndim == 2:
        return data
    if data.shape[-1] == 4:
        data = data[..., :3]
    if component is None or str(component).lower() in ('gray', 'grey', 'luminance'):
        if data.shape[-1] >= 3:
            return data[..., 0] * 0.299 + data[..., 1] * 0.587 + data[..., 2] * 0.114
        return data.mean(axis=-1)
    index = _COMPONENTS.get(str(component).lower()) if not isinstance(component, int) \
        else int(component)
    if index is None or not 0 <= index < data.shape[-1]:
        raise ValueError(f'virtual sample {path.name}: component is red, green, blue, '
                         f'gray or an index below {data.shape[-1]}, not {component!r}')
    return data[..., index]


def _shape_channel(values: np.ndarray, black: float, gamma: float) -> np.ndarray:
    if black:
        values = np.clip((values - black) / max(1.0 - black, 1e-6), 0.0, 1.0)
    if gamma != 1.0:
        values = np.power(np.clip(values, 0.0, None), gamma)
    return values.astype(np.float32, copy=False)


def load(path, *, pixel_size_um: Optional[float] = None, center_um=None,
         tile: Optional[bool] = None) -> Specimen:
    """The specimen a manifest or an image file describes (cached).

    ``pixel_size_um``, ``center_um`` and ``tile`` override the manifest.
    """
    path = Path(path).resolve()
    try:
        stamp = path.stat().st_mtime_ns
    except OSError as error:
        raise ValueError(f'virtual sample {path}: {error}') from None
    key = ('image', str(path), stamp, pixel_size_um,
           None if center_um is None else tuple(float(v) for v in center_um), tile)
    return cached_specimen(key, lambda: _load(path, key, pixel_size_um, center_um, tile))


def _load(path: Path, key, pixel_size_um, center_um, tile) -> Specimen:
    if path.suffix.lower() == '.json':
        try:
            meta = json.loads(path.read_text(encoding='utf-8'))
        except ValueError as error:
            raise ValueError(f'virtual sample {path.name}: not valid JSON ({error})') from None
        if not isinstance(meta, Mapping):
            raise ValueError(f'virtual sample {path.name}: the manifest is a JSON object')
        channels = meta.get('channels')
        if channels is None and meta.get('file'):
            channels = [{'file': meta['file'], 'name': meta.get('name', path.stem)}]
        if not isinstance(channels, Sequence) or not channels:
            raise ValueError(f'virtual sample {path.name}: "channels" lists the stains '
                             f'({{"file": ..., "fluorophore": ...}})')
    else:
        meta = {}
        channels = [{'file': path.name, 'name': path.stem}]
    pixel = pixel_size_um if pixel_size_um is not None else meta.get('pixelSizeUm')
    pixel = DEFAULT_PIXEL_UM if pixel is None else float(pixel)
    if not pixel > 0:
        raise ValueError(f'virtual sample {path.name}: "pixelSizeUm" must be positive')
    images = {}
    arrays, names, dyes, heights, brightness = [], [], [], [], []
    for k, channel in enumerate(channels):
        if not isinstance(channel, Mapping) or not channel.get('file'):
            raise ValueError(f'virtual sample {path.name}: channel {k} needs a "file"')
        file = (path.parent / str(channel['file'])).resolve()
        if file not in images:
            if not file.is_file():
                raise ValueError(f'virtual sample {path.name}: no image {channel["file"]!r}')
            images[file] = _read_image(file)
        values = _component(images[file], channel.get('component'), file)
        values = _shape_channel(values, float(channel.get('blackLevel', 0.0)),
                                float(channel.get('gamma', 1.0)))
        arrays.append(values)
        names.append(str(channel.get('name', file.stem if len(channels) == 1 else f'channel {k}')))
        dyes.append(channel.get('fluorophore'))
        heights.append(float(channel.get('zUm', 0.0)))
        brightness.append(float(channel.get('brightness', 1.0)))
    shapes = {a.shape for a in arrays}
    if len(shapes) != 1:
        raise ValueError(f'virtual sample {path.name}: its images differ in size '
                         f'({", ".join(str(s) for s in sorted(shapes))})')
    if dyes:
        from .fluorophores import get as fluorophore
        for dye in dyes:
            if dye is not None:
                fluorophore(dye)                 # an unknown dye is named now
    center = center_um if center_um is not None else meta.get('centerUm', (0.0, 0.0))
    wrap = bool(meta.get('tile', False)) if tile is None else bool(tile)
    # Image rows run down; the specimen's y runs up the rows too (row 0 at
    # the smallest y), as the camera frames and scan images show it.
    return Specimen.from_arrays(
        arrays, pixel, names=names, fluorophores=dyes, z_um=heights, brightness=brightness,
        center_um=tuple(center), wrap=wrap, key=key,
        description=str(meta.get('description', '')), source=str(meta.get('source', '')),
    )


def write_manifest(path, channels: Sequence[Mapping], pixel_size_um: float, **extra) -> Path:
    """Write a manifest (for a script that saves its own ground truth)."""
    path = Path(path)
    body = {'pixelSizeUm': float(pixel_size_um), **extra, 'channels': list(channels)}
    path.write_text(json.dumps(body, indent=2) + '\n', encoding='utf-8')
    return path


__all__ = ['DEFAULT_PIXEL_UM', 'IMAGE_SUFFIXES', 'ImageSpecimenInfo', 'SUBDIR', 'available',
           'load', 'resolve', 'search_folders', 'write_manifest']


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
