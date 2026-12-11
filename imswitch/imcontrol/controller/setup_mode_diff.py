"""Small, presentation-only fallback for setup-mode updates.

Controllers own their human-readable previews.  If those intentionally omit a
changed field, show its actual stored-state path rather than a vague message.
This helper never modifies state or inspects hardware.
"""


def describe_state_changes(before, after, *, limit=12, prefix=""):
    """Describe differences between JSON-serializable saved state payloads.

    Bound the number and length of lines to keep the Update dialog usable even
    for large component snapshots.  Missing fields are shown explicitly.
    """
    lines = []
    omitted = 0
    missing = object()

    def display(value):
        if value is missing:
            return "(absent)"
        text = repr(value)
        return text if len(text) <= 95 else text[:92] + "..."

    def append(path, old, new):
        nonlocal omitted
        if len(lines) >= limit:
            omitted += 1
            return
        lines.append(f"{path or 'State'}: {display(old)} → {display(new)}")

    def walk(old, new, path):
        if old == new:
            return
        if isinstance(old, dict) and isinstance(new, dict):
            for key in sorted(old.keys() | new.keys(), key=str):
                key_path = f"{path}.{key}" if path else str(key)
                walk(old.get(key, missing), new.get(key, missing), key_path)
        elif isinstance(old, list) and isinstance(new, list):
            if len(old) != len(new):
                append(f"{path} length", len(old), len(new))
            for index in range(max(len(old), len(new))):
                walk(
                    old[index] if index < len(old) else missing,
                    new[index] if index < len(new) else missing,
                    f"{path}[{index}]",
                )
        else:
            append(path, old, new)

    walk(before, after, prefix)
    if omitted:
        lines.append(f"... and {omitted} additional changed field(s)")
    return lines
