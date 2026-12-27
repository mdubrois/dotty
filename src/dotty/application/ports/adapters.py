"""What the application is given to reach the outside."""

from __future__ import annotations

# system imports
from collections.abc import Callable, Mapping
from dataclasses import dataclass

# local imports
from dotty.application.ports.artifact_store import CookRepository
from dotty.application.ports.clock import Clock
from dotty.application.ports.embedding_provider import EmbeddingProvider
from dotty.application.ports.environment import Environment
from dotty.application.ports.file_access import FileAccess
from dotty.application.ports.inference_provider import InferenceProvider
from dotty.application.ports.scheduler import Scheduler
from dotty.application.ports.token_counter import TokenCounter
from dotty.application.ports.tool_client import ToolClient
from dotty.application.ports.web_client import WebClient


@dataclass(frozen=True)
class Adapters:
    """The outbound adapters that runs use."""

    repository: CookRepository
    clock: Clock
    environment: Environment
    inference: Mapping[str, InferenceProvider]
    embeddings: Mapping[str, EmbeddingProvider]
    tokens: TokenCounter
    schedulers: Mapping[str, Callable[[int], Scheduler]]
    tool_client: Callable[[], ToolClient]
    files: FileAccess
    web: WebClient
