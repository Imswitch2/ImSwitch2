"""Connects the point-cloud render controls to the reconstruction viewer.

The panel emits intent and the reconstruction viewer's own controller applies
it, so this controller never reaches across to another widget — it only
translates between the two, and keeps the panel in step with whichever result
is selected.
"""

from __future__ import annotations

import numpy as np

from imswitch.improcess.model.result import result_kind
from .basecontrollers import ImProcessWidgetController


class SmlmRenderController(ImProcessWidgetController):
    """Drives :class:`~imswitch.improcess.view.SmlmRenderWidget`."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._result = None
        #: The selected localization result, whether or not the embedded
        #: viewer can draw it; what "Open in napari-storm" sends.
        self._stormResult = None

        self._widget.sigSettingsChanged.connect(self._onSettingsChanged)
        self._widget.sigAppearanceChanged.connect(self._onAppearanceChanged)
        self._widget.sigOpenInNapariStormRequested.connect(self._onOpenInNapariStorm)
        self._commChannel.sigCurrentResultChanged.connect(self.setResult)
        self._commChannel.sigNapariStormAvailabilityChanged.connect(self._refreshNapariStormContext)
        suppression = getattr(self._commChannel, "sigPointCloudSuppressionChanged", None)
        if suppression is not None:
            suppression.connect(self._onPointCloudSuppressionChanged)

        # The panel is usually opened after a result is already selected, and
        # the signal above only reports *future* changes — seed from whatever
        # is selected now so the controls are live the moment it appears.
        try:
            selected = self._commChannel.getSelectedResults()
            self.setResult(selected[0][1] if selected else None)
        except Exception as exc:
            self._logger.debug("Could not seed render controls: %s", exc)

    def setResult(self, result) -> None:
        """Point the controls at ``result``, or disable them."""
        if result is None or result_kind(result) != "localization":
            self._result = None
            self._stormResult = None
            self._widget.setResultContext(available=False)
            self._widget.setNapariStormContext(
                available=False, reason="Select a localization result first."
            )
            return

        # Opening in napari-storm's own dock does not depend on the embedded
        # point-cloud viewer, so it is offered even when that one is off.
        self._stormResult = result
        self._refreshNapariStormContext()

        problem = self._viewerProblem(result)
        if problem:
            # Nothing would draw the change, so say why instead of offering
            # controls that do nothing.
            self._result = None
            self._widget.setResultContext(available=False, problem=problem)
            return

        self._result = result
        locs = getattr(result, "locs", None)
        self._widget.setResultContext(
            available=True,
            has_z=getattr(result, "dims", "2D") == "3D",
            has_uncertainty=self._hasUncertainty(locs),
            name=str(getattr(result, "name", "result")),
            count=len(result),
        )

    def _onPointCloudSuppressionChanged(self, result) -> None:
        """The held result moved into napari-storm's dock or came back."""
        held = getattr(self, "_stormResult", None)
        if held is not None and result is held:
            self.setResult(held)

    def _viewerProblem(self, result=None) -> str:
        """Why the point-cloud viewer cannot draw ``result``, or "" when it can."""
        try:
            if result is not None:
                try:
                    return self._commChannel.getPointCloudViewerProblem(result)
                except TypeError:
                    pass  # a channel that only answers for the viewer as a whole
            return self._commChannel.getPointCloudViewerProblem()
        except Exception as exc:
            self._logger.debug("Could not ask for the point-cloud viewer: %s", exc)
            return ""

    def _refreshNapariStormContext(self) -> None:
        """Enable or disable *Open in napari-storm* for the held result."""
        if getattr(self, "_stormResult", None) is None:
            self._widget.setNapariStormContext(
                available=False, reason="Select a localization result first."
            )
            return
        problem = self._napariStormProblem()
        self._widget.setNapariStormContext(available=not problem, reason=problem)

    def _napariStormProblem(self) -> str:
        """Why the result cannot be opened in napari-storm, or "" when it can."""
        getter = getattr(self._commChannel, "getNapariStormProblem", None)
        if not callable(getter):
            return "napari plugin endpoints are not available in this session."
        try:
            return str(getter() or "")
        except Exception as exc:
            self._logger.debug("Could not ask for napari-storm: %s", exc)
            return "napari plugin endpoints are not available in this session."

    def _onOpenInNapariStorm(self) -> None:
        result = getattr(self, "_stormResult", None)
        if result is None:
            return
        self._commChannel.sigOpenInNapariStormRequested.emit(result)

    @staticmethod
    def _hasUncertainty(locs) -> bool:
        """Whether variable-width mode has anything real to work from.

        Mirrors what the display declares to napari-storm: a width or a photon
        count that is actually populated, not merely a column that exists.
        """
        if locs is None or not len(locs):
            return False
        names = getattr(np.asarray(locs).dtype, "names", None) or ()
        for column in ("lp_x_nm", "sigma_x_nm", "photons"):
            if column in names and bool(np.any(locs[column] > 0)):
                return True
        return False

    def _onSettingsChanged(self, overrides, renderRange) -> None:
        if self._result is None:
            return
        self._commChannel.sigSmlmRenderSettingsChanged.emit(
            self._result, dict(overrides), dict(renderRange)
        )

    def _onAppearanceChanged(self, appearance) -> None:
        if self._result is None:
            return
        self._commChannel.sigSmlmRenderAppearanceChanged.emit(
            self._result, dict(appearance)
        )


__all__ = ["SmlmRenderController"]
