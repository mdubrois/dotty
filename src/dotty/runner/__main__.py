"""Entry point of a worker: ``python -m dotty.runner``.

Reads one ``cook`` line after another from stdin, and answers on stdout.
"""

from __future__ import annotations

# system imports
import asyncio
import importlib
import io
import json
import os
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

# third-party imports
from pydantic import ValidationError

# local imports
from dotty.adapters.outbound.library_loader import import_library_module
from dotty.adapters.outbound.schedulers.process import is_file_reference
from dotty.adapters.outbound.schedulers.python_node import call_node
from dotty.application.failures import traceback_text
from dotty.application.validation import describe_error
from dotty.domain.errors import error_by_name
from dotty.domain.messages import Json
from dotty.domain.node import CookContext, InputSource, Node
from dotty.domain.services import SERVICE_METHODS

_LINE_LIMIT = 2**28


class _Output:
    """Writes the lines of the protocol, from any thread."""

    def __init__(self, file: io.BufferedWriter) -> None:
        self._file = file
        self._lock = threading.Lock()

    def send(self, message: dict[str, Any]) -> None:
        data = json.dumps(message).encode() + b"\n"
        with self._lock:
            self._file.write(data)
            self._file.flush()

    def log(self, level: str, message: str) -> None:
        self.send({"type": "log", "level": level, "message": message})

    def chunk(self, port: str, text: str) -> None:
        self.send({"type": "chunk", "port": port, "value": text})


class _LogText(io.TextIOBase):
    """Turns what node code prints into log messages."""

    def __init__(self, output: _Output) -> None:
        self._output = output
        self._line = ""

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        *lines, self._line = (self._line + text).split("\n")
        for line in lines:
            self._output.log("info", line)
        return len(text)

    def finish(self) -> None:
        if self._line:
            self._output.log("info", self._line)
            self._line = ""


class _Service:
    """A service whose methods are calls to the engine."""

    def __init__(self, name: str, worker: _Worker) -> None:
        self._name = name
        self._worker = worker

    def __getattr__(self, method: str) -> Callable[[Any], Any]:
        if (self._name, method) not in SERVICE_METHODS:
            raise AttributeError(f"{self._name} has no method {method!r}")

        async def call(request: Json) -> Json:
            return await self._worker.call(self._name, method, request)

        return call


class _Services:
    """Everything available as ``context.services`` in a worker."""

    def __init__(self, worker: _Worker) -> None:
        self.inference = _Service("inference", worker)
        self.embeddings = _Service("embeddings", worker)
        self.tools = _Service("tools", worker)
        self.tokens = _Service("tokens", worker)
        self.files = _Service("files", worker)
        self.web = _Service("web", worker)


def _read_inputs(inputs: dict[str, Any]) -> dict[str, Any]:
    return {
        name: (
            json.loads(Path(value["$file"]).read_text(encoding="utf-8"))
            if is_file_reference(value)
            else value
        )
        for name, value in inputs.items()
    }


def _write_outputs(outputs: dict[str, Any], folder: Path, limit: int) -> dict[str, Any]:
    sent = {}
    for name, value in outputs.items():
        text = json.dumps(value)
        if len(text) > limit or is_file_reference(value):
            path = folder / f"output-{name}.json"
            path.write_text(text, encoding="utf-8")
            sent[name] = {"$file": str(path)}
        else:
            sent[name] = value
    return sent


def _load_class(code: dict[str, Any]) -> type[Node]:
    module = (
        import_library_module(code["namespace"], Path(code["root"]), code["module"])
        if code["root"]
        else importlib.import_module(code["module"])
    )
    found: Any = module
    for part in code["class_name"].split("."):
        found = getattr(found, part)
    return found


class _Worker:
    """Cooks the nodes that the engine sends, one at a time."""

    def __init__(self, output: _Output) -> None:
        self._output = output
        self._calls: dict[int, asyncio.Future[Any]] = {}
        self._count = 0

    async def call(self, service: str, method: str, request: Json) -> Json:
        """Ask the engine to call a service."""
        accepts, returns = SERVICE_METHODS[service, method]
        self._count += 1
        number = self._count
        future = asyncio.get_running_loop().create_future()
        self._calls[number] = future
        self._output.send(
            {
                "type": "service_call",
                "id": number,
                "service": service,
                "method": method,
                "arguments": accepts.dump_python(request, mode="json"),
            }
        )
        try:
            return returns.validate_python(await future)
        finally:
            del self._calls[number]

    async def serve(self, reader: asyncio.StreamReader) -> None:
        """Read lines until stdin is closed."""
        async with asyncio.TaskGroup() as group:
            while line := await reader.readline():
                message = json.loads(line)
                if message["type"] == "cook":
                    group.create_task(self._cook(message))
                elif message["type"] == "service_result":
                    self._settle(message)

    def _settle(self, message: dict[str, Any]) -> None:
        future = self._calls.get(message["id"])
        if future is None or future.done():
            return
        error = message.get("error")
        if error is not None:
            future.set_exception(error_by_name(error["name"], error["message"]))
        else:
            future.set_result(message.get("value"))

    async def _cook(self, message: dict[str, Any]) -> None:
        printed = _LogText(self._output)
        sys.stdout = sys.stderr = printed
        folder = Path(message["output_dir"])
        try:
            cls = await asyncio.to_thread(_load_class, message["code"])
            context = CookContext(
                services=_Services(self),
                sink=self._output,
                node_uid=message["node_uid"],
                parent_uid=message["parent_uid"],
                node_path=message["node_path"],
                run_id=message["run_id"],
                category=message["category"],
                idempotency_key=message["idempotency_key"],
                env=message["env"],
                context_options=message["context_options"],
                sources={
                    name: InputSource(*source)
                    for name, source in message["sources"].items()
                },
            )
            inputs = await asyncio.to_thread(_read_inputs, message["inputs"])
            outcome = await call_node(cls, inputs, context)
            outputs = await asyncio.to_thread(
                _write_outputs, outcome.outputs, folder, message["inline_limit"]
            )
            reply = {
                "type": "result",
                "outputs": outputs,
                "inactive_outputs": list(outcome.inactive_outputs),
                "patch": outcome.patch,
            }
        except Exception as error:
            text = (
                f"Invalid value: {describe_error(error)}"
                if isinstance(error, ValidationError)
                else str(error)
            )
            name = type(error).__name__
            if isinstance(error, ValidationError) or name == "NodeCookError":
                name = ""
            reply = {
                "type": "error",
                "name": name,
                "message": text,
                "traceback": traceback_text(error),
            }
        printed.finish()
        self._output.send(reply)


async def _main() -> None:
    # Node code gets stderr as file 1, so that a program it starts cannot
    # write in the middle of the protocol.
    output = _Output(os.fdopen(os.dup(1), "wb"))
    os.dup2(2, 1)
    reader = asyncio.StreamReader(limit=_LINE_LIMIT)
    loop = asyncio.get_running_loop()
    await loop.connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(reader), sys.stdin
    )
    await _Worker(output).serve(reader)


if __name__ == "__main__":
    asyncio.run(_main())
