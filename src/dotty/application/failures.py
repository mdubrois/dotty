"""Tells why something failed, without the values that were rejected."""

from __future__ import annotations

# system imports
import traceback
from collections.abc import Iterator

# third-party imports
from pydantic import ValidationError

# local imports
from dotty.application.validation import describe_error
from dotty.domain.errors import DottyError

MAX_FRAMES = 50
"""Frames kept of each traceback: the last ones, nearest to the error."""
_CAUSE = "The above exception was the direct cause of the following exception:"
_CONTEXT = "During handling of the above exception, another exception occurred:"


def error_text(error: BaseException) -> str:
    """Return what to tell of an error, without the values it rejects."""
    if isinstance(error, ValidationError):
        return f"Invalid value: {describe_error(error)}"
    if isinstance(error, DottyError):
        return str(error)
    return f"{type(error).__name__}: {error}"


def traceback_text(error: BaseException) -> str:
    """Return the traceback of an error and of those that led to it.

    Unlike that of Python, it leaves out the values that a validation rejected.
    """
    return "\n\n".join(_blocks(error, set()))


def _blocks(error: BaseException, seen: set[int]) -> Iterator[str]:
    if id(error) in seen:
        return
    seen.add(id(error))
    cause = error.__cause__
    before = cause or (None if error.__suppress_context__ else error.__context__)
    if before is not None and id(before) not in seen:
        yield from _blocks(before, seen)
        yield _CAUSE if cause else _CONTEXT
    frames = "".join(traceback.format_tb(error.__traceback__, limit=-MAX_FRAMES))
    text = describe_error(error) if isinstance(error, ValidationError) else str(error)
    lines = [f"{type(error).__name__}: {text}", *getattr(error, "__notes__", ())]
    yield "\n".join([f"Traceback (most recent call last):\n{frames.rstrip()}", *lines])
    if isinstance(error, BaseExceptionGroup):
        for inner in error.exceptions:
            yield from _blocks(inner, seen)
