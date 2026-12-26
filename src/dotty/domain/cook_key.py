"""Digests and cache keys."""

from __future__ import annotations

# system imports
import hashlib
import json
from collections.abc import Mapping

# local imports
from dotty.domain.messages import Json


def file_json(value: Json) -> str:
    """Return a value as the text of a JSON file that people read."""
    return f"{json.dumps(value, indent=2, ensure_ascii=False)}\n"


def canonical_json(value: Json) -> str:
    """Return the one JSON text of a value, whatever its key order."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(value: Json) -> str:
    """Return the SHA-256 of the canonical JSON of a value."""
    return digest_bytes(canonical_json(value).encode("utf-8", "surrogatepass"))


def digest_bytes(data: bytes) -> str:
    """Return the SHA-256 of some bytes."""
    return hashlib.sha256(data).hexdigest()


def cook_key(
    *,
    node_uid: str,
    type_id: str,
    type_version: str,
    inputs: Mapping[str, Json],
    execution: Mapping[str, Json],
    hooks: Mapping[str, Json],
    source_digest: str | None,
    ports: Json = None,
) -> str:
    """Return the cache key of a node.

    :param node_uid: Uid of the node.
    :param type_id: Its type.
    :param type_version: Version of its type.
    :param inputs: For each port, its literal, the dynamic variable of its secret,
        or the digests of the values its edges carry.
    :param execution: Settings that can change the result.
    :param hooks: Hook references.
    :param source_digest: Digest of the source file, for local nodes.
    :param ports: Types of the ports that the node declares itself.
    """
    return digest(
        {
            "node_uid": node_uid,
            "type": type_id,
            "type_version": type_version,
            "inputs": dict(inputs),
            "execution": dict(execution),
            "hooks": dict(hooks),
            "source": source_digest,
            **({} if ports is None else {"ports": ports}),
        }
    )
