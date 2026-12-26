"""The ``mcp-list-tools`` node type."""

from __future__ import annotations

# third-party imports
from pydantic import BaseModel, Field

# local imports
from dotty.domain.messages import ServerSpec, SideEffects, ToolSpec
from dotty.domain.node import CookContext, Node, NodeDefinition, register_node


class McpListToolsInputs(BaseModel):
    """Inputs of the mcp-list-tools node."""

    server: ServerSpec
    side_effects: dict[str, SideEffects] = Field(default_factory=dict)
    trust_annotations: bool = False


class McpListToolsOutputs(BaseModel):
    """Outputs of the mcp-list-tools node."""

    tools: list[ToolSpec]


@register_node
class McpListTools(Node[McpListToolsInputs, McpListToolsOutputs]):
    """List the tools of an MCP server."""

    definition = NodeDefinition(
        name="mcp-list-tools",
        description="List the tools of an MCP server.",
        version="0.1.0",
    )

    async def cook(
        self, inputs: McpListToolsInputs, context: CookContext
    ) -> McpListToolsOutputs:
        """List the tools and set the side effects of each one."""

        def effects(tool: ToolSpec) -> SideEffects:
            if tool.name in inputs.side_effects:
                return inputs.side_effects[tool.name]
            if inputs.trust_annotations:
                if tool.annotations.get("readOnlyHint"):
                    return "read_only"
                if tool.annotations.get("idempotentHint"):
                    return "idempotent"
            return "unsafe"

        tools = await context.services.tools.list_tools(inputs.server)
        unknown = inputs.side_effects.keys() - {tool.name for tool in tools}
        if unknown:
            context.log(
                f"side_effects names unknown tools: {sorted(unknown)}", "warning"
            )
        return McpListToolsOutputs(
            tools=[
                tool.model_copy(update={"side_effects": effects(tool)})
                for tool in tools
            ]
        )
