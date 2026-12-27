# Storage, timing and events

Every cook of a leaf node writes one cook record, successful or not.

```text
<cook_folder>/
  graph-task-A-cook-2026-01-31-14-05-09.json    The cook graph
  graph-task-A-cook-2026-01-31-14-05-09/        Its data
    data.sqlite                                 Everything below, but large values
    values/<digest>.parquet                     One large value
    scratch/<cook_id>/                          output_dir, deleted after the cook
    lock
```

Write few files: a folder is created when something goes in it, `output_dir` only for a
node that runs in another program, and the cook file is saved only if it changed.

The database has the tables `records`, `cache` (cook key to current `cook_id`), `started`
(an action began, no result yet), `insertions` (the node a hook inserted), `logs`,
`messages`, `runs` (status, and node uid to `cook_id`) and `events`. The end of a cook is
one transaction: its record, its logs, its cache entry and the end of its `started` mark.
The database stays open during a run only, so that a server can keep many runs.

`Engine(store="filesystem")` writes JSON files instead, that any tool can read, and passes
the same contract tests. Use it also where SQLite cannot lock, such as a network folder.
A cook graph keeps the store it was created with.

```text
    artifacts/<cook_id>.json                    A cook record
    artifacts/<cook_id>.log.ndjson              Its logs
    cache/<cook_key>.json                       Points to the current cook_id
    cache/<cook_key>.started                    An action began, no result yet
    cache/<cook_key>.insertion.json             The node a hook inserted
    runs/<run_id>/run.json                      Status, and node uid to cook_id
    runs/<run_id>/events.ndjson                 All events, in order
    messages/<digest>.json                      One message, stored once
```

- A cook record has: `cook_id`, `cook_key`, `run_id`, `node_uid`, `node_path`, `type`,
  `type_version`, `status`, `inputs` (literals with dynamic variables unresolved, edges
  as `cook_id` references), `outputs`, `error`, `usage` and `timing`.
- Edges are recorded with the digest of the value they carried, as well as its
  `cook_id`.
- `timing` has `queued_at`, `started_at`, `finished_at` (UTC, ISO 8601) and
  `wait_ms` and `cook_ms` (monotonic clock). Containers report the elapsed time of
  the whole body and the sum of their children. A cache hit keeps the original
  timing.
- Write files atomically: temporary file, then rename.
- Outputs are stored complete, inline or by reference, because they are the cache. Add
  `.dotty/` to `.gitignore` and document that it may contain sensitive data.

## Encryption

`engine.start(..., cipher=...)`, like `cook` and `prepare`, encrypts everything that
this cook writes: the cook file, records, cache, logs, events, messages and large
values, with both stores. Without a cipher, files stay readable.

- A `Cipher` has `encrypt(data, context)`, `decrypt(data, context)` and
  `fingerprint(text)`. `AesGcmCipher(key)` uses AES-256-GCM with a random nonce, and
  keys derived from `key` with HKDF. The caller keeps the key: never write or log it.
- A cipher belongs to one cook, not to the engine, so each user can have their own key.
- `context` is the file name, or the table and row. It is authenticated, so one file
  cannot replace another. That of the cook file is constant, so it can be moved.
- Digests and cook keys in file names and database keys are replaced by their
  `fingerprint`: the digest of a short text would let anyone check a guess of it.
- Resuming needs the same cipher. Refuse, with `EncryptionError`, an encrypted file
  without a cipher and a readable cook file with one: never mix both in a cook graph.
- Only Python nodes in the engine's process can cook. Refuse `out-of-process`, other
  interpreters and other languages, which exchange large values through files.
- The logs of the process name the failed node but not its error, which could quote
  the data. The error is in the result.
- Not hidden: the name of the graph and the time, in the file name; sizes, dates and
  the number of files; random ids; in SQLite, also the start time of runs.
- Not encrypted: files that the code of a node writes itself, in `output_dir` or
  elsewhere, and what is sent to models and tools.
- The CLI and HTTP have no cipher option in 0.1.

## Values stored by reference

Cook records stay small. These values are replaced in them by
`{"$ref": "<path>", "digest": "...", "type": "...", "count": N}`:

- **Messages.** Each message is stored once. A history is a list of
  digests (`items` in its reference), so a long agent loop does not copy its whole history at every step.
- **Embeddings.** A `vector` is never written in a cook record, a log or an event. It
  goes to a Parquet file, whatever its size.
- **Large values.** Any other value above 1 MB as JSON goes to a Parquet file. The limit
  is `DOTTY_INLINE_LIMIT`, in bytes.

Parquet layout: one row per element for a list, else one row. Column `value` holds
vectors as fixed-size lists of `float32`, and `str`, `int`, `float` or `bool` as native
types. Anything else goes in a column `json` as text.

- Convert vectors to `float32` before passing them on, so that a value is the same
  whether it was just computed or read from the cache.
- Files are named by the digest of their content, and never change. Read them only when
  a node or a caller needs the value.
- References work the same in the API, the CLI and HTTP: large outputs are shown as
  references, and Python code gets the value. HTTP also returns a message by its digest.

## Events

Events are Pydantic models with `type`, `run_id`, `seq`, `time`, `node_uid` and
`node_path`:
`run_started`, `node_queued`, `node_started`, `node_log`, `node_chunk`,
`nodes_added` (nodes, edges, forwards and `generated_by`), `node_finished` (status,
`from_cache`, timing, usage, and the `error` and `traceback` of a failure) and `run_finished` (total usage).

- Streamed text is grouped: `node_chunk` carries what a port produced in the last
  50 ms, or since the last chunk when the port ends. One group is one event, both
  stored and sent live. Joining the chunks gives the complete output.
- A `traceback` includes the errors that led to this one. Like `error`, it hides secrets
  and leaves out the values that a validation rejected.
- `seq` starts at 1 and has no gaps. `run.events(after=seq)` replays, then follows.
- Subscribers read from the stored events, so a slow one never blocks cooking, and
  a late one misses nothing.
- `run.events()` ends once the lock of the cook graph is released: it can be cooked again.
