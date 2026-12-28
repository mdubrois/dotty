# Libraries

`DOTTY_LIBRARY_PATH` lists library folders separated by `:`. They are loaded
in order, after `builtin`.

```text
my_library/
  library.json
  nodes/shout.py
```

```json
{
  "namespace": "my_library",
  "description": "Text helpers.",
  "version": "0.1.0",
  "python_modules": ["nodes/shout.py"]
}
```

- `python_modules` hold registered node classes. Node types are written in Python only.
  Paths are relative to the library and must stay inside it.
- Import modules under `dotty_libraries.<namespace>`. Never edit `sys.path`.
- A duplicate namespace, a duplicate type and version, or a missing folder is an
  error naming both locations. `builtin` cannot be replaced.
- Loading a library runs its code. Document that libraries must be trusted.
