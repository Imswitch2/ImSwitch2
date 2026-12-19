from imswitch.imcommon.model import initLogger


class MockThorlabsMFFManager:
    """Mock flip mirror manager."""

    def __init__(self, deviceInfo, name, **lowLevelManagers):
        self.__logger = initLogger(self, instanceName=name)
        self.name = name
        self.deviceInfo = deviceInfo
        self._state = 0
        self._connected = True
        self._last_error = None

        if deviceInfo.initialState is not None:
            self._state = int(deviceInfo.initialState)

        self.state_names = self._normalize_state_names(deviceInfo.stateNames)

        self.__logger.info(f"{self.name}: using mock ThorlabsMFF")

    def _normalize_state_names(self, state_names):
        default = {0: "0", 1: "1"}

        if not state_names:
            return default

        return {
            0: str(state_names.get("0", state_names.get(0, "0"))),
            1: str(state_names.get("1", state_names.get(1, "1"))),
        }

    def get_state_names(self):
        return dict(self.state_names)

    def is_connected(self):
        return self._connected

    def get_last_error(self):
        return self._last_error

    def move_to(self, state):
        state = int(state)
        if state not in (0, 1):
            raise ValueError("Flip mirror state must be 0 or 1")
        self._state = state

    def get_state(self):
        return self._state

    def close(self):
        self._connected = False

    def finalize(self):
        self.close()


# MultiManager imports modules and classes by the configured managerName. Keep
# source-branch managerNames loadable while canonical class names follow the
# project-wide manager naming convention.
MockThorlabsMFF = MockThorlabsMFFManager
ThorlabsMFF_mock = MockThorlabsMFFManager
