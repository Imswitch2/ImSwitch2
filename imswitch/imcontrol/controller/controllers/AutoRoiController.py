import os
import time

import numpy as np

from imswitch.imcommon.model import dirtools, initLogger
from imswitch.imcontrol.model.autoroi.advisor import (DetectorNoise, estimate_snr, fit_bleaching, plan_budget,
                                                      suggest)
from imswitch.imcontrol.model.autoroi.learner import scikit_learn_available
from imswitch.imcontrol.model.autoroi.profiles import TargetProfile, list_profiles, load_profile, save_profile
from imswitch.imcontrol.model.autoroi.proposer import ProposerSettings
from imswitch.imcontrol.model.autoroi.session import AutoRoiSession
from imswitch.imcontrol.model.autoroi.stream import LatestFrameWorker
from ..basecontrollers import ImConWidgetController

_roisFolderPath = os.path.join(dirtools.UserFileDirs.Root, 'smart_pipelines', 'rois')
#: Frames of a ROI's signal before its bleaching rate is fitted.
_BLEACH_FRAMES = 8


class AutoRoiController(ImConWidgetController):
    """ Linked to AutoRoiWidget. Proposes ROIs on a camera's live frames,
    learns from the user's accept/reject answers (``imswitch/imcontrol/model/autoroi/``),
    keeps the accepted ROIs as a ROI set, and, when asked, suggests how to
    record them. Suggestions only: this panel changes no device.

    Frames come from the live view (``sigUpdateImage``) and are processed on
    a worker thread, newest frame first; a frame that arrives while one is
    being processed replaces any frame still waiting. """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.__logger = initLogger(self, tryInheritParent=True)
        self._session = AutoRoiSession(self._proposerSettings())
        self._worker = None
        self._generation = 0              # bumped when the session or camera changes: older results are dropped
        self._camera = None
        self._rois = None                 # RoiSet of the accepted proposals
        self._roiOfTrack = {}             # proposal id -> ROI id
        self._lastResult = None
        self._shownFrames = 0            # results drawn (tests wait on it)
        self._advisor = False
        self._signals = []                # [(time, signal)] of the advised ROI, for the bleaching fit
        self._advised = None              # the ROI id the advice is about
        self._rings = {}                  # (ROI id, ROI set version) -> (ROI pixels, ring pixels) indices

        cameras = self._cameras()
        self._widget.setCameras(cameras)
        self._camera = cameras[0] if cameras else None
        self._refreshProfiles()
        self._showLearned()
        self._showRois()

        w = self._widget
        w.sigEnabledToggled.connect(self.setEnabled)
        w.sigCameraChanged.connect(self._cameraChanged)
        w.sigSettingsChanged.connect(self._settingsChanged)
        w.sigAskToggled.connect(lambda on: setattr(self._session, 'questions_per_frame', 1 if on else 0))
        w.sigAutoAcceptToggled.connect(self._setAutoAccept)
        w.sigUndoClicked.connect(self.undo)
        w.sigNewSampleClicked.connect(self.newSample)
        w.sigForgetClicked.connect(self.forgetAnswers)
        w.sigSaveProfileClicked.connect(self.saveProfile)
        w.sigProfileChosen.connect(self.loadProfile)
        w.sigSaveRoisClicked.connect(self.saveRois)
        w.sigClearRoisClicked.connect(self.clearRois)
        w.sigAdvisorToggled.connect(self._advisorToggled)
        w.sigAdvisorSettingsChanged.connect(self._showAdvice)
        w.sigProposalAnswered.connect(self.answer)
        self._commChannel.sigUpdateImage.connect(self._onImage)

    # -- set-up -------------------------------------------------------------------------

    def _cameras(self):
        try:
            return list(self._master.detectorsManager.getAllDeviceNames())
        except Exception:
            return []

    def _proposerSettings(self):
        values = self._widget.settings()
        return ProposerSettings(mode=values['mode'], sensitivity=values['sensitivity'],
                                object_size_px=values['object_size_px'],
                                offset_adu=self._widget.advisorSettings()['offset'])

    def _setAutoAccept(self, on):
        self._session.set_auto_accept(bool(on))

    def _settingsChanged(self):
        try:
            self._session.set_settings(self._proposerSettings())
        except ValueError as error:
            self._widget.setStatus(f'Settings not used: {error}')

    def _cameraChanged(self, name):
        self._camera = name or None
        self._generation += 1
        self._session.reset_tracks()
        self._widget.hideProposals()

    # -- the stream -----------------------------------------------------------------------

    def setEnabled(self, enabled):
        """ Start or stop proposing on the chosen camera's live frames. """
        if enabled and self._worker is None:
            generation = self._generation
            self._worker = LatestFrameWorker(self._session.process,
                                             lambda result: self._delivered(result, generation), self._failed)
            self._widget.setStatus(f'Waiting for live frames from {self._camera or "?"} (start Live view)')
        elif not enabled and self._worker is not None:
            self._worker.stop()
            self._worker = None
            self._widget.hideProposals()
            self._widget.setStatus('Off')

    def _onImage(self, detectorName, image, init=False, scale=None, isCurrentDetector=False):
        """ GUI thread, every displayed frame: hand the chosen camera's frame
        to the worker (a copy; never blocks). """
        if self._worker is None or str(detectorName) != self._camera:
            return
        array = np.asarray(image)
        if array.ndim != 2:
            return
        self._worker.offer(array)

    def _delivered(self, result, generation):
        self._invokeOnControllerThreadIfNeeded(lambda: self._show(result, generation))

    def _failed(self, error):
        self.__logger.warning(f'Auto ROI: a frame could not be processed: {error}')
        self._invokeOnControllerThreadIfNeeded(
            lambda: self._widget.setStatus(f'A frame could not be processed: {type(error).__name__}: {error}'))

    def _show(self, result, generation=None):
        if self._worker is None or (generation is not None and generation != self._generation):
            return                       # made by an earlier session or for another camera
        self._lastResult = result
        self._shownFrames += 1
        for proposal_id in result.newly_auto_accepted:
            self._addRoi(proposal_id, auto=True)
        transform = self._displayTransform()
        from imswitch.imcontrol.model.smartpipeline.roi_set import detector_points_to_display

        polygons, states, ids, asked = [], [], [], []
        for view in result.proposals:
            r0, c0, r1, c1 = view.box
            corners = [(r0 - 0.5, c0 - 0.5), (r0 - 0.5, c1 - 0.5), (r1 - 0.5, c1 - 0.5), (r1 - 0.5, c0 - 0.5)]
            polygons.append(detector_points_to_display(corners, result.frame_shape, transform))
            states.append(view.state)
            ids.append(view.id)
            asked.append(view.asked)
        self._widget.showProposals(self._camera, polygons, states, ids, asked)
        counts = {}
        for view in result.proposals:
            counts[view.state] = counts.get(view.state, 0) + 1
        dropped = self._worker.dropped
        self._widget.setStatus(f'{len(result.proposals)} proposals ({counts.get("likely", 0)} likely, '
                               f'{counts.get("unsure", 0)} unsure) · {1e3 * result.seconds:.0f} ms per frame'
                               + (f' · {dropped} frames skipped to keep up' if dropped else ''))
        if self._advisor:
            self._trackSignal(result)
            self._showAdvice()

    def _displayTransform(self):
        from imswitch.imcontrol.controller.display_transform import display_transform_from_properties

        info = (getattr(self._setupInfo, 'detectors', None) or {}).get(self._camera)
        return display_transform_from_properties(getattr(info, 'managerProperties', None))

    # -- answers --------------------------------------------------------------------------

    def answer(self, proposalId, accepted):
        """ The user's yes/no about a proposal on the live view. """
        try:
            message = self._session.answer(int(proposalId), bool(accepted))
        except KeyError:
            self._widget.setStatus('That proposal is gone (the object left the view); answer another one')
            return
        if accepted:
            self._addRoi(int(proposalId), auto=False)
        else:
            self._removeRoi(int(proposalId))
        self._widget.setAutoAcceptAvailable(self._session.gate.open)
        self._showLearned(message)

    def undo(self):
        proposal = self._session.undo()
        if proposal is not None:
            self._removeRoi(proposal)
        self._showLearned()

    def newSample(self):
        self._session.new_sample()
        self._widget.setAutoAcceptAvailable(False)
        self._showLearned('New sample: tracking and the agreement meter restart; the answers stay')

    def forgetAnswers(self):
        self._session.forget_answers()
        self._widget.setAutoAcceptAvailable(False)
        self._showLearned('Answers forgotten')

    def _showLearned(self, message=None):
        status = self._session.status()
        if status['answers']:
            text = (f'{status["answers"]} answers ({status["positives"]} yes, {status["negatives"]} no) · '
                    f'{status["agreement"]}')
        else:
            text = 'No answers yet'
        if status['auto_accept_on']:
            text += ' · auto-accept on'
        learner = f'Learner: {status["learner"]}'
        if not scikit_learn_available():
            learner += ('. Rare or unusual targets learn better with the random forest: '
                        'pip install "imswitch2[autoroi]"')
        if message:
            learner = f'{message}. {learner}'
        self._widget.setLearned(text, learner)

    # -- accepted ROIs --------------------------------------------------------------------

    def _ensureRois(self, shape):
        from imswitch.imcontrol.model.smartpipeline.live_source import frame_identity_of
        from imswitch.imcontrol.model.smartpipeline.roi_set import RoiSet

        if self._rois is None or self._rois.shape != tuple(shape) or self._rois.detector != self._camera:
            try:
                identity = frame_identity_of(self._master.detectorsManager[self._camera]).to_dict()
            except Exception:
                identity = None
            self._rois = RoiSet.empty(shape, detector=self._camera or '', identity=identity)
            self._roiOfTrack = {}
            self._advised, self._signals, self._rings = None, [], {}
        return self._rois

    def _addRoi(self, proposalId, auto):
        mask = self._session.accepted_mask(proposalId)
        if mask is None or proposalId in self._roiOfTrack:
            return
        roi = self._ensureRois(mask.shape).add_mask(mask, source='auto', proposal=int(proposalId),
                                                    by='auto-accept' if auto else 'user',
                                                    profile=self._session.profile.name, time=time.time())
        if roi is not None:
            self._roiOfTrack[proposalId] = roi
            self._advised, self._signals = roi, []
        self._showRois()

    def _removeRoi(self, proposalId):
        roi = self._roiOfTrack.pop(proposalId, None)
        if roi is not None and self._rois is not None:
            self._rois.remove([roi])
            if roi == self._advised:
                self._advised, self._signals = None, []
            self._showRois()

    def _showRois(self):
        rois = self._rois
        if rois is None or not len(rois):
            self._widget.setRoisSummary('No accepted ROIs', False)
            return
        auto = sum(1 for v in rois.info.values() if v.get('by') == 'auto-accept')
        self._widget.setRoisSummary(f'{len(rois)} accepted ROIs ({auto} by auto-accept) on {rois.shape[1]}x'
                                    f'{rois.shape[0]} px of {rois.detector}', True)

    def saveRois(self):
        if self._rois is None or not len(self._rois):
            return
        path = self._widget.askForRoisPath(_roisFolderPath)
        if not path:
            return
        try:
            saved = self._rois.save(path)
        except Exception as error:
            self._widget.setStatus(f'The ROIs could not be saved: {type(error).__name__}: {error}')
            return
        self._widget.setStatus(f'Saved {len(self._rois)} ROIs to {saved} (Smart Pipeline: "Load ROIs…")')

    def clearRois(self):
        if self._rois is not None:
            self._rois.clear()
        self._roiOfTrack, self._signals, self._advised, self._rings = {}, [], None, {}
        self._showRois()

    # -- profiles ---------------------------------------------------------------------------

    def _refreshProfiles(self):
        try:
            names = list_profiles()
        except Exception:
            names = []
        self._widget.setProfiles(names, self._session.profile.name)

    def saveProfile(self):
        name = self._widget.askForProfileName()
        if not name:
            return
        self._session.profile.name = name
        try:
            path = save_profile(self._session.profile)
        except Exception as error:
            self._widget.setStatus(f'The target could not be saved: {type(error).__name__}: {error}')
            return
        self._refreshProfiles()
        self._widget.setStatus(f'Saved target "{name}" ({len(self._session.profile.answers)} answers) to {path}')

    def loadProfile(self, name):
        if not name or name == '(new)':
            profile = TargetProfile(name='unsaved', settings=self._proposerSettings())
        else:
            try:
                profile = load_profile(name)
            except Exception as error:
                self._widget.setStatus(f'Target "{name}" could not be loaded: {error}')
                return
        running = self._worker is not None
        if running:
            self.setEnabled(False)
        learner = self._session.learner_kind
        self._session = AutoRoiSession(profile=profile, learner=learner,
                                       questions_per_frame=1 if self._widget.askCheck.isChecked() else 0)
        # The new session numbers its proposals afresh: accepted ROIs stay, but
        # no longer answer to proposal ids, and the old session's results are dropped.
        self._generation += 1
        self._roiOfTrack = {}
        self._widget.setSettings(profile.settings.to_dict())
        self._widget.setAutoAcceptAvailable(False)
        self._session.set_auto_accept(False)
        if running:
            self.setEnabled(True)
        self._showLearned(f'Loaded target "{profile.name}"' if profile.answers else None)

    # -- advisor --------------------------------------------------------------------------

    def _advisorToggled(self, on):
        self._advisor = bool(on)
        self._signals = []
        self._showAdvice()

    def _noise(self):
        """ The camera calibration entered in the panel (gain, offset). """
        settings = self._widget.advisorSettings()
        gain, offset = settings['gain'], settings['offset']
        return DetectorNoise(gain_e_per_adu=gain, offset_adu=offset, calibrated=(gain, offset) != (1.0, 0.0))

    def _ring(self, roi):
        """ Pixel indices of the ROI and of an empty ring around it (about
        one ROI radius wide, other ROIs excluded), computed once per ROI set
        version on the ROI's neighbourhood only. """
        from scipy import ndimage as ndi

        key = (roi, self._rois.version)
        if key in self._rings:
            return self._rings[key]
        rows, cols = np.nonzero(self._rois.labels == roi)
        if rows.size == 0:
            return None
        width = max(3, int(max(np.ptp(rows), np.ptp(cols)) // 2))
        margin = width + 3
        r0, c0 = max(rows.min() - margin, 0), max(cols.min() - margin, 0)
        r1 = min(rows.max() + margin + 1, self._rois.shape[0])
        c1 = min(cols.max() + margin + 1, self._rois.shape[1])
        labels = self._rois.labels[r0:r1, c0:c1]
        mask = labels == roi
        ring = ndi.binary_dilation(mask, iterations=width) & ~ndi.binary_dilation(mask, iterations=2) & (labels == 0)
        inside = np.nonzero(mask)
        outside = np.nonzero(ring)
        found = ((inside[0] + r0, inside[1] + c0), (outside[0] + r0, outside[1] + c0))
        self._rings = {k: v for k, v in self._rings.items() if k[1] == self._rois.version}
        self._rings[key] = found
        return found

    def _pixels(self, roi, result):
        """ The ROI's pixels and its ring's in the frame ``result`` was made
        on (the ring without the proposals of that frame). """
        frame = getattr(result, 'frame', None)
        if frame is None or self._rois is None or frame.shape != self._rois.shape:
            return None
        found = self._ring(roi)
        if found is None:
            return None
        inside, (rr, cc) = found
        keep = np.ones(rr.size, dtype=bool)
        for view in result.proposals:
            r0, c0, r1, c1 = view.box
            keep &= ~((rr >= r0) & (rr < r1) & (cc >= c0) & (cc < c1))
        if keep.sum() < 10:
            return None
        return frame[inside], frame[rr[keep], cc[keep]]

    def _trackSignal(self, result):
        """ The advised ROI's signal over time (for the bleaching fit). """
        if self._advised is None:
            return
        pixels = self._pixels(self._advised, result)
        if pixels is not None:
            noise = self._noise()
            signal = (float(pixels[0].mean()) - float(pixels[1].mean())) * noise.gain_e_per_adu
            self._signals.append((float(result.timestamp), signal))

    def _exposureSeconds(self):
        from imswitch.imcontrol.model.smartpipeline.live_source import exposure_seconds

        try:
            return exposure_seconds(self._master.detectorsManager[self._camera])
        except Exception:
            return None

    def _showAdvice(self):
        if not self._advisor:
            return
        roi, result = self._advised, self._lastResult
        pixels = self._pixels(roi, result) if (roi is not None and result is not None) else None
        if pixels is None:
            self._widget.setAdvice('Accept a ROI (with live frames running) to see its SNR.')
            return
        settings = self._widget.advisorSettings()
        noise = self._noise()
        if not noise.calibrated:
            inside, ring = pixels
            spread = float(np.std(ring, ddof=1))
            snr = (float(inside.mean()) - float(ring.mean())) * np.sqrt(inside.size) / spread if spread > 0 else 0.0
            self._widget.setAdvice(
                f'ROI {roi}: SNR about {snr:.1f} (from the spread of the empty ring around it).\n'
                'Enter the camera\'s gain and offset to get how much longer to expose, how many frames to '
                'average, and the bleaching budget: without them the shot noise cannot be told from the read '
                'noise, and the factors would be guesses.')
            return
        try:
            estimate = estimate_snr(*pixels, noise)
        except ValueError as error:
            self._widget.setAdvice(f'ROI {roi}: {error}')
            return
        lines = [f'ROI {roi} (the last accepted)'] + [s.text for s in suggest(estimate, settings['target_snr'])]
        lines.append(self._budgetText(estimate, settings))
        self._widget.setAdvice('\n'.join(lines))

    def _budgetText(self, estimate, settings):
        if len(self._signals) < _BLEACH_FRAMES:
            return f'Bleaching budget after {_BLEACH_FRAMES} measured frames of this ROI ({len(self._signals)} so far).'
        times = np.array([t for t, _ in self._signals])
        signals = np.array([v for _, v in self._signals])
        # Live view lights the sample continuously: the light received is the
        # time since the first measurement (seconds), whatever frames were skipped.
        fit = fit_bleaching(signals, np.ones(signals.size), light_before=times - times[0])
        if fit is None:
            return f'No bleaching seen over {len(self._signals)} measured frames.'
        exposure = self._exposureSeconds()
        if not exposure:
            return (f'Signal falls to 1/e after about {fit.dose_per_e_fold:.0f} s of this illumination '
                    '(camera exposure unknown, so no frame count).')
        frames_fit = type(fit)(dose_per_e_fold=fit.dose_per_e_fold / exposure, frames_used=fit.frames_used)
        plan = plan_budget(estimate, frames_fit, settings['frames'], target_snr=settings['target_snr'],
                           cap=settings['cap'])
        return (plan.text(settings['target_snr']) + f' Assumes the sample was lit continuously during Live and '
                f'{1e3 * exposure:.0f} ms of the same light per time-lapse frame. A plan only: the panel changes '
                'nothing.')

    # -- closing --------------------------------------------------------------------------

    def closeEvent(self):
        if self._worker is not None:
            self._worker.stop()
            self._worker = None
        try:
            self._widget.detachOverlay()
        except Exception:
            pass
        return super().closeEvent()
