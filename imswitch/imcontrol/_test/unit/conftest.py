"""Fixtures for the ImControl unit tests."""
import pytest


@pytest.fixture(autouse=True)
def _scan_coordinators_made_by_a_test_end_with_it(monkeypatch):
    """Hand back the gate tickets of every coordinator a test arms and abandons.

    Many tests arm a ``ScanExecutionCoordinator`` (or reserve a run on one) and
    stop at the assertion, with the iteration still in flight. That is fine for
    the coordinator, but the run's and iteration's tickets sit in the
    process-wide acquisition gate, and the root conftest fails the test that
    leaves them. They are released here, directly: the test's fake detectors
    and NI-DAQ are not asked to finish anything.
    """
    from imswitch.imcontrol.model.managers import _scan_execution as se

    made = []
    original = se.ScanExecutionCoordinator.__init__

    def recording_init(self, *args, **kwargs):
        original(self, *args, **kwargs)
        made.append(self)   # strong: the test's own reference is gone by teardown

    monkeypatch.setattr(se.ScanExecutionCoordinator, '__init__', recording_init)
    yield
    for coordinator in made:
        for token in (getattr(coordinator, '_activeToken', None),
                      getattr(coordinator, '_activeRunToken', None)):
            if token is not None:
                se._releaseScanTickets(token)
