# Build plan

## Milestones

Build one milestone at a time. Each ends with its tests passing and one commit or pull
request. Do not leave stubs for later milestones.

1. **Skeleton.** `pyproject.toml`, tool settings, import contracts, CI on Python 3.14.
2. **Domain.** Models, uids, ports, edges, topology, dynamic variables, JSON round trip.
   *Done when:* the file in [graphs.md](graphs.md) round-trips, building the same graph
   in Python produces the same JSON, and cycles, type mismatches and level-skipping
   edges are rejected.
3. **Cooking.** Registry, orchestrator, in-process scheduler, cook graphs and folders,
   resuming, cache, filesystem store, events, timing, hooks, node insertion, side
   effects, messages and values by reference, `text-node`, `merge-texts`, `merge-list`,
   `graph`.
   *Done when:* the cache consequences in [cooking.md](cooking.md) are tested, nested
   graphs cook with `max_parallel=1`, two independent nodes provably overlap, the design
   file is byte-for-byte unchanged after a cook, two cooks of it share no uid and no
   data, and resuming a finished cook file cooks nothing. Recooking to an identical
   output cooks nothing downstream, and an `unsafe` node interrupted before its result
   was stored is not repeated.
4. **Control flow.** `condition`, `for-each`, inactivity, generators, failure,
   cancellation.
   *Done when:* the same child has a different uid in every iteration of every loop, a
   test generator adds nodes after itself, a node already connected to it receives the
   forwarded value, and resuming the cook replays the patch from cache.
5. **Models and tools.** OpenRouter, `inference`, `embed-text`, `mcp-list-tools`,
   `tool-execution`, `agent-loop`, `post-inference`, `context-usage`, `compact-context`,
   auto-compaction, usage.
   *Done when:* a mocked two-step tool conversation completes, a model reply containing
   `${ENV_VAR.OPENROUTER_API_KEY}` stays literal, the key appears in no file, event or
   error, run usage equals the sum of the mocked responses, a fully cached run spends
   zero, a conversation above 80% of the window is compacted once to 40% before the
   inference and not again at the next step, `reasoning_details` is sent back unchanged,
   a 50-step loop stores each message once, and no cook record contains an embedding.
6. **Libraries and versions.** Library loading, conform steps, several versions of one
   type.
7. **Runtimes.** Out-of-process scheduler, worker pool, runner, protocol, other
   languages, scheduler and environment inheritance, timeouts.
   *Done when:* the scheduler contract tests pass for both schedulers, and the
   precedence argument, node, parent, default is tested.
8. **Interfaces and storage.** CLI, HTTP API, SSE, SQLite adapter. Postgres adapter
   in 0.2.
9. **Documentation.** README, runnable examples, one example library.

## Not in 0.1

The distributed scheduler (the name is reserved and raises an error), a graphical
editor beyond the [web page](interfaces.md#web-page), human approval and pausing, spending limits, authentication, Windows support,
custom loops that carry state between iterations, and providers other than OpenRouter.
Do not build these or add abstractions for them beyond the ports above.
