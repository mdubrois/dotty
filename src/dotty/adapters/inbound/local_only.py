"""Refuses the requests that a web site of someone else makes a browser send."""

from __future__ import annotations

# system imports
from urllib.parse import urlsplit

# third-party imports
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

# local imports
from dotty.application.ports.environment import Environment

HOSTS_VARIABLE = "DOTTY_ALLOWED_HOSTS"
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_READING = frozenset({"GET", "HEAD", "OPTIONS"})


def _host_name(host: str) -> str:
    """Return a ``Host`` header without its port, or nothing if it is malformed."""
    try:
        return urlsplit(f"//{host}").hostname or ""
    except ValueError:
        return ""


def _is_same_site(origin: str, host: str) -> bool:
    try:
        return urlsplit(origin).netloc.lower() == host.lower()
    except ValueError:
        return False


class LocalOnly:
    """Checks where requests come from, since there is no authentication.

    A site can point its own name at this computer, and then read and send what it
    wants: only the ``Host`` header tells. It can also send a request without
    reading the answer: ``Origin`` tells.
    """

    def __init__(self, app: ASGIApp, environment: Environment) -> None:
        """Wrap an application.

        :param environment: Names more hosts, separated by commas.
        """
        self._app = app
        self._environment = environment

    def _problem(self, method: str, headers: Headers) -> str | None:
        """Return why a request is refused, or None."""
        host = headers.get("host", "")
        more = (self._environment.get(HOSTS_VARIABLE) or "").lower().split(",")
        allowed = LOCAL_HOSTS | {name.strip() for name in more if name.strip()}
        if _host_name(host) not in allowed:
            return (
                "This server does not answer to this host name. Use localhost, or "
                f"add the name to {HOSTS_VARIABLE} on the server."
            )
        origin = headers.get("origin")
        if method in _READING or origin is None or _is_same_site(origin, host):
            return None
        return "Another web site cannot send requests to this server."

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Answer a request, or refuse it."""
        app = self._app
        if scope["type"] == "http":
            problem = self._problem(scope["method"], Headers(scope=scope))
            if problem is not None:
                app = JSONResponse({"detail": problem}, 403)
        await app(scope, receive, send)
