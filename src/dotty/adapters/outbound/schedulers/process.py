"""Child processes and the protocol they speak: one JSON object per line."""

from __future__ import annotations

# system imports
import asyncio
import contextlib
import json
import os
import signal
import sys
from collections import deque
from collections.abc import Awaitable
from pathlib import Path

# third-party imports
from pydantic import ValidationError

# local imports
from dotty.application.ports.scheduler import CookOutcome, CookRequest
from dotty.domain.errors import NodeCookError, NotStartedError, error_by_name
from dotty.domain.messages import Json
from dotty.domain.node import CookSink
from dotty.domain.services import SERVICE_METHODS, Services

PROTOCOL = 1
KILL_AFTER_SECONDS = 5
_LINE_LIMIT = 2**28
CODE_RUNNER = Path(__file__).parents[3] / "runner" / "code_node.py"
"""The program that cooks the code written in a node. It only needs Python."""


def python_interpreter(request: CookRequest) -> str:
    """Return the interpreter that a Python node must use."""
    own = request.execution.interpreters.get("python")
    if request.node_type.runtime == "host" or not own:
        return sys.executable
    return own


def check_may_leave(request: CookRequest) -> None:
    """Refuse to give the inputs of an encrypted cook to another program.

    Large values go through files, and the program could write others.

    :raises NotStartedError: If the cook is encrypted.
    """
    if request.encrypted:
        raise NotStartedError(
            "An encrypted cook graph only runs Python nodes in the process of the "
            "engine. Use the in-process scheduler, and no other interpreter or "
            "language for this node."
        )


def is_python(request: CookRequest) -> bool:
    """Tell whether a node is written in Python."""
    return request.node_type.runtime in ("host", "python")


def foreign_command(request: CookRequest) -> list[str]:
    """Return the command that runs a node in another language."""
    runtime, entrypoint = (request.node_type.runtime, str(request.node_type.entrypoint))
    if runtime == "file":
        return [entrypoint]
    if runtime == "code":
        return [python_interpreter(request), "-P", str(CODE_RUNNER)]
    default = {"ruby": "ruby", "go": "go", "rust": "cargo"}[runtime]
    program = request.execution.interpreters.get(runtime, default)
    return {
        "ruby": [program, entrypoint],
        "go": [program, "run", entrypoint],
        "rust": [program, "run", "--quiet", "--release", "--manifest-path", entrypoint],
    }[runtime]


def _write_inputs(request: CookRequest, *, use_files: bool) -> dict[str, Json]:
    """Return the inputs to send, moving large ones to files."""
    if not use_files:
        return request.inputs
    sent = {}
    for name, value in request.inputs.items():
        text = json.dumps(value)
        if len(text) > request.inline_limit or is_file_reference(value):
            path = request.output_dir / f"input-{name}.json"
            path.write_text(text, encoding="utf-8")
            sent[name] = {"$file": str(path)}
        else:
            sent[name] = value
    return sent


def is_file_reference(value: Json) -> bool:
    """Tell whether a value stands for the contents of a file."""
    return isinstance(value, dict) and value.keys() == {"$file"}


def _read_outputs(outputs: dict[str, Json], folder: Path) -> dict[str, Json]:
    """Read the outputs that a child process left in files."""
    folder = folder.resolve()
    result = {}
    for name, value in outputs.items():
        if is_file_reference(value):
            path = (folder / str(value["$file"])).resolve()
            if not path.is_relative_to(folder):
                raise NodeCookError(
                    f"Output {name!r} names a file outside output_dir. Write it inside."
                )
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as error:
                raise NodeCookError(
                    f"Cannot read the file of output {name!r}: {error}"
                ) from error
        result[name] = value
    return result


async def cook_message(request: CookRequest) -> bytes:
    """Return the line that asks a child process to cook a node."""
    python = is_python(request)
    use_files = python or request.node_type.definition.accepts_files
    inputs = await asyncio.to_thread(_write_inputs, request, use_files=use_files)
    message: dict[str, Json] = {
        "protocol": PROTOCOL,
        "type": "cook",
        "node_type": request.node_type.type_id,
        "inputs": inputs,
        "output_dir": str(request.output_dir),
        "context_options": dict(request.context_options),
        "node_uid": request.node_uid,
        "node_path": request.node_path,
        "run_id": request.run_id,
    }
    location = request.node_type.location
    if python and location is not None:
        message |= {
            "parent_uid": request.parent_uid,
            "category": request.category,
            "idempotency_key": request.idempotency_key,
            "inline_limit": request.inline_limit,
            "env": dict(request.env),
            "sources": {
                name: [source.path, source.category]
                for name, source in request.sources.items()
            },
            "code": {
                "namespace": location.namespace,
                "module": location.module,
                "class_name": location.class_name,
                "root": str(location.root) if location.root else None,
            },
        }
    return json.dumps(message).encode() + b"\n"


async def answer_service_call(
    services: Services, message: dict[str, Json]
) -> dict[str, Json]:
    """Make a service call for a worker and return the reply to send."""
    reply: dict[str, Json] = {"type": "service_result", "id": message.get("id")}
    name = (str(message.get("service")), str(message.get("method")))
    if name not in SERVICE_METHODS:
        error = {"name": "", "message": f"There is no service {name}."}
        return {**reply, "error": error}
    accepts, returns = SERVICE_METHODS[name]
    try:
        request = accepts.validate_python(message.get("arguments"))
        method = getattr(getattr(services, name[0]), name[1])
        value = returns.dump_python(await method(request), mode="json")
    except Exception as error:
        text = "invalid arguments" if isinstance(error, ValidationError) else str(error)
        return {**reply, "error": {"name": type(error).__name__, "message": text}}
    return {**reply, "value": value}


def _parse_line(line: str) -> dict[str, Json]:
    """Return the message of a line, empty if it is only text."""
    try:
        message = json.loads(line)
    except ValueError:
        return {}
    return message if isinstance(message, dict) else {}


class ChildProcess:
    """A program that cooks nodes, in its own process group."""

    def __init__(self, process: asyncio.subprocess.Process) -> None:
        """Wrap a process. Use ``start`` to create one."""
        self._process = process
        self._sink: CookSink | None = None
        self._tail: deque[str] = deque(maxlen=20)
        self._errors = asyncio.get_running_loop().create_task(self._read_errors())

    @classmethod
    async def start(
        cls, command: list[str], env: dict[str, str], folder: str | None
    ) -> ChildProcess:
        """Start a program.

        :param command: Program and arguments, never a shell command.
        :param env: Its whole environment.
        :param folder: Its working directory.
        :raises NotStartedError: If it cannot be started.
        """
        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                cwd=folder,
                start_new_session=True,
                limit=_LINE_LIMIT,
            )
        except (OSError, ValueError) as error:
            raise NotStartedError(
                f"Cannot start {command[0]}: {error}. Check that it is "
                "installed, or set its path in execution.interpreters, and that "
                "execution.working_dir exists."
            ) from error
        return cls(process)

    @property
    def alive(self) -> bool:
        """Whether the process is still running."""
        return self._process.returncode is None

    async def _read_errors(self) -> None:
        async for raw in self._process.stderr:
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            self._tail.append(line)
            if self._sink is not None:
                self._sink.log("info", line)

    async def _send(self, data: bytes) -> None:
        with contextlib.suppress(ConnectionError):
            self._process.stdin.write(data)
            await self._process.stdin.drain()

    async def cook(self, request: CookRequest, *, reuse: bool) -> CookOutcome:
        """Cook one node.

        :param request: The node.
        :param reuse: Whether the process stays alive for other nodes.
        :raises NodeCookError: If the node failed or the process died.
        """
        self._sink = request.sink
        await asyncio.to_thread(request.output_dir.mkdir, parents=True)
        await self._send(await cook_message(request))
        if not reuse:
            self._process.stdin.close()
        try:
            async with asyncio.TaskGroup() as group:
                last = await self._read(request, group, reuse=reuse)
        except BaseExceptionGroup as errors:
            raise errors.exceptions[0] from None
        if not reuse:
            await self._end(last)
        if last is None:
            raise await self._died()
        self._sink = None
        if last["type"] == "error":
            error = error_by_name(
                str(last.get("name", "")), str(last.get("message", ""))
            )
            if last.get("traceback"):
                error.add_note(f"\nIn the other process:\n{last['traceback']}")
            raise error
        outputs = last.get("outputs")
        if not isinstance(outputs, dict):
            raise NodeCookError("The result has no 'outputs' object.")
        return CookOutcome(
            await asyncio.to_thread(_read_outputs, outputs, request.output_dir),
            tuple(last.get("inactive_outputs", ())),
            last.get("patch"),
        )

    async def _read(
        self, request: CookRequest, group: asyncio.TaskGroup, *, reuse: bool
    ) -> dict[str, Json] | None:
        """Read lines until the result, or until the end of the output."""
        last: dict[str, Json] | None = None
        while (line := await self._read_line()) is not None:
            message = _parse_line(line)
            if message.get("type") not in ("result", "error"):
                self._relay(request, group, message, line)
                continue
            if last is not None:
                raise NodeCookError("The program sent more than one result or error.")
            last = message
            if reuse:
                return last
        return last

    async def _read_line(self) -> str | None:
        """Return the next line, or None at the end of the output."""
        try:
            raw = await self._process.stdout.readline()
        except ValueError as error:
            raise NodeCookError(
                "A line of the output is too long. Write the value to a "
                "file in output_dir."
            ) from error
        return raw.decode("utf-8", "replace").rstrip("\r\n") if raw else None

    def _relay(
        self,
        request: CookRequest,
        group: asyncio.TaskGroup,
        message: dict[str, Json],
        line: str,
    ) -> None:
        """Pass on what a program says before its result."""
        kind = message.get("type")
        if kind == "log":
            text = str(message.get("message", ""))
            request.sink.log(str(message.get("level", "info")), text)
        elif kind == "chunk":
            text = str(message.get("value", ""))
            request.sink.chunk(str(message.get("port")), text)
        elif kind == "service_call" and is_python(request):
            group.create_task(self._answer(request.services, message))
        elif line:
            request.sink.log("info", line)

    async def _answer(self, services: Services, message: dict[str, Json]) -> None:
        reply = await answer_service_call(services, message)
        await self._send(json.dumps(reply).encode() + b"\n")

    async def _end(self, last: dict[str, Json] | None) -> None:
        """Wait for a program that had only one node to cook."""
        try:
            async with asyncio.timeout(KILL_AFTER_SECONDS):
                code = await self._process.wait()
        except TimeoutError:
            await self.kill()
            return
        await self._errors
        if code != 0 and (last is None or last["type"] == "result"):
            raise await self._died()

    async def _died(self) -> NodeCookError:
        code = await self._process.wait()
        await self._errors
        tail = "\n".join(self._tail)
        if "No module named" in tail and "dotty" in tail:
            return NodeCookError(
                "The Python interpreter of this node does not have dotty "
                "installed. Install it there, or change execution.interpreters."
            )
        details = f" Last lines:\n{tail}" if tail else ""
        return NodeCookError(
            f"The process ended with code {code} and no result.{details}"
        )

    def _signal(self, number: int) -> None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(self._process.pid, number)

    async def kill(self) -> None:
        """Stop the process and everything it started."""
        self._sink = None
        if self.alive:
            self._signal(signal.SIGTERM)
            try:
                async with asyncio.timeout(KILL_AFTER_SECONDS):
                    await self._process.wait()
            except TimeoutError:
                pass
        # What it started may have ignored the first signal.
        self._signal(signal.SIGKILL)
        await self._process.wait()
        await self._errors


async def finish_anyway(work: Awaitable[None]) -> None:
    """Wait for some work, even if this task is cancelled meanwhile."""
    task = asyncio.ensure_future(work)
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise


async def run_once(command: list[str], request: CookRequest) -> CookOutcome:
    """Start a program, cook one node with it and let it exit."""
    check_may_leave(request)
    child = await ChildProcess.start(
        command, dict(request.env), request.execution.working_dir
    )
    try:
        return await child.cook(request, reuse=False)
    finally:
        await finish_anyway(child.kill())
