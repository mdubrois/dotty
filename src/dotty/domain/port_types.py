"""Port type names, compatibility rules, and typed walks over JSON values."""

from __future__ import annotations

# system imports
import enum
import re
import struct
import types
from collections.abc import Callable
from typing import Annotated, Any, Literal, TypeVar, Union, get_args, get_origin

# third-party imports
from pydantic import BaseModel, SecretStr

# local imports
from dotty.domain.errors import RegistrationError
from dotty.domain.messages import (
    HttpServer,
    InferenceResponse,
    Json,
    Message,
    StdioServer,
    ToolCall,
    ToolResult,
    ToolSpec,
)
from dotty.domain.usage import TokenUsage


class _VectorMark:
    """Marks a list of floats as an embedding."""


Vector = Annotated[list[float], _VectorMark()]
"""An embedding. It never appears in a cook record, a log or an event."""

_NAMED: dict[str, Any] = {
    "str": str,
    "int": int,
    "float": float,
    "bool": bool,
    "any": Any,
    "secret": SecretStr,
    "message": Message,
    "tool_spec": ToolSpec,
    "tool_call": ToolCall,
    "tool_result": ToolResult,
    "usage": TokenUsage,
    "inference_response": InferenceResponse,
    "vector": Vector,
    "builtin:stdio_server": StdioServer,
    "builtin:http_server": HttpServer,
}
_TOKEN = re.compile(r"\s*([a-z_][a-z0-9_]*(?::[a-z][a-z0-9_-]*)?|[\[\],|])")
ModelType = TypeVar("ModelType", bound=type[BaseModel])


def register_port_type(name: str) -> Callable[[ModelType], ModelType]:
    """Make a Pydantic model usable as a port type.

    :param name: ``namespace:type_name``.
    :returns: A class decorator.
    :raises RegistrationError: If the name is malformed.
    """
    if not re.fullmatch(r"[a-z][a-z0-9_]*:[a-z][a-z0-9_-]*", name):
        raise RegistrationError(
            f"Port type {name!r} must be written 'namespace:type_name'."
        )

    def register(cls: ModelType) -> ModelType:
        _NAMED[name] = cls
        return cls

    return register


def _is_vector(annotation: Json) -> bool:
    return get_origin(annotation) is Annotated and any(
        isinstance(item, _VectorMark) for item in get_args(annotation)[1:]
    )


def _strip(annotation: Json) -> Json:
    """Remove ``Annotated`` and ``None`` from an annotation."""
    while get_origin(annotation) is Annotated and not _is_vector(annotation):
        annotation = get_args(annotation)[0]
    if get_origin(annotation) in (Union, types.UnionType):
        members = [m for m in get_args(annotation) if m is not type(None)]
        if len(members) == 1:
            return _strip(members[0])
    return annotation


def type_name(annotation: Json) -> str:
    """Return the port type name of an annotation.

    An optional type has the name of the type itself.

    :param annotation: A Python type annotation.
    :raises RegistrationError: If the type cannot be used on a port.
    """
    annotation = _strip(annotation)
    if _is_vector(annotation):
        return "vector"
    for name, known in _NAMED.items():
        if annotation is known:
            return name
    origin, args = get_origin(annotation), get_args(annotation)
    if origin in (Union, types.UnionType):
        names = [type_name(m) for m in args if m is not type(None)]
        return " | ".join(dict.fromkeys(names))
    if origin is Literal:
        names = [type_name(type(value)) for value in args]
        return " | ".join(dict.fromkeys(names))
    if annotation is list or origin is list:
        return f"list[{type_name(args[0]) if args else 'any'}]"
    if origin is tuple and len(args) == 2 and args[1] is Ellipsis:
        return f"list[{type_name(args[0])}]"
    if annotation is dict or origin is dict:
        inner = [type_name(arg) for arg in args] or ["str", "any"]
        return f"dict[{', '.join(inner)}]"
    if isinstance(annotation, type) and issubclass(annotation, enum.Enum):
        return "str"
    raise RegistrationError(
        f"{annotation!r} cannot be used on a port. Use a built-in port type, "
        "or register the model with register_port_type()."
    )


def _tokenize(name: str) -> list[str]:
    tokens, position = [], 0
    text = name.rstrip()
    while position < len(text):
        match = _TOKEN.match(text, position)
        if match is None:
            raise RegistrationError(f"Unknown port type {name!r}.")
        tokens.append(match.group(1))
        position = match.end()
    return tokens


class _TypeParser:
    """Reads the annotation that a port type name describes."""

    def __init__(self, name: str) -> None:
        self._name = name
        self._tokens = _tokenize(name)

    def parse(self) -> Json:
        parsed = self._union()
        if self._tokens:
            raise self._error()
        return parsed

    def _error(self) -> RegistrationError:
        return RegistrationError(f"Unknown port type {self._name!r}.")

    def _next_is(self, token: str) -> bool:
        return bool(self._tokens) and self._tokens[0] == token

    def _take(self, token: str) -> None:
        if not self._next_is(token):
            raise self._error()
        self._tokens.pop(0)

    def _union(self) -> Json:
        result = self._single()
        while self._next_is("|"):
            self._take("|")
            result = Union[result, self._single()]  # noqa: UP007
        return result

    def _single(self) -> Json:
        if not self._tokens:
            raise self._error()
        word = self._tokens.pop(0)
        if word == "list":
            self._take("[")
            inner = self._union()
            self._take("]")
            return list[inner]
        if word == "dict":
            return self._dict()
        if word not in _NAMED:
            raise self._error()
        return _NAMED[word]

    def _dict(self) -> Json:
        self._take("[")
        key, value = str, self._union()
        if self._next_is(","):
            self._take(",")
            key, value = value, self._union()
        self._take("]")
        return dict[key, value]


def annotation_of(name: str) -> Json:
    """Return the annotation of a port type name.

    :param name: For example ``list[message]``.
    :raises RegistrationError: If the name is unknown or malformed.
    """
    return _TypeParser(name).parse()


def _compatible(source: Json, target: Json) -> bool:
    source, target = _strip(source), _strip(target)
    if source is Any or target is Any:
        return True
    if _is_vector(source) or _is_vector(target):
        return _is_vector(source) and _is_vector(target)
    source_origin, target_origin = get_origin(source), get_origin(target)
    if source_origin in (Union, types.UnionType):
        return all(_compatible(m, target) for m in get_args(source))
    if target_origin in (Union, types.UnionType):
        return any(_compatible(source, m) for m in get_args(target))
    if source_origin or target_origin:
        if source_origin is not target_origin:
            return False
        pairs = zip(get_args(source), get_args(target), strict=True)
        return all(_compatible(a, b) for a, b in pairs)
    if source is target or (source is int and target is float):
        return True
    return issubclass(source, target) and issubclass(target, BaseModel)


def is_compatible(source: str, target: str) -> bool:
    """Tell whether an output type can be connected to an input type.

    :param source: Port type name of the output.
    :param target: Port type name of the input.
    """
    return _compatible(annotation_of(source), annotation_of(target))


def element_type(name: str) -> str:
    """Return the type of the elements of a list type."""
    annotation = _strip(annotation_of(name))
    if get_origin(annotation) is list:
        return type_name(get_args(annotation)[0])
    return "any"


def _kind_of(annotation: Json) -> str | None:
    """Return what ``walk`` calls a type, or None if it does not visit it."""
    if _is_vector(annotation):
        return "vector"
    if annotation is Message:
        return "message"
    args = get_args(annotation)
    if get_origin(annotation) in (list, tuple) and args:
        return "messages" if _strip(args[0]) is Message else None
    return None


def walk(
    annotation: Json, value: Json, visit: Callable[[str, Json], tuple[bool, Json]]
) -> Json:
    """Rebuild a JSON value, replacing some typed parts of it.

    :param annotation: Python annotation that describes the value.
    :param value: The value, as JSON.
    :param visit: Called with ``message``, ``messages`` or ``vector`` and each
        such part. Returns whether it replaced it, and the replacement.
    """
    annotation = _strip(annotation)
    if value is None or annotation is Any:
        return value
    kind = _kind_of(annotation)
    if kind:
        done, replacement = visit(kind, value)
        if done:
            return replacement
        if kind != "messages":
            return value
    return _walk_inside(annotation, value, visit)


def _walk_inside(
    annotation: Json, value: Json, visit: Callable[[str, Json], tuple[bool, Json]]
) -> Json:
    origin, args = get_origin(annotation), get_args(annotation)
    if origin in (list, tuple) and isinstance(value, list) and args:
        return [walk(args[0], item, visit) for item in value]
    if not isinstance(value, dict):
        return value
    if origin is dict:
        return {key: walk(args[1], item, visit) for key, item in value.items()}
    if not isinstance(annotation, type) or not issubclass(annotation, BaseModel):
        return value
    types_of = {
        name: field.rebuild_annotation()
        for name, field in annotation.model_fields.items()
    }
    return {
        key: walk(types_of.get(key, Any), item, visit) for key, item in value.items()
    }


def to_float32(values: list[float]) -> list[float]:
    """Round floats to the precision vectors are stored with."""
    layout = f"<{len(values)}f"
    return list(struct.unpack(layout, struct.pack(layout, *values)))


def normalize_vectors(name: str, value: Json) -> Json:
    """Convert every vector inside a value to ``float32``.

    :param name: Port type name of the value.
    :param value: The value, as JSON.
    """

    def visit(kind: str, part: Json) -> tuple[bool, Json]:
        if kind == "vector":
            return True, to_float32(part)
        return False, part

    return walk(annotation_of(name), value, visit)
