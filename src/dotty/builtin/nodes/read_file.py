"""The ``read-file`` node type."""

from __future__ import annotations

# system imports
from typing import Any

# third-party imports
from pydantic import BaseModel, SecretStr

# local imports
from dotty.builtin.json_text import file_key, read_json
from dotty.domain.node import (
    CONTEXT,
    CookContext,
    Node,
    NodeDefinition,
    port_field,
    register_node,
)
from dotty.domain.services import FileRequest


class ReadFileInputs(BaseModel):
    """Inputs of the read-file node."""

    file: str = port_field(description="path on the server")
    as_json: bool = port_field(False, label="Read as JSON")
    decrypt: bool = False
    key: SecretStr | None = port_field(None, description="only to decrypt")


class ReadFileOutputs(BaseModel):
    """Outputs of the read-file node."""

    content: Any


@register_node
class ReadFile(Node[ReadFileInputs, ReadFileOutputs]):
    """Read a text file."""

    definition = NodeDefinition(
        name="read-file",
        description="Read a text or JSON file, encrypted or not.",
        version="0.1.0",
        category=CONTEXT,
        cache_policy="never",
    )

    async def cook(
        self, inputs: ReadFileInputs, context: CookContext
    ) -> ReadFileOutputs:
        """Return the text of the file, or its JSON value."""
        key = file_key(inputs.key, wanted=inputs.decrypt)
        text = await context.services.files.read(FileRequest(path=inputs.file, key=key))
        return ReadFileOutputs(
            content=read_json(text, inputs.file) if inputs.as_json else text
        )
