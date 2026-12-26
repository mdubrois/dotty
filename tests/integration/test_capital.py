"""The example graph, cooked from its file through the command line."""

# system imports
import json
from pathlib import Path

# local imports
from dotty.adapters.inbound.cli import main
from helpers import KEY, reply, sent

GRAPH = Path(__file__).parents[2] / "examples" / "graphs" / "capital.json"


def test_capital(api, folder, monkeypatch, capsys):
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    route = api.post("/chat/completions").mock(
        return_value=reply("The capital of France is Paris.")
    )
    before = GRAPH.read_bytes()
    assert main(["cook", str(GRAPH), "--cook-folder", str(folder)]) == 0
    output = capsys.readouterr()
    assert json.loads(output.out) == {"answer": "The capital of France is Paris."}
    assert sent(route)["messages"] == [
        {"role": "system", "content": "you're an assitant that answer to request"},
        {"role": "user", "content": "what is the capital of France?"},
    ]
    assert GRAPH.read_bytes() == before
    [cook_file] = folder.glob("*.json")
    assert main(["cook", str(cook_file)]) == 0
    assert route.call_count == 1
    assert KEY not in output.err + output.out
