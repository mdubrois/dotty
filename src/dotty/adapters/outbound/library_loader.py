"""Loads node types from library folders."""

from __future__ import annotations

# system imports
import importlib
import inspect
import json
import re
import sys
import types
from collections.abc import Iterable
from pathlib import Path

# third-party imports
from pydantic import BaseModel, ConfigDict, Field, ValidationError

# local imports
from dotty.application.registry import CodeLocation, NodeType
from dotty.application.validation import describe_error
from dotty.domain.cook_key import digest_bytes
from dotty.domain.errors import LibraryError
from dotty.domain.node import Node

PACKAGE = "dotty_libraries"
BUILTIN_FOLDER = Path(__file__).parents[2] / "builtin"


class LibraryFile(BaseModel):
    """The contents of ``library.json``."""

    model_config = ConfigDict(extra="forbid")

    namespace: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    description: str = ""
    version: str
    python_modules: list[str] = Field(default_factory=list)


def _package(name: str, path: list[str]) -> None:
    module = types.ModuleType(name)
    module.__path__ = path
    sys.modules[name] = module


def import_library_module(namespace: str, root: Path, name: str) -> types.ModuleType:
    """Import a module of a library, without touching ``sys.path``.

    :param namespace: Namespace of the library.
    :param root: Its folder.
    :param name: Dotted name of the module inside the folder.
    """
    if PACKAGE not in sys.modules:
        _package(PACKAGE, [])
    package = f"{PACKAGE}.{namespace}"
    current = sys.modules.get(package)
    if current is None or list(current.__path__) != [str(root)]:
        for loaded in [m for m in sys.modules if m.startswith(f"{package}.")]:
            del sys.modules[loaded]
        _package(package, [str(root)])
        importlib.invalidate_caches()
    return importlib.import_module(f"{package}.{name}")


def python_node_type(
    cls: type[Node], namespace: str, *, root: Path | None = None, builtin: bool = False
) -> NodeType:
    """Return the registered form of a node class.

    :param cls: A class marked with ``register_node``.
    :param namespace: Namespace of its library.
    :param root: Folder of the library, if it comes from one.
    :param builtin: Whether it is part of Dotty.
    """
    source = inspect.getsourcefile(cls) or cls.__module__
    name = cls.__module__.removeprefix(f"{PACKAGE}.{namespace}.")
    path = Path(source)
    return NodeType(
        type_id=f"{namespace}:{cls.definition.name}",
        definition=cls.definition,
        inputs_model=cls.inputs_model,
        outputs_model=cls.outputs_model,
        runtime=cls.definition.runtime or ("host" if builtin else "python"),
        cls=cls,
        location=CodeLocation(namespace, name, cls.__qualname__, root),
        source=source,
        source_digest=(
            digest_bytes(path.read_bytes()) if path.is_file() and not builtin else None
        ),
    )


class FolderLibrarySource:
    """The built-in library, then the folders of a search path."""

    def __init__(self, folders: Iterable[str | Path] = ()) -> None:
        """Create the source.

        :param folders: Library folders. Loading one runs its code.
        """
        self._folders = [BUILTIN_FOLDER, *(Path(f) for f in folders)]

    def load(self) -> list[NodeType]:
        """Load every library, in order.

        :raises LibraryError: If one is missing, invalid or duplicated.
        """
        seen: dict[str, Path] = {}
        result: list[NodeType] = []
        for folder in self._folders:
            root = folder.expanduser().resolve()
            library = self._read(root)
            if library.namespace in seen:
                raise LibraryError(
                    f"Two libraries have the namespace {library.namespace!r}: "
                    f"{seen[library.namespace]} and {root}."
                )
            seen[library.namespace] = root
            loaded = self._load(library, root)
            sources: dict[tuple[str, str], str] = {}
            for item in loaded:
                key = (item.type_id, item.version)
                if key in sources:
                    raise LibraryError(
                        f"{item.type_id} {item.version} is declared twice: in "
                        f"{sources[key]} and in {item.source}."
                    )
                sources[key] = item.source
            result += loaded
        return result

    @staticmethod
    def _read(root: Path) -> LibraryFile:
        path = root / "library.json"
        try:
            return LibraryFile.model_validate(
                json.loads(path.read_text(encoding="utf-8"))
            )
        except FileNotFoundError as error:
            raise LibraryError(
                f"There is no library in {root}: library.json is missing. "
                "Check DOTTY_LIBRARY_PATH."
            ) from error
        except ValidationError as error:
            raise LibraryError(f"{path}: {describe_error(error)}") from error
        except ValueError as error:
            raise LibraryError(f"{path} is not valid JSON: {error}") from error

    @staticmethod
    def _inside(root: Path, relative: str) -> Path:
        path = (root / relative).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise LibraryError(f"{relative!r} is not a file inside the library {root}.")
        return path

    def _load(self, library: LibraryFile, root: Path) -> list[NodeType]:
        builtin = root == BUILTIN_FOLDER.resolve()
        found = []
        for relative in library.python_modules:
            path = self._inside(root, relative)
            name = ".".join(path.relative_to(root).with_suffix("").parts)
            if not re.fullmatch(r"[A-Za-z_]\w*(\.[A-Za-z_]\w*)*", name):
                raise LibraryError(f"{path} is not a valid module name.")
            try:
                module = (
                    importlib.import_module(f"dotty.builtin.{name}")
                    if builtin
                    else import_library_module(library.namespace, root, name)
                )
            except Exception as error:
                raise LibraryError(f"Cannot import {path}: {error}") from error
            found += [
                python_node_type(
                    cls,
                    library.namespace,
                    root=None if builtin else root,
                    builtin=builtin,
                )
                for cls in vars(module).values()
                if isinstance(cls, type)
                and issubclass(cls, Node)
                and cls.registered
                and cls.__module__ == module.__name__
            ]
        return found
