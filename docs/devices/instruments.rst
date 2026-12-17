*************************
Instruments — reference
*************************

Instruments are measurement devices that are not part of an image
acquisition: power meters and polarimeters. They are plugged in when needed,
so they are usually **transient**: ImSwitch does not touch them at startup,
the Hardware status window shows them as *Not connected*, and you connect
them when you need them.

Instruments are used by scripts (reads, settings, actions) and by
measurement runs — a laser power LUT, a waveplate polarisation map. They are
never part of an ordinary recording.

**Vendor libraries.**  The Thorlabs instruments need ``pyvisa`` and a VISA
library. The ``hardware`` extra (``pip install -e ".[hardware]"``, see
:doc:`../installation`) installs ``pyvisa`` and ``pyvisa-py``; the Thorlabs
software (Optical Power Monitor, PAX1000 software) installs the NI-VISA
runtime, which the default backend ``""`` uses. ImSwitch starts without
``pyvisa``; only connecting the instrument fails.


How instruments are configured
==============================

Instruments live under the top-level ``"instruments"`` dict of the setup
JSON, one entry per physical instrument:

.. code-block:: json

    "instruments": {
        "pm1": {
            "managerName": "ThorlabsPM100Manager",
            "transient": true,
            "managerProperties": {"serial": "P0011748", "wavelengthNm": 775}
        },
        "pax1": {
            "managerName": "ThorlabsPAX1000Manager",
            "transient": true,
            "managerProperties": {"serial": "M01012314", "wavelengthNm": 633}
        }
    }

``transient`` (default ``false``)
    ``true``: not connected at startup and shown as *Not connected* — not an
    error. ``false``: connected at startup like any other device.

``connectOnStartup`` (default ``false``)
    A transient instrument that is still connected at startup when it is
    plugged in. If that connect fails, the instrument shows the error and
    stays disconnected; ImSwitch carries on.

An instrument that fails to connect, or faults while connected (a read
error, the USB cable pulled), is shown with the error in the Hardware status
window. It is never replaced by a simulation.


Connecting and disconnecting
============================

**Hardware → Hardware status** lists instruments under *Instruments*. Select
one and use **Connect**, **Disconnect** or **Reconnect**. Instruments can be
connected while a scan or recording runs — they take no part in it — but
not while a measurement run or a script holds them: the refusal names the
holder.

From a script:

.. code-block:: python

    api.imcontrol.getInstruments()            # name, connected, identity, quantities, ...
    api.imcontrol.connectInstrument('pm1')
    api.imcontrol.readInstrument('pm1', n=5)  # a quick look: list of {quantity: value}
    api.imcontrol.disconnectInstrument('pm1')

To make several reads, settings and actions without anybody else changing the
instrument in between, reserve it. Every call through the handle carries the
reservation; when the ``with`` block ends, the handle is dead:

.. code-block:: python

    with api.imcontrol.reserve(instruments=['pm1']) as r:
        pm1 = r.instrument('pm1')
        pm1.set('wavelength_nm', 775)          # returns the value the meter applied
        pm1.action('zero', confirm_dark=True)  # only with the beam blocked
        window = pm1.read(10, allow_unverified=True)
        powers = [s.values['power'] for s in window.samples]

``read`` returns only samples acquired after the call. Until an instrument's
timing has been checked on hardware (see the cards below) a read needs
``allow_unverified=True``, and measurement runs need
``allow_unverified_timing``; their results are then kept but never exported as
a qualified result (no LUT file).


The Instruments panel
=====================

A setup with instruments gets an **Instruments** panel in Hardware Control
(added even if ``availableWidgets`` does not list it). Each instrument shows
its state, its live readings -- power with an SI prefix, azimuth and
ellipticity in degrees, the degree of polarisation and the normalised Stokes
vector s1 / s2 / s3 for a polarimeter -- its settings (the wavelength) and
actions (Zero, after a "beam blocked" confirmation), and Connect /
Disconnect.

A polarimeter also shows its state on a small **Poincaré sphere**: the dot
sits at a radius equal to the degree of polarisation, a fading trail follows
the last readings, and dragging rotates the view (the *Sphere* box hides
it). It is drawn with plain Qt painting, no OpenGL.

With **Live** on, a connected instrument is read continuously. While a
measurement run or a script holds it, the panel makes no reads of its own:
it shows the holder's samples and says who holds it, and its settings and
actions are disabled. Live readings are a look, not a measurement: they do
not need verified timing.


Measuring on a grid of rotator positions
========================================

``api.imcontrol.measureRotatorGrid`` steps rotators over a grid and samples
instruments after every move, into one ``*.run.h5`` file:

.. code-block:: python

    report = api.imcontrol.measureRotatorGrid(
        [('qwp', [i * 5.0 for i in range(37)]),      # outer axis, 0 ... 180°
         ('hwp', [i * 2.5 for i in range(37)])],     # inner axis, 0 ... 90°
        ['pax1'], samples_per_point=5, allow_unverified_timing=True,
    )
    print(report.run_file)

The rotators, the instruments and the waveform outputs are reserved for the
whole run; the rotators return to where they started. **Stop** in
ImScripting ends the run after the current point and keeps the data. Only
rotators audited for measurement runs are accepted -- Standa, Kinesis and
Elliptec mounts -- and never one that runs as a simulation (an unplugged
Elliptec bus, a Standa without its controller), unless the run passes
``allow_simulated=True`` (mock setups; recorded in the run file).

**Viewing a polarisation map.** In ImProcess: *Tools → Load reconstructor
→ Polarisation map*, open the ``*.run.h5`` file, and run *Polarisation map*
from the Parameters panel. It shows the measured states on a 3D Poincaré
sphere and the best angle pair for each target polarisation. The scripting
tutorial ``measurement/01_polarisation_map.py`` does all of this on
``example_no_hardware.json``.

A half-wave plate turned by θ turns the polarisation by 4θ on the Poincaré
sphere, a quarter-wave plate by about 2θ: give the HWP the finer step.


Polarisation calibration: ask for a state, the waveplates turn there
=====================================================================

A polarisation *map* (above) lists the best angle pair for a few fixed
targets. A polarisation **calibration** answers for any state. It is made
from the same kind of run: ``measurePolarisationCalibration`` (or
**Hardware → Measure calibration… → Polarisation**) steps two rotators over
0-180° and reads a polarimeter at every pair, fits a two-waveplate model
(retardances, the waveplates' zero positions, the input polarisation), and
saves the measured states and the fit in ``ImSwitchConfig/calibrations`` as a
``*.polcal.json`` file, next to the laser power calibrations. The first
rotator is the one first in the beam; if the fit matches better the other
way round, the calibration records that.

.. code-block:: python

    info = api.imcontrol.measurePolarisationCalibration(
        ['qwp', 'hwp'], 'pax1', angle_step_deg=10, laser='488',
        allow_unverified_timing=True)          # until the PAX is verified
    print(info['fit_rms_deg'])                 # how well the model fits, degrees
    api.imcontrol.setPolarisation(info['id'], azimuth_deg=30, ellipticity_deg=10,
                                  polarimeter='pax1')    # turns the rotators, reads back

Azimuth ψ is the orientation (0° horizontal, ±90° vertical), ellipticity χ
0° linear, +45° right and −45° left circular (the convention of the
polarisation map; check it against a known waveplate on your rig). The
request is refused, and nothing moves, if the calibration predicts missing
the state by more than ``tolerance_deg`` (5° default) -- two waveplates and
a fixed input cannot make every state when the input is not linear or the
plates are not quarter- and half-wave. With ``polarimeter`` the result
carries the state read after the move and its distance from the request.

A calibration is only valid for the wavelength it was measured at (saved
with it when ``laser`` is given) and for the optical path in front of the
polarimeter: recalibrate after changing either.

**Polarisation states are named rotator positions.** After a calibration,
``api.imcontrol.savePolarisationStates(id, {'pump': (30, 10), 'probe': (-45, 0)})``
computes the angles of each state and saves them as the named position
``pol-<name>`` (label = the name) on *both* waveplate rotators, in the setup
file (``save_to_setup=False``: this session only). Scans, setup modes and
scripts then select a state like any rotator position
(``setRotatorNamedPosition``). A rotator tells its named positions apart by
angle, so these positions are *commands only* (``matchByAngle`` false): they
may share a plate angle -- H, +45° and circular typically do on one plate --
and are never reported as the rotator's current position, since one plate's
angle does not identify a state.

**Polarisation states as setup modes.**
``api.imcontrol.savePolarisationModes(id, states)`` saves the states as named
positions and then makes each one a setup mode ("Polarisation H", ...) in a
setup-mode group "Polarisation" that holds only the two rotators' positions.
Each mode *follows* its named position (the angle is the fallback), so saving
the states again after a recalibration moves the modes along. Choose them in
the setup modes panel, with a shortcut, or from a script, like any mode.

``getPolarisationCalibrations()`` lists the saved ones; **Hardware →
Calibrations…** lists them too, with the fit and the model. In ImProcess the
*Polarisation map* also fits the same model to the run: a grey layer shows the
states the two plates can reach, and the target table gets, per target, the
angles the model says make it and how far off that is.


Positioner scale: micrometres per volt, measured with a camera
==============================================================

**Hardware → Measure calibration… → Positioner scale** (or
``api.imcontrol.measurePositionerScale(positioner, detector)``) checks how far
a positioner really moves for a commanded distance. It steps the positioner by
±1 and ±2 times a step (default 5 % of the field of view), takes an image
after each step, measures how far the image moved by phase correlation (to a
fraction of a pixel) and converts that with the camera's pixel size. The
slope of *moved against commanded* is the factor by which the configured
conversion is off; for NI-DAQ positioners the corrected ``conversionFactor``
(µm per volt) is the old one times that factor. The result also gives the
direction the positioner moves in the image and how linear it is, and is
saved in ``ImSwitchConfig/calibrations/positioner_scale``. *Use for this
session* sets the new conversion at once, for moves by hand and for scans
alike (the stage stays where it is; its reported position is re-expressed; the scan panels design their next scan anew, and the Simple point scan page takes the new reach); *Use and save in setup file* also writes
``managerProperties.conversionFactor`` of that positioner into the setup file.

It needs the camera's live view on a sample with structure. It is refused for
a scanning detector (a point detector whose image is made by moving this very
positioner): its pixel size comes from the scale being measured. The
positioner returns to where it was, also after an error, and steps its range
does not allow are left out.


Laser power LUT
===============

``api.imcontrol.measureLaserPowerLut`` measures a laser's power against its
**raw** drive (volts, AOTF amplitude — any loaded LUT is bypassed) and writes
the two-column file that ``calibCsvPath`` loads, if the measurement passes
acceptance:

.. code-block:: python

    report = api.imcontrol.measureLaserPowerLut(
        '775', 'pm1', drive_values=[i * 0.1 for i in range(51)],
        confirm_dark=lambda: True,   # return True only once the beam is blocked
    )
    print(report.lut_file or report.refused)

The laser, the meter and the waveform outputs are reserved for the whole
run. The laser's value and emission are recorded first and restored on every
exit path; the meter is set to the laser's wavelength and zeroed with
emission off, after ``confirm_dark()`` returned ``True``. Runs are written to
``ImSwitchConfig/measurement_runs`` unless ``folder`` is given. Supported
lasers: ``NidaqLaserManager`` and ``AAAOTFLaserManager``.


ThorlabsPM100Manager
====================

Thorlabs PM100D / PM100USB / PM100A power meters over VISA. Reports
``power`` in W. Setting ``wavelength_nm`` (the meter clamps it to its
sensor's range; the readback is what applies). Action ``zero`` (needs the
beam blocked; waits until the meter reports it done).

Timing is not yet verified on hardware: whether ``READ?`` starts a fresh
measurement.

**Setup JSON**

.. code-block:: json

    "instruments": {
        "pm1": {
            "managerName": "ThorlabsPM100Manager",
            "transient": true,
            "managerProperties": {"serial": "P0011748", "wavelengthNm": 775}
        }
    }

**managerProperties**

.. list-table::
   :widths: 25 12 63
   :header-rows: 1

   * - Field
     - Type
     - Meaning
   * - ``serial``
     - str
     - Serial number, as in the VISA resource ``USB0::0x1313::0x8078::<serial>::INSTR``.  Required.
   * - ``visaBackend``
     - str
     - pyvisa backend: ``""`` (NI-VISA, default) or ``"@py"`` (pyvisa-py).
   * - ``timeoutMs``
     - int
     - VISA timeout in ms.  Default 2000.
   * - ``wavelengthNm``
     - float
     - Correction wavelength set on connect.  Optional; otherwise the meter keeps its own.


ThorlabsPAX1000Manager
======================

Thorlabs PAX1000 rotating-waveplate polarimeters over VISA, in measurement
mode 9. Reports ``azimuth`` and ``ellipticity`` (rad), ``dop`` and
``power`` (W). The waveplate starts rotating on connect and stops on
disconnect. Settings ``wavelength_nm`` and ``mode``.

Not yet verified on hardware: the timing (what fields 0-8 of a reading
are), the unit of the power field (``powerUnit``), and whether the firmware
answers the settings readbacks — a setting it does not read back keeps the
value ImSwitch sent.

**Setup JSON**

.. code-block:: json

    "instruments": {
        "pax1": {
            "managerName": "ThorlabsPAX1000Manager",
            "transient": true,
            "managerProperties": {"serial": "M01012314", "wavelengthNm": 633}
        }
    }

**managerProperties**

.. list-table::
   :widths: 25 12 63
   :header-rows: 1

   * - Field
     - Type
     - Meaning
   * - ``serial``
     - str
     - Serial number, as in the VISA resource string.  Required.
   * - ``visaBackend``
     - str
     - pyvisa backend: ``""`` (NI-VISA, default) or ``"@py"`` (pyvisa-py).
   * - ``timeoutMs``
     - int
     - VISA timeout in ms.  Default 5000.
   * - ``wavelengthNm``
     - float
     - Wavelength set on connect.  Optional.
   * - ``powerUnit``
     - str
     - Unit of the power field of a reading: ``"W"`` (default) or ``"mW"``.  Check against the Thorlabs software.
   * - ``updateBoundS``
     - float
     - A reading returned this long after a read started was measured entirely after it.  Default 0.5.
   * - ``updatePeriodS``
     - float
     - Minimum spacing of distinct readings.  Default 0.1.


MockPowerMeterManager
=====================

A simulated power meter for hardware-free setups (``example_no_hardware``
has one). Same quantities, setting and ``zero`` action as the PM100.

**managerProperties**

.. list-table::
   :widths: 25 12 63
   :header-rows: 1

   * - Field
     - Type
     - Meaning
   * - ``powerW``
     - float
     - Simulated optical power at the sensor.  Default 0.001.
   * - ``noiseW``
     - float
     - RMS noise per reading.  Default 2e-7.
   * - ``serial``
     - str
     - Reported serial number.  Default ``"MOCK-PM"``.


MockPAXManager
==============

A simulated PAX1000 behind two waveplates, for hardware-free setups. Same
quantities as the PAX1000. The waveplates are fixed angles, or follow two
rotator entries of the setup (``plate1Rotator`` / ``plate2Rotator``), so
moving those rotators changes the polarisation it reads --
``example_no_hardware`` couples it to its mock QWP and HWP.

**managerProperties**

.. list-table::
   :widths: 25 12 63
   :header-rows: 1

   * - Field
     - Type
     - Meaning
   * - ``plate1Deg``
     - float
     - Simulated angle of the first waveplate (quarter-wave).  Default 0.
   * - ``plate2Deg``
     - float
     - Simulated angle of the second waveplate (half-wave).  Default 0.
   * - ``plate1Rotator``
     - str
     - Rotator whose position is the first waveplate's angle, instead of ``plate1Deg``.  Optional.
   * - ``plate2Rotator``
     - str
     - Rotator whose position is the second waveplate's angle, instead of ``plate2Deg``.  Optional.
   * - ``noiseDeg``
     - float
     - Angular noise per reading.  Default 0.2.
   * - ``serial``
     - str
     - Reported serial number.  Default ``"MOCK-PAX"``.
