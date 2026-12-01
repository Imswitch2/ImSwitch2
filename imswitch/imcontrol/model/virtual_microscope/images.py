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

from .specimen import Specimen, _default_peak, cached_specimen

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


def _beads(spec, field_um, texel_um: float, seed: int = 0) -> np.ndarray:
    """A channel of beads (``"beads": {"count", "diameterUm", "seed",
    "marginUm"}``) on the grid of a geometry channel: uniformly stained
    spheres, scattered at random over the field (``marginUm`` from its
    edges), each drawn as its projected thickness."""
    if not isinstance(spec, Mapping):
        raise ValueError('"beads" is {"count": ..., "diameterUm": ...}')
    count = int(spec.get('count', 40))
    diameter = float(spec.get('diameterUm', 0.1))
    margin = float(spec.get('marginUm', 1.0))
    if count < 0 or diameter <= 0 or margin < 0:
        raise ValueError('"beads": "count" not negative, "diameterUm" positive')
    cols = int(round(field_um[0] / texel_um))
    rows = int(round(field_um[1] / texel_um))
    grid = np.zeros((rows, cols), dtype=np.float32)
    rng = np.random.default_rng(int(spec.get('seed', 0)) + 7919 * int(seed))
    radius = 0.5 * diameter / texel_um
    reach = int(np.ceil(radius)) + 1
    d = np.arange(-reach, reach + 1)
    for _ in range(count):
        col = rng.uniform(margin / texel_um, cols - margin / texel_um)
        row = rng.uniform(margin / texel_um, rows - margin / texel_um)
        c0, r0 = int(col), int(row)
        dx = (c0 + d)[None, :] + 0.5 - col
        dy = (r0 + d)[:, None] + 0.5 - row
        # Thickness of a sphere along the line of sight, sub-texel sampled
        # for a bead of a few texels: sqrt(r^2 - rho^2), at least a texel's.
        thickness = np.sqrt(np.maximum(radius ** 2 - dx ** 2 - dy ** 2, 0.0))
        if thickness.max() <= 0:
            thickness = np.exp(-0.5 * (dx ** 2 + dy ** 2) / 0.25)
        rs, cs = r0 + d, c0 + d
        inside_r = (rs >= 0) & (rs < rows)
        inside_c = (cs >= 0) & (cs < cols)
        grid[np.ix_(rs[inside_r], cs[inside_c])] += thickness[np.ix_(inside_r, inside_c)]
    return grid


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
         tile: Optional[bool] = None, seed: int = 0) -> Specimen:
    """The specimen a manifest or an image file describes (cached).

    ``pixel_size_um``, ``center_um`` and ``tile`` override the manifest;
    ``seed`` draws another labelling of a geometry specimen.
    """
    path = Path(path).resolve()
    try:
        stamp = path.stat().st_mtime_ns
    except OSError as error:
        raise ValueError(f'virtual sample {path}: {error}') from None
    key = ('image', str(path), stamp, pixel_size_um,
           None if center_um is None else tuple(float(v) for v in center_um), tile, int(seed))
    return cached_specimen(key, lambda: _load(path, key, pixel_size_um, center_um, tile,
                                              int(seed)))


def _load(path: Path, key, pixel_size_um, center_um, tile, seed=0) -> Specimen:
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
    customDyes = meta.get('fluorophores')
    if customDyes:
        from .fluorophores import Fluorophore, register
        if not isinstance(customDyes, Mapping):
            raise ValueError(f'virtual sample {path.name}: "fluorophores" is '
                             f'{{"<name>": {{"like": ..., ...}}}}')
        for dyeName, spec in customDyes.items():
            try:
                register(Fluorophore.from_mapping(str(dyeName), spec))
            except (TypeError, ValueError) as error:
                raise ValueError(f'virtual sample {path.name}: {error}') from None
    images = {}
    arrays, names, dyes, heights, groups, brightness = [], [], [], [], [], []
    field = meta.get('fieldUm')
    for k, channel in enumerate(channels):
        if not isinstance(channel, Mapping) or not (channel.get('file')
                                                    or channel.get('geometry')
                                                    or channel.get('beads')):
            raise ValueError(f'virtual sample {path.name}: channel {k} needs a "file", '
                             f'a "geometry" or "beads"')
        name = str(channel.get('name', f'channel {k}'))
        if channel.get('beads'):
            if field is None or len(field) != 2:
                raise ValueError(f'virtual sample {path.name}: a beads channel needs the '
                                 f'manifest\'s "fieldUm": [<width>, <height>]')
            try:
                values = _beads(channel['beads'], (float(field[0]), float(field[1])), pixel, seed)
            except (KeyError, TypeError, ValueError) as error:
                raise ValueError(f'virtual sample {path.name}: channel {name}: {error}') from None
            arrays.append(values)
            names.append(name)
            dyes.append(channel.get('fluorophore'))
            heights.append(float(channel.get('zUm', 0.0)))
            groups.append(k)
            brightness.append(float(channel.get('brightness', 1.0)))
            continue
        if channel.get('geometry'):
            if field is None or len(field) != 2:
                raise ValueError(f'virtual sample {path.name}: a geometry channel needs the '
                                 f'manifest\'s "fieldUm": [<width>, <height>]')
            from . import geometry
            try:
                planes = geometry.render(channel, path.parent,
                                         field_um=(float(field[0]), float(field[1])),
                                         texel_um=pixel, seed=seed)
            except (KeyError, ValueError) as error:
                raise ValueError(f'virtual sample {path.name}: channel {name}: {error}') from None
            for values, z in planes:
                arrays.append(values)
                names.append(name if len(planes) == 1 else f'{name} z={z:+.2f} µm')
                dyes.append(channel.get('fluorophore'))
                heights.append(float(channel.get('zUm', 0.0)) + z)
                groups.append(k)
                brightness.append(float(channel.get('brightness', 1.0)))
            continue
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
        groups.append(k)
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
    # Each manifest channel peaks at its brightness under the default PSF;
    # the planes of one keep their ratios.
    for group in sorted(set(groups)):
        members = [i for i, g in enumerate(groups) if g == group]
        total = arrays[members[0]] if len(members) == 1 else np.sum(
            [arrays[i] for i in members], axis=0)
        peak = _default_peak(total, pixel)
        if peak > 0:
            for i in members:
                arrays[i] = arrays[i] * np.float32(brightness[i] / peak)
    center = center_um if center_um is not None else meta.get('centerUm', (0.0, 0.0))
    wrap = bool(meta.get('tile', False)) if tile is None else bool(tile)
    # Image rows run down; the specimen's y runs up the rows too (row 0 at
    # the smallest y), as the camera frames and scan images show it.
    specimen = Specimen.from_arrays(
        arrays, pixel, names=names, fluorophores=dyes, z_um=heights, normalise=False,
        center_um=tuple(center), wrap=wrap, key=key,
        description=str(meta.get('description', '')), source=str(meta.get('source', '')),
    )
    if meta.get('labels'):
        _attach_labels(specimen, meta['labels'], path, pixel, groups,
                       [str(c.get('name', f'channel {k}')) for k, c in enumerate(channels)])
    return specimen


def _attach_labels(specimen: Specimen, spec, path: Path, pixel: float, groups, stains) -> None:
    """The manifest's compartment map as the specimen's structure labels:
    each compartment by name, and where a stain is, the stain."""
    if not isinstance(spec, Mapping) or not spec.get('file'):
        raise ValueError(f'virtual sample {path.name}: "labels" is {{"file": ..., '
                         f'"names": [...]}}')
    file = (path.parent / str(spec['file'])).resolve()
    if not file.is_file():
        raise ValueError(f'virtual sample {path.name}: no label image {spec["file"]!r}')
    if file.suffix.lower() in ('.tif', '.tiff'):
        import tifffile
        raw = np.asarray(tifffile.imread(str(file)))
    else:
        from PIL import Image
        with Image.open(file) as image:
            raw = np.asarray(image)
    if raw.ndim == 3:
        raw = raw[..., 0]
    names = [str(n) for n in spec.get('names', ())]
    count = int(raw.max()) + 1
    names = (names + [f'region {i}' for i in range(len(names), count)])[:count]
    names[0] = 'none'
    rows, cols = specimen.shape
    labelPixel = float(spec.get('pixelSizeUm', pixel))
    r = np.minimum(((np.arange(rows) + 0.5) * pixel / labelPixel).astype(np.intp),
                   raw.shape[0] - 1)
    c = np.minimum(((np.arange(cols) + 0.5) * pixel / labelPixel).astype(np.intp),
                   raw.shape[1] - 1)
    labels = raw[np.ix_(r, c)].astype(np.uint8)
    for group in sorted(set(groups)):
        total = np.sum([ch.density for ch, g in zip(specimen.channels, groups) if g == group],
                       axis=0)
        names.append(stains[group])
        labels[total > 0.05 * float(total.max() or 1.0)] = len(names) - 1
    specimen.label_map = labels
    specimen.structure_names = tuple(names)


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
