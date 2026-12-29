"""Errors the request handler turns into user-facing messages."""


class InputError(ValueError):
    pass


class SourceError(RuntimeError):
    pass


class HarnessError(RuntimeError):
    pass
