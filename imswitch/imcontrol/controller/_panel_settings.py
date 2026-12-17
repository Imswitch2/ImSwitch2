"""Remember a panel's plain settings across restarts.

A small adapter for the persistence registry (``WidgetStatePersistence``) for
panels whose settings are a handful of widget values and that start nothing:
the Tiling and Timelapse panels. It is not a controller, so it does not take
part in setup modes (those pick up every ``StatefulComponentMixin`` controller).
"""
from typing import Any, Callable, Dict


class PanelSettingsAdapter:
    """Saves and restores named values through getter/setter pairs.

    ``fields`` maps a key to ``(getter, setter)``. A key missing from a saved
    state, or whose setter raises, leaves that widget as it is; the rest are
    still restored.
    """

    stateSchemaVersion = 1
    legacyStateNames = ()

    def __init__(self, componentName: str,
                 fields: Dict[str, "tuple[Callable[[], Any], Callable[[Any], None]]"],
                 logger=None):
        self.componentName = componentName
        self._fields = fields
        self._logger = logger

    def getComponentState(self) -> dict:
        return {key: getter() for key, (getter, _setter) in self._fields.items()}

    def applyComponentState(self, state: dict, *, applyMode: Any = None) -> list:
        warnings = []
        for key, (_getter, setter) in self._fields.items():
            if key not in (state or {}):
                continue
            try:
                setter(state[key])
            except Exception as error:
                warnings.append(f'{self.componentName}: could not restore {key}: {error}')
                if self._logger is not None:
                    self._logger.debug(f'Could not restore {key}', exc_info=True)
        return warnings

    def describeComponentState(self, state: dict) -> list:
        return [f'  {key}: {value}' for key, value in (state or {}).items()]

    def getComponentStateHazards(self, state: dict, *, applyMode: Any = None,
                                 context: dict = None) -> list:
        return []
