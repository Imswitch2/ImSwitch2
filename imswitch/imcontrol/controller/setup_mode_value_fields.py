"""Presentation helpers for opt-in, one-level compound Setup Mode values."""


def formatCompoundValue(value, editor, *, compact=False):
    """Use field labels/units without changing the saved mapping or its keys."""
    if not isinstance(value, dict):
        return '—'
    fields = {field['key']: field for field in editor.get('fields', [])}
    if compact:
        if editor.get('summary') == 'on_off' and all(isinstance(v, bool) for v in value.values()):
            count = sum(value.values())
            return f'{count} ON · {len(value) - count} OFF'
        noun = editor.get('countLabel', 'fields')
        return f'{len(value)} {noun}'
    parts = []
    for key, val in value.items():
        field = fields.get(key, {})
        if isinstance(val, bool):
            text = 'ON' if val else 'OFF'
        elif isinstance(val, (int, float)):
            text = f'{val}{field.get("unit", "")}'
        else:
            text = next((str(c.get('label', val)) for c in field.get('choices', [])
                         if c.get('value') == val), str(val))
        parts.append(f'{field.get("label", key)}: {text}')
    return ', '.join(parts) or '—'
