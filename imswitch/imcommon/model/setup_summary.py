"""Short, display-only description of the setup loaded for a viewer."""

from textwrap import shorten


def viewerSetupSummary(filename, setup):
    """Return the selected filename and a few readable lines from the loaded setup."""
    lines = []
    extra = getattr(setup, '_catchAll', None) or {}
    description = extra.get('// description') or extra.get('description')
    if isinstance(description, str) and description.strip():
        lines.append(shorten(description.partition('. ')[0].rstrip('.') + '.', width=125, placeholder='…'))

    processing = extra.get('processing')
    processing = processing if isinstance(processing, dict) else {}
    for label, names in (
        ('Detectors', getattr(setup, 'detectors', None)),
        ('Lasers', getattr(setup, 'lasers', None)),
        ('Positioners', getattr(setup, 'positioners', None)),
        ('Reconstructors', processing.get('reconstructors')),
        ('Processors', processing.get('processors')),
    ):
        if isinstance(names, (dict, list)):
            items = [name for name in names if isinstance(name, str) and name.strip()]
            if items:
                display = ', '.join(items[:3])
                if len(items) > 3:
                    display += f' (+{len(items) - 3})'
                lines.append(f'{label}  ·  {display}')
    other = []
    for field, label in (('rotators', 'rotators'), ('flipMirrors', 'flip mirrors'),
                         ('slms', 'SLMs'), ('instruments', 'instruments'),
                         ('scanEngines', 'scan engines')):
        devices = getattr(setup, field, None)
        if devices:
            other.append(f'{label} ({len(devices)})')
    if other:
        lines.append('Hardware  ·  ' + ', '.join(other))
    return filename or 'In-memory setup', '\n'.join(lines)
