#!/usr/bin/env python3
"""A stand-in for an interpreter, that misbehaves as the input text says."""

# system imports
import json
import sys

request = json.loads(sys.stdin.readline())
text = request["inputs"]["text"]
print("not json")
print(json.dumps({"type": "log", "level": "info", "message": "counting"}))
print("on stderr", file=sys.stderr)
if text == "error":
    print(json.dumps({"type": "error", "message": "cannot shout"}))
elif text == "exit":
    sys.exit(4)
elif text == "twice":
    for _ in range(2):
        print(json.dumps({"type": "result", "outputs": {"text": "1"}}))
elif text == "escape":
    outputs = {"text": {"$file": "/etc/hosts"}}
    print(json.dumps({"type": "result", "outputs": outputs}))
elif text == "file":
    path = f"{request['output_dir']}/text.json"
    with open(path, "w") as file:
        file.write('"42"')
    outputs = {"text": {"$file": path}}
    print(json.dumps({"type": "result", "outputs": outputs}))
else:
    outputs = {"text": text.upper()}
    print(json.dumps({"type": "result", "outputs": outputs}))
