"""Build the shipped virtual samples: ``tubulin`` from the procedural cell
generator (``virtual_microscope.cytoskeleton``), the others from the archives in
examples/virtual_samples.

Each archive holds the geometry a sample was generated from (filament centre
lines, or mitochondrial tube axes with radii), its compartment masks, a README
with the sources that guided it, and a simulated image. The virtual microscope
labels the geometry itself, so only the geometry, the masks and the credits
are shipped (imswitch/_data/virtual_samples/<name>/ and <name>.json); the
centre lines are resampled to 40 nm steps along their arc (smooth curves:
under 1 nm off), the masks stored as PNG.

    python tools/build_virtual_samples.py [name ...]
"""
import io
import json
import sys
import zipfile
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
ARCHIVES = REPO / 'examples' / 'virtual_samples'
OUT = REPO / 'imswitch' / '_data' / 'virtual_samples'
STEP_UM = 0.04

#: name -> (archive, geometry file, mask file, manifest fields)
SAMPLES = {
    'vimentin': ('Vimentin-simulation.zip', 'centerlines.npz', 'Compartments.ome.tif', {
        'title': 'Vimentin, antibody-labelled (STED)',
        'description': 'A polarized interphase fibroblast: long wavy vimentin filaments and '
                       'loose bundles around the nucleus and at the rear, short squiggles '
                       'in the leading lamella. One 2-D section through the nucleus.',
        'source': 'Procedural phantom, qualitatively guided by Terriac et al., Cells 6, 2 '
                  '(2017), doi:10.3390/cells6010002 (three-colour STED of vimentin); '
                  'Helfand et al., Mol. Biol. Cell 22, 1274 (2011), '
                  'doi:10.1091/mbc.E10-08-0699; Goerlitz et al. (2014), a STED microscope '
                  'for routine biomedical applications. No experimental pixels or traces '
                  'were used.',
        'fieldUm': [44.4, 35.2], 'pixelSizeUm': 0.02,
        'channels': [{'name': 'vimentin', 'fluorophore': 'ATTO647N', 'geometry': {
            'file': 'vimentin/centerlines.npz', 'kind': 'filaments', 'shellRadiusUm': 0.015,
            'labelsPerUm': 206.25, 'jitterUm': 0.003, 'brightnessShape': 2.0, 'seed': 66241}}],
        'labels': {'file': 'vimentin/compartments.png', 'pixelSizeUm': 0.02,
                   'names': ['none', 'cytoplasm', 'nucleus']},
        'reference': {'modality': 'sted', 'psfFwhmNm': 82, 'pixelSizeUm': 0.02,
                      'apparentWidthNmQuartiles': [84.7, 87.3, 91.0],
                      'lengthDensityPerUm': {'within2umOfNucleus': 11.55, 'elsewhere': 6.98}},
    }),
    'omp25': ('Omp25-simulation.zip', 'geometry.npz', None, {
        'title': 'Mitochondria, rsEGFP2-Omp25 (MoNaLISA)',
        'description': 'A U2OS-like interphase cell: 105 mitochondria as networks of '
                       'variable-radius tubes (0.06-0.6 um across) in 3-D around the focal '
                       'plane, their outer membrane labelled with the reversibly switchable '
                       'rsEGFP2, enriched in a crescent beside the nucleus.',
        'source': 'Procedural phantom, qualitatively guided by Masullo et al., Nat. Commun. 9, '
                  '3281 (2018), doi:10.1038/s41467-018-05799-w (rsEGFP2-Omp25 MoNaLISA) and '
                  'Minet et al., Nat. Commun. (2026), doi:10.1038/s41467-026-78580-z; data '
                  'archive doi:10.5281/zenodo.22877255. No experimental pixels were traced.',
        'fieldUm': [35.84, 35.84], 'pixelSizeUm': 0.025,
        'channels': [{'name': 'Omp25', 'fluorophore': 'rsEGFP2', 'geometry': {
            'file': 'omp25/geometry.npz', 'kind': 'tubes', 'labelsPerUm2': 1000.0,
            'jitterUm': 0.005, 'brightnessShape': 2.0, 'planeSpacingUm': 0.25, 'seed': 3172}}],
        'reference': {'modality': 'monalisa', 'psfFwhmNm': 65, 'axialFwhmNm': 412,
                      'pixelSizeUm': 0.035, 'peakSpacingUm': 0.35,
                      'nominalDiameterUm': 0.394},
    }),
}


#: name -> (generator, seed, manifest fields): drawn by
#: virtual_microscope.cytoskeleton, on a field of the manifest's size.
PROCEDURAL = {
    'tubulin': ('microtubules', 4, {
        'title': 'Microtubules of a whole cell (STED)',
        'description': 'A spread, polarised interphase cell: a radial microtubule array '
                       'from a centrosome beside the nucleus to the cell edge -- dense at '
                       'the centrosome, thinning outwards, gently curved, with Golgi-derived '
                       'and free segments, deflected around the nucleus, and runs along the '
                       'edge where they meet it. One 2-D section through the nucleus.',
        'source': 'Procedural (imswitch.imcontrol.model.virtual_microscope.cytoskeleton): '
                  'microtubules grown as worm-like chains (persistence ~20 um in the cell) '
                  'from a centrosome, stopping or turning at the cell edge, qualitatively '
                  'guided by COS-7 and U2OS tubulin images (Molecular Expressions, M. W. '
                  'Davidson; D. Malide, NIH) and Descloux, Grussmayer and Radenovic, Nat. '
                  'Methods 16, 918 (2019), doi:10.1038/s41592-019-0515-7. No experimental '
                  'pixels or traces were used.',
        'fieldUm': [44.4, 35.2], 'pixelSizeUm': 0.02,
        'channels': [{'name': 'tubulin', 'fluorophore': 'ATTO647N', 'geometry': {
            'file': 'tubulin/centerlines.npz', 'kind': 'filaments', 'shellRadiusUm': 0.023,
            'labelsPerUm': 262.5, 'jitterUm': 0.003, 'brightnessShape': 2.0, 'seed': 12871}}],
        'labels': {'file': 'tubulin/compartments.png', 'pixelSizeUm': 0.02,
                   'names': ['none', 'cytoplasm', 'nucleus']},
        'reference': {'modality': 'sted', 'psfFwhmNm': 55, 'pixelSizeUm': 0.02},
    }),
}

README = """# {title}

{description}

Generated by `tools/build_virtual_samples.py` with
`imswitch.imcontrol.model.virtual_microscope.cytoskeleton.{generator}` (seed {seed}): the
same code and seed give the same cell. `centerlines.npz` holds the filament centre lines
(`points`, `lengths`) in µm from the field's upper-left corner (x right, y down), resampled
to 40 nm steps; `compartments.png` is 0 outside the cell, 1 cytoplasm, 2 nucleus, at 20 nm.
The virtual microscope labels the centre lines itself (antibody shell, label density,
brightness spread), with no PSF baked in.

## Guided by

{source}

This is a geometric phantom: the paths are grown by rules (worm-like chains, the nucleus
and the cell edge as obstacles), not traced from or fitted to images of cells.
"""


def _apparent_widths_nm(paths, field_um, fwhm_nm, geometry, rng, n=400):
    """Quartiles of the FWHM of Gaussian fits across isolated filaments,
    imaged at ``fwhm_nm`` on a 10 nm grid (labels on the shell, as shipped)."""
    import sys as _sys
    _sys.path.insert(0, str(REPO))
    from scipy.ndimage import gaussian_filter, map_coordinates
    from scipy.spatial import cKDTree

    from imswitch.imcontrol.model.virtual_microscope.geometry import _splat, label_filaments
    grid = 0.01
    x, y, w = label_filaments(paths, shell_um=geometry['shellRadiusUm'],
                              labels_per_um=geometry['labelsPerUm'],
                              jitter_um=geometry['jitterUm'],
                              brightness_shape=geometry['brightnessShape'], rng=rng)
    image = np.zeros((int(field_um[1] / grid), int(field_um[0] / grid)), np.float32)
    _splat(image, x / grid - 0.5, y / grid - 0.5, w)
    image = gaussian_filter(image, fwhm_nm / 1000 / 2.3548 / grid)
    points = np.concatenate([p[:-1] for p in paths])
    owner = np.concatenate([np.full(len(p) - 1, i) for i, p in enumerate(paths)])
    tangent = np.concatenate([np.diff(p, axis=0) for p in paths])
    tree = cKDTree(points)
    widths = []
    for k in rng.permutation(len(points)):
        if len(widths) >= n:
            break
        near = tree.query_ball_point(points[k], 0.5)
        if any(owner[j] != owner[k] for j in near):
            continue                                       # not isolated
        t = tangent[k] / max(np.linalg.norm(tangent[k]), 1e-9)
        normal = np.array([-t[1], t[0]])
        s = np.linspace(-0.3, 0.3, 601)
        xy = points[k][None, :] + s[:, None] * normal[None, :]
        profile = map_coordinates(image, [xy[:, 1] / grid - 0.5, xy[:, 0] / grid - 0.5], order=1)
        profile = profile - profile.min()
        if profile.max() <= 0:
            continue
        top = int(np.argmax(profile))
        level = 0.5 * profile[top]
        left = np.nonzero(profile[:top] < level)[0]
        right = np.nonzero(profile[top:] < level)[0]
        if not left.size or not right.size:
            continue
        i, j = left[-1], top + right[0]
        # The half-maximum crossings, interpolated between samples.
        xl = s[i] + (level - profile[i]) / (profile[i + 1] - profile[i]) * (s[i + 1] - s[i])
        xr = s[j - 1] + (level - profile[j - 1]) / (profile[j] - profile[j - 1]) * (s[j] - s[j - 1])
        widths.append(1000 * (xr - xl))
    return [round(float(q), 1) for q in np.percentile(widths, [25, 50, 75])]


def build_procedural(name, generator, seed, manifest):
    sys.path.insert(0, str(REPO))
    from PIL import Image

    from imswitch.imcontrol.model.virtual_microscope import cytoskeleton
    manifest = json.loads(json.dumps(manifest))
    field = tuple(manifest['fieldUm'])
    rng = np.random.default_rng(seed)
    cell = dict(manifest.pop('cell', {}))
    for key in ('nucleus_um', 'nucleus_shift'):
        if key in cell:
            cell[key] = tuple(cell[key])
    shape = cytoskeleton.spread_cell(rng, field, **cell)
    paths = getattr(cytoskeleton, generator)(shape, rng)
    paths = [resample(p, STEP_UM) for p in paths]
    paths = [p for p in paths if len(p) >= 2]
    folder = OUT / name
    folder.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(folder / 'centerlines.npz',
                        points=np.concatenate(paths).astype(np.float32),
                        lengths=np.array([len(p) for p in paths], dtype=np.int32))
    Image.fromarray(shape.compartments(field, manifest['labels']['pixelSizeUm'])).save(
        folder / 'compartments.png', optimize=True)
    near, rest = cytoskeleton.length_density(paths, shape, field)
    reference = manifest['reference']
    reference['apparentWidthNmQuartiles'] = _apparent_widths_nm(
        paths, field, reference['psfFwhmNm'], manifest['channels'][0]['geometry'],
        np.random.default_rng(seed))
    reference['lengthDensityPerUm'] = {'within2umOfNucleus': round(near, 2),
                                       'elsewhere': round(rest, 2)}
    (folder / 'README.md').write_text(README.format(generator=generator, seed=seed, **manifest),
                                      encoding='utf-8')
    (OUT / f'{name}.json').write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + '\n',
                                      encoding='utf-8')
    print(f'{name}: {len(paths)} paths, {sum(len(p) for p in paths)} vertices, '
          f'density {near:.1f}/{rest:.1f} um/um2, widths {reference["apparentWidthNmQuartiles"]}')


def resample(path, step):
    """A polyline at about ``step`` µm along its arc (columns beyond x, y follow)."""
    seg = np.hypot(*np.diff(path[:, :2], axis=0).T)
    s = np.concatenate([[0.0], np.cumsum(seg)])
    if s[-1] <= 0:
        return path[:1]
    n = max(2, int(np.ceil(s[-1] / step)) + 1)
    t = np.linspace(0.0, s[-1], n)
    return np.column_stack([np.interp(t, s, path[:, k]) for k in range(path.shape[1])])


def main():
    import tifffile
    from PIL import Image

    OUT.mkdir(parents=True, exist_ok=True)
    only = set(sys.argv[1:])
    for name, (generator, seed, manifest) in PROCEDURAL.items():
        if not only or name in only:
            build_procedural(name, generator, seed, manifest)
    for name, (archive, geometryName, maskName, manifest) in SAMPLES.items():
        if only and name not in only:
            continue
        with zipfile.ZipFile(ARCHIVES / archive) as z:
            with np.load(io.BytesIO(z.read(geometryName)), allow_pickle=False) as data:
                keys = list(data.files)
                paths = [np.asarray(data[k], dtype=np.float64) for k in keys]
            readme = z.read('README.md').decode('utf-8')
            mask = None
            if maskName:
                mask = tifffile.imread(io.BytesIO(z.read(maskName)))
        folder = OUT / name
        folder.mkdir(exist_ok=True)
        if paths[0].shape[1] == 2:
            paths = [resample(p, STEP_UM) for p in paths]
            extra = {}
        else:
            # Tube axes are already at 44 nm with their radius and height.
            extra = {'objects': np.array([int(k.split('_')[1]) for k in keys], dtype=np.int32)}
        np.savez_compressed(folder / geometryName,
                            points=np.concatenate(paths).astype(np.float32),
                            lengths=np.array([len(p) for p in paths], dtype=np.int32), **extra)
        if mask is not None:
            Image.fromarray(np.asarray(mask, dtype=np.uint8)).save(folder / 'compartments.png',
                                                                    optimize=True)
        (folder / 'README.md').write_text(readme, encoding='utf-8')
        (OUT / f'{name}.json').write_text(json.dumps(manifest, indent=2, ensure_ascii=False)
                                          + '\n', encoding='utf-8')
        size = sum(f.stat().st_size for f in folder.iterdir())
        print(f'{name}: {len(paths)} paths, {sum(len(p) for p in paths)} vertices, '
              f'{size / 1e6:.2f} MB')
    return 0


if __name__ == '__main__':
    sys.exit(main())
