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


def test_rest_user_errors_are_400_with_a_message_and_openapi_lists_the_rest(qtbot):
    # An unknown name or a bad value was a bare "500 Internal Server Error"
    # that said nothing; and one export with a callable parameter
    # (measureLaserPowerLut's progress callback) made /openapi.json fail.
    from typing import Callable, Optional

    from fastapi.testclient import TestClient

    class _Errs:
        @APIExport()
        def getThing(self, name: str) -> str:
            raise ValueError(f"no thing called {name!r}")

        @APIExport()
        def lookThing(self, name: str) -> str:
            raise KeyError(name)

        @APIExport()
        def breakThing(self) -> str:
            raise RuntimeError("device went away")

        @APIExport()
        def withCallback(self, progress: Optional[Callable] = None) -> str:
            return 'ok'

    info = SimpleNamespace(pyroServerInfo=SimpleNamespace(
        name='ImSwitchServer', host='127.0.0.1', port=54336))
    ImSwitchServer(generateAPI([_Errs()]), info).createAPI()

    from imswitch.imcontrol.controller.server.ImSwitchServer import app
    client = TestClient(app, raise_server_exceptions=False)
    prefix = '/' + _Errs.__module__.split('.')[-1]

    r = client.get(f'{prefix}/getThing', params={'name': 'x'})
    assert r.status_code == 400 and "no thing called 'x'" in r.json()['detail']
    r = client.get(f'{prefix}/lookThing', params={'name': 'x'})
    assert r.status_code == 400 and 'x' in r.json()['detail']
    r = client.get(f'{prefix}/breakThing')
    assert r.status_code == 500 and r.json()['detail'] == 'device went away'
    assert client.get(f'{prefix}/withCallback').json() == 'ok'

    spec = client.get('/openapi.json')
    assert spec.status_code == 200
    assert f'{prefix}/getThing' in spec.json()['paths']
    assert client.get('/').status_code == 404


def test_rest_results_that_json_cannot_carry_are_converted_or_refused(qtbot):
    # getLiveFrame (an array), a getter that returns NaN and a call that
    # returns a handle object all ended as a bare, unlogged 500.
    import numpy as np
    from fastapi.testclient import TestClient

    class _Odd:
        @APIExport()
        def frame(self) -> np.ndarray:
            return np.arange(4, dtype=np.uint16).reshape(2, 2)

        @APIExport()
        def reading(self) -> dict:
            return {'power': float('nan'), 'n': np.int64(3)}

        @APIExport()
        def handle(self) -> object:
            return object()

    info = SimpleNamespace(pyroServerInfo=SimpleNamespace(
        name='ImSwitchServer', host='127.0.0.1', port=54337))
    ImSwitchServer(generateAPI([_Odd()]), info).createAPI()

    from imswitch.imcontrol.controller.server.ImSwitchServer import app
    client = TestClient(app, raise_server_exceptions=False)
    prefix = '/' + _Odd.__module__.split('.')[-1]
    assert client.get(f'{prefix}/frame').json() == [[0, 1], [2, 3]]
    assert client.get(f'{prefix}/reading').json() == {'power': None, 'n': 3}
    r = client.get(f'{prefix}/handle')
    assert r.status_code == 501 and 'cannot be sent over REST' in r.json()['detail']
