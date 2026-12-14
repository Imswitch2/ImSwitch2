"""Closing the controllers: which of them the hardware shutdown waits for."""
from imswitch.imcommon.controller.basecontrollers import WidgetControllerFactory


def _factoryWith(*controllers):
    import weakref
    factory = WidgetControllerFactory(moduleCommChannel=None)
    factory._WidgetControllerFactory__createdControllers.extend(
        weakref.ref(controller) for controller in controllers)
    return factory


class _Raises:
    def closeEvent(self):
        raise RuntimeError('panel could not tidy up')


class _RaisesWhileBusy(_Raises):
    def shutdownComplete(self):
        return False


class _Closes:
    closed = False

    def closeEvent(self):
        self.closed = True


def test_a_controller_that_raises_while_closing_does_not_hold_up_the_hardware_shutdown():
    # It stayed "pending" for good: the close froze for the whole timeout and
    # then no device was finalized.
    bad, good = _Raises(), _Closes()
    assert _factoryWith(bad, good).closeAllCreatedControllers(waitTimeoutS=5.0) is True
    assert good.closed


def test_a_controller_that_raises_with_work_still_running_is_waited_for():
    busy = _RaisesWhileBusy()
    assert _factoryWith(busy).closeAllCreatedControllers(waitTimeoutS=0.2) is False
