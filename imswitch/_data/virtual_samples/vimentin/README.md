# Synthetic antibody-labeled vimentin STED

A fictional polarized interphase fibroblast, single modeled 2D section through the nuclear footprint. The leading lamella is on the right, with sparse short filament segments. The perinuclear mesh and trailing half on the left contain long, wavy filaments and loose bundles. Shape, density, bundle spacing, label brightness and count statistics are model choices. The reference images guided the geometry qualitatively. No experimental pixels or filament traces were used.

## Source credits

- E. Terriac, G. Coceano, Z. Mavajian, T. A. Hageman, A. F. Christ, I. Testa, F. Lautenschläger and A. K. B. Gad (2017), Vimentin Levels and Serine 71 Phosphorylation in the Control of Cell-Matrix Adhesions, Migration Speed, and Shape of Transformed Human Fibroblasts. Figure 1 uses three-color STED to distinguish long vimentin filaments, short squiggles and particles. The phantom renders long filaments and squiggles. https://doi.org/10.3390/cells6010002
- B. T. Helfand et al. (2011), Vimentin organization modulates the formation of lamellipodia. Figure 1 describes the enrichment of long filaments toward the rear and nucleus of polarized fibroblasts and short forms in the lamella. https://doi.org/10.1091/mbc.E10-08-0699
- F. Görlitz et al. (2014), A STED Microscope Designed for Routine Biomedical Applications. Figure 5 reports apparent widths up to 50 nm for primary/secondary-antibody-labeled vimentin under their higher-resolution imaging conditions. This simulation instead targets the user's approximately 90 nm apparent widths. https://pure.mpg.de/rest/items/item_2035117_7/component/file_2035200/content

## Files and calibration

Vimentin-STED.ome.tif is a 2220 x 1760 count image with 20 nm square pixels (44.4 x 35.2 µm). Open in Fiji/Bio-Formats. The cell and nuclear masks are stored in the matching Compartments.ome.tif (0 exterior, 1 cytoplasm, 2 nucleus). The NPZ contains one N x 2 array for each continuous filament segment, in µm from the top-left image edge, x rightward and y downward. Crossings in 2D do not imply molecular branch points. The preview has a 5 µm bar and the native-scale crop a 2 µm bar.

Run generate.py with Python, NumPy, SciPy, Pillow and DejaVu Sans. Set the random seed for an independent realization. A 15 nm effective label-shell radius includes the core radius and fluorophore displacement. The generator blurs stochastic label positions with a Gaussian effective 82 nm FWHM lateral PSF, integrates over pixels, adds diffuse background and simulates Poisson counts. The field represents the section directly, with no 3D scan, measured PSF or instrument-specific noise fit.

The generator fits Gaussian-plus-offset profiles in the noisy TIFF averaged over 240 nm of arc using centerline normals. It excludes other centerlines within 220 nm. isolated-widths-nm.csv records accepted measurements. measurements.json gives quartiles and aggregated centerline lengths per cytoplasmic area within 2 µm of the nucleus and farther away. Bundle widths and biological population variability were not estimated.
