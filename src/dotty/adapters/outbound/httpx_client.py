"""Web requests with httpx."""

from __future__ import annotations

# system imports
import logging
import re
import ssl
from contextvars import ContextVar

# third-party imports
import httpx

# local imports
from dotty.adapters.outbound.bearer import bearer
from dotty.domain.errors import WebError
from dotty.domain.services import WebReply, WebRequest

_QUOTED = 300
_HEADER_NAME = re.compile(r"[\w!#$%&'*+.^`|~-]+", re.ASCII)
_HEADER_VALUE = re.compile(r"[\t -~]*")
_sending: ContextVar[bool] = ContextVar("sending", default=False)


def _is_loggable(record: logging.LogRecord) -> bool:
    """Keep addresses, which may hold data, out of the logs of httpx."""
    return not _sending.get()


for _name in ("httpx", "httpcore.connection", "httpcore.http11", "httpcore.proxy"):
    logging.getLogger(_name).addFilter(_is_loggable)


def _address(text: str) -> httpx.URL:
    try:
        url = httpx.URL(text.strip())
    except httpx.InvalidURL as error:
        raise WebError(f"The URL is not valid: {error}", acted=False) from error
    if url.scheme not in ("http", "https") or not url.host:
        raise WebError("The URL must start with http:// or https://", acted=False)
    return url


def _headers(request: WebRequest) -> httpx.Headers:
    """Return the headers of a request, without quoting a value in an error."""
    headers = httpx.Headers()
    for name, value in request.headers.items():
        text = value.strip()
        if not _HEADER_NAME.fullmatch(name) or not _HEADER_VALUE.fullmatch(text):
            raise WebError(
                f"Header {name!r} has characters that cannot be sent. Use ASCII, on "
                "one line, and no space in the name.",
                acted=False,
            )
        headers[name] = text
    if request.token:
        authorization = bearer(request.token)
        if authorization is None:
            raise WebError(
                "The token has characters that a header cannot hold. Check the "
                "variable that it names.",
                acted=False,
            )
        headers["Authorization"] = authorization
    return headers


def _check(response: httpx.Response, name: str) -> None:
    status = response.status_code
    if response.is_success:
        return
    if response.is_redirect:
        raise WebError(f"{name} redirects elsewhere ({status}). Use the final URL.")
    detail = response.text.strip()[:_QUOTED]
    text = f"{name} answered {status} {response.reason_phrase}. {detail}".strip()
    # A server that refuses a request (4xx) did not do what it asks.
    raise WebError(text, acted=status >= 500 or status == 408)


class HttpxClient:
    """Sends web requests, each once."""

    def __init__(self) -> None:
        """Create the client. Nothing is opened before the first request."""
        self._tls: ssl.SSLContext | None = None

    async def send(self, request: WebRequest) -> WebReply:
        """Send a request. Only a GET follows redirections.

        :raises WebError: If there is no answer, or if it is an error.
        """
        url = _address(request.url)
        # What follows the path can hold data or a password.
        name = f"{url.scheme}://{url.netloc.decode().rpartition('@')[2]}{url.path}"
        headers = _headers(request)
        # Reading the certificates is slow, so it is done once.
        self._tls = self._tls or httpx.create_ssl_context()
        mark = _sending.set(True)
        try:
            async with httpx.AsyncClient(
                verify=self._tls,
                timeout=request.timeout_seconds,
                follow_redirects=request.method == "GET",
            ) as client:
                response = await client.request(
                    request.method, url, headers=headers, content=request.body
                )
        except httpx.HTTPError as error:
            unsent = isinstance(error, httpx.ConnectError | httpx.ConnectTimeout)
            # The text of a protocol error quotes what it refuses.
            quotes = isinstance(error, httpx.LocalProtocolError)
            reason = "" if quotes else str(error)
            reason = reason or type(error).__name__
            raise WebError(f"{name}: no answer: {reason}", acted=not unsent) from error
        finally:
            _sending.reset(mark)
        _check(response, name)
        return WebReply(
            status=response.status_code,
            content_type=response.headers.get("content-type", ""),
            text=response.text,
        )
