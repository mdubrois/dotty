"""Requests to web servers."""

from __future__ import annotations

# system imports
from typing import Protocol

# local imports
from dotty.domain.services import WebReply, WebRequest


class WebClient(Protocol):
    """Sends web requests, without ever trying again."""

    async def send(self, request: WebRequest) -> WebReply:
        """Send a request.

        :raises WebError: If there is no answer, or if it is an error.
        """
        ...
