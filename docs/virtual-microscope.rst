******************
Virtual microscope
******************

Without hardware, ImSwitch's simulated detectors look at a **virtual
microscope**: a specimen, lit by the lasers as the experiment switches them,
imaged by a modality and read by a detector with its noise. It lives in
``imswitch.imcontrol.model.virtual_microscope``, a package of its own (plain
numpy and scipy, no Qt, no device managers), so the same specimen and the same
physics serve every mock detector, scripts and tests. A detector manager
attaches it through its ``mockSample`` manager property; :doc:`mock-infrastructure`
lists which mocks exist and how they are switched on.

.. contents::
   :local:
   :depth: 2

What it simulates
=================

.. list-table::
   :header-rows: 1
   :widths: 18 22 60

   * - Modality
     - Detector
     - Model
   * - Confocal
     - ``APDManager``, ``PMTManager`` (``"modality": "confocal"``, the default)
     - Gaussian excitation PSF (``psfFwhmUm``), saturating as I / (I + I_sat)
       and widening with it, a pinhole that rejects defocused planes, dark
       counts, dead time.
   * - STED
     - ``APDManager``, ``PMTManager`` (``"modality": "sted"``)
     - pySTED's physics, reimplemented: saturating pulsed excitation, a vortex
       donut with a residual zero, gated depletion, anti-Stokes excitation,
       a pinhole, and bleaching under the donut (below).
   * - MoNaLISA / parallel RESOLFT
     - ``HamamatsuManager`` (mock, no ``modality``)
     - 2-D: a foci lattice fixed on the camera, a stage-scanned, reversibly
       switchable specimen; ON/OFF/readout doses from the scan's TTLs
       (:doc:`mock-infrastructure`); an RSFP's switching contrast, fatigue
       and live-view switching (below).
   * - Widefield
     - ``AVManager`` (mock; ``"modality": "widefield"``, the default);
       ``HamamatsuManager`` (mock, ``"modality": "widefield"``)
     - Detection PSF from the NA and the dye's emission (Zhang et al. 2007),
       widened by the pixel; defocus spreads the light without losing it.
   * - Structured illumination
     - ``AVManager`` (``"sim"``)
     - A sinusoidal pattern fixed to the camera stepping through phases and
       angles, one per frame.
   * - Single-molecule localisation (STORM)
     - ``AVManager`` (``"smlm"``)
     - Single molecules drawn from the specimen that blink with Alexa 647's
       published switching, come back with activation light and bleach
       (below).
   * - Light sheet
     - ``AVManager`` (``"lightsheet"``)
     - A Gaussian sheet lights only the planes near focus.

The specimen
============

A specimen is one or more **channels** -- the stains -- each a map of
fluorophores per texel on a common grid in µm, with the dye that stains it and
the height of its plane, plus a map of which structure dominates each texel.
Detectors that name the same specimen image the same object: in the shipped
etSTED demo the camera and the APD see the same cell and beads.

Presets
-------

``"preset"`` (with ``"seed"``) draws one procedurally on a 60 µm field at
25 nm: ``cells`` (the default), ``filaments``, ``beads`` and ``resolution``
(see :doc:`mock-infrastructure`).

Shipped samples
---------------

``"image": "<name>"`` picks a realistic sample instead. ImSwitch ships three,
procedural phantoms whose geometry was guided by published microscopy, kept
as geometry and labelled when they are built, at the texel the modality needs,
with no PSF baked in:

.. list-table::
   :header-rows: 1
   :widths: 12 50 38

   * - Name
     - What it is
     - Guided by
   * - ``vimentin``
     - A polarized fibroblast's vimentin: 529 filaments (long, wavy and
       bundled at the rear and around the nucleus, short in the lamella),
       antibody-labelled on a 15 nm shell; cytoplasm and nucleus labelled.
       44.4 x 35.2 µm, 20 nm texels, ATTO 647N.
     - Terriac et al., *Cells* 6, 2 (2017); Helfand et al., *Mol. Biol.
       Cell* 22, 1274 (2011).
   * - ``tubulin``
     - A spread, polarised cell's microtubules, grown by the cell
       generator (below): about 400, radiating from a centrosome beside the
       nucleus to the edge, bending round the nucleus, some running along
       the edge; labelled on a 23 nm shell; the nucleus free of them. 44.4 x
       35.2 µm, 20 nm texels, ATTO 647N.
     - COS-7 tubulin images (Molecular Expressions; D. Malide, NIH);
       Descloux et al., *Nat. Methods* 16, 918 (2019).
   * - ``omp25``
     - A U2OS-like cell's 105 mitochondria as branched tubes of varying
       radius in 3-D, their outer membrane labelled (rsEGFP2-Omp25), in
       planes 0.25 µm apart around focus. 35.8 µm square, 25 nm texels.
     - Masullo et al., *Nat. Commun.* 9, 3281 (2018); Minet et al.,
       *Nat. Commun.* (2026).

No experimental pixels or traces were used. Each sample's folder in
``imswitch/_data/virtual_samples`` has its README with the full credits; its
manifest records the measurements of the sample's own reference rendering,
which the tests reproduce: under the reference's Gaussian PSF (82 nm for
vimentin, 55 nm for tubulin) isolated filaments have its apparent widths
(about 87 and 70 nm). ``tools/build_virtual_samples.py`` rebuilds them:
``tubulin`` with the cell generator, the others from the archives in
``examples/virtual_samples``.

The cell generator
------------------

``virtual_microscope.cytoskeleton`` draws a cell the way its parts are
built, not traced: an irregular spread outline (low Fourier modes of a circle
and one to three lamellar lobes), a nucleus displaced away from the widest
lobe, and filaments grown as worm-like chains with the nucleus and the cell
edge as obstacles. **Microtubules** start over the pericentriolar material of
a centrosome beside the nucleus (and the Golgi around it, plus free
segments), have a persistence length of about 20 µm in the cell, are
deflected around the nucleus, and at the edge either stop or turn and run
along it: the radial array of a spread cell. **Vimentin** grows softer and
wavier (about 8 µm), wrapping the nucleus and thinning towards the edge. The
same seed gives the same cell. It draws the shipped ``tubulin`` sample and
the ``cells`` preset; the shipped ``vimentin`` sample stays the archive's,
whose long perinuclear arcs read more like vimentin than the generator's
meshwork.

Your own samples
----------------

A sample is a JSON manifest in the ``virtual_samples`` folder of the ImSwitch
user folder (``ImSwitchConfig/virtual_samples``), looked up by name before
the shipped ones; ``"image"`` can also be a path. Its stains are images or
geometry:

.. code-block:: json

    {
      "description": "Actin rings along an axon (STED-like ground truth).",
      "source": "Where it comes from, with references.",
      "pixelSizeUm": 0.02,
      "tile": false,
      "channels": [
        {"name": "actin", "file": "axon_actin.png", "fluorophore": "ATTO647N"},
        {"name": "tubulin", "file": "axon.png", "component": "green",
         "fluorophore": "AF488", "brightness": 0.6, "blackLevel": 0.05,
         "gamma": 1.0, "zUm": 0.0}
      ],
      "labels": {"file": "compartments.png", "names": ["none", "cytoplasm"]}
    }

* An image is read as **fluorophore density**: it should be the structure as
  labelled, sharp -- not a micrograph of it, which already carries a PSF and
  noise the virtual microscope would add again. ``component`` picks a colour
  of a colour image (``red``, ``green``, ``blue``, ``gray`` -- the default,
  or an index), so one RGB image can carry several stains; ``blackLevel`` is
  subtracted, ``gamma`` applied; ``brightness`` sets the stains' ratio (each
  peaks at its brightness under the default PSF); ``zUm`` places its plane.
* A **geometry** stain is labelled when the specimen is built:
  ``{"geometry": {"file": "lines.npz", "kind": "filaments",
  "shellRadiusUm": 0.023, "labelsPerUm": 260}}`` (centre lines; labels on a
  shell, Poisson in number, gamma in brightness) or ``"kind": "tubes"``
  (axes with radius and height, ``x, y, z, r``; labels on the surface of the
  union of an object's tubes, ``labelsPerUm2``, binned into planes of
  ``planeSpacingUm``). Geometry needs the manifest's ``fieldUm``
  ([width, height]); x runs right and y down from the field's top-left
  corner. ``.npz`` files hold one array per filament, or ``points`` and
  ``lengths``.
* A **beads** stain scatters spheres over the field:
  ``{"beads": {"count": 70, "diameterUm": 0.1, "seed": 11, "marginUm": 1.0}}``
  (uniformly stained, drawn as their projected thickness; needs ``fieldUm``).
  With the ``TetraSpeck`` dye they show in every arm -- the fiducials of a
  registration between a camera and a scan. The shipped ``vimentin_beads``
  is the vimentin cell with 70 of them, for the etSTED demo.
* ``tile`` repeats the specimen, so a field larger than the image is not
  empty; ``centerUm`` moves it; a bare image without a manifest is one stain
  at the block's ``pixelSizeUm`` (default 20 nm).
* ``labels`` (optional) is a map of compartments; where a stain is, its label
  is the stain.

In a ``mockSample`` block, ``pixelSizeUm`` renders a geometry sample at
another texel (finer for STED), ``seed`` draws another labelling, and
``centerUm`` and ``tile`` override the manifest.

Fluorophores
============

A stain's dye (``"fluorophore"`` in the manifest, or the block's
``"fluorophore"`` for a preset) decides which lasers excite it -- by its
absorption at the laser's wavelength, the laser manager's ``wavelength`` or
the block's ``wavelengthNm`` -- and what share of its emission the detector's
``detectionBandNm`` collects. The library has ``DAPI``, ``AF488``, ``EGFP``,
``rsEGFP2``, ``AF568``, ``ATTO647N``, ``AF647`` and ``AF647-BME`` (Alexa 647
as it blinks in MEA and in β-mercaptoethanol, below); ``generic`` (the presets'
default) is excited by every laser and seen by every detector, and so is
``TetraSpeck`` (multicolour beads). Spectra are
modelled: an asymmetric Gaussian absorption, an emission that rises as a
Gaussian and falls off exponentially to the red (the tail a STED laser
depletes in). A manifest can describe its own dyes (``"fluorophores":
{"MyDye": {"like": "ATTO647N", "emissionNm": 700}}``).

STED
====

``"modality": "sted"`` on an APD or PMT. The physics is pySTED's (Bilodeau et
al., "Development of AI-assisted microscopy frameworks through realistic
simulation with pySTED", *Nat. Mach. Intell.* 6, 1197 (2024)), reimplemented
from its equations (pySTED's code is CC-BY-4.0 and Cython; it takes seconds a
frame):

* excitation per pulse ``p_exc = 1 - exp(-sigma_abs phi_ex T)``: it
  saturates;
* depletion with ``zeta = I_sted / I_s``, ``I_s = hc / (tau lambda_sted
  sigma_ste)``, through the gated fluorescence share of Leutenegger, Eggeling
  and Hell (*Opt. Express* 18, 26417 (2010)) that pySTED uses;
* a vortex donut (Debye integral) with a ``zeroResidual`` (1 %) at its centre,
  a pinhole of ``pinholeAu`` (0.7 Airy units), anti-Stokes excitation by the
  STED light;
* bleaching (Oracz et al., *Sci. Rep.* 7, 11354 (2017), as in pySTED):
  ``k = k1 I_sted^b`` from the excited state, plus a share of every
  excitation (``bleach_per_excitation``; pySTED leaves it out). The dwell at
  each beam position is convolved with the bleach-rate profile on a 40 nm
  grid, so the donut bleaches the lines it passes before they are read, and
  each frame sees what the last one left. ``"stedBleaching": false`` turns
  it off.

With pySTED's fitted ATTO 647N, 635 nm excitation and 750 nm depletion, this
gives 205 nm confocal and 58 nm at 150 mW at the sample. pySTED's powers are
before its objective (transmission 0.77 at 750 nm): at the 115 mW that
reach its sample this model gives 66 nm, where an independent replica of
pySTED's vectorial model gives about 225 nm and 75 nm -- the difference is
the scalar donut, the Gaussian detection and a 664 nm (not 690 nm)
emission. At 775 nm depletion (the demo, cross-section scaled by the
emission tail times lambda^4) it is 83 nm at 150 mW and 57 nm at 350 mW;
the bleaching constants were fitted at 750 nm and are extrapolated there.
Anti-Stokes excitation is in the model but negligible with the modelled
absorption edge. Keys:
``depletion`` (the STED lasers), ``depletionPowerMw`` (power at the sample at
full range, 350), ``excitationPowerUw`` (20), ``excitationNm``,
``depletionNm``, ``emissionNm`` (default: the lasers' and the dye's),
``na`` (1.4), ``refractiveIndex`` (1.518), ``stedPulsePs`` (400),
``repetitionRateMHz`` (40), ``zeroResidual`` (0.01), ``gateDelayNs`` (0.75),
``gateWidthNs`` (8), ``pinholeAu`` (0.7), ``fluorophore`` (``ATTO647N``, for a
stain without STED constants), ``antiStokes`` (true).

Each power setting's effective PSF is computed once (a few ms), applied to
the specimen by FFT and cached; a scan at one setting costs what a confocal
scan does. The diffuse autofluorescence is depleted with the rest; a STED
scan has no scatter background unless ``scatterBackground`` asks for one.

MoNaLISA and reversibly switchable proteins
===========================================

The MoNaLISA mock camera images one focal plane -- it is 2-D MoNaLISA. A
sample that has height, as the ``omp25`` mitochondria do (tubes 60-600 nm
across, their axes within about +-0.7 µm of focus), is kept in planes 0.25 µm
apart only so that each piece of membrane is as bright as its distance from
that one focal plane makes it: weighted by a Gaussian axial response of
``axialFwhmUm`` (412 nm, the sample's own reference model). Nothing is
scanned in z unless the setup names a ``zAxis``.

The ``switching`` block makes the sample reversibly switchable, as an RSFP
is, in the frame-to-frame scheme of the scan: the ON pulses (405 nm) switch
emitters on (``onPerMs``), the OFF standing waves switch off all but the
foci (``offPerMs``: the OFF dose sets the resolution), and the readout
(488 nm) switches off what it reads (``readoutPerMs``) -- a negative
switcher's photon budget: rsEGFP2 emits about 20 photons per cycle (its
fluorescence yield over its off-switching yield, 0.32 / 1.58 %) -- one or
two of them detected -- so more readout power or a longer readout soon stops
adding signal while the background keeps growing. Readout light outside the
camera's exposure is not counted.

**Rates from the dye's switching model.** rsEGFP2 carries the state model of
SMIS (Bourgeois, *Commun. Biol.* 6, 53 (2023); its rsEGFP2 parameters after
Woodhouse et al. 2020 and Adam et al. 2022): a fluorescent state in pH
exchange with a protonated one, two off states (*trans* and a second dark
one) that absorb at 405 nm (and slightly at 488 nm) and switch back, with
the extinction coefficients and switching yields of the library. For a
laser with a power calibration the rate at full range is the model's at its
calibrated intensity -- its power over the lit field, ``illuminatedFieldUm``
(40 µm square), taken as the intensity at the pattern's maxima (the foci,
the OFF maxima), as published MoNaLISA protocols state theirs. The demo's
lasers are strong (below): at full range OFF 44/ms and readout 21/ms; ON
would be 101/ms, but the demo's 405 nm laser has an ``efficiency`` of 0.07
in the ``switching`` block (7/ms): at the published ON intensity the
purified protein's photophysics would switch everything on 15 times over,
while RESOLFT at those settings switches 80-90 % on (Nat. Commun. 2026,
above) -- and with the 405 nm light driving fatigue, the difference is the
sample's life. At the published settings -- ON 30 % (600 W/cm²), OFF 15 %
(750 W/cm²), readout 10 % (240 W/cm²), set as the Laser widget's Scan
powers -- a 1 ms ON pulse switches ~88 % on, the 2 ms OFF pulse is 13
e-folds, a 1 ms readout reads ~88 % of what is on: the protocol's pulses,
matched to the dye. At full readout the emitters are read out within 0.05
ms -- the same photons per cycle on ten times the background. The camera
logs the rates a scan runs with (times the lasers' efficiency), and from
where.

**Photon budget.** rsEGFP2 gives some 20 photons per switching cycle and a
RESOLFT setup detects a few of them per molecule (3.6 in Frahm et al., Opt.
Express 27, 21956 (2019)); some tens of molecules in an 80 nm focus on a
bright membrane make 100-300 photoelectrons a focus and frame. The demo's
``peakCounts`` (6500) puts its brightest foci there at the published
settings: a peak pixel of some 25 electrons over about 6 of background,
read by a camera of 0.46 e-/count with 1.6 e- of read noise
(``electronsPerCount``, ``readNoiseCounts`` 3.5): a raw frame shows the
foci only just above its noise, the reconstruction the structure at a
signal-to-noise ratio of about ten, and a time-lapse loses a third of it in
20 frames. Its live exposure is 10 ms, for a live view at a dim Live
readout. ``onPerMs``, ``offPerMs`` and
``readoutPerMs`` in the block win over the model; a dye without a model, or
a laser without a calibration, runs on them (defaults 5, 5 and 0.3).
A switchable dye adds:

* **switching contrast** -- the OFF light leaves ``switchingResidual`` of the
  emitters on everywhere it falls (back-switching by the OFF light and
  off-state fluorescence): that share reads as the confocal focus, under the
  RESOLFT one. rsEGFP2: 2.5 %, the model's photostationary share under
  488 nm alone (its off states absorb a little at 488 nm and switch back);
  7-8 % has been reported in cells, rising with the OFF power.
* **fatigue** -- three ways, each per frame:

  - every ON pulse that switches back what the OFF light switched off is a
    cycle, and ``fatigueCycles`` of them lose half the emitters. With an
    OFF step, everything the ON light switches back on was off, so a point
    at ON intensity g (the 405 nm spot) is cycled 1 - exp(-dose g) times a
    frame. rsEGFP2: about 2000 cycles (the model's bleaching yield over the
    photons a cycle absorbs; Grotjohann et al.: 2100, in vitro);
  - the OFF light back-switches the residual share of what it lights and
    switches it off again -- a cycle each, ``residual / (1 - residual)``
    per e-fold of OFF dose (the photostationary balance the residual is),
    over the pattern's mean (half its maxima), everywhere, as a scan moves
    every point through the pattern;
  - the ON light itself: ``fatigueOnDose`` e-folds of ON switching (the
    dose, at a point, that would switch all but 1/e of what is off back on)
    lose half the emitters it reaches, whatever state they are in. In
    cells the 405 nm dose is what mainly drives rsEGFP2's fatigue
    ("All-optical strategies to minimize photobleaching in reversibly
    switchable fluorescent proteins", Nat. Commun. 2025); rsEGFP2: 900.

  The last is set from what RESOLFT time-lapses in cells show: at 80-90 %
  ON switching they end after some 20 frames ("Time-lapse RESOLFT
  nanoscopy empowered by deep learning", Nat. Commun. 2026, where ten times
  less light lasts about five times longer), and MoNaLISA's own long
  recordings are 40-50 frames (Masullo et al., Nat. Commun. 2018). With it
  an 18 x 18-step demo scan at the published settings loses about 5 % of
  the sample per frame, about half of it from the 405 nm light: half after
  some 12 frames, a third left after 20. The ON power is a trade: at 10 %
  a frame switches half on and costs 3 %, at 30 % 88 % and 6 %, at full
  power everything and 13 %. The readout decays the ON state to the residual, in a scan
  as in the live view, and a frame the camera takes in the live view (free
  running, recorded) fatigues the sample too -- a look by the display does
  not.
* **switching in the live view** -- the lasers are continuous, so between
  two live frames (the camera free-runs at its frame rate, looked at or
  not) the sample is lit all the time, not only while a frame exposes: the
  readout switches emitters off and the ON lasers, if they are on, switch
  them back, from where the last live frame left them (a gap of more than
  a second counts as one second): with the 488 nm readout alone the
  sample goes dark within a few frames (down to the residual); with the
  405 nm laser on as well it settles where the two balance. The OFF lasers
  switch off all but the zeros of their pattern, at the foci: the spots
  narrow and dim, as far as the ON light lets them (it switches back what the
  OFF light switched off; with both on, the OFF dose settles at their
  ratio). A frame the display only looks at again does not switch anything.
* **the OFF light's own fluorescence in the live view** -- the OFF light is
  488 nm like the readout, and every emitter it switches off fluoresces on
  the way (some 20 photons a cycle, whichever light drives it). In the live
  view the camera exposes all the time, so turning the OFF laser on lights
  the sample up in its standing-wave pattern (dark at its zeros, where the
  foci are): a flash as everything on switches off, then the light of the
  residual it keeps back-switching, and with the ON laser on as well, of
  what that switches back. At full OFF power this is far brighter than the
  readout foci; the sample stays switched off when the OFF laser goes off
  again, until the ON light brings it back. In a scan the camera reads only
  during the readout and sees none of it.

The shipped ``omp25`` sample is rsEGFP2, so the MoNaLISA demo has all
three; ``switchingResidual``, ``fatigueCycles`` and ``fatigueOnDose`` in the
block override the dye's (``"fatigueOnDose": null`` turns the ON light's
part off), and ``fluorophore`` makes a preset switchable. Both numbers depend on
the light used (the Fluorescent Protein Resource Center lists them for
rsEGFP2 and notes the dependence on OFF-switching power); fatigue's sharp
initial drop in the first cycles is not modelled.

An RSFP is a different regime from an SMLM dye. rsEGFP2 is switched as an
ensemble, thousands of times, a few tens of photons each; an SMLM dye such as
Alexa 647 blinks molecule by molecule into a long-lived dark state, with
thousands of photons per burst, until it bleaches after a few dozen bursts --
the ``smlm`` camera modality below. Positive switchers (such as Padron, which
the readout light switches *on*) are not modelled.

Laser power
===========

A mock laser is what its manager is: an NI-DAQ laser's value is the voltage
of its analog line (0-5 V in the shipped mocks), or a percentage of its
calibrated power when a power calibration is in force. The virtual
microscope reads a laser's setting -- its TTL and analog power line in a
scan, else the Laser widget's on/off and value -- as the share of its full
power it gives, times the ``efficiency`` the block gives it. The value is
the drive the laser was last sent where its manager records it (an NI-DAQ
laser does, ``appliedDrive``), else the value the Laser widget publishes:
with separated Live/Scan powers (``deviceCategorySettings.lasers.powerMode:
separated``) a scan drives its lasers at their Scan setpoints while the
widget publishes the Live ones, and the virtual sample sees what the laser
gives -- Scan during the scan, Live again after it.

**Calibrations.** A laser with a power calibration (``calibrationId`` in its
``managerProperties``, naming a record in the calibration store
``ImSwitchConfig/calibrations``; or one its manager runs on) is read through
it: a drive is the power the calibration gives at it, so a non-linear
calibration is followed, and a physical model takes its watts from it. The
shipped demo setups' lasers have simulated calibrations, shipped in
``imswitch/_data/user_defaults/calibrations/sim`` and copied into the
store's ``sim`` subfolder (``ImSwitchConfig/calibrations/sim``) at start-up.
They resolve by id like any calibration, so the Laser widget runs on them,
but *Hardware -> Calibrations...* offers them only to simulated lasers and
never lists them for a real setup, so they cannot be mistaken for a
measurement:

.. list-table::
   :header-rows: 1
   :widths: 30 20 50

   * - Calibration
     - Full range (5 V)
     - Basis
   * - ``sim-640exc-sted-demo``
     - 20 µW
     - STED demo excitation (pySTED's range)
   * - ``sim-775sted-sted-demo``
     - 350 mW
     - STED demo depletion (the top of pySTED's range)
   * - ``sim-405on-monalisa-demo``
     - 32 mW
     - 2 kW/cm² over a 40 x 40 µm field, MoNaLISA ON switching (used at ~30 %;
       the demo's ``switching`` block gives it an efficiency of 0.07)
   * - ``sim-488off-monalisa-demo``
     - 80 mW
     - 5 kW/cm² over the field, MoNaLISA OFF standing waves (~15 %)
   * - ``sim-488exc-monalisa-demo``
     - 38.4 mW
     - 2.4 kW/cm² over the field, MoNaLISA readout (~10 %)
   * - ``sim-647exc-storm-demo``
     - 64 mW
     - 4 kW/cm² over the field, STORM readout (the demo reference is
       1 kW/cm² at 25 %)
   * - ``sim-405act-storm-demo``
     - 0.5 mW
     - ~30 W/cm² over the field, STORM activation

The MoNaLISA lasers are calibrated as strong lasers, with the published
rsEGFP2 MoNaLISA intensities at a fraction of their range. The demo keeps
two powers per laser (``powerMode: separated``): the Simple page's **Live**
screens the sample at the Laser widget's Live powers, and an acquisition
takes each laser at its Scan power (``simpleMoNaLISA`` ``laserPower:
widget``; they start at 0) -- so a dim Live readout (a few %) does not
switch the sample off while you look for a cell, and the scan still runs at
the published settings. With rsEGFP2's switching model the powers set the
switching rates (above). Without a calibration the
block says what full range is where the physics needs a power: for STED
``excitationPowerUw`` (20) and ``depletionPowerMw`` (350). When a STED scan
is armed the detector logs what its settings give, and from where::

    Virtual STED at the sample: excitation 640 (EXC) 8 uW (40% of 20 uW,
    calibration sim-640exc-sted-demo); depletion 775 (STED) 210 mW (60% of
    350 mW, calibration sim-775sted-sted-demo). ATTO647N, 640/775 nm:
    effective PSF 76 nm FWHM.

Camera modalities
=================

``AVManager``'s mock camera images the specimen when its ``mockSample``
block is set. The field is the camera's -- its ROI times the *Camera pixel
size* parameter -- centred on the optical axis; the ``stage`` moves the
specimen under it:

.. code-block:: json

    "mockSample": {
      "image": "tubulin",
      "modality": "widefield",
      "stage": {"x": ["Mock XY Stage", "X"], "y": ["Mock XY Stage", "Y"]},
      "excitation": ["640 (EXC)"],
      "peakCounts": 1500
    }

``stage`` is a positioner name (its X, Y and Z axes) or per axis
``["<positioner>", "<axis>"(, <µm per unit>)]``; the camera reads where it
is from what the positioner controller publishes, so moving the stage in the
Positioner widget or from a script moves the image. ``excitation`` lasers
light it as the Laser widget sets them (without them it is always lit);
``peakCounts`` (2000) is the counts of the brightest structure in focus at
full power in a 100 ms exposure, scaled by the camera's exposure. Common keys:
``na``, ``refractiveIndex``, ``emissionNm``, ``psfFwhmUm``,
``illuminationFwhmUm`` (a Gaussian illumination spot), ``scatterBackground``,
``bleachHalfLifeS``, ``fluorophore``, ``detectionBandNm``, ``focusUm``.

The mock **Hamamatsu** camera images the specimen the same way when its
``mockSample`` block names a camera ``modality`` (without one it draws the
MoNaLISA lattice, below): free-running it shows the live sample, on
triggers it takes the frames the triggers expose. Free-running, it takes a
frame every frame period (its *internal frame rate*) whether or not anything
reads it, as a real camera does: the live view, which only looks at the
latest frame, sees the camera's clock -- its events -- move, and a
recording reads the frames a look took without taking them again. Two keys
place a camera as it is mounted and give it something to watch:

* ``fieldRotationDeg`` and ``fieldOffsetUm`` (``[x, y]``) rotate and shift
  the field on the specimen (widefield, SIM, light sheet) -- what a
  camera-to-scan registration on beads finds;
* ``events`` -- transient spots: about every ``everyFrames`` (50) frames a
  Gaussian spot of ``sigmaUm`` (0.4) lights up at a random place in the
  field (fixed on the specimen), ``brightness`` (1.5) times the brightest
  structure, fading over ``durationFrames`` (6) frames; lit by the
  excitation like the stains, repeatable with ``seed``. The activity an
  event-triggered experiment waits for.
* ``aberrationsNm`` -- a pupil aberration in the detection path of a
  widefield camera, ``{"<Noll index>": <nm RMS>}`` (for example
  ``{"6": 80, "8": -40}``: astigmatism and coma). The image is blurred with
  a scalar pupil-FFT point spread function; the peak drops by about the
  Maréchal Strehl ratio and no light is lost; a ``psfFwhmUm`` wider than
  the diffraction limit is kept as an added blur. Widefield only (SIM,
  light sheet and SMLM ignore it). ``set_wavefront_correction``
  on the camera model puts a corrector's phase in front of it, so a
  sensorless adaptive-optics search can be tested on it (:doc:`adaptive-optics`).

The etSTED demo (``etsted_advanced_mock_setup.json``) has both: its camera,
lit at 488 nm, sees the beads of ``vimentin_beads`` and the events; its APD,
at 640/775 nm, the vimentin and the beads, in STED.

* **widefield** -- out-of-focus planes blur but keep their photons: no
  sectioning.
* **sim** -- ``simPeriodUm`` (default 1.15 lambda_ex / 2NA), ``simAngles``
  (3), ``simPhases`` (3), ``simModulation`` (0.9), ``simAngleOffsetDeg``.
  The pattern is fixed to the camera; each frame takes the next phase, then
  the next angle. The image of pattern times specimen is computed as
  ``V0 + m Re(exp(i(k.r + phi)) E_k)``, ``E_k`` the specimen under the PSF
  times ``exp(-i k.u)``: one cached view per angle, no FFT per frame.
* **smlm** -- ``smlmMolecules`` (200 000) molecules drawn from the density;
  see :ref:`virtual-storm`.
* **lightsheet** -- ``sheetFwhmUm`` (2 µm at the waist; it widens along x
  over its Rayleigh range), ``sheetWavelengthNm``; the detection is focused
  on the sheet.

The camera's noise: ``cameraType`` (``scmos``, ``emccd``, ``ccd``),
``quantumEfficiency`` (1), ``offsetCounts`` (100), ``readNoiseCounts`` (1.5),
``countsPerElectron`` (1), ``emGain`` (1; gamma-distributed per electron,
the EMCCD excess noise), ``darkCurrent``, ``fullWellElectrons``,
``bitDepth`` (16) and ``pixelVariation`` (an sCMOS's per-pixel offset, read
noise and gain, seeded: the same hot pixels every run; Huang et al.,
*Nat. Methods* 10, 653 (2013)). ``mockRandomSeed`` seeds it.

.. _virtual-storm:

STORM
=====

``"modality": "smlm"`` on a mock camera. ``smlmMolecules`` (200 000) single
molecules are drawn from the specimen's density, and each one switches in
time: it starts on (as in dSTORM, where the first frames are a widefield
image), the ``excitation`` light switches it off, it comes back after a dark
time -- sooner with the ``activation`` lasers -- and at every switching
event it has one chance in its number of switching cycles to bleach. A
switching event gives the dye's photons whatever the exposure or the power: a
shorter exposure spreads them over more frames, more power packs them into a
shorter on-time. On-times fall inside a frame, so a molecule that comes on
late in a frame is dim in it. Each on molecule is a spot of its mean photons
under the detection PSF; the camera draws the shot noise.
``smlmBackground`` (15) is the background, in photons per pixel in 100 ms at
the reference intensity; it follows the excitation, so the camera is dark
with the lasers off.

**Alexa Fluor 647.** The four published inputs per buffer are from Table 1
of Dempsey et al. (2011). Their single-molecule measurements used 647 nm
excitation at 0.8 kW/cm² and a frame rate of 33 Hz. The on and dark times
in the last column are model-derived:

.. list-table::
   :header-rows: 1
   :widths: 16 14 14 14 14 14 14

   * - Dye
     - Buffer
     - Photons per switching event
     - On-off duty cycle
     - Survival after 400 s
     - Switching cycles
     - Derived: on / dark
   * - ``AF647``
     - MEA
     - 3823
     - 0.0005
     - 0.83
     - 14
     - 77 ms / 153 s
   * - ``AF647-BME``
     - βME
     - 5202
     - 0.0012
     - 0.73
     - 26
     - 59 ms / 49 s

The photons are detected photons, on their microscope; the camera's
``quantumEfficiency`` (1) applies on top. The paper tabulates no on-time.
It follows from the four numbers: a molecule that bleaches with one chance
in 14 per event and of which 83 % are left after 400 s lives 2150 s on
average, so a cycle takes 153 s, and 0.0005 of that is 77 ms on. That is
about 50 000 detected photons per second while on. Neither these times nor
the activation gain (``activation_gain = 30``) were measured in the paper.

**Power.** An excitation level of 1 is the demo's reference intensity,
1 kW/cm² at 25 % readout power. The on-time is inversely proportional to
the level and the dark
time does not depend on it, so more power makes events shorter and the
frames sparser, at the same photons per event. A laser's ``efficiency`` in
the block says how far above the reference its full range reaches:
``"excitation": {"647 (EXC)": 4.0}`` is a laser of four times the reference.

**The sample.** Any specimen can be the sample. A stain whose dye does not
blink (the shipped samples are ATTO 647N) is taken as restained with the
block's ``fluorophore`` -- ``AF647`` by default -- so swapping the sample is
changing ``"image"``; a manifest can also carry its own blinking dye
(``"fluorophores": {"MyDye": {"like": "AF647", "blinking": {"onTimeS": 0.03,
"darkTimeS": 60, "events": 10, "photonsPerEvent": 2500}}}``).

**The demo.** ``python -m imswitch.demo storm`` (``storm_mock_setup.json``):
a mock camera of 100 nm pixels and 20 ms exposure on the ``tubulin`` cell,
500 000 molecules of ``AF647``, a 647 nm laser calibrated to 64 mW at the
sample (4 kW/cm² over a 40 µm field) and a 405 nm laser. The lasers start
off and the camera is dark. Raise the 647 nm laser: the cell lights up,
goes dark within a few frames, and blinks -- at 25 % (the demo reference)
events of 77 ms over four frames, at 100 % of 19 ms in one or two, some 60
molecules on at a time over the whole cell. Raise the 405 nm laser when the
frames get sparse. Record a few thousand frames and localise them in
ImProcess (``smlm-localizer``; the setup loads the SMLM processors and the
SMLM render panel, nothing else -- open FRC, Graph or the ROI tools from
*Tools* and *Load processor* when you want them): the localisations have about
3800 photons and trace the microtubules. Or watch
them appear while the camera runs: the setup has the Live Reconstruction
panel (*Free-running*, **Live**). The
camera logs at start-up what it runs on::

    Virtual SMLM on Camera: 500000 molecules of AF647: 3823 photons per
    switching event, on for 77 ms, duty cycle 0.0005, 14 switching cycles.

Shipped setups and demos
========================

* ``python -m imswitch.demo sted`` -- ``sted_mock_setup.json``: galvos, an
  APD in STED mode and a widefield camera on the ``vimentin`` cell; a 640 nm
  excitation and a 775 nm STED laser with analog power lines. Raise the STED
  laser and the image sharpens from about 205 nm to about 60 nm and dims, and
  the donut bleaches what it scans. It has the Live Reconstruction panel
  (*View only* on the APD: switch **Live** on and run a scan).
* ``python -m imswitch.demo confocal`` -- the confocal point-scanning mock.
* ``python -m imswitch.demo monalisa`` -- the MoNaLISA camera on the
  ``omp25`` mitochondria (rsEGFP2), in planes with a 412 nm axial response
  (``axialFwhmUm``).
* ``python -m imswitch.demo storm`` -- blinking Alexa 647 on the ``tubulin``
  cell (:ref:`virtual-storm`).
* ``python -m imswitch.demo widefield`` -- the ``tubulin`` cell on a camera
  whose field follows the XY stage.
* The other mock setups under ``imcontrol_setups/mock`` give their detectors a specimen too: ``cells`` for the
  point-scan, step-board and no-laser camera setups, the Time Tagger setups' APD the card's own beads, the MoNaLISA
  Hamamatsu setup the ``omp25`` lattice. Where a setup has lasers, the sample is dark with them off; where it has none,
  it is always lit. The camera of ``simple_mock_setup.json`` keeps random frames: its smart-pipeline demo
  triggers on their fluctuations.
* The default no-hardware setup: its mock camera sees the ``cells`` its APD
  scans, both lit by the ``Mock 488 laser`` (dark with it off). ``Mock X``
  and ``Mock Y`` move the camera's view; the APD's image is placed by the
  galvos alone (a point-scan sample has no stage).

From a script
=============

.. code-block:: python

    from imswitch.imcontrol.model.virtual_microscope.camera import render, FrameState
    frame = render('vimentin', shape=(512, 512), pixel_um=0.065, modality='sim',
                   state=FrameState(index=4), noise=True, seed=1, na=1.4)

    from imswitch.imcontrol.model.virtual_microscope.sted import StedOptics
    StedOptics.from_property({'depletion': ['775']}).resolution_nm(p_sted=0.5)

What is left out
================

* PSFs are scalar Debye profiles and Gaussians, not vectorial or aberrated;
  the donut is the scalar vortex focus.
* Defocus is per plane: a specimen is a stack of 2-D planes, not a volume.
* STED bleaching survival is applied at the beam position, not per molecule
  under the PSF (pySTED thins integer molecules); between two power settings
  the PSF is quantised to 3 % in power.
* Camera bleaching is per frame and spread evenly over the lit field.
* SMLM molecules make at most one transition each way per frame, are all in
  focus (no z, no astigmatism) and do not drift; the off rate is linear in
  the power and the dark time independent of it; the activation gain is
  modelled. SIM patterns are two-beam (2-D SIM), ideal sinusoids.
* Spectra are modelled curves, not measured ones.
* RSFP switching rates come from the dye's state model only for calibrated
  lasers, at the intensity of the pattern's maxima (a uniform power over the
  lit field); otherwise they are the block's, per ms at full range. The
  state model's pH exchange is taken at equilibrium, its thermal return and
  the 405 nm light's own off-switching are left out; fatigue has no initial
  drop; positive switchers are not modelled. In the live view the OFF
  pattern's narrowing is the two-state balance around its zeros.

References
==========

* Bilodeau, A. et al. Development of AI-assisted microscopy frameworks through
  realistic simulation with pySTED. *Nat. Mach. Intell.* 6, 1197-1215 (2024).
  doi:10.1038/s42256-024-00903-w
* Leutenegger, M., Eggeling, C. & Hell, S. W. Analytical description of STED
  microscopy performance. *Opt. Express* 18, 26417 (2010).
* Oracz, J. et al. Photobleaching in STED nanoscopy and its dependence on the
  photon flux applied for reversible silencing of the fluorophore. *Sci. Rep.*
  7, 11354 (2017).
* Zhang, B., Zerubia, J. & Olivo-Marin, J.-C. Gaussian approximations of
  fluorescence microscope point-spread function models. *Appl. Opt.* 46,
  1819 (2007).
* Masullo, L. A. et al. Enhanced photon collection enables four dimensional
  fluorescence nanoscopy of living systems. *Nat. Commun.* 9, 3281 (2018).
* Sage, D. et al. Super-resolution fight club: assessment of 2D and 3D
  single-molecule localization microscopy software. *Nat. Methods* 16, 387
  (2019).
* Dempsey, G. T. et al. Evaluation of fluorophores for optimal performance
  in localization-based super-resolution imaging. *Nat. Methods* 8, 1027
  (2011).
* Grotjohann, T. et al. rsEGFP2 enables fast RESOLFT nanoscopy of living
  cells. *eLife* 1, e00248 (2012).
* Bourgeois, D. Single molecule imaging simulations with advanced
  fluorophore photophysics. *Commun. Biol.* 6, 53 (2023) -- SMIS, whose
  rsEGFP2 state model (GPL-3.0) the switching rates follow.
* Woodhouse, J. et al. Photoswitching mechanism of a fluorescent protein
  revealed by time-resolved crystallography and transient absorption
  spectroscopy. *Nat. Commun.* 11, 741 (2020).
* Adam, V. et al. Rational control of off-state heterogeneity in a
  photoswitchable fluorescent protein provides switching contrast
  enhancement. *ChemPhysChem* 23, e202200192 (2022).
* Huang, F. et al. Video-rate nanoscopy using sCMOS camera-specific
  single-molecule localization algorithms. *Nat. Methods* 10, 653 (2013).
* Hirsch, M. et al. A stochastic model for electron multiplication
  charge-coupled devices. *PLoS ONE* 8, e53671 (2013).
