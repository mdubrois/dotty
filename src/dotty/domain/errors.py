"""Exception hierarchy. Every error derives from ``DottyError``."""

from __future__ import annotations

# system imports
from collections.abc import Iterable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # local imports
    from dotty.domain.usage import TokenUsage


class DottyError(Exception):
    """Base class of every error raised by Dotty."""


class GraphValidationError(DottyError):
    """A graph description is invalid. Holds every problem found."""

    def __init__(self, errors: Iterable[str]) -> None:
        """Create the error.

        :param errors: One message per problem, each with its node path.
        """
        self.errors = list(errors)
        super().__init__("Invalid graph:\n- " + "\n- ".join(self.errors))


class EdgeError(DottyError):
    """Two ports cannot be connected."""


class DynamicVariableError(DottyError):
    """A dynamic variable is malformed or names something unknown."""


class SerializationError(DottyError):
    """Something cannot be written in a graph file."""


class RegistrationError(DottyError):
    """A node type or port type cannot be registered."""


class LibraryError(DottyError):
    """A node library cannot be loaded."""


class ConformError(DottyError):
    """A stored description cannot be upgraded."""


class NotFoundError(DottyError):
    """A node, run, record or file does not exist."""


class CookLockedError(DottyError):
    """Another run is using the cook graph."""


class LeaseLostError(CookLockedError):
    """Another run took the cook graph over, or it was deleted."""


class CookChangedError(DottyError):
    """The cook graph was changed elsewhere since it was read."""


class StoreError(DottyError):
    """The database of the cook graphs failed. Never quotes what was sent."""


class EncryptionError(DottyError):
    """Cook data cannot be encrypted, or cannot be decrypted."""


class GraphLockedError(DottyError):
    """The graph cannot be changed now."""


class SchedulerNotAvailableError(DottyError):
    """The requested scheduler does not exist in this version."""


class NodeCookError(DottyError):
    """The code of a node failed."""


class NodeTimeoutError(NodeCookError):
    """A node took longer than its ``timeout_seconds``."""


class NotStartedError(NodeCookError):
    """The program of a node was not started, so it did nothing."""


class UncertainOutcomeError(NodeCookError):
    """An unsafe action may have happened, and its result is unknown."""


class ContextOverflowError(NodeCookError):
    """The messages do not fit in the context window of the model."""


class ProviderError(NodeCookError):
    """A model provider failed. ``usage`` is what was consumed anyway."""

    def __init__(self, message: str, usage: TokenUsage | None = None) -> None:
        """Create the error.

        :param message: What happened and what to do.
        :param usage: Tokens consumed before the failure, if any.
        """
        super().__init__(message)
        self.usage = usage


class ToolTransportError(NodeCookError):
    """A tool server failed. ``acted`` is False if no tool was called."""

    def __init__(self, message: str, *, acted: bool = True) -> None:
        """Create the error.

        :param message: What happened and what to do.
        :param acted: Whether the tool may have done what was asked.
        """
        super().__init__(message)
        self.acted = acted


class WebError(NodeCookError):
    """A web request failed. ``acted`` is False if the server did nothing."""

    def __init__(self, message: str, *, acted: bool = True) -> None:
        """Create the error.

        :param message: What happened and what to do.
        :param acted: Whether the server may have done what was asked.
        """
        super().__init__(message)
        self.acted = acted


def error_by_name(name: str, message: str) -> DottyError:
    """Rebuild an error received from another process.

    :param name: Class name of the original error.
    :param message: Its message.
    :returns: An error of the same class, or a ``NodeCookError``.
    """
    known = {
        cls.__name__: cls
        for cls in (
            NodeCookError,
            NodeTimeoutError,
            ContextOverflowError,
            ProviderError,
            ToolTransportError,
            WebError,
            DynamicVariableError,
        )
    }
    if name in known:
        return known[name](message)
    return NodeCookError(f"{name}: {message}" if name else message)
