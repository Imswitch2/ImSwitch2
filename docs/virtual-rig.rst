**************************************
The virtual rig: try a change for real
**************************************

``imswitch.testing`` starts the real program (the ``main()`` a user starts) on
a shipped mock setup, in a process and a home folder of its own, runs a script
in it the way the Scripting tab would, closes the window the way a user
would, and reports what happened.  Use it for anything a unit test cannot
show: a panel on real data, a recording that is opened in ImProcess and
reconstructed, a layout that must survive a restart.  Nothing of the
developer's own ``ImSwitchConfig`` is read or written: the run uses a
throwaway ``HOME``.

It is for developers and testers; a user of ImSwitch2 never needs it.  The
mock setups it runs on are described in :doc:`virtual-microscope` and
:doc:`mock-infrastructure`.

From a test
===========

.. code-block:: python

    from imswitch.testing import run

    def test_a_snap_shows_the_cell(tmp_path):
        result = run('''
            api.imcontrol.setLaserActive('640', True)
            api.imcontrol.setLaserValue('640', 5)
            frame = api.imcontrol.snapImage(...)
            rig.report(brightest=int(frame.max()))
        ''', demo='widefield', home=tmp_path)
        result.check()
        assert result.reported['brightest'] > 1000

``run`` takes the script as source text or as the path of a ``.py`` file.
``result.check()`` raises an ``AssertionError`` with the whole story unless the
run succeeded.  The most used arguments:

.. list-table::
   :header-rows: 1
   :widths: 22 78

   * - Argument
     - Meaning
   * - ``demo`` / ``setup``
     - A demo name (``python -m imswitch.demo`` lists them) or a shipped setup
       file name.  With neither, the setup a new computer starts with.
   * - ``modules``
     - Module ids to load; default ``imcontrol`` and ``improcess``.  The
       Scripting module need not be listed.
   * - ``home``
     - The throwaway ``HOME`` (use pytest's ``tmp_path``); a new temporary
       folder when left out.  The user folder, recordings and the log are under it.
   * - ``timeout``
     - Seconds the script may take, boot not included (default 120).
   * - ``viewer``
     - ``'real'``, ``'stub'`` or ``'auto'``; see below.
   * - ``screenshot``
     - Save ``final.png`` of the window before it is closed.  A screenshot
       shows the real window: look at it.
   * - ``allowErrors``, ``allowDialogs``
     - Report, but do not fail on, ERROR log lines or undeclared modal
       dialogs.

From a shell, to look at something yourself::

    python -m imswitch.testing --demo sted my_script.py --screenshot

The exit code is 0 only when the run succeeded.  Without a script the program
is only started and closed.  ``--json`` prints the result as JSON.

What a run checks without being asked
=====================================

A run fails, and says why, when

* a module did not load;
* the script raised an exception or ran past the timeout;
* anything was logged at ERROR that the script did not declare with
  ``rig.expectError``;
* a modal dialog opened that the script did not declare with
  ``rig.answerDialog``;
* the window did not close, or a module raised while shutting down.

What the script can use
=======================

The scope is the Scripting tab's (``api``, ``controllers``, ``mainWindow`` and
the actions) plus ``rig``:

.. list-table::
   :widths: 28 72

   * - ``rig.onGui(fn)``
     - Run ``fn`` on the GUI thread and return its result.  Use it to reach
       what has no script API (all of ImProcess today).
   * - ``rig.waitUntil(condition)``
     - Wait for a condition instead of sleeping for a fixed time.
   * - ``rig.report(name=value)``
     - Hand a value back to the test as ``result.reported``.
   * - ``rig.screenshot(name, widget)``
     - Save a PNG of the whole window (or of one widget) into ``rig.folder``.
   * - ``rig.expectError(text)``, ``rig.answerDialog(...)``
     - Declare an ERROR log line or a modal dialog the story is expected to
       produce.
   * - ``rig.folder``
     - A folder of the run's own for files the script makes; kept after the
       run (``result.folder``).

ImProcess has no script API.  ``imswitch/testing/improcess.py`` drives its
window through the slots its buttons call; every access to a private name
sits in its ``_Private`` class, which is the list a future API has to offer.

The image viewer
================

napari needs OpenGL.  ``viewer='real'`` runs under a display: the one in
``DISPLAY``, otherwise an ``Xvfb`` of the run's own (``apt install xvfb``;
software GL is enough).  ``viewer='stub'`` needs nothing, but loads ImControl
only, with an Image panel that draws nothing.  ``'auto'`` (the default) is
``real`` when a display or Xvfb can be had and ``stub`` otherwise.  ImProcess
always needs the real viewer.  A boot takes about 5 s with the stub and 17 s
with the real viewer, so do a whole user story per run.

The tests that use it
=====================

They are in ``imswitch/testing/_test/``:

* ``test_every_shipped_setup.py`` finds every shipped mock setup on disk and
  checks that it starts without a warning, moves its stages, switches its
  lasers, snaps, records and scans, and that what the setup declares is what
  the program built.  A new mock setup is covered the day it is added.
* ``test_acquire_then_process_*.py`` record on a demo and then open the
  recording in ImProcess and process it, asserting on numbers: widefield,
  MoNaLISA, STED, STORM and FLIM, a timelapse, a tiling, drift workflows, a
  live reconstruction while recording, autofocus with setup modes, and an
  in-memory hand-over.  Copy ``test_acquire_then_process_widefield.py`` for a
  new story.
* Restart stories (layout, ROI sets, Tiling and Timelapse settings) and the
  right-click actions of both viewers.

CI runs them in the ``apps`` job together with the window tests of
``imcontrol/_test/ui``.

The runner sets ``IMSWITCH_ALLOW_SECOND_INSTANCE=1`` so that a run does not
stop at the second-instance question (see :doc:`user-folder`).
