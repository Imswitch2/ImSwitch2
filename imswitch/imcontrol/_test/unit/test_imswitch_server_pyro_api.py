"""The Pyro side of ImSwitchServer exposes the API functions."""
from types import SimpleNamespace

import Pyro5.server

from imswitch.imcommon.model import APIExport, generateAPI
from imswitch.imcontrol.controller.server.ImSwitchServer import ImSwitchServer


class _Ctl:
    @APIExport()
    def getLaserNames(self) -> list:
        return ['488']

    @APIExport()
    def getPositionerNames(self) -> list:
        return ['X']


def test_pyro_clients_can_call_the_api_functions(qtbot):
    info = SimpleNamespace(pyroServerInfo=SimpleNamespace(
        name='ImSwitchServer', host='127.0.0.1', port=54333))
    server = ImSwitchServer(generateAPI([_Ctl()]), info)

    server.createAPI()

    exposed = Pyro5.server._get_exposed_members(server, only_exposed=True)
    assert {'getLaserNames', 'getPositionerNames'} <= exposed['methods']
    assert server.getLaserNames() == ["488"]


def test_the_rest_routes_are_built_for_exports_fastapi_cannot_describe(qtbot):
    # FastAPI turned each export's return annotation into a response model and
    # raised on np.ndarray and the like (snapImage, getLiveFrame, ...), which
    # ended the server thread before either server started.
    from typing import Optional

    import numpy as np

    class _Frames:
        @APIExport()
        def snapFrame(self, name: str = 'cam') -> Optional[np.ndarray]:
            return None

        @APIExport()
        def frameSignals(self) -> SimpleNamespace:
            return SimpleNamespace()

    info = SimpleNamespace(pyroServerInfo=SimpleNamespace(
        name='ImSwitchServer', host='127.0.0.1', port=54334))
    server = ImSwitchServer(generateAPI([_Frames()]), info)

    server.createAPI()

    from imswitch.imcontrol.controller.server.ImSwitchServer import app
    served = {route.path.rsplit('/', 1)[-1] for route in app.routes}
    assert {'snapFrame', 'frameSignals'} <= served


def test_a_rest_call_does_not_run_on_the_servers_event_loop(qtbot):
    # As coroutines the handlers ran one at a time on the single event loop:
    # a long call kept every other client waiting, a laser-off included.
    import inspect

    class _Slow:
        @APIExport()
        def recordForAWhile(self) -> list:
            return []

    info = SimpleNamespace(pyroServerInfo=SimpleNamespace(
        name='ImSwitchServer', host='127.0.0.1', port=54335))
    ImSwitchServer(generateAPI([_Slow()]), info).createAPI()

    from imswitch.imcontrol.controller.server.ImSwitchServer import app
    endpoints = [route.endpoint for route in app.routes
                 if route.path.endswith('/recordForAWhile')]
    assert endpoints and not any(inspect.iscoroutinefunction(e) for e in endpoints)
