# Versions and conforming

Three versions, all semver, never mixed up:

| Field | Versions | Changed by |
| --- | --- | --- |
| `schema_version` | The JSON file format | Dotty maintainers |
| `version` on the graph | This particular graph | The graph author |
| `type_version` on a node | The node type the node was written for | The node author |

Bump a node type's patch version for a fix with unchanged ports, minor for new
optional ports, major for anything else. Below 1.0.0, minor may break ports.

When loading a node whose `type_version` is not the latest:

1. If that exact version is registered, use it. A library may ship several versions
   of a type side by side.
2. Otherwise apply its conform steps until a registered version is reached.
3. If the chain has a gap, or the file is newer than the installed type, raise
   `ConformError` naming the node path and both versions.

`load_graph(path, conform="latest")` skips step 1 and upgrades everything.
Every new version of a node type must ship a step from the previous version, even
if it changes nothing:

```python
@Shout.conform_step(from_version="0.1.0", to_version="0.1.1")
def rename_mark(node: ConformNode) -> ConformNode:
    """Rename the ``mark`` input to ``suffix``.

    :param node: The stored node, as a mutable description.
    :returns: The upgraded node.
    """
    node.rename_input("mark", "suffix")
    return node
```

- Steps are pure and deterministic. `rename_input` and `rename_output` also
  rewrite the edges attached to that port.
- Schema and graph versions use the same mechanism: `schema_conform_step` for the
  file format, and `graph_conform_step(graph_name, from_version, to_version)` for a
  graph's author.
- Loading never rewrites the file. It returns the graph and a `ConformReport`;
  the caller saves if they want to.
