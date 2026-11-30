# Synthetic whole-cell tubulin STED

A fictional, spread COS-7-like interphase cell represented in one two-dimensional optical section intersecting the nucleus. The geometry is procedural and was qualitatively guided by published microscopy. The nuclear footprint is filament-free by construction. A real section below the nucleus or a z-projection can have microtubules across that footprint. This is a geometric phantom, not a reconstruction or a model of microtubule growth.

Open Whole-cell-tubulin.ome.tif and Compartments.ome.tif in Fiji/Bio-Formats. The tubulin image contains simulated photon counts. The aligned compartment map uses 0 for exterior, 1 for cytoplasm and 2 for nucleus. Pixel spacing is 20 nm. Run generate.py with Python, NumPy, SciPy, Pillow and DejaVu Sans to regenerate. The NPZ holds one N×2 array per continuous centerline, in µm from the image's upper-left outer edge (x right, y down). The native detail is a 512 × 512 pixel crop starting at x=1290, y=685 (zero-based). Both previews use the same linear intensity window, 0 to 48 counts.

An asymmetric smooth cell boundary, a displaced perinuclear organizing region and a nuclear exclusion contour constrain the trajectories. Additional nonradial paths introduce local crossings. Neither experimental pixels nor traced filaments enter the generator. Projected labels sampled on a 23 nm effective shell are convolved with a 55 nm FWHM effective Gaussian PSF on a 10 nm grid, then integrated into pixels, combined with diffuse background and Poisson sampled. Geometry, label distribution, photon yield and optical blur are modeling assumptions.

measurements.json records length densities in µm per µm² within 2 µm of the nuclear mask and throughout the remaining cytoplasm. Densities come from the centerlines. Widths come from Gaussian fits to transverse intensity profiles averaged over isolated 240 nm arcs in the noisy TIFF. Width quartiles are in nm. Measurements describe this realization. No distribution was fitted to a population of cells.

## Reference credits

- Michael W. Davidson and Florida State University, Molecular Expressions. COS-7 whole-cell anti-tubulin/FITC and DAPI fluorescence image. Reference for cell-scale geometry and the nuclear footprint. https://micro.magnet.fsu.edu/primer/techniques/fluorescence/gallery/cells/cos7/cos7cellsexlarge8.html
- Daniela Malide, NIH, Bethesda. COS-7 cell, confocal and super-resolution microscopy, Wellcome Collection (CC BY-NC 4.0). Visual reference for tubulin paths in the STED channel. https://wellcomecollection.org/works/zzusk3a7
- Axial plane single-molecule super-resolution microscopy of whole cells. COS-7 axial sections show the interlaced microtubule network surrounding a low-staining nucleus. https://pmc.ncbi.nlm.nih.gov/articles/PMC6968758/
- A. Descloux, K. S. Grußmayer and A. Radenovic (2019), Parameter-free image resolution estimation based on decorrelation analysis. Fixed antibody-labeled COS-7 tubulin STED reference from the first pilot. https://doi.org/10.1038/s41592-019-0515-7
