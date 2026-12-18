***************************
Sensorless adaptive optics
***************************

``imswitch.imcontrol.model.sensorless_ao`` corrects aberrations from images
alone, without a wavefront sensor: a modal search over Zernike modes after
Booth et al. (2002) and Hall et al. (2020). It is the logic only. It drives a
corrector through a function you give it and scores images through another,
so the same search can run against an SLM, a deformable mirror or the
virtual microscope.

.. note::

   Simulated only. No corrector is bound yet: putting a correction on a
   real SLM (through slmcore's pattern sections) or mirror is the next step
   and needs a rig test. Until then the search runs against the virtual
   microscope (:doc:`virtual-microscope`, ``aberrationsNm``) or from a
   script that supplies its own ``apply`` function.

How it searches
===============

For each mode in turn (default: Noll 5--11, astigmatism, coma, trefoil and
primary spherical; tip, tilt and defocus only move the image):

1. Take an image with the mode at its current value minus the bias, at the
   value, and plus the bias, and score each with the metric.
2. If an outer trial scores best, move the three trials one bias that way
   (one more image) until the middle one is best, at most ``max_shifts``
   times. Far from the optimum the metric falls off more slowly than a
   Gaussian, and a vertex extrapolated from one side overshoots.
3. Fit a parabola through the logarithms of the three scores (a Gaussian
   through the scores) and set the mode to its vertex.

Then the next mode; all modes once is one round, and two rounds usually
suffice. The search ends with the corrector at the correction it reports,
also when it is stopped or a measurement fails.

Coefficients are nm RMS of the Noll-normalised basis
(``imswitch.imcommon.model.zernike``, the same basis as the aberration fit of
:doc:`improcess`'s PSF analysis), for the phase the corrector *adds*: an
aberration ``a`` is corrected by ``-a``.

Metrics
=======

``fourier``
    The power in a band of spatial frequencies (``low`` to ``high``, as
    fractions of the Nyquist frequency) over the zero-frequency power. For
    widefield and other camera images of a structured specimen; insensitive
    to the overall brightness.
``sharpness``
    ``sum(I²) / sum(I)²`` after the background.
``intensity``
    The total signal: for confocal and two-photon point scans, where an
    aberration lowers the light through the pinhole.

Choosing the bias
=================

About 0.5 to 1 rad of phase at the detection wavelength, that is lambda/12
to lambda/6 RMS (60 nm at 520 nm is 0.7 rad). Too small, and the noise
decides; too large, and the three trials span a region where the metric is
no longer Gaussian. ``repeats`` averages several images per trial. A mode
moves at most ``max_step_nm`` in one step (default: as far as the trials
can walk, ``(max_shifts + 1) * bias_nm``), and a metric that scores all
three trials the same (a dark frame) leaves the mode where it was.

Example
=======

.. code-block:: python

    from imswitch.imcontrol.model import sensorless_ao as ao

    def apply(coeffs_nm):          # put the correction on the corrector
        corrector.set_zernike(coeffs_nm)

    def measure():                 # take an image, score it
        return ao.fourier_band_metric(camera.snap())

    result = ao.run_modal_search(apply, measure, ao.ModalSearch(bias_nm=60, rounds=2))
    print(ao.describe(result))

On the virtual microscope, a camera with ``"aberrationsNm": {"5": -50, "6":
90, "7": 40, "8": -60, "11": 45}`` (134 nm RMS) is corrected to under 15 nm
RMS in two rounds from noisy 96 × 96 frames
(``test_sensorless_ao.py``).

References
==========

* M. J. Booth, M. A. A. Neil, R. Juškaitis, T. Wilson, "Adaptive aberration
  correction in a confocal microscope", PNAS 99, 5788 (2002),
  doi:10.1073/pnas.082544799.
* N. Hall, J. Titlow, M. J. Booth, I. M. Dobbie, "Microscope-AOtools: a
  generalised adaptive optics implementation", Opt. Express 28, 28987
  (2020), doi:10.1364/OE.401117. The method only; no code is copied.
* R. J. Noll, "Zernike polynomials and atmospheric turbulence", J. Opt. Soc.
  Am. 66, 207 (1976), doi:10.1364/JOSA.66.000207.
