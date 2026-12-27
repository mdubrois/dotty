"""Build a graph in Python with the example library, then cook it.

No API key is needed: ``uv run python examples/shout.py``.
"""

# system imports
import sys
from pathlib import Path

# local imports
from dotty import Engine, Graph

LIBRARY = Path(__file__).parent / "libraries" / "text_tools"


def main() -> None:
    """Shout each word of a list."""
    engine = Engine(libraries=[LIBRARY])

    body = Graph("one_word", "Shout one word.", "0.1.0", registry=engine.registry)
    body.add_input("item", str)
    body.add_output("text", str)
    shout = body.add("text_tools:shout", name="shout")
    body.inputs.item > shout.inputs.text
    shout.outputs.text > body.outputs.text

    graph = Graph("shout_all", "Shout every word.", "0.1.0", registry=engine.registry)
    graph.add_input("words", list[str])
    graph.add_output("words", list[str])
    loop = graph.add("builtin:for-each", name="loop", body=body)
    graph.inputs.words > loop.inputs.items
    loop.outputs.text > graph.outputs.words

    result = engine.cook_sync(graph, inputs={"words": ["hello", "world"]})
    sys.stdout.write(f"{result.outputs['words']}\n")


if __name__ == "__main__":
    main()
