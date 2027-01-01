# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.4.1] - 2027-01-01

### Added

- Conform Changelog to Keep a Changelog format.

## [0.4.0] - 2026-12-29

### Added

- Tabs in the web page, to open several graphs and switch between them. Each tab keeps
  its own file, changes, undo, settings and run, and goes on cooking in the background.
  At most 4 tabs cook at once. Reloading the page shows its tabs again.
- A **?** icon in the web page, which opens the documentation.

### Changed

- In the web page, New, Open, a dropped file and Past cooks open a new tab instead of
  replacing the graph on the screen. A file or a cook graph that is already open shows
  its tab.

## [0.3.1] - 2026-12-29

### Added

- A light and dark theme toggle on the documentation site. It follows the system
  setting by default.

## [0.3.0] - 2026-12-28

### Added

- GitHub template for bug reports and feature requests.
- The web page shows the version of Dotty next to its name.
- `GET /version` in the HTTP API.

### Removed

- Node types that are not Python classes: the `ruby`, `go`, `rust` and `file` runtimes,
  and the `nodes` list of `library.json`, with `entrypoint` and `accepts_files`. A
  library that has a `nodes` key, even an empty one, no longer loads: remove the key and
  write those types in Python.

## [0.2.0] - 2026-12-28

### Added

- A Postgres store, `dotty.postgres.PostgresStore`, with `schema_sql` for the migrations
  and the extra `dotty[postgres]`. It works through PgBouncer in transaction mode.
- `Engine.open`, `Engine.delete_cook` and `Engine.delete_cooks`.
- `owner` on `cook`, `start` and `prepare`, for the Postgres store.
- `RunResult.cook_uid` and `CookGraph.ref`. A cook graph can be cooked by its uid.
- `Engine(environment=...)` and `Engine(inference=...)`.
- `CookChangedError`, `LeaseLostError` and `StoreError`. `Environment`,
  `InferenceProvider`, `InferenceRequest`, `InferenceReply` and `ModelRef` are public.
- `py.typed`.

### Changed

- `RunResult.cook_path`, `CookGraph.path` and the `cook_path` of `run_started` are `None`
  when the cook graph is in a database.
- The events of a run are sent to its followers before they are stored.
- Inside Dotty: `CookRepository` finds cook graphs by path or uid, and
  `ArtifactStore.write_graph` replaces `CookRepository.save`.

## [0.1.0] - 2026-12-28

### Added

- Initial release of Dotty with basic engine, cook graph handling, and file-based storage.