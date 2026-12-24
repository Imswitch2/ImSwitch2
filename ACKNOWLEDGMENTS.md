# Acknowledgments & third-party code

Imswitch2 stands on a lot of other people's work. This file records that in
three tiers:

1. **[Vendored & ported code](#1-vendored--ported-code)** — code from other
   projects that lives in this repository, with its licence.
2. **[Role-model projects](#2-role-model-projects)** — projects we learned
   from, matched the behaviour of, or took ideas from, without copying code.
3. **[Scientific citation](#3-scientific-citation)** — the papers behind the
   methods we implement.

If you think something is missing or wrong here, please tell us — see
[Corrections & contact](#corrections--contact). We would much rather add an
acknowledgment than keep an unattributed line of code.

---

## 1. Vendored & ported code

Code in this repository that originates from another project. Each item is
also marked with a `Provenance` block in the source file itself. Full licence
texts live in [`licenses/`](https://github.com/Imswitch2/Imswitch2/tree/main/licenses).

| Component | Upstream | Licence | Where it lives |
|---|---|---|---|
| Fast region properties | [fast-regionprops](https://github.com/maweigert/fast-regionprops) — Martin Weigert | BSD-3-Clause ([text](https://github.com/Imswitch2/Imswitch2/blob/main/licenses/fast-regionprops-BSD-3-Clause.txt)) | `imswitch/imcommon/algorithms/fast_regionprops.py` — core vendored verbatim (upstream commit `89c6741`); the `ImSwitch2 extensions` section below the divider is ours |
| ROI/plot GUI tools | [Tormenta](https://github.com/fedebarabas/tormenta) — Federico Barabas | GPL-3.0 (same as this project; notices inline) | `imswitch/imcommon/view/guitools/pyqtgraphtools.py`, `imagetools.py` |
| Pyro5 serialisation helpers | Talley Lambert | BSD-3-Clause (notice inline in file) | `imswitch/imcontrol/controller/server/_serialize.py` |
| Contrast auto-scaling | ImageJ 1.x `ContrastEnhancer` routine | Public domain | `imswitch/imcommon/view/guitools/imagetools.py` |
| CIE 1931 2° colour matching functions (1 nm, 360-830 nm) | [CIE](https://cie.co.at/data-tables) standard observer tables, exported once from [colour-science](https://www.colour-science.org) 0.4.6 | CIE data tables (freely published); colour-science is BSD-3-Clause, only the table values are used | `imswitch/_data/cie1931_2deg_cmf.csv`, read by `imswitch/imcommon/view/guitools/colorutils.py` |
| MoNaLISA Windows DLLs (classic *Legacy DLL* reconstruction): OpenCV 3.4.0 core, imgproc and imgcodecs; NVIDIA CUDA 9.0 runtime; `GPU_acc_recon.dll` | OpenCV — Intel, Willow Garage, NVIDIA, AMD, OpenCV Foundation, Itseez; CUDA runtime — NVIDIA; `GPU_acc_recon.dll` — upstream [ImSwitch](https://github.com/ImSwitch/ImSwitch) (commit `94dddff1`) | OpenCV: BSD-3-Clause ([text](https://github.com/Imswitch2/Imswitch2/blob/main/licenses/opencv-3.4.0-BSD-3-Clause.txt)); `cudart64_90.dll`: redistributable under the NVIDIA CUDA Toolkit EULA; `GPU_acc_recon.dll`: as distributed with ImSwitch (GPL-3.0) | Not in the source tree or the wheel. Downloaded on request by `imswitch-monalisa-dlls fetch` (SHA-256 checked), and bundled in the Windows installer (`imswitch/_data/libs`) |
| PI GCS device library | `PIPython` — Physik Instrumente | Vendor SDK — see upstream terms | `imswitch/imcontrol/model/interfaces/pipython/` |
| The Imaging Source wrapper | `pyicic` / IC Imaging Control | Vendor SDK — see upstream terms | `imswitch/imcontrol/model/interfaces/pyicic/` |
| COMET drift: drift model and its HDF5 file, memory budget, progress schedule, fiducial adapter | [napari-storm](https://github.com/napari-storm/napari-storm) 3.3.0 — Mark Bates and Lenny Reinkensmeier | BSD-3-Clause ([text](https://github.com/Imswitch2/Imswitch2/blob/main/licenses/napari-storm-BSD-3.txt)) | `imswitch/improcess/analysis/smlm_comet.py` — ported and adapted (not imported); the drift HDF5 layout is kept identical so a drift saved in one program loads in the other |
| Cobolt 06-01 laser driver | Derived from the Lantz Cobolt driver | See upstream terms | `imswitch/imcontrol/model/lantzdrivers/cobolt/` |
| MCP23017 I/O expander library | [Adafruit MCP23017 Arduino Library](https://github.com/adafruit/Adafruit-MCP23017-Arduino-Library) — Limor Fried, Adafruit Industries | BSD (notice inline in both files; see Known gaps) | `firmware/triggerscope_step/TriggerScopeStep/Adafruit_MCP23017.cpp`, `.h` |
| Fiji bridge jars | `imglib2-imglyb` 1.1.0 and `imglib2-unsafe` 1.0.0 — [ImgLib2](https://imglib.net/) developers | Simplified BSD (see Known gaps) | `imswitch/improcess/fiji/jars/` — checksums and sources in its `README.md` |

**Upstream project.** Imswitch2 is a fork of
[ImSwitch](https://github.com/ImSwitch/ImSwitch) (GPL-3.0), itself descended
from Tormenta. The whole repository inherits that lineage, not just the files
listed above.

### Known gaps

These are tracked openly rather than quietly:

- **fast-regionprops** declares `BSD-3-Clause` in its `pyproject.toml` but
  ships **no LICENSE file**, so there is no upstream copyright line to
  reproduce. We reproduce the standard BSD-3-Clause text naming the author
  from the project metadata. If the author publishes a LICENSE file, we will
  match it exactly.
- **Adafruit MCP23017 library**: the vendored files carry Adafruit's notice
  ("BSD license, all text above must be included in any redistribution"),
  which we keep, but the upstream repository's full licence text is not yet
  reproduced in [`licenses/`](https://github.com/Imswitch2/Imswitch2/tree/main/licenses).
- **ImgLib2 bridge jars** (`imglib2-imglyb`, `imglib2-unsafe`) are
  redistributed as binaries under the Simplified BSD licence their Maven
  metadata declares; the upstream licence text with its copyright line is
  not yet reproduced in [`licenses/`](https://github.com/Imswitch2/Imswitch2/tree/main/licenses).
- **MoNaLISA DLLs in the Windows installer**: `cudart64_90.dll` is named as
  redistributable in Attachment A of the NVIDIA CUDA Toolkit EULA, whose text
  is not reproduced here; `GPU_acc_recon.dll` has no licence file of its own
  upstream. Neither is in the source tree or the wheel.
- **Vendor SDKs** (`pipython`, `pyicic`, Cobolt/Lantz) predate this fork and
  their exact redistribution terms have not been re-verified by us. If you
  are a rights holder and redistribution here is not covered, contact us and
  we will vendor differently or drop to an optional dependency.

---

## 2. Role-model projects

No code copied — but these shaped how Imswitch2 works, and deserve credit.

- **[Micro-Manager](https://micro-manager.org/) and
  [pymmcore-plus](https://github.com/pymmcore-plus/pymmcore-plus)** — the
  Micro-Manager device bridge (`examples/plugins/imswitch-device-micromanager`)
  drives devices through MMCore (LGPL-2.1) via pymmcore-plus, and reads
  Micro-Manager `.cfg` files the way MMCore does; MMCore is used as a
  library, not copied. See tier 3.

- **[Fiji / ImageJ](https://fiji.sc/)** — the reference for scientific image
  processing UX. ImProcess deliberately mirrors its vocabulary and muscle
  memory: the Image / Image operations menu split, and operations like Image
  Calculator, Math, Filters, Transform, Scale, Type conversion, Subtract
  Background and binary/label morphology. Our keyboard defaults follow Fiji's
  where an equivalent exists (`Ctrl+O` open, `Ctrl+Shift+C` brightness/
  contrast, `Ctrl+H` histogram, `Ctrl+M` measure, ...). All of it is
  reimplemented on numpy/scipy/scikit-image — what we took is *behaviour*,
  which is exactly what makes a tool feel familiar. The *Cyan Hot* and
  *Magenta Hot* lookup tables (`imswitch/imcommon/model/colormaps.py`) follow
  ImageJ's LUTs of those names.
- **[Picasso](https://github.com/jungmannlab/picasso)** (Jungmann Lab, MIT) —
  the model for our whole SMLM pipeline. Our spot detection
  (`smlm/detection.py`) and single-spot fitting (`smlm/fitting.py`) are
  independent implementations of the Picasso approach — the net-gradient
  detector, and the localize → filter → render flow — written against
  numpy/scipy from the published method (Schnitzbauer et al. 2017), not
  copied from Picasso source. Picasso's drop-in plugin ergonomics also
  inspired ImProcess's `.py` plugin folder. We reproduce their licence in
  [`licenses/picasso-MIT.txt`](https://github.com/Imswitch2/Imswitch2/blob/main/licenses/picasso-MIT.txt) even though no code
  is vendored, because our implementation follows their method closely.
  **If any of it is closer to Picasso's code than we believe, tell us** — see
  [Corrections & contact](#corrections--contact).
- **[npe2](https://github.com/napari/npe2) and
  [magicgui](https://github.com/pyapp-kit/magicgui)** (napari and pyapp-kit
  contributors, BSD-3-Clause) — ImProcess reads napari plugins' npe2
  manifests and their magicgui function signatures to run plugin functions
  as recorded workflow steps (`napari-function`); the plugins themselves run
  unmodified, nothing is copied.
- **[napari](https://napari.org/)** — the viewer Imswitch2 embeds, and the
  source of our layer/display-model thinking.
- **[SLMcore](https://github.com/Imswitch2/slmcore)** (Guillaume Minet;
  GPL-3.0-only; `slmcore-microscopy` on PyPI) — the SLM control, pattern
  generation and CGH framework the SLM widget, its controller and the config
  editor's SLM authoring build on; a dependency, not vendored.
- **[pySTED](https://github.com/FLClab/pySTED)** (Bilodeau et al., FLClab) —
  the virtual microscope's STED and photobleaching model and its dye
  constants (`imswitch/imcontrol/model/virtual_microscope/sted.py`,
  `fluorophores.py`) are reimplemented from pySTED's published equations;
  no code copied. See tier 3.
- **SMIS** (Single-Molecule Imaging Simulator, D. Bourgeois) — the
  virtual microscope's rsEGFP2 switching-state model (`fluorophores.py`) is
  reimplemented from the published model; no code copied. See tier 3.

---

## 3. Scientific citation

If you use these parts of Imswitch2 in published work, please cite the
original methods — this matters more to the authors than a mention here.

- **ImSwitch** — Casas Moreno et al., *JOSS* 6(64):3394 (2021).
  [doi:10.21105/joss.03394](https://doi.org/10.21105/joss.03394) — see
  [`CITATION.cff`](https://github.com/Imswitch2/Imswitch2/blob/main/CITATION.cff).
- **Picasso / SMLM localization** — Schnitzbauer et al., *Nature Protocols*
  12, 1198–1228 (2017). [doi:10.1038/nprot.2017.024](https://doi.org/10.1038/nprot.2017.024)
- **Ultrack** — the *Track cells (ultrack)* step of ImProcess — Bragantini et
  al., *Nature Methods* (2025).
  [doi:10.1038/s41592-025-02778-0](https://doi.org/10.1038/s41592-025-02778-0)
- **MoNaLISA** — Masullo et al., *Nature Communications* 9, 3281 (2018).
  [doi:10.1038/s41467-018-05799-w](https://doi.org/10.1038/s41467-018-05799-w)
- **Fiji** — Schindelin et al., *Nature Methods* 9, 676–682 (2012).
  [doi:10.1038/nmeth.2019](https://doi.org/10.1038/nmeth.2019)
- **Micro-Manager** — the Micro-Manager device bridge — Edelstein et al.,
  *Journal of Biological Methods* (2014).
  [doi:10.14440/jbm.2014.36](https://doi.org/10.14440/jbm.2014.36)
- **scikit-image** — van der Walt et al., *PeerJ* 2:e453 (2014).
  [doi:10.7717/peerj.453](https://doi.org/10.7717/peerj.453)
- **napari** — napari contributors.
  [doi:10.5281/zenodo.3555620](https://doi.org/10.5281/zenodo.3555620)
- **Event-triggered STED (etSTED)** — the etSTED controller, its analysis
  pipelines and event saver — Alvelid et al., *Nature Methods* (2022).
  [doi:10.1038/s41592-022-01588-y](https://doi.org/10.1038/s41592-022-01588-y)
- **Reflection-based focus lock** — Alvelid & Testa, *J. Phys. D: Appl.
  Phys.* (2019).
  [doi:10.1088/1361-6463/ab4c13](https://doi.org/10.1088/1361-6463/ab4c13)
- **Phasor lifetime analysis** — the phasor estimator of the time-resolved
  tools (`imswitch/imcontrol/model/timeresolved/fitting.py`) — Digman et al.,
  *Biophysical Journal* (2008).
  [doi:10.1529/biophysj.107.120154](https://doi.org/10.1529/biophysj.107.120154)
- **PyImageJ** — the Fiji bridge of ImProcess — Rueden et al., *Nature
  Methods* (2022).
  [doi:10.1038/s41592-022-01655-4](https://doi.org/10.1038/s41592-022-01655-4)
- **pySTED** — Bilodeau et al., *Nature Machine Intelligence* (2024).
  [doi:10.1038/s42256-024-00903-w](https://doi.org/10.1038/s42256-024-00903-w)
- **SMIS** — Bourgeois, *Communications Biology* (2023).
  [doi:10.1038/s42003-023-04432-x](https://doi.org/10.1038/s42003-023-04432-x)
- **Time-gated STED** — the gated-STED workflow and the Lifetime widget's
  gate views (`imswitch/imcontrol/model/workflows/time_resolved.py`) —
  Vicidomini et al., *Nature Methods* 8, 571–573 (2011),
  [doi:10.1038/nmeth.1624](https://doi.org/10.1038/nmeth.1624); Moffitt,
  Osseforth & Michaelis, *Optics Express* 19, 4242 (2011),
  [doi:10.1364/oe.19.004242](https://doi.org/10.1364/oe.19.004242).
- **τ-STED** — the name and the idea of a lifetime-based STED image come from
  Leica Microsystems' TauSTED: Alvarez et al., *Nature Methods* application
  note (June 2021),
  [PDF](https://media.nature.com/original/magazine-assets/d42473-021-00241-0/d42473-021-00241-0.pdf).
  Imswitch2's tau-STED workflow fits a lifetime per pixel; it does not
  implement Leica's phasor method.
- **STED donut focus** — the vortex focus of the virtual microscope
  (`imswitch/imcontrol/model/virtual_microscope/psf.py`) — Xie et al.,
  *JOSA A* 30, 1640 (2013).
  [doi:10.1364/josaa.30.001640](https://doi.org/10.1364/josaa.30.001640)
- **Tile stitching hand-off** — the `TileConfiguration.txt` written with
  every tiling (`imswitch/imcontrol/model/workflows/tile_dataset.py`) is the
  format of Fiji's Grid/Collection stitching, Preibisch, Saalfeld & Tomancak,
  *Bioinformatics* 25, 1463–1465 (2009),
  [doi:10.1093/bioinformatics/btp184](https://doi.org/10.1093/bioinformatics/btp184),
  which BigStitcher also reads, Hörl et al., *Nature Methods* 16, 870–874
  (2019), [doi:10.1038/s41592-019-0501-0](https://doi.org/10.1038/s41592-019-0501-0).
- **Virtual microscope and virtual samples** — the physics papers the virtual
  microscope follows are listed under *References* in
  [`docs/virtual-microscope.rst`](https://github.com/Imswitch2/Imswitch2/blob/main/docs/virtual-microscope.rst); each virtual
  sample's sources are in its own `README.md` under
  `imswitch/_data/virtual_samples/`.

---

## A note on AI-assisted development

Parts of Imswitch2 were written with AI assistance. Standard image-processing
and instrument-control routines have a limited number of sensible
implementations, so some of our code may read similarly to code in other
open-source projects even where it was written independently and no copying
took place. Where we knowingly used someone's code, it is listed in tier 1
with its licence; where we knowingly followed someone's design, it is listed
in tier 2.

We cannot rule out that an unattributed resemblance slipped through. We would
rather hear about it and fix it than leave it.

---

## Corrections & contact

**If you believe your project is the source of code or a design here and is
not credited — or is credited incorrectly — please
[open an issue](https://github.com/Imswitch2/Imswitch2/issues) or contact the
maintainers.** We commit to:

1. adding the attribution, and
2. reproducing your licence, relicensing, or **removing the code entirely** if
   there is a genuine licence conflict — whichever you need.

No argument, no delay. We are a research project and getting this right
matters more to us than any individual function.

*This is a good-faith statement of intent, not a legal disclaimer or a
substitute for licence compliance. Where we knowingly vendor code, we comply
with its licence — that is what tier 1 and [`licenses/`](https://github.com/Imswitch2/Imswitch2/tree/main/licenses) are for.*
