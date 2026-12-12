"""Show each pattern's name next to its enable checkbox in the slmcore panel.

slmcore 0.2.0 titles a pattern row through its ``active`` checkbox, but every
later render of that field puts the generic label "Active" back, so top hat,
vortex and the others cannot be told apart. Giving the field an explicit label
makes the name survive the renders. This reaches into slmcore's Qt internals,
so it degrades to the stock view if they change; drop it once slmcore labels
the rows itself.
"""
from __future__ import annotations

from dataclasses import replace

from imswitch.imcommon.model import initLogger

_logger = initLogger('slm_pattern_names')


def install_named_pattern_views() -> bool:
    """Register a patterns view that keeps pattern names; True if installed."""
    try:
        from slmcore.core.engine.parameters.spec import make_display_name
        from slmcore.core.engine.section.components import PatternsState
        from slmcore.qt.sections.group_factory import DEFAULT_GROUP_VIEW_FACTORY
        from slmcore.qt.sections.group_views import PatternsGroupView
    except ImportError as error:
        _logger.warning(f'SLM pattern names are not shown: {error}')
        return False

    if getattr(DEFAULT_GROUP_VIEW_FACTORY.view_type_for(PatternsState()),
               'shows_pattern_names', False):
        return True

    class NamedPatternsGroupView(PatternsGroupView):
        shows_pattern_names = True

        def _create_item_form(self, *, form_name, **kwargs):
            form = super()._create_item_form(form_name=form_name, **kwargs)
            try:
                field = form.field('active')
                field.definition = replace(
                    field.definition, label=make_display_name(form_name))
                field.refresh()
            except Exception:  # no checkbox for this row, or internals moved
                pass
            return form

    DEFAULT_GROUP_VIEW_FACTORY.register(PatternsState, NamedPatternsGroupView)
    return True
