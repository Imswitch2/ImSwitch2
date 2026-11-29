"""Color theme for napari viewers hosted inside ImSwitch."""

from napari.utils.theme import available_themes, get_theme, register_theme


def midnightViewerTheme() -> str:
    """Register the instrument palette once per process and return its napari ID."""
    name = 'imswitch-midnight'
    if name not in available_themes():
        palette = get_theme('dark').model_dump()
        palette.update(
            id=name, label='ImSwitch² Midnight Porcelain', background='#0B1929',
            foreground='#11263B', primary='#253F59', secondary='#496680',
            highlight='#375B79', current='#375B79', text='#EEECE5', icon='#EEECE5',
            warning='#E8B8BF', error='#E596A9',
        )
        register_theme(name, palette, 'imswitch2')
    return name
