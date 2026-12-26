"""Cooks the code of one ``python-code`` node, then exits.

The code is imported as a module, in which ``inputs`` and ``outputs`` are already
defined. This program only uses the standard library, so that any Python 3.11
interpreter can run it. What the code prints goes to the logs of the node.
"""

from __future__ import annotations

# system imports
import importlib.util
import json
import os
import sys
import traceback
from pathlib import Path
from typing import Any

_MODULE = "python_code"


def _run(path: Path, inputs: dict[str, Any]) -> Any:  # noqa: ANN401
    """Import the file of the code, and return its ``outputs``."""
    spec = importlib.util.spec_from_file_location(_MODULE, path)
    module = importlib.util.module_from_spec(spec)
    module.inputs, module.outputs = inputs, {}
    sys.modules[_MODULE] = module
    spec.loader.exec_module(module)
    return module.outputs


def _line_of(error: BaseException, path: Path) -> str:
    """Return where in the code an error happened, if its text does not say."""
    frames = traceback.extract_tb(error.__traceback__)
    lines = [frame.lineno for frame in frames if frame.filename == str(path)]
    return f" (line {lines[-1]})" if lines else ""


def _reply(path: Path, inputs: dict[str, Any]) -> str:
    """Return the last line of the protocol: the result, or the error."""
    try:
        outputs = _run(path, inputs)
        if not isinstance(outputs, dict):
            raise TypeError("outputs must stay a dictionary")
        return json.dumps({"type": "result", "outputs": outputs})
    except BaseException as error:
        traceback.print_exc()
        message = f"{type(error).__name__}: {error}{_line_of(error, path)}"
        return json.dumps({"type": "error", "message": message})


def main() -> None:
    """Read the ``cook`` line, run the code and write its result."""
    message = json.loads(sys.stdin.buffer.readline())
    # The code gets stderr as file 1, so that it cannot write in the protocol.
    output = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    sys.stderr.reconfigure(encoding="utf-8", line_buffering=True)
    sys.stdout = sys.stderr
    sys.dont_write_bytecode = True
    inputs = message["inputs"]
    path = Path(message["output_dir"]) / "node_code.py"
    path.write_text(inputs.pop("code"), encoding="utf-8")
    output.write(f"{_reply(path, inputs)}\n".encode())
    output.flush()


if __name__ == "__main__":
    main()
