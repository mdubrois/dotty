"""The ``dotty`` command."""

from __future__ import annotations

# system imports
import argparse
import asyncio
import logging
import signal
import sys
from collections.abc import Sequence

# local imports
from dotty.application.run import Run, RunRequest
from dotty.application.run_service import RunService
from dotty.bootstrap import default_registry, make_run_service
from dotty.domain.cook_key import file_json
from dotty.domain.errors import DottyError
from dotty.domain.events import (
    Event,
    NodeFinished,
    NodeLog,
    NodeStarted,
    RunFinished,
    RunStarted,
)

COOKED, FAILED, INVALID, CANCELLED = 0, 1, 2, 130


def _pair(text: str) -> tuple[str, str]:
    name, separator, value = text.partition("=")
    if not separator or not name:
        raise argparse.ArgumentTypeError(f"{text!r} must be NAME=VALUE")
    return name, value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dotty", description="Cook graphs of AI nodes."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    cook = commands.add_parser(
        "cook", help="cook a design graph, or resume a cook graph"
    )
    cook.add_argument("graph", help="path of the graph file")
    cook.add_argument(
        "--scheduler",
        choices=("in-process", "out-of-process", "distributed"),
        help="where every node runs",
    )
    cook.add_argument("--cook-folder", metavar="PATH")
    cook.add_argument(
        "--input",
        metavar="NAME=VALUE",
        type=_pair,
        action="append",
        default=[],
        help="an input of the graph; repeatable",
    )
    cook.add_argument(
        "--context-option",
        metavar="NAME=VALUE",
        type=_pair,
        action="append",
        default=[],
        help="a context option; repeatable",
    )
    cook.add_argument(
        "--max-parallel",
        metavar="N",
        type=int,
        help="leaf nodes cooking at once; default 4",
    )
    cook.add_argument(
        "--data-collection",
        choices=("allow", "deny"),
        help="deny: only use model providers that do not collect the data",
    )
    cook.add_argument(
        "--zdr",
        action=argparse.BooleanOptionalAction,
        help="only use model providers that keep nothing (zero data retention)",
    )
    part = cook.add_mutually_exclusive_group()
    part.add_argument(
        "--target", metavar="NODE", help="cook this node and what it needs"
    )
    part.add_argument(
        "--from-node", metavar="NODE", help="also cook what comes after it"
    )
    cook.add_argument(
        "--recook",
        metavar="NODE",
        action="append",
        default=[],
        help="ignore the cached result of a node; repeatable",
    )
    cook.add_argument(
        "--recook-downstream",
        action="store_true",
        help="also recook everything after the recooked nodes",
    )
    cook.add_argument(
        "--fail-fast", action="store_true", help="stop at the first failure"
    )
    cook.add_argument(
        "--json",
        action="store_true",
        help="write events to stdout, one JSON object per line",
    )
    return parser


def _progress(event: Event) -> str | None:
    """Return the line that shows an event to a person."""
    match event:
        case RunStarted():
            return f"cook graph: {event.cook_path}"
        case NodeStarted():
            return f"cooking {event.node_path}"
        case NodeLog():
            return f"{event.node_path}: {event.level}: {event.message}"
        case NodeFinished():
            notes = [
                note
                for note in (
                    "from cache" if event.from_cache else None,
                    event.reason,
                    event.error,
                )
                if note
            ]
            detail = f" ({'; '.join(notes)})" if notes else ""
            return f"{event.status} {event.node_path}{detail}"
        case RunFinished():
            spent = event.usage.spent.total
            tokens = f"{spent.input_tokens} in, {spent.output_tokens} out"
            return f"run {event.status}; tokens: {tokens}"
    return None


async def _follow(run: Run, *, as_json: bool) -> None:
    async for event in run.events():
        if as_json:
            sys.stdout.write(f"{event.model_dump_json()}\n")
            sys.stdout.flush()
        line = _progress(event)
        if line is not None:
            sys.stderr.write(f"{line}\n")
        if isinstance(event, RunFinished) and not as_json:
            sys.stdout.write(file_json(event.outputs))


async def _cook(service: RunService, options: argparse.Namespace) -> int:
    run = await service.start(
        options.graph,
        RunRequest(
            text_inputs=dict(options.input),
            context_options=dict(options.context_option),
            cook_folder=options.cook_folder,
            scheduler=options.scheduler,
            max_parallel=options.max_parallel,
            target=options.target,
            from_node=options.from_node,
            recook=tuple(options.recook),
            recook_downstream=options.recook_downstream,
            fail_fast=options.fail_fast,
            data_collection=options.data_collection,
            zdr=options.zdr,
        ),
    )
    async with asyncio.TaskGroup() as group:
        loop = asyncio.get_running_loop()
        for number in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(number, lambda: group.create_task(run.cancel()))
        await _follow(run, as_json=options.json)
        result = await run.result()
        for number in (signal.SIGINT, signal.SIGTERM):
            loop.remove_signal_handler(number)
    return {"cooked": COOKED, "cancelled": CANCELLED}.get(result.status, FAILED)


def main(arguments: Sequence[str] | None = None) -> int:
    """Run the command line.

    :param arguments: Arguments, without the name of the program.
    :returns: The exit code.
    """
    options = _parser().parse_args(arguments)
    # Failures are shown as progress already.
    logging.basicConfig(level=logging.ERROR, stream=sys.stderr)
    try:
        service = make_run_service(default_registry())
        return asyncio.run(_cook(service, options))
    except DottyError as error:
        sys.stderr.write(f"{error}\n")
        return INVALID
    except KeyboardInterrupt:
        return CANCELLED


if __name__ == "__main__":
    sys.exit(main())
