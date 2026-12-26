"""The ``tool-execution`` node type."""

from __future__ import annotations

# system imports
import json

# third-party imports
from pydantic import BaseModel

# local imports
from dotty.builtin.requests import with_tokens
from dotty.domain.messages import Message, ToolCall, ToolResult, ToolSpec
from dotty.domain.node import (
    TOOL_RESULT,
    CookContext,
    Node,
    NodeDefinition,
    register_node,
)
from dotty.domain.services import ToolCallRequest


class ToolExecutionInputs(BaseModel):
    """Inputs of the tool-execution node."""

    tool_call: ToolCall
    tools: list[ToolSpec]


class ToolExecutionOutputs(BaseModel):
    """Outputs of the tool-execution node."""

    result: ToolResult
    messages: list[Message]


@register_node
class ToolExecution(Node[ToolExecutionInputs, ToolExecutionOutputs]):
    """Call one tool."""

    definition = NodeDefinition(
        name="tool-execution",
        description="Call one tool, as a model asked.",
        version="0.1.0",
        category=TOOL_RESULT,
        side_effects="unsafe",
        side_effects_from_tool=True,
    )

    async def cook(
        self, inputs: ToolExecutionInputs, context: CookContext
    ) -> ToolExecutionOutputs:
        """Call the tool. What the model did wrong is reported to it."""
        result = await self._call(inputs, context)
        message = Message(
            role="tool",
            content=result.content,
            tool_call_id=result.tool_call_id,
            source_path=context.node_path,
            category=context.category,
        )
        return ToolExecutionOutputs(
            result=result, messages=await with_tokens(context.services, [message])
        )

    @staticmethod
    async def _call(inputs: ToolExecutionInputs, context: CookContext) -> ToolResult:
        call = inputs.tool_call

        def refuse(problem: str) -> ToolResult:
            return ToolResult(
                tool_call_id=call.id, name=call.name, content=problem, is_error=True
            )

        tool = next((t for t in inputs.tools if t.name == call.name), None)
        if tool is None:
            known = ", ".join(t.name for t in inputs.tools) or "none"
            return refuse(f"Unknown tool {call.name!r}. Available: {known}.")
        try:
            arguments = json.loads(call.arguments or "{}")
        except ValueError as error:
            return refuse(f"The arguments are not valid JSON: {error}")
        if not isinstance(arguments, dict):
            return refuse("The arguments must be a JSON object.")
        return await context.services.tools.call_tool(
            ToolCallRequest(tool=tool, call_id=call.id, arguments=arguments)
        )
