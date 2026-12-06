"""Explicit restoration refusal compatible with native list[str] callers."""


class ComponentStateRefusal(str):
    """A saved operation was not established, not just a recoverable warning.

    Native state loaders continue to log/display it as a string. Setup Mode
    application promotes it to a structured component failure.
    """
