.. _auto-roi:

Auto ROI: proposals that learn what you want
=============================================

The **Auto ROI** panel (``availableWidgets: ["AutoRoi"]``, or *View > Add
panel*) proposes regions of interest on a camera's live view and learns from
your answers which of them you want. Accepted proposals become a ROI set
that the Smart Pipeline panel loads (:ref:`imcontrol-smart-pipeline`). An
optional advisor estimates the last accepted ROI's signal-to-noise ratio and
suggests how to record it. **It only suggests: the panel changes no
detector, laser or scan.**

Nothing in this panel has been tried on a microscope yet (simulated only).

Using it
--------

1. Choose the **Camera**, then what to **Find**: *Cells / nuclei* (the
   default), *Spots* (vesicles, beads, puncta) or *Any structure* (two
   scales and spots together, for objects of unknown size or shape).
   **Object size** is the typical diameter in camera pixels.
2. Tick **Propose ROIs on the live view** and start Live view. Outlines
   appear once an object was found in 3 of the last 5 frames; they stay 5
   frames after it was last found, so they do not flicker.
3. Answer on the live view: **click** a proposal to accept it,
   **right-click** to reject it (a click is a press and release without
   moving: panning that starts on an outline is not an answer). Each answer
   teaches the panel what you want; answering the same proposal again
   replaces your earlier answer.
   You do not need to answer everything: correcting the outlines that are
   wrong is the quickest way to teach it.
4. Once the model has answers of both kinds, likely proposals are drawn
   thick, unsure ones thin; at most one proposal per frame carries a **?**:
   the one whose answer would teach the model most (with few answers, a
   typical one; later, the least certain). Untick *Ask me about unsure
   proposals* to switch questions off.
5. **Sensitivity** sets how faint an object may be and still be proposed.
   Higher finds more, junk included; your answers teach it to drop the junk.

What it learned
---------------

- **Agreement.** Each answer is compared with what the model said about
  that proposal just before you answered. "agrees 19/20" means the model
  was right on 19 of your last 20 answers: an honest estimate of how well it
  does on the sample in front of you.
- **Auto-accept** becomes available when the model agrees with 18 of your
  last 20 answers. It then accepts proposals the model is sure about (score
  at least 0.8) without a click; it pauses again when more than 5 of the
  last 20 answers disagree. **New sample** restarts tracking and the meter
  (the answers stay); **Forget answers** starts from nothing; **Undo answer**
  takes back the last one.
- **Learner.** With the optional extra installed (``pip install
  "imswitch2[autoroi]"``, scikit-learn) the panel uses a random forest;
  without it, a logistic model in NumPy. The logistic model learns simple
  targets ("all cells"); rare or unusual targets ("only dividing cells")
  need the forest (below).
- **Targets.** *Save as…* stores the answers under a name (for example
  "Mitotic cells") in ``config/autoroi_profiles/`` of your ImSwitch folder;
  choose it in **Target** to start the next experiment from them. The model
  is refitted from the answers, so a target works with either learner.
  Features are relative to the local background, so a target holds when the
  laser power, gain or bleaching changes the brightness -- once the
  camera's **offset** is entered (in the advisor box): an offset adds to
  object and background alike and shifts every ratio.

Accepted ROIs
-------------

Accepted proposals are kept as a ROI set on the camera's grid (source
``auto``; which proposal and whether you or auto-accept accepted it).
**Save ROIs…** writes it as a ``.tif`` label image with a ``.json`` sidecar;
the Smart Pipeline panel's *Load ROIs…* reads it, and a re-segmentation
there keeps them like drawn ROIs.

Suggest how to record (optional)
--------------------------------

Tick the box to see, for the last accepted ROI:

- its **SNR** (of the ROI's mean), from the frame itself: the signal above
  an empty ring around it. Until the camera's **gain** (e⁻/ADU) and
  **offset** are entered the panel shows only an SNR estimated from the
  ring's spread: without them shot noise cannot be told from read noise,
  so it gives no factors;
- with them, what would bring it to the **target SNR**: a longer dwell or
  exposure (the least light), averaging *n* frames (each frame adds read
  noise, so as much light or more) or, last, more laser power, each with
  the extra light it costs. A ROI that cannot reach the target with 8 times
  the light is said so (consider binning); saturated pixels are reported
  first;
- after 8 measured frames, the **bleaching budget** of a time-lapse of
  *frames* frames: how many stay above the target as they are, and how many
  with *bleaching compensation* (the light raised to hold the signal, capped
  at **Compensation cap** times the starting dose, default 2×). The fit
  assumes the sample is lit continuously during Live (it uses the time
  between frames, so skipped frames count) and that each time-lapse frame
  gets the camera's current exposure of the same light.

Compensation does not create photons; it spends them sooner. In the
simulation below it kept 27 instead of 15 frames above SNR 10 for 1.9× the
light, and the signal then fell faster. Phototoxicity starts before
bleaching shows, so every suggestion states the extra light. The panel only
shows the numbers: change the exposure, dwell or laser yourself.

How it was designed (simulated)
-------------------------------

The numbers come from a simulation on synthetic fields (interphase and
mitotic nuclei, debris, out-of-focus cells, clumps, Poisson noise; about 34
proposals per field; 6 runs), with a simulated user who corrects up to two
proposals per field and gives a wrong answer 5 % of the time:

- **All cells**: F1 0.9 after a median of 11.5 corrections with the forest
  (29 with the logistic model). Accepting every proposal gives 0.685.
- **Only mitotic cells** (7 % of proposals): F1 0.9 after 17 corrections
  with the forest, which reached it in every run; the logistic model never
  did. The best size and contrast thresholds, tuned with the full truth,
  reach 0.937.
- Correcting mistakes needed the fewest clicks; being asked about the least
  certain proposal came close; random clicks were slowest. With accept-only
  clicks the score stayed at 0.82 to 0.90: rejecting matters.
- While the sample dimmed to 40 % and blurred, the forest kept a median F1
  of 0.935 on the fields that came next.
- The advisor's one-frame advice brought ROIs that started at SNR 4.5 or
  more to 9.6 to 10.4 for a target of 10; at SNR 3 one frame is optimistic.

The design and the literature behind it (learning from accept/reject,
active learning, adaptive illumination, phototoxicity) are summarised in
the maintainers' design notes; no published light-microscopy system we know
of learns from live accept/reject answers during acquisition.

Limits
------

- Frames come from the live view, which updates a few times a second; the
  panel works at that rate, skipping frames when it falls behind (the
  status line counts them).
- A clump of touching cells is one proposal: it can be rejected, not split.
- The SNR model is Poisson signal and background plus read noise; the
  bleaching model is a single exponential in the light received.
- Not tried on real hardware, on a GPU, or with users yet.
