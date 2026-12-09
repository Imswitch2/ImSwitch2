# Synthetic rsEGFP2–Omp25 MoNaLISA section

A fictional U2OS-like interphase cell at one instant and focal plane. Omp25-MoNaLISA.ome.tif is a 16-bit simulated intensity image on a 35 nm grid (35.84 µm field). Both PNGs are display copies with scale bars. The native data have no baked-in scale bars. Open the TIFF in Fiji with Bio-Formats. Omp25-detail.png enlarges a 5.6 µm square centered near the measured profile.

## References and their roles

- L. A. Masullo et al., Enhanced photon collection enables four dimensional fluorescence nanoscopy of living systems, Nature Communications (2018). Figure 4f demonstrates rsEGFP2–Omp25 outer-membrane contrast in axial-color-coded MoNaLISA volumes. The paper describes 35 nm lateral scan steps and reports filament width measurements on other labels. https://doi.org/10.1038/s41467-018-05799-w
- G. Minet, A. Ray, F. Pennacchietti, G. Coceano, F. Jug and I. Testa, Time-lapse RESOLFT nanoscopy empowered by deep learning, Nature Communications (2026). Figure 5a compares regular MoNaLISA and Fast-MoNaLISA in U2OS cells expressing rsEGFP2–Omp25. Figure 5c shows a volumetric field. References guided topology and contrast qualitatively. No experimental pixels were traced or reused. https://doi.org/10.1038/s41467-026-78580-z
- Experimental data archive identified by Minet et al. for subsequent comparisons: https://doi.org/10.5281/zenodo.22877255

## Reproduction and ground truth

Run python generate.py with NumPy, SciPy, Pillow and DejaVu Sans. Geometry is a union of variable-radius rounded tubes per organelle. New branches share a membrane with their parent. The code samples the implicit outer surface, weights it by axial distance from focus, applies stochastic label variability, convolves with a lateral Gaussian, integrates pixels, adds background and samples Poisson counts. The effective Gaussian lateral FWHM of 65 nm and axial FWHM of approximately 412 nm are model choices. Intensities have no instrument-specific gain calibration. Switching kinetics, illumination patterns, raw camera frames, motion and reconstruction artifacts are outside this model.

geometry.npz stores one array per object and arm, with columns x, y, z and local radius in µm. XY originates at the top-left image edge, with Y increasing downward. Z=0 is the focal plane. Focal-plane-IDs.ome.tif marks mitochondrial interiors intersecting z=0 with integer organelle IDs. A mitochondrion outside this plane can contribute fluorescence to the synthetic image through the axial response. Separate IDs can overlap in projection.

line-profile.csv gives a transverse intensity profile averaged over five adjacent centerline vertices. measurements.json gives its position, normal, nominal local tube diameter, measured separation of the two outer-membrane intensity peaks, and midpoint intensity dip relative to the dimmer peak. The generator selects a near-focus example with two clear peaks. This is an illustrative measurement rather than an estimate over the full network.

Morphology, connectivity, dimensions, brightness and axial distribution were selected for this phantom. Statistical realism remains untested. For benchmarking, compare width, branch density, membrane-to-interior contrast and intensity distributions with independent regular-MoNaLISA cells. For sparse-scan or deep-learning evaluation, an additional patterned-illumination acquisition and raw-camera model is needed.
