# Compatibility and upgrades

From version 1.0, Duckpad follows [semantic versioning](https://semver.org) for
the stable surfaces below. Before 1.0, a minor release can change them; its
release notes list each change under **Breaking changes**, with what to do.

## Stable surfaces

- **Project files.** `flow.json` records its file format as an integer in
  `"format"`. Duckpad migrates a project in an older format when it reads it, and
  saves it in the current one. It refuses a project in a newer format and asks
  for a newer Duckpad. Unknown fields are kept and reported as warnings. SQL
  directives that start with `-- @x-` are reserved for other tools and ignored.
  See [project files](AUTHORING.md).
- **The node grammar.** The `-- @param` declarations and the other
  [SQL directives](SQL.md#declarations), and the ids and parameters of the
  built-in templates.
- **The Python SDK.** `import duckpad as dp` and its SDK contract: a project
  declares the contract it targets, and a server accepts a range of contracts.
  The `pyproject.toml` of a Python project lists its own dependencies only; the
  server supplies DuckDB and Python. See [Python nodes](PYTHON.md).
- **The command line.** The commands, options and exit codes of `duckpad`
  ([installation](INSTALLATION.md#version-and-instance-diagnostics),
  [automation](AUTOMATION.md)).
- **Environment variables** that start with `DUCKPAD_`.
- **The automation API** under `/api/v1` ([automation](AUTOMATION.md)) and the
  names of the [MCP tools](MCP.md#tools-and-workflow).
- **Webhook and notification payloads** ([webhooks](AUTOMATION.md#trigger-a-scenario-with-a-webhook),
  [notifications](JOBS.md#notifications)).
- **The instance directory and its database.** A release upgrades an instance in
  place from any earlier release of the same major version, and from 0.29.0 or
  0.30.0 to any 1.x release. Before each migration, Duckpad keeps a copy of the
  database. A backup from an earlier release restores, then upgrades at the next
  start.

Everything else is internal and can change in any release: the `/api` routes
outside `/api/v1`, which the web interface uses; the database schema itself;
the worker modules and the rest of the `duckpad` Python package outside the SDK;
and files in the instance directory that these guides do not describe.

## Version numbers

For the stable surfaces, from 1.0:

- a **patch** release, such as 1.2.3, fixes bugs;
- a **minor** release, such as 1.3.0, adds features and can deprecate existing behavior;
- a **major** release, such as 2.0.0, can remove what was deprecated or change
  it; its release notes explain the migration.

A deprecation is announced in the release notes and in these guides. Where the
surface allows it, Duckpad also warns when it is used, for example among the
editor's problems or on the command line. A deprecated surface is removed
no earlier than the next major release.

## Supported versions

Fixes are released for the latest minor version. Security fixes follow the
[security policy](../SECURITY.md).

Downgrades are not supported: an older Duckpad refuses a database that a newer
one has upgraded. To go back, restore the backup taken before the upgrade with
the older version. See [upgrades and backups](INSTALLATION.md#upgrades-and-backups).

## Packages and images

Each release publishes `ghcr.io/hugues31/duckpad:X.Y.Z`. A stable release also
moves the tag of its line, `X.Y`, and from 1.0 the major tag `X`, plus `latest`.
Follow a line tag, as the [Docker instructions](INSTALLATION.md#run-with-docker)
do: pulling it again brings the compatible releases of that line, and changing
it is a deliberate upgrade. Pre-releases only publish their own version.

The Python package accepts the DuckDB minor version that its release was
validated with, and [offline extensions](OFFLINE_EXTENSIONS.md) follow it. A
newer DuckDB minor arrives with a Duckpad release.
