"""Composition root: the only place that wires adapters."""

from __future__ import annotations

# system imports
import os
from collections.abc import Callable, Mapping, Sequence
from functools import lru_cache
from pathlib import Path

# local imports
from dotty.adapters.outbound.cook_repository import FileCookRepository
from dotty.adapters.outbound.environment import OsEnvironment
from dotty.adapters.outbound.httpx_client import HttpxClient
from dotty.adapters.outbound.library_loader import FolderLibrarySource, python_node_type
from dotty.adapters.outbound.local_files import LocalFiles
from dotty.adapters.outbound.mcp_client import ToolConnections
from dotty.adapters.outbound.openrouter import OpenRouter
from dotty.adapters.outbound.schedulers.in_process import InProcessScheduler
from dotty.adapters.outbound.schedulers.out_of_process import OutOfProcessScheduler
from dotty.adapters.outbound.system_clock import SystemClock
from dotty.adapters.outbound.token_counter import LengthTokenCounter
from dotty.adapters.outbound.value_store import DEFAULT_INLINE_LIMIT
from dotty.application.ports.adapters import Adapters
from dotty.application.ports.clock import Clock
from dotty.application.ports.environment import Environment
from dotty.application.ports.tool_client import ToolClient
from dotty.application.registry import Registry
from dotty.application.run_service import RunService
from dotty.domain.errors import DottyError
from dotty.domain.node import Node

LIBRARY_PATH_VARIABLE = "DOTTY_LIBRARY_PATH"
INLINE_LIMIT_VARIABLE = "DOTTY_INLINE_LIMIT"
STORES = ("sqlite", "filesystem")


def make_registry(
    library_folders: Sequence[str | Path],
    node_types: Mapping[str, Sequence[type[Node]]] | None = None,
) -> Registry:
    """Load the built-in library and others.

    :param library_folders: Library folders, in order.
    :param node_types: Classes to add, by namespace.
    :raises LibraryError: If a library is invalid.
    """
    registry = Registry(FolderLibrarySource(library_folders).load())
    for namespace, classes in (node_types or {}).items():
        if namespace == "builtin":
            raise DottyError("The builtin library cannot be changed.")
        for cls in classes:
            registry.add(python_node_type(cls, namespace))
    return registry


def library_path(environment: Environment) -> tuple[str, ...]:
    """Return the folders listed in ``DOTTY_LIBRARY_PATH``."""
    text = environment.get(LIBRARY_PATH_VARIABLE) or ""
    return tuple(part for part in text.split(":") if part)


@lru_cache(maxsize=8)
def _cached_registry(folders: tuple[str, ...], where: str) -> Registry:
    return make_registry(folders)


def default_registry() -> Registry:
    """Return the registry of the libraries listed in the environment."""
    return _cached_registry(library_path(OsEnvironment()), os.getcwd())


def _inline_limit(environment: Environment) -> int:
    text = environment.get(INLINE_LIMIT_VARIABLE)
    if not text:
        return DEFAULT_INLINE_LIMIT
    if not text.isdigit():
        raise DottyError(
            f"{INLINE_LIMIT_VARIABLE} must be a number of bytes, not {text!r}."
        )
    return int(text)


def make_run_service(
    registry: Registry,
    *,
    store: str = "sqlite",
    clock: Clock | None = None,
    environment: Environment | None = None,
    tool_client: Callable[[], ToolClient] | None = None,
) -> RunService:
    """Return a run service with its adapters.

    :param registry: Known node types.
    :param store: ``sqlite`` or ``filesystem``, for new cook graphs.
    :param clock: Replaces the system clock, in tests.
    :param environment: Replaces ``os.environ``, in tests.
    :param tool_client: Replaces how tools are reached, in tests.
    :raises DottyError: If a setting is invalid.
    """
    if store not in STORES:
        raise DottyError(f"Unknown store {store!r}. Use one of {', '.join(STORES)}.")
    clock = clock or SystemClock()
    environment = environment or OsEnvironment()
    tokens = LengthTokenCounter()
    openrouter = OpenRouter(clock, tokens)
    adapters = Adapters(
        repository=FileCookRepository(
            sqlite=store == "sqlite", inline_limit=_inline_limit(environment)
        ),
        clock=clock,
        environment=environment,
        inference={"openrouter": openrouter},
        embeddings={"openrouter": openrouter},
        tokens=tokens,
        schedulers={
            "in-process": lambda limit: InProcessScheduler(),
            "out-of-process": OutOfProcessScheduler,
        },
        tool_client=tool_client or (lambda: ToolConnections(environment)),
        files=LocalFiles(),
        web=HttpxClient(),
    )
    return RunService(registry, adapters)
