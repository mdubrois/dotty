"""The ``save-file`` node type."""

from __future__ import annotations

# system imports
import json
from typing import Any

# third-party imports
from pydantic import BaseModel, SecretStr

# local imports
from dotty.builtin.json_text import file_key
from dotty.domain.errors import NodeCookError
from dotty.domain.node import (
    CookContext,
    Node,
    NodeDefinition,
    port_field,
    register_node,
)
from dotty.domain.services import SaveFileRequest


class SaveFileInputs(BaseModel):
    """Inputs of the save-file node."""

    content: Any
    file: str = port_field(description="path on the server, replaced if it exists")
    as_json: bool = port_field(False, label="Write as JSON")
    encrypt: bool = False
    key: SecretStr | None = port_field(None, description="only to encrypt")


class SaveFileOutputs(BaseModel):
    """Outputs of the save-file node."""

    path: str


@register_node
class SaveFile(Node[SaveFileInputs, SaveFileOutputs]):
    """Write a text file."""

    definition = NodeDefinition(
        name="save-file",
        description="Save a text or JSON file, encrypted or not.",
        version="0.1.0",
        side_effects="idempotent",
        # The file may have changed since, whatever the inputs.
        cache_policy="never",
    )

    async def cook(
        self, inputs: SaveFileInputs, context: CookContext
    ) -> SaveFileOutputs:
        """Write the file and return its full path."""
        key = file_key(inputs.key, wanted=inputs.encrypt)
        if inputs.as_json:
            text = json.dumps(inputs.content, indent=4, ensure_ascii=False) + "\n"
        elif isinstance(inputs.content, str):
            text = inputs.content
        else:
            raise NodeCookError("The content is not a text. Turn on Write as JSON.")
        request = SaveFileRequest(path=inputs.file, key=key, text=text)
        return SaveFileOutputs(path=await context.services.files.save(request))
