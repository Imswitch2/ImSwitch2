"""Auto ROI: live ROI proposals that learn what the user wants.

Qt-free core of the *Auto ROI* panel (design and the simulation behind it:
``docs/auto-roi.rst``):

- :mod:`.proposer` finds candidate objects in a frame (high recall) and
  measures relative features of each;
- :mod:`.tracker` links candidates from frame to frame, so a proposal keeps
  its id and an answer about it holds while it is tracked;
- :mod:`.learner` turns accept/reject answers into a score per proposal
  (a random forest when scikit-learn is installed, otherwise a NumPy
  logistic model);
- :mod:`.teacher` picks the few proposals worth asking about, keeps the
  agreement meter and the auto-accept gate;
- :mod:`.profiles` saves and loads what was learned as a named target;
- :mod:`.advisor` estimates each ROI's SNR and suggests how to record it
  (suggestions only: nothing here touches hardware);
- :mod:`.session` ties them together for one live stream.

Coordinates are the detector's frame as delivered, (row, column), in pixels.
"""
