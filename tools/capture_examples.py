"""Cook every example graph and save a screen capture of the web page showing it.

``uv run python tools/capture_examples.py [name ...]`` writes ``docs/images/*.png``.
The name ``tabs`` is the image of the README, which shows two examples in two tabs.
It needs Google Chrome or Chromium; ``CHROME`` can name its program. It needs no API
key and calls no model: ``ScriptedModel`` gives the answers seen in the images.
"""

from __future__ import annotations

# system imports
import asyncio
import logging
import os
import shutil
import sys
import tempfile
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, ClassVar

# third-party imports
import uvicorn
from fastapi import FastAPI
from fastapi.responses import HTMLResponse

# local imports
from dotty.adapters.inbound.http import INLINE_VARIABLE, create_app
from dotty.application.run import RunRequest
from dotty.application.run_service import RunService
from dotty.bootstrap import default_registry, make_run_service
from dotty.domain.errors import DottyError
from dotty.domain.messages import ToolCall
from dotty.domain.services import InferenceReply, InferenceRequest, ModelRef
from dotty.domain.usage import TokenUsage

ROOT = Path(__file__).parents[1]
GRAPHS = ROOT / "examples" / "graphs"
IMAGES = ROOT / "docs" / "images"
CHROMES = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "google-chrome",
    "chromium",
)
PARALLEL_CHROMES = 3
CHROME_SECONDS = 40

INPUTS: dict[str, dict[str, Any]] = {
    "hello": {"name": "Ada"},
    "branches": {"text": "Is it raining?"},
    "for-each": {"words": ["graph", "node", "edge"]},
    "nested": {"name": "  ada   lovelace "},
    "capital": {},
    "explainer": {"topic": "tides"},
    "compare": {"topics": ["tides", "waves"]},
    "tools": {"question": "Is it warmer in Lisbon or in Oslo?"},
    "discussion": {
        "question": "What is the capital of France?",
        "follow_up": "Which river crosses it?",
    },
    "agent-loop": {"user_prompt": "Say hello."},
}
"""What each example is cooked with. An example without an entry is an error."""

TABS = "tabs"
"""Name of the image with several tabs."""

TABS_EXAMPLES = ("explainer", "tools")
"""The examples in its tabs. The last one is on the screen."""

TABS_PAGE = """<!doctype html>
<iframe width="1440" height="810"></iframe>
<script>
  // Closing the frame keeps its tab in the session, as a reload does. The page then
  // shows that tab again, and opens the run of its own address in another one.
  const [first, last] = location.hash.slice(1).split(",");
  const frame = document.querySelector("iframe");
  frame.src = `/#${first}`;
  const timer = setInterval(() => {
    const cooked = '.graph_tab[data-status="cooked"]';
    if (!frame.contentDocument?.querySelector(cooked)) return;
    clearInterval(timer);
    frame.remove();
    location.replace(`/#${last}`);
  }, 50);
</script>
"""
"""Opens two runs, one after the other, in the same tab of the browser."""

ANSWERS = {
    "what is the capital of france?": "The capital of France is Paris.",
    "which river crosses it?": "The Seine crosses Paris.",
    "say hello.": "Hello!",
    "tides": "Tides are the rise and fall of the sea caused by the Moon and the Sun.",
    "waves": "Waves are ripples that the wind makes on the surface of the sea.",
    "is it warmer in lisbon or in oslo?": "Lisbon is warmer: 24 °C against -3 °C.",
}
COMPARISON = "Both move the sea. Gravity causes tides, and the wind causes waves."


class ScriptedModel:
    """Answers the examples without calling a model."""

    async def complete(
        self, request: InferenceRequest, on_text: Callable[[str], None]
    ) -> InferenceReply:
        """Return the answer written in this file for the last prompt."""
        calls: tuple[ToolCall, ...] = ()
        if request.tools and request.messages[-1].role != "tool":
            calls = tuple(
                ToolCall(id=city, name="get_weather", arguments=f'{{"city": "{city}"}}')
                for city in ("Lisbon", "Oslo")
            )
        text = "" if calls else self._answer(request)
        on_text(text)
        return InferenceReply(
            text=text,
            tool_calls=calls,
            finish_reason="tool_calls" if calls else "stop",
            usage=TokenUsage(input_tokens=40, output_tokens=20, model=request.model),
        )

    @staticmethod
    def _answer(request: InferenceRequest) -> str:
        prompts = [item.content for item in request.messages if item.role == "user"]
        last = prompts[-1].strip().lower()
        if last in ANSWERS:
            return ANSWERS[last]
        return ANSWERS["tides"] if last.endswith("explain:\n\ntides") else COMPARISON

    async def context_window(self, request: ModelRef) -> int | None:
        """Return the same window for every model."""
        return 200_000


class ScriptedEnvironment:
    """The environment of this program, with a key that opens nothing.

    The page may read the files of ``graph-file`` nodes, as ``docs/human.md`` sets it.
    """

    values: ClassVar = {"OPENROUTER_API_KEY": "not-a-key", INLINE_VARIABLE: "1"}

    def get(self, name: str) -> str | None:
        """Return a variable."""
        return self.values.get(name) or os.environ.get(name)


def make_service() -> RunService:
    """Return a run service that asks ``ScriptedModel`` only."""
    service = make_run_service(default_registry(), environment=ScriptedEnvironment())
    adapters = replace(service.adapters, inference={"openrouter": ScriptedModel()})
    return RunService(service.registry, adapters)


def find_chrome() -> str:
    """Return the program of the browser.

    :raises DottyError: If there is none.
    """
    for name in (os.environ.get("CHROME", ""), *CHROMES):
        if name and (found := shutil.which(name)):
            return found
    raise DottyError("Chrome was not found. Install it, or set CHROME to its program.")


async def capture(chrome: str, address: str, image: Path) -> None:
    """Save what the browser shows at an address.

    :raises DottyError: If the browser saved nothing.
    """
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        shot = Path(profile, "shot.png")
        process = await asyncio.create_subprocess_exec(
            chrome,
            "--headless=new",
            "--no-first-run",
            "--hide-scrollbars",
            "--force-device-scale-factor=2",
            "--window-size=1440,810",
            "--virtual-time-budget=8000",
            f"--user-data-dir={profile}/profile",
            f"--screenshot={shot}",
            address,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            await asyncio.wait_for(process.wait(), CHROME_SECONDS)
        except TimeoutError:
            process.kill()
            await process.wait()
        try:
            await asyncio.to_thread(shutil.move, shot, image)
        except FileNotFoundError as error:
            raise DottyError(
                f"{image.name}: the browser saved no image of {address}."
            ) from error


async def cook(service: RunService, name: str, cooks: str) -> str:
    """Cook an example, and return the id of its run.

    :raises DottyError: If it does not cook.
    """
    request = RunRequest(inputs=INPUTS[name], cook_folder=cooks)
    run = await service.start(GRAPHS / f"{name}.json", request)
    result = await run.result()
    if result.status != "cooked":
        raise DottyError(f"{name} did not cook: {result.errors}")
    logging.info("%s %s", name, result.outputs)
    return run.run_id


async def cook_and_capture(
    service: RunService, port: int, name: str, chrome: str, cooks: str
) -> None:
    """Cook an example, or those of the tabs, then save the image."""
    examples = TABS_EXAMPLES if name == TABS else (name,)
    runs = [await cook(service, example, cooks) for example in examples]
    page = TABS if name == TABS else ""
    image = IMAGES / f"{name}.png"
    await capture(chrome, f"http://127.0.0.1:{port}/{page}#{','.join(runs)}", image)
    logging.info("%s", image.relative_to(ROOT))


def make_app(service: RunService) -> FastAPI:
    """Return the server of the web page, with the page that opens several tabs."""
    app = create_app(service, ScriptedEnvironment())
    app.add_api_route(f"/{TABS}", lambda: HTMLResponse(TABS_PAGE))
    return app


async def capture_all(names: list[str]) -> None:
    """Serve the page, then capture examples, a few at a time."""
    chrome, service = find_chrome(), make_service()
    config = uvicorn.Config(make_app(service), port=0, log_level="warning")
    server = uvicorn.Server(config)
    limit = asyncio.Semaphore(PARALLEL_CHROMES)
    IMAGES.mkdir(parents=True, exist_ok=True)

    async def one(name: str, port: int, cooks: str) -> None:
        async with limit:
            await cook_and_capture(service, port, name, chrome, cooks)

    with tempfile.TemporaryDirectory() as cooks:
        async with asyncio.TaskGroup() as group:
            serving = group.create_task(server.serve())
            while not server.started:
                if serving.done():
                    raise DottyError("The server did not start.")
                await asyncio.sleep(0.05)
            port = server.servers[0].sockets[0].getsockname()[1]
            try:
                async with asyncio.TaskGroup() as captures:
                    for name in names:
                        captures.create_task(one(name, port, cooks))
            finally:
                server.should_exit = True


def main() -> None:
    """Capture the examples named in the arguments, or all of them."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    os.chdir(ROOT)
    examples = sorted(path.stem for path in GRAPHS.glob("*.json"))
    names = sys.argv[1:] or [*examples, TABS]
    if unknown := set(names) - INPUTS.keys() - {TABS}:
        raise SystemExit(f"Add inputs in {__file__} for: {', '.join(sorted(unknown))}")
    asyncio.run(capture_all(names))


if __name__ == "__main__":
    main()
