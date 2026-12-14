*********
ImControl
*********

``ImControl`` is the acquisition side of ImSwitch2: lasers, stages,
detectors, DAQ, scanning and recording.  It is the module that talks to
the microscope, and the one driven by a hardware setup file — see
:doc:`imcontrol-setups` and :doc:`setupinfo-reference` for the JSON
configuration behind it.

.. image:: ./images/imcontrol-window.png
   :alt: The ImControl module of ImSwitch2 on a MoNaLISA microscope, with a
         live image of OMP25 on the outer mitochondrial membrane of a cell
   :align: center

ImControl on a MoNaLISA microscope during live imaging of OMP25, a protein of
the outer mitochondrial membrane: the multifocal illumination pattern is
visible on the cell.  The flip mirrors, rotators, positioners and setup modes
are along the top; detector settings, the detectors to acquire with and
recording are on the left; the napari image display is in the middle; and the
lasers and the SLM panel are on the right.  Which panels appear follows the
hardware setup file; where they open is described under
:ref:`default-panel-placement`.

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
