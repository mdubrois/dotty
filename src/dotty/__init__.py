"""Build and cook graphs of AI nodes.

Names are imported when they are first used, so that a worker process starts
quickly.
"""

from __future__ import annotations

# system imports
import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    # local imports
    from dotty.adapters.outbound.aes_cipher import AesGcmCipher
    from dotty.api import Engine, Graph, load_graph, save_graph
    from dotty.application.cook_graph import CookGraph
    from dotty.application.ports.cipher import Cipher
    from dotty.application.ports.environment import Environment
    from dotty.application.ports.inference_provider import InferenceProvider
    from dotty.application.run import Run, RunResult
    from dotty.domain.errors import (
        ConformError,
        ContextOverflowError,
        CookChangedError,
        CookLockedError,
        DottyError,
        EdgeError,
        EncryptionError,
        GraphLockedError,
        GraphValidationError,
        LeaseLostError,
        NodeCookError,
        NotFoundError,
        SchedulerNotAvailableError,
        SerializationError,
        StoreError,
        UncertainOutcomeError,
    )
    from dotty.domain.messages import (
        InferenceResponse,
        Message,
        ToolCall,
        ToolResult,
        ToolSpec,
    )
    from dotty.domain.models import (
        EdgeSpec,
        ExecutionSpec,
        GraphBody,
        GraphPatch,
        GraphSpec,
        NodeSpec,
        PortSpec,
    )
    from dotty.domain.node import (
        ContainerNode,
        CookContext,
        DynamicComposite,
        GeneratorResult,
        HookContext,
        IterativeComposite,
        Node,
        NodeDefinition,
        port_field,
        register_node,
    )
    from dotty.domain.port_types import Vector, register_port_type
    from dotty.domain.services import InferenceReply, InferenceRequest, ModelRef
    from dotty.domain.usage import TokenUsage
    from dotty.domain.versioning import (
        ConformNode,
        ConformReport,
        graph_conform_step,
        schema_conform_step,
    )

_MODULES = {
    "domain.services": ("InferenceReply", "InferenceRequest", "ModelRef"),
    "application.ports.inference_provider": ("InferenceProvider",),
    "application.ports.environment": ("Environment",),
    "adapters.outbound.aes_cipher": ("AesGcmCipher",),
    "api": ("Engine", "Graph", "load_graph", "save_graph"),
    "application.cook_graph": ("CookGraph",),
    "application.ports.cipher": ("Cipher",),
    "application.run": ("Run", "RunResult"),
    "domain.errors": (
        "ConformError",
        "CookChangedError",
        "LeaseLostError",
        "StoreError",
        "ContextOverflowError",
        "CookLockedError",
        "EdgeError",
        "EncryptionError",
        "GraphLockedError",
        "GraphValidationError",
        "NodeCookError",
        "NotFoundError",
        "SchedulerNotAvailableError",
        "SerializationError",
        "DottyError",
        "UncertainOutcomeError",
    ),
    "domain.messages": (
        "InferenceResponse",
        "Message",
        "ToolCall",
        "ToolResult",
        "ToolSpec",
    ),
    "domain.models": (
        "EdgeSpec",
        "ExecutionSpec",
        "GraphBody",
        "GraphPatch",
        "GraphSpec",
        "NodeSpec",
        "PortSpec",
    ),
    "domain.node": (
        "ContainerNode",
        "CookContext",
        "DynamicComposite",
        "GeneratorResult",
        "HookContext",
        "IterativeComposite",
        "Node",
        "NodeDefinition",
        "port_field",
        "register_node",
    ),
    "domain.port_types": ("Vector", "register_port_type"),
    "domain.usage": ("TokenUsage",),
    "domain.versioning": (
        "ConformNode",
        "ConformReport",
        "graph_conform_step",
        "schema_conform_step",
    ),
}
_SOURCES = {name: module for module in _MODULES for name in _MODULES[module]}

__all__ = [
    "AesGcmCipher",
    "Cipher",
    "ConformError",
    "ConformNode",
    "ConformReport",
    "ContainerNode",
    "ContextOverflowError",
    "CookChangedError",
    "CookContext",
    "CookGraph",
    "CookLockedError",
    "DottyError",
    "DynamicComposite",
    "EdgeError",
    "EdgeSpec",
    "EncryptionError",
    "Engine",
    "Environment",
    "ExecutionSpec",
    "GeneratorResult",
    "Graph",
    "GraphBody",
    "GraphLockedError",
    "GraphPatch",
    "GraphSpec",
    "GraphValidationError",
    "HookContext",
    "InferenceProvider",
    "InferenceReply",
    "InferenceRequest",
    "InferenceResponse",
    "IterativeComposite",
    "LeaseLostError",
    "Message",
    "ModelRef",
    "Node",
    "NodeCookError",
    "NodeDefinition",
    "NodeSpec",
    "NotFoundError",
    "PortSpec",
    "Run",
    "RunResult",
    "SchedulerNotAvailableError",
    "SerializationError",
    "StoreError",
    "TokenUsage",
    "ToolCall",
    "ToolResult",
    "ToolSpec",
    "UncertainOutcomeError",
    "Vector",
    "graph_conform_step",
    "load_graph",
    "port_field",
    "register_node",
    "register_port_type",
    "save_graph",
    "schema_conform_step",
]


def __getattr__(name: str) -> Any:  # noqa: ANN401
    """Import a public name the first time it is used."""
    if name not in _SOURCES:
        raise AttributeError(f"module 'dotty' has no attribute {name!r}")
    module = importlib.import_module(f"dotty.{_SOURCES[name]}")
    value = getattr(module, name)
    globals()[name] = value
    return value
