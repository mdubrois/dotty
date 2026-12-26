"""Moves large values, messages and vectors out of cook records."""

from __future__ import annotations

# system imports
from typing import Any

# local imports
from dotty.application.ports.value_store import ValueStore
from dotty.domain.cook_key import canonical_json, digest
from dotty.domain.messages import Json, Message
from dotty.domain.port_types import annotation_of, walk

_REFERENCE_KEYS = frozenset({"$ref", "digest", "type", "count"})


def is_reference(value: Json) -> bool:
    """Tell whether a stored value is a reference."""
    return isinstance(value, dict) and value.keys() >= _REFERENCE_KEYS


def _is_history(value: Json) -> bool:
    """Tell whether a value is a list of messages, whatever its port type.

    A list that went through ``merge-list`` is a ``list[any]``.
    """
    keys = Message.model_fields.keys()
    return (
        isinstance(value, list)
        and bool(value)
        and all(isinstance(i, dict) and i.keys() == keys for i in value)
    )


def encode(store: ValueStore, type_name: str, value: Json) -> Json:
    """Return the form of a value that goes in a cook record.

    :param store: Where to put what does not.
    :param type_name: Port type name.
    :param value: The value, as JSON.
    """

    def put(message: dict[str, Any]) -> tuple[str, str]:
        key = digest(message)
        return key, store.put_message(key, message)

    def visit(kind: str, part: Json) -> tuple[bool, Json]:
        if kind == "vector":
            return True, store.put_value("vector", part)
        if kind == "message":
            key, path = put(part)
            return True, {"$ref": path, "digest": key, "type": "message", "count": 1}
        items = [put(message)[0] for message in part]
        return True, {
            "$ref": "messages",
            "digest": digest(items),
            "type": "list[message]",
            "count": len(items),
            "items": items,
        }

    if type_name == "list[vector]" and value:
        return store.put_value(type_name, value)
    if is_reference(value):
        return store.put_value(type_name, value)
    if _is_history(value):
        return visit("messages", value)[1]
    stored = walk(annotation_of(type_name), value, visit)
    if is_reference(stored):
        return stored
    if (
        len(canonical_json(stored).encode("utf-8", "surrogatepass"))
        > store.inline_limit
    ):
        return store.put_value(type_name, stored)
    return stored


def decode(store: ValueStore, type_name: str, stored: Json) -> Json:
    """Return the value that ``encode`` stored."""

    def visit(kind: str, part: Json) -> tuple[bool, Json]:
        if not is_reference(part):
            return False, part
        if kind == "vector":
            return True, store.get_value(part)
        if kind == "message":
            return True, store.get_message(part["digest"])
        return True, [store.get_message(key) for key in part["items"]]

    if is_reference(stored) and stored["$ref"] == "messages":
        return visit("messages", stored)[1]
    if is_reference(stored) and not stored["$ref"].startswith("messages/"):
        stored = store.get_value(stored)
        if type_name in ("vector", "list[vector]"):
            return stored
    return walk(annotation_of(type_name), stored, visit)
