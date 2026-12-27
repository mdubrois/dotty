"""Node uids and node paths."""

from __future__ import annotations

# system imports
import re
import uuid

RESERVED_NAMES = frozenset({"graph", "inputs", "outputs"})
_NODE_NAME = re.compile(r"[a-z][a-z0-9_]*\Z")


def new_uid() -> str:
    """Return a random uid, for a root graph, a run or a cook."""
    return str(uuid.uuid4())


def child_uid(parent_uid: str, name: str) -> str:
    """Return the uid of a node inside a parent.

    :param parent_uid: Uid of the parent, used as UUID namespace.
    :param name: Node name, or iteration number.
    :returns: The same uid for the same arguments, always.
    """
    return str(uuid.uuid5(uuid.UUID(parent_uid), name))


def is_uid(text: str) -> bool:
    """Tell whether a text is a uid rather than a node path."""
    try:
        uuid.UUID(text)
    except ValueError:
        return False
    return "-" in text


def is_valid_uid(text: str) -> bool:
    """Tell whether a text can be used as the uid of a graph."""
    return is_uid(text)


def is_node_name(name: str) -> bool:
    """Tell whether a name is allowed for a node."""
    return bool(_NODE_NAME.match(name)) and name not in RESERVED_NAMES


def join_path(parent: str, name: str) -> str:
    """Return the path of a child.

    :param parent: Path of the parent, empty for the root graph.
    :param name: Name of the child.
    """
    return f"{parent}/{name}" if parent else name


def is_inside(path: str, container: str) -> bool:
    """Tell whether a path is strictly below a container."""
    return path.startswith(f"{container}/")
