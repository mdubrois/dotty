"""The ``inference`` node type."""

from __future__ import annotations

# system imports
from typing import Any

# third-party imports
from pydantic import BaseModel, Field, SecretStr, model_validator

# local imports
from dotty.builtin.requests import DEFAULT_MODEL, PrivacyInputs, with_tokens
from dotty.domain.messages import InferenceResponse, Message, ToolCall, ToolSpec
from dotty.domain.node import (
    INSTRUCTION,
    REASONING,
    CookContext,
    InputSource,
    Node,
    NodeDefinition,
    register_node,
)
from dotty.domain.services import InferenceRequest
from dotty.domain.usage import TokenUsage
from dotty.domain.versioning import ConformNode


class InferenceInputs(PrivacyInputs):
    """Inputs of the inference node."""

    model: str = Field(default=DEFAULT_MODEL, min_length=1)
    provider: str = "openrouter"
    api_key: SecretStr = Field(
        default=SecretStr("${ENV_VAR.OPENROUTER_API_KEY}"), title="API key"
    )
    prompt: str | None = None
    system: str | None = None
    messages: list[Message] = Field(default_factory=list)
    tools: list[ToolSpec] = Field(default_factory=list)
    web_search: bool = Field(
        default=True, description="let the model search the web; searches are billed"
    )
    temperature: float | None = None
    max_tokens: int | None = Field(default=None, gt=0)
    response_schema: dict[str, Any] | None = None
    max_retries: int = Field(default=2, ge=0)
    auto_compact: bool = True
    compact_at: float = Field(default=0.8, gt=0, le=1)
    compact_to: float = Field(default=0.4, gt=0, le=1)
    compact_categories: list[str] | None = None
    compact_model: str | None = None
    window: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _check_messages(self) -> InferenceInputs:
        if not self.prompt and not self.messages:
            raise ValueError("connect or set at least one of prompt, messages")
        return self


class InferenceOutputs(BaseModel):
    """Outputs of the inference node."""

    text: str
    messages: list[Message]
    tool_calls: list[ToolCall]
    response: InferenceResponse
    usage: TokenUsage
    finish_reason: str | None = None


@register_node
class Inference(Node[InferenceInputs, InferenceOutputs]):
    """Ask a language model."""

    definition = NodeDefinition(
        name="inference",
        description="Ask a language model to answer.",
        version="0.2.0",
        category=REASONING,
        consumes_tokens=True,
        default_pre_cook=("dotty.builtin.hooks:auto_compact",),
    )

    async def cook(
        self, inputs: InferenceInputs, context: CookContext
    ) -> InferenceOutputs:
        """Send the conversation and return the reply.

        :param inputs: Model, conversation and options.
        :param context: Gives access to the provider.
        """
        messages = await with_tokens(
            context.services, self._conversation(inputs, context)
        )
        reply = await context.services.inference.complete(
            InferenceRequest(
                provider=inputs.provider,
                model=inputs.model,
                api_key=inputs.api_key.get_secret_value(),
                messages=tuple(messages),
                tools=tuple(inputs.tools),
                web_search=inputs.web_search,
                temperature=inputs.temperature,
                max_tokens=inputs.max_tokens,
                response_schema=inputs.response_schema,
                max_retries=inputs.max_retries,
                stream_port="text",
                data_collection=inputs.data_collection,
                zdr=inputs.zdr,
            )
        )
        answer = Message(
            role="assistant",
            content=reply.text,
            tool_calls=reply.tool_calls,
            reasoning_details=reply.reasoning_details,
            source_path=context.node_path,
            category=context.category,
            context_tokens=reply.usage.input_tokens + reply.usage.output_tokens,
        )
        history = await with_tokens(context.services, [*messages, answer])
        return InferenceOutputs(
            text=reply.text,
            messages=history,
            tool_calls=list(reply.tool_calls),
            response=InferenceResponse(
                text=reply.text,
                messages=tuple(history),
                tool_calls=reply.tool_calls,
                usage=reply.usage,
                finish_reason=reply.finish_reason,
            ),
            usage=reply.usage,
            finish_reason=reply.finish_reason,
        )

    @staticmethod
    def _conversation(inputs: InferenceInputs, context: CookContext) -> list[Message]:
        """Put the system message first and the prompt last."""
        own = InputSource(context.node_path, INSTRUCTION)
        messages = list(inputs.messages)
        if inputs.system:
            source = context.sources.get("system", own)
            system = Message(
                role="system",
                content=inputs.system,
                source_path=source.path,
                category=source.category,
            )
            if messages and messages[0].role == "system":
                messages = messages[1:]
            messages.insert(0, system)
        if inputs.prompt:
            source = context.sources.get("prompt", own)
            messages.append(
                Message(
                    role="user",
                    content=inputs.prompt,
                    source_path=source.path,
                    category=source.category,
                )
            )
        return messages


@Inference.conform_step(from_version="0.1.0", to_version="0.2.0")
def add_web_search(node: ConformNode) -> ConformNode:
    """Keep a node written before ``web_search`` from starting to search.

    :param node: The stored node.
    """
    node.inputs.setdefault("web_search", False)
    return node
