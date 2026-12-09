"""Build the shipped virtual samples from the archives in examples/virtual_samples.

Each archive holds the geometry a sample was generated from (filament centre
lines, or mitochondrial tube axes with radii), its compartment masks, a README
with the sources that guided it, and a simulated image. The virtual microscope
labels the geometry itself, so only the geometry, the masks and the credits
are shipped (imswitch/_data/virtual_samples/<name>/ and <name>.json); the
centre lines are resampled to 40 nm steps along their arc (smooth curves:
under 1 nm off), the masks stored as PNG.

    python tools/build_virtual_samples.py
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
    'tubulin': ('Whole-cell-simulation.zip', 'centerlines.npz', 'Compartments.ome.tif', {
        'title': 'Microtubules of a whole cell (STED)',
        'description': 'A spread COS-7-like interphase cell: microtubules from a displaced '
                       'perinuclear organising region to the cell edge, with crossings, '
                       'short fragments and edge-parallel runs; the nucleus free of them. '
                       'One 2-D section through the nucleus.',
        'source': 'Procedural phantom, qualitatively guided by the COS-7 tubulin images of '
                  'Molecular Expressions (M. W. Davidson, Florida State University) and of '
                  'D. Malide, NIH (Wellcome Collection, CC BY-NC 4.0), and by Descloux, '
                  'Grussmayer and Radenovic, Nat. Methods 16, 918 (2019), '
                  'doi:10.1038/s41592-019-0515-7 (COS-7 tubulin STED). No experimental '
                  'pixels or traces were used.',
        'fieldUm': [44.4, 35.2], 'pixelSizeUm': 0.02,
        'channels': [{'name': 'tubulin', 'fluorophore': 'ATTO647N', 'geometry': {
            'file': 'tubulin/centerlines.npz', 'kind': 'filaments', 'shellRadiusUm': 0.023,
            'labelsPerUm': 262.5, 'jitterUm': 0.003, 'brightnessShape': 2.0, 'seed': 12871}}],
        'labels': {'file': 'tubulin/compartments.png', 'pixelSizeUm': 0.02,
                   'names': ['none', 'cytoplasm', 'nucleus']},
        'reference': {'modality': 'sted', 'psfFwhmNm': 55, 'pixelSizeUm': 0.02,
                      'apparentWidthNmQuartiles': [69.0, 71.6, 75.2],
                      'lengthDensityPerUm': {'within2umOfNucleus': 11.96, 'elsewhere': 6.35}},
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
    for name, (archive, geometryName, maskName, manifest) in SAMPLES.items():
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
