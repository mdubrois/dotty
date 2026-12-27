#!/usr/bin/env python3
"""A program that speaks the protocol without using dotty."""

# system imports
import json
import sys

request = json.loads(sys.stdin.readline())
assert sys.stdin.read() == ""
text = request["inputs"]["text"]
print("not json")
print(json.dumps({"type": "log", "level": "info", "message": "counting"}))
print("on stderr", file=sys.stderr)
if text == "error":
    print(json.dumps({"type": "error", "message": "cannot count"}))
elif text == "exit":
    sys.exit(4)
elif text == "twice":
    for _ in range(2):
        print(json.dumps({"type": "result", "outputs": {"count": 1}}))
elif text == "escape":
    outputs = {"count": {"$file": "/etc/hosts"}}
    print(json.dumps({"type": "result", "outputs": outputs}))
elif text == "file":
    path = f"{request['output_dir']}/count.json"
    with open(path, "w") as file:
        file.write("42")
    outputs = {"count": {"$file": path}}
    print(json.dumps({"type": "result", "outputs": outputs}))
else:
    outputs = {"count": len(text.split())}
    print(json.dumps({"type": "result", "outputs": outputs}))
