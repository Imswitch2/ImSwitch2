"""A Labels or Points layer has no contrast to remember: watching it must not
log the "no contrast_limits event" warning that is meant for image layers."""
import logging
from types import SimpleNamespace

from imswitch.improcess.view.ReconstructionView import ReconstructionView


def _view(caplog):
    view = ReconstructionView.__new__(ReconstructionView)
    view._logger = logging.getLogger('watch-levels')
    return view


def test_a_layer_without_contrast_is_watched_silently(caplog):
    view = _view(caplog)
    with caplog.at_level(logging.WARNING, logger='watch-levels'):
        view._watchLevels(SimpleNamespace(name='labels', events=SimpleNamespace()))
    assert caplog.text == ''


def test_an_image_layer_whose_event_is_missing_still_warns(caplog):
    view = _view(caplog)
    layer = SimpleNamespace(name='image', contrast_limits=(0, 1), events=SimpleNamespace())
    with caplog.at_level(logging.WARNING, logger='watch-levels'):
        view._watchLevels(layer)
    assert 'no contrast_limits event' in caplog.text
