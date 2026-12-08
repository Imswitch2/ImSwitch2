"""SLM managers name the SLM and the missing field when geometry is absent."""

from types import SimpleNamespace

import pytest

from imswitch.imcontrol.model.managers.slms.HamamatsuSLMdviManager import (
    HamamatsuSLMdviManager,
)
from imswitch.imcontrol.model.managers.slms.HamamatsuSLMusbManager import (
    HamamatsuSLMusbManager,
)


def _info(definition=None, **legacy):
    fields = dict(width=None, height=None, pixelSize=None, serial_number='SN1',
                  monitorIdx=None, managerProperties={'mockermode': True},
                  definition=definition or {})
    fields.update(legacy)
    return SimpleNamespace(**fields)


@pytest.fixture(params=[HamamatsuSLMdviManager, HamamatsuSLMusbManager])
def manager_class(request, qapp):
    return request.param


@pytest.mark.parametrize('missing, legacy', [
    ('width', dict(height=48, pixelSize=0.0125)),
    ('height', dict(width=64, pixelSize=0.0125)),
    ('pixel_size_um', dict(width=64, height=48)),
])
def test_missing_geometry_field_names_slm_and_field(manager_class, missing, legacy):
    with pytest.raises(ValueError) as error:
        manager_class(_info(**legacy), 'SLM7')

    assert 'SLM7' in str(error.value)
    assert f"'{missing}'" in str(error.value)


def test_invalid_geometry_value_names_slm_and_field(manager_class):
    info = _info(definition={'geometry': {'width': 'wide', 'height': 48, 'pixel_size_um': 1.0}})

    with pytest.raises(ValueError, match=r"SLM SLM7: geometry field 'width'"):
        manager_class(info, 'SLM7')


def test_definition_geometry_alone_is_enough(manager_class):
    info = _info(definition={'geometry': {'width': 64, 'height': 48, 'pixel_size_um': 12.5}})

    manager = manager_class(info, 'SLM7')

    assert (manager.width, manager.height, manager.pixel_size) == (64, 48, 12.5)
    manager.finalize()
