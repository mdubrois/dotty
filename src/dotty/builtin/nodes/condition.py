"""The ``condition`` node type."""

from __future__ import annotations

# system imports
import re
from typing import Any, Literal

# third-party imports
from pydantic import BaseModel

# local imports
from dotty.domain.node import CONTROL, CookContext, Node, NodeDefinition, register_node


class ConditionInputs(BaseModel):
    """Inputs of the condition node."""

    value: Any
    operator: Literal[
        "equals",
        "not_equals",
        "greater_than",
        "less_than",
        "contains",
        "matches",
        "is_empty",
        "is_true",
    ]
    operand: Any = None


class ConditionOutputs(BaseModel):
    """Outputs of the condition node. Only one is active."""

    when_true: Any = None
    when_false: Any = None


def compare(value: Any, operator: str, operand: Any) -> bool:  # noqa: ANN401
    """Apply an operator.

    :raises TypeError: If the operator does not apply to the values.
    """
    match operator:
        case "equals":
            return value == operand
        case "not_equals":
            return value != operand
        case "greater_than":
            return value > operand
        case "less_than":
            return value < operand
        case "contains":
            return operand in value
        case "matches":
            return re.search(operand, value) is not None
        case "is_empty":
            return value is None or value in ("", [], {})
        case _:
            return value is True


@register_node
class Condition(Node[ConditionInputs, ConditionOutputs]):
    """Send a value to one of two branches."""

    definition = NodeDefinition(
        name="condition",
        description="Send a value to one of two branches.",
        version="0.1.0",
        category=CONTROL,
    )

    def cook(self, inputs: ConditionInputs, context: CookContext) -> ConditionOutputs:
        """Compare, then deactivate one output."""
        found = compare(inputs.value, inputs.operator, inputs.operand)
        context.deactivate("when_false" if found else "when_true")
        return ConditionOutputs(when_true=inputs.value, when_false=inputs.value)
