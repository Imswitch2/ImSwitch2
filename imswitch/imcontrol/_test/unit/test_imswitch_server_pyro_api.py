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
