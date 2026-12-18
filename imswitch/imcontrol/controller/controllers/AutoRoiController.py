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
        self._camera = None
        self._rois = None                 # RoiSet of the accepted proposals
        self._roiOfTrack = {}             # proposal id -> ROI id
        self._lastFrame = None
        self._lastResult = None
        self._shownFrames = 0            # results drawn (tests wait on it)
        self._advisor = False
        self._signals = {}                # ROI id -> [signal per frame] for the bleaching fit
        self._advised = None              # the ROI id the advice is about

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
        w.sigAutoAcceptToggled.connect(self._session.set_auto_accept)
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
                                object_size_px=values['object_size_px'])

    def _settingsChanged(self):
        try:
            self._session.set_settings(self._proposerSettings())
        except ValueError as error:
            self._widget.setStatus(f'Settings not used: {error}')

    def _cameraChanged(self, name):
        self._camera = name or None
        self._session.reset_tracks()
        self._lastFrame = None
        self._widget.hideProposals()

    # -- the stream -----------------------------------------------------------------------

    def setEnabled(self, enabled):
        """ Start or stop proposing on the chosen camera's live frames. """
        if enabled and self._worker is None:
            self._worker = LatestFrameWorker(self._session.process, self._delivered, self._failed)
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
        self._lastFrame = array
        self._worker.offer(array)

    def _delivered(self, result):
        self._invokeOnControllerThreadIfNeeded(lambda: self._show(result))

    def _failed(self, error):
        self.__logger.warning(f'Auto ROI: a frame could not be processed: {error}')
        self._invokeOnControllerThreadIfNeeded(
            lambda: self._widget.setStatus(f'A frame could not be processed: {type(error).__name__}: {error}'))

    def _show(self, result):
        if self._worker is None:
            return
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
            self._trackSignals()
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
            self._signals = {}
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
            self._advised = roi
        self._showRois()

    def _removeRoi(self, proposalId):
        roi = self._roiOfTrack.pop(proposalId, None)
        if roi is not None and self._rois is not None:
            self._rois.remove([roi])
            self._signals.pop(roi, None)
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
        self._roiOfTrack, self._signals, self._advised = {}, {}, None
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
        self._widget.setAutoAcceptAvailable(False)
        if running:
            self.setEnabled(True)
        self._showLearned(f'Loaded target "{profile.name}"' if profile.answers else None)

    # -- advisor --------------------------------------------------------------------------

    def _advisorToggled(self, on):
        self._advisor = bool(on)
        self._signals = {}
        self._showAdvice()

    def _noise(self):
        """ The camera calibration entered in the panel (gain, offset); with
        gain 1 and offset 0 the SNR is relative, and the advice says so. """
        settings = self._widget.advisorSettings()
        gain, offset = settings['gain'], settings['offset']
        return DetectorNoise(gain_e_per_adu=gain, offset_adu=offset, calibrated=(gain, offset) != (1.0, 0.0))

    def _roiAndPatch(self, roi):
        """ The ROI's pixels and an empty patch around it (a ring two ROI
        widths wide, other ROIs and proposals excluded). """
        from scipy import ndimage as ndi

        frame = self._lastFrame
        if frame is None or self._rois is None or frame.shape != self._rois.shape:
            return None
        mask = self._rois.labels == roi
        if not mask.any():
            return None
        rows, cols = np.nonzero(mask)
        width = max(3, int(max(np.ptp(rows), np.ptp(cols)) // 2))
        ring = ndi.binary_dilation(mask, iterations=width) & ~ndi.binary_dilation(mask, iterations=2)
        ring &= self._rois.labels == 0
        if self._lastResult is not None:
            for view in self._lastResult.proposals:
                r0, c0, r1, c1 = (int(round(v)) for v in view.box)
                ring[max(r0, 0):r1, max(c0, 0):c1] = False
        if ring.sum() < 10:
            return None
        return frame[mask], frame[ring]

    def _trackSignals(self):
        if self._rois is None:
            return
        for roi in self._rois.ids():
            pixels = self._roiAndPatch(roi)
            if pixels is not None:
                self._signals.setdefault(roi, []).append(float(pixels[0].mean() - pixels[1].mean()))

    def _showAdvice(self):
        if not self._advisor:
            return
        roi = self._advised
        pixels = self._roiAndPatch(roi) if roi is not None else None
        if pixels is None:
            self._widget.setAdvice('Accept a ROI (with live frames running) to see its SNR.')
            return
        settings = self._widget.advisorSettings()
        noise = self._noise()
        try:
            estimate = estimate_snr(*pixels, noise)
        except ValueError as error:
            self._widget.setAdvice(f'ROI {roi}: {error}')
            return
        lines = [f'ROI {roi}' + ('' if noise.calibrated else ' (camera gain and offset not entered: the SNR is '
                                               'relative, the factors are rough)')]
        lines += [s.text for s in suggest(estimate, settings['target_snr'])]
        series = self._signals.get(roi, [])
        if len(series) >= _BLEACH_FRAMES:
            fit = fit_bleaching(series, np.ones(len(series)))
            if fit is None:
                lines.append(f'No bleaching seen over the last {len(series)} frames.')
            else:
                plan = plan_budget(estimate, fit, settings['frames'], target_snr=settings['target_snr'],
                                   cap=settings['cap'])
                lines.append(plan.text(settings['target_snr']) + ' (the panel changes nothing: this is a plan)')
        else:
            lines.append(f'Bleaching budget after {_BLEACH_FRAMES} frames of this ROI ({len(series)} so far).')
        self._widget.setAdvice('\n'.join(lines))

    # -- closing --------------------------------------------------------------------------

    def closeEvent(self):
        if self._worker is not None:
            self._worker.stop()
            self._worker = None
        return super().closeEvent()
