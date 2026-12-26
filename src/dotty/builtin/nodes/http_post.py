"""The ``http-post`` node type."""

from __future__ import annotations

# system imports
import json
from typing import Any

# local imports
from dotty.builtin.web import WebInputs, WebOutputs, send
from dotty.domain.node import (
    CookContext,
    Node,
    NodeDefinition,
    port_field,
    register_node,
)


class HttpPostInputs(WebInputs):
    """Inputs of the http-post node."""

    body: Any = port_field(
        None, description="a text is sent as it is, anything else as JSON"
    )


@register_node
class HttpPost(Node[HttpPostInputs, WebOutputs]):
    """Send data to a web address."""

    definition = NodeDefinition(
        name="http-post",
        description="POST a text or JSON to a URL, and read its answer.",
        version="0.1.0",
        side_effects="unsafe",
        acts_through_web=True,
    )

    async def cook(self, inputs: HttpPostInputs, context: CookContext) -> WebOutputs:
        """Send the request, once."""
        body, content_type = inputs.body, None
        if isinstance(body, str):
            content_type = "text/plain; charset=utf-8"
        elif body is not None:
            body = json.dumps(body, ensure_ascii=False)
            content_type = "application/json"
        return await send("POST", inputs, context, body=body, content_type=content_type)
