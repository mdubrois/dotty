"""What the nodes that send web requests share."""

from __future__ import annotations

# system imports
from typing import Any, Literal

# third-party imports
from pydantic import BaseModel, Field, SecretStr

# local imports
from dotty.builtin.json_text import read_json
from dotty.domain.node import CookContext, port_field
from dotty.domain.services import WebRequest


class WebInputs(BaseModel):
    """Inputs of every web request."""

    url: str = Field(title="URL", min_length=1)
    headers: dict[str, str] = Field(default_factory=dict)
    token: SecretStr | None = port_field(
        None, description="sent as Authorization: Bearer"
    )
    timeout_seconds: float = Field(default=30.0, gt=0)


class WebOutputs(BaseModel):
    """Outputs of every web request. ``data`` is the JSON of the answer, if any."""

    text: str
    data: Any = None
    status: int


def _is_json(content_type: str) -> bool:
    kind = content_type.partition(";")[0].strip().lower()
    return kind == "application/json" or kind.endswith("+json")


async def send(
    method: Literal["GET", "POST"],
    inputs: WebInputs,
    context: CookContext,
    *,
    body: str | None = None,
    content_type: str | None = None,
) -> WebOutputs:
    """Send a request and read its answer.

    :param method: ``GET`` or ``POST``.
    :param inputs: Address and headers.
    :param context: Context of the node.
    :param body: What to send.
    :param content_type: Type of the body, unless the headers say another.
    """
    headers = dict(inputs.headers)
    if content_type and "content-type" not in {name.lower() for name in headers}:
        headers["Content-Type"] = content_type
    reply = await context.services.web.send(
        WebRequest(
            method=method,
            url=inputs.url,
            headers=headers,
            token=inputs.token.get_secret_value() if inputs.token else None,
            body=body,
            timeout_seconds=inputs.timeout_seconds,
        )
    )
    has_json = _is_json(reply.content_type) and reply.text.strip()
    data = read_json(reply.text, "The answer") if has_json else None
    return WebOutputs(text=reply.text, data=data, status=reply.status)
