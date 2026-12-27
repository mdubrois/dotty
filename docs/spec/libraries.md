# Libraries

`DOTTY_LIBRARY_PATH` lists library folders separated by `:`. They are loaded
in order, after `builtin`.

```text
my_library/
  library.json
  nodes/shout.py
  nodes/word_count/main.go
```

```json
{
  "namespace": "my_library",
  "description": "Text helpers.",
  "version": "0.1.0",
  "python_modules": ["nodes/shout.py"],
  "nodes": [
    {
      "name": "word-count",
      "description": "Count the words in a text.",
      "version": "0.1.0",
      "category": "generic",
      "runtime": "go",
      "entrypoint": "nodes/word_count/main.go",
      "inputs": {"text": {"type": "str"}},
      "outputs": {"count": {"type": "int"}}
    }
  ]
}
```

- `python_modules` hold registered node classes; `nodes` declares types written in
  other languages. Paths are relative to the library and must stay inside it. A
  type that calls a model adds `"consumes_tokens": true`.
- Import modules under `dotty_libraries.<namespace>`. Never edit `sys.path`.
- A duplicate namespace, a duplicate type and version, or a missing folder is an
  error naming both locations. `builtin` cannot be replaced.
- Loading a library runs its code. Document that libraries must be trusted.
