"""A node that does what its text asks, to compare schedulers."""

# system imports
import asyncio
import os
import time
from typing import Any

# third-party imports
from pydantic import BaseModel, SecretStr

# local imports
from dotty import CookContext, Node, NodeDefinition, register_node


class ProbeInputs(BaseModel):
    action: str
    value: Any = None
    secret: SecretStr = SecretStr("${ENV_VAR.PROBE_TOKEN}")


class ProbeOutputs(BaseModel):
    value: Any = None
    other: Any = None


@register_node
class Probe(Node[ProbeInputs, ProbeOutputs]):
    definition = NodeDefinition(
        name="probe", description="Do something.", version="0.1.0"
    )

    async def cook(self, inputs: ProbeInputs, context: CookContext) -> ProbeOutputs:
        match inputs.action:
            case "echo":
                context.log("one", "warning")
                context.stream("value", "a")
                context.stream("value", "b")
                return ProbeOutputs(value=inputs.value)
            case "context":
                return ProbeOutputs(
                    value={
                        "path": context.node_path,
                        "uid": context.node_uid,
                        "parent": context.parent_uid,
                        "category": context.category,
                        "options": dict(context.context_options),
                        "env": dict(context.env),
                        "sources": {k: v.path for k, v in context.sources.items()},
                    }
                )
            case "service":
                counts = await asyncio.gather(
                    context.services.tokens.count_texts(["12345678"]),
                    context.services.tokens.count_texts(["1234"]),
                )
                return ProbeOutputs(value=counts)
            case "inactive":
                context.deactivate("other")
                return ProbeOutputs(value=1)
            case "secret":
                value = inputs.secret.get_secret_value()
                context.log(f"secret {value}")
                raise ValueError(f"secret {value}")
            case "pid":
                return ProbeOutputs(value=os.getpid())
            case "die":
                os._exit(3)
            case "block":
                time.sleep(inputs.value)  # noqa: ASYNC251
            case "wait":
                await asyncio.Event().wait()
        raise ValueError(f"unknown action {inputs.action}")
