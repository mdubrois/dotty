"""The ``http-get`` node type."""

from __future__ import annotations

# local imports
from dotty.builtin.web import WebInputs, WebOutputs, send
from dotty.domain.node import CONTEXT, CookContext, Node, NodeDefinition, register_node


@register_node
class HttpGet(Node[WebInputs, WebOutputs]):
    """Read a web address."""

    definition = NodeDefinition(
        name="http-get",
        description="GET a URL, and read its text or JSON.",
        version="0.1.0",
        category=CONTEXT,
        cache_policy="never",
    )

    async def cook(self, inputs: WebInputs, context: CookContext) -> WebOutputs:
        """Send the request."""
        return await send("GET", inputs, context)
