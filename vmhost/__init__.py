"""Run Linux-only Dot Sandbox features in a local Linux VM from macOS or Windows."""


class VMError(ValueError):
    """A refusal with a fixed code and a message the owner can act on."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
