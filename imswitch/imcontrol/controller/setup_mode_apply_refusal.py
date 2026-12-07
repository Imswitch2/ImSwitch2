"""Explicit restoration refusal compatible with native list[str] callers."""


class ComponentStateRefusal(str):
    """A saved operation was not established, not just a recoverable warning.

    Native state loaders continue to log/display it as a string. Setup Mode
    application promotes it to a structured component failure.
    """

    def __new__(cls, message, *, device='', operation='', code=None):
        refusal = super().__new__(cls, message)
        refusal.device = device
        refusal.operation = operation
        refusal.code = code
        return refusal

    def suppressionKey(self, component):
        # Only explicitly classified conditions may ignore changing details.
        return (component, self.device, self.operation,
                self.code or str(self))
