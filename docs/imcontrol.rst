*********
ImControl
*********

``ImControl`` is the acquisition side of ImSwitch2: lasers, stages,
detectors, DAQ, scanning and recording.  It is the module that talks to
the microscope, and the one driven by a hardware setup file — see
:doc:`imcontrol-setups` and :doc:`setupinfo-reference` for the JSON
configuration behind it.

.. image:: ./images/imcontrol-window.png
   :alt: The ImControl module of ImSwitch2 during a two-colour confocal scan
         of the simulated tubulin and vimentin sample
   :align: center

ImControl during a two-colour confocal scan of ImSwitch's simulated sample --
tubulin (green) and vimentin (magenta) phantoms imaged by the virtual
microscope on a setup with no real hardware.  Detector settings, the
detectors to acquire with, the lasers and the positioners are on the left,
the napari image display is in the middle, and recording and the scan panel
are on the right.  Which panels appear follows the hardware setup file; where
they open is described under :ref:`default-panel-placement`.

The pages below cover that interface panel by panel, and the scanning,
tiling and z-stack acquisitions ImControl can run.  Driving the same
hardware from a script is covered under :doc:`scripting`.

.. toctree::
    :maxdepth: 1

    gui
    advanced-scanning
    expert-scanning
    tiling
    timelapse
    zstack-workflow
