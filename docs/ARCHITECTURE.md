# Architecture

FastAPI serves the React application and authenticated API. SQL runs in isolated
DuckDB workers by default. Git stores project definitions, SQLite stores instance
metadata, and execution contexts retain result data.

`Services.open()` and `Engine` default to isolated execution and connection
authorization. Embedded callers explicitly select `isolated=False`; disabling
connection grants is a separate `enforce_access=False` option. Every engine owns
an `Access` service in either mode. `ContextPool` owns the connection configuration
used by launches, previews and cursor setup.

Within `execution/`, `runs.py` owns the run lifecycle. `launches.py` prepares its
snapshot, `journal.py` persists progress and recovers interrupted runs, `nodes.py`
and `python_nodes.py` execute code, `values.py` freezes computed variables, and
`publication.py` replaces and retires results. Partition runs call those services
through public methods.

## Modules

Paths below are relative to `src/duckpad/`.

| Modules | Responsibility |
| --- | --- |
| `app.py`, `cli.py` | Application wiring, lifecycle, static interface, startup and instance process lease |
| `api/`, `schemas.py` | Session, account, admin, project, worktree, Git, Job and result routes; HTTP errors and request dependencies |
| `auth.py`, `access.py`, `project_view.py` | Accounts, project authorization, membership views and editor snapshots |
| `services.py` | Service wiring shared by the API, tests and scripts |
| `models.py`, `store.py`, `migrations/`, `paths.py` | Instance schema, transactions and directory layout |
| `catalog.py`, `sealing.py`, `secret_references.py` | Connections, environments, secret encryption and server references |
| `projects.py`, `bundle.py`, `archive.py`, `merge.py` | Project files, snapshots, save conflicts, ZIPs and semantic merges |
| `project_files.py`, `identifiers.py`, `json_document.py`, `named_documents.py`, `project_schema.py`, `validation.py`, `processing.py` | File registry, identifier grammar, lossless JSON, per-output named documents, document schemas, ordered semantic validation and node processing inputs |
| `git/` | Git commands, worktrees, remote synchronization and account credentials |
| `templates.py`, `builtin_templates.py`, `components.py`, `graph.py` | SQL compilation, node contracts and graph expansion |
| `variables.py`, `partitions.py`, `partition_runs.py`, `partition_storage.py` | Value resolution, partition planning, attempts and retained artifacts |
| `engine.py`, `execution/`, `datasets.py`, `materialize.py` | Admission, workers, cancellation, publication, previews and invalidation |
| `published_datasets.py`, `published_copies.py` | Outputs offered to catalog readers: which runs update them, who reads what, their files and reading workers |
| `semantics.py`, `measures.py`, `dataset_semantics.py`, `semantic_suggestions.py` | What published datasets mean: `semantics.json`, aggregate formulas and the queries that compute them, what each reader gets, and the suggestions read in the flow |
| `verified_questions.py`, `assistant/question.py` | Questions on published datasets: the ones someone verified, checked again after each update, and one asked to the model with the catalog tools alone |
| `lineage.py`, `trace/`, `sqlast.py`, `partition_lineage.py` | SQL analysis and provenance over retained execution data |
| `agent_catalog.py`, `catalog_sql.py` | What agents find and read in published datasets: search, provenance, and the check and sealed worker of the SQL they write |
| `sandbox.py`, `sql_worker.py` | JSON RPC, worker processes and filesystem restrictions |
| `extensions.py`, `project_extensions.py` | Instance imports and versioned project requirements |
| `jobs.py`, `automation.py` | Reviewed execution targets and the versioned automation API |
| `assistant/` | Provider configuration, private conversations, tools and run approvals |
| `resources.py`, `example.py` | Machine resource counters and the Northstar fixtures |

The frontend's `api.ts` owns HTTP access. `routes.tsx` selects components in
`pages/`; `App.tsx` provides the signed-in layout. `shell.ts` and `worktree.tsx`
share session and working-branch state. `toasts.ts` holds the toasts that any
component or helper shows, and `Toaster.tsx` renders them in that layout. See [Contributing](../CONTRIBUTING.md)
for source layout and checks.

## Files and data

The instance directory holds `instance.sqlite`, projects, worktrees, uploads,
extensions and exports. Its default master key is `duckpad-master.key`; operators
can supply it separately. The directory uses mode 0700 and SQLite uses 0600.

Project repositories contain the [declarative files](AUTHORING.md#project-layout-and-python-dependencies).
They exclude source data, results, virtual environments and instance settings.
Running an old project commit still uses the current connection catalog.

SQLite stores accounts, access grants, configuration, Jobs, scenarios, conversations, save
conflicts and execution history. `Store` encrypts connection secrets, provider
keys, the SSO client secret and SSH private keys on write; services decrypt them
on read. Passwords, sessions, API tokens and the OAuth codes and tokens of authorized apps are hashed. See
[persistence](../docs/PERSISTENCE.md) for transactions and migrations, and
[installation](INSTALLATION.md#secrets-and-the-master-key) for key management.

Ordinary result tables live in a worktree/environment DuckDB context and disappear
on backend shutdown. Partitions also retain immutable disk artifacts for
collection and bounded previews. History persists independently.
Export downloads use separate saved copies of the latest successful exported
bytes. See [results](RESULTS.md) and [partitions](PARTITIONS.md).

## Settings scopes

| Scope | Entry point | Contents |
| --- | --- | --- |
| Instance | Instance settings | Accounts, SSO, assistant, Git hosts, environments, connections, extension imports and SQL resources; instance admins configure them |
| Project | Project settings | Membership, connection grants and deletion; project admins manage membership, instance admins grant connections |
| Project definition | Workspace tabs | Flow, SQL, documentation, variables, views and extension requirements; versioned with the branch |
| User | Account menu → User settings | Password, API tokens, authorized apps, SSH key, language, theme and link style |

Language, theme and link style are browser-local, shared by accounts using that browser.
Project roles and permissions are listed in the
[access matrix](INSTALLATION.md#accounts-and-project-access).

## Browser navigation

Page addresses are part of the 1.0 contract: people paste them in tickets, chats
and documentation, and agents receive review links. A 1.x release keeps the
paths and query parameters below working; anything else in an address is
internal and can change.

| URL | Destination |
| --- | --- |
| `/projects` | Project dashboard |
| `/projects/:projectId/jobs` | Jobs and scenarios |
| `/projects/:projectId/settings/:section` | Project settings: `participants`, `connections`, `python`, `partitions`, `extensions` or `general`; `/projects/:projectId/settings` opens `participants` |
| `/worktrees/:worktreeId/:tab` | A working branch: `flow`, `code`, `documentation`, `variables` or `history` |
| `/instance-settings/:section` | Instance configuration: `users`, `sso`, `assistant`, `git-hosts`, `environments`, `notifications`, `connections`, `extensions`, `sql-resources` or `monitoring`; `/instance-settings` opens `users` |
| `/user-settings/:section` | Account settings: `password`, `ssh-key`, `api-tokens` or `authorized-apps`; `/user-settings` opens Preferences |
| `/run-approvals/:approvalId` | Review of a run an external agent requests ([MCP](MCP.md#the-human-decision)) |
| `/oauth/authorize` | OAuth authorization of an app, with the OAuth query parameters ([MCP](MCP.md#protocol-reference)) |

Worktree IDs avoid putting branch names or paths in URLs. Query parameters:

| Parameter | Pages | Meaning |
| --- | --- | --- |
| `environment` | Branch tabs, project pages | A configured environment; an unknown one falls back to the first |
| `worktree` | Project pages | The branch the page belongs to: its tabs, search and branch-level settings (`python`, `partitions`, `extensions`) use it; without it, the project's last opened branch, then its main branch |
| `node` | `flow` | Selects and reveals a node; nodes inside component instances are written `instance::node` |
| `lineage`, `output`, `column`, `direction` | `flow` | Opens lineage on a node (`lineage`, same path syntax as `node`), its output port, a column, and `direction=impact` for downstream impact instead of origin |
| `dataset`, `row`, `partition` | `flow` | With `lineage`, `output` and `column`, explains one cell of a materialized result: the result's dataset ID, the row position and the JSON partition context. The link stops resolving once that result is recalculated |
| `file` | `code` | Opens a project file by its path |
| `variable` | `variables` | Selects a variable |
| `run` | `history` | Opens a run |

Other query parameters (returns from instance settings, extension prefills, sign-in
errors) and the one-time `#setup=` link printed at first launch are internal.
Unknown routes show a not-found screen; inaccessible resources show an
unavailable screen.

Sign-in preserves a validated internal destination, including across OIDC.
Code drafts survive tab changes within a worktree. The flow's editors (Inspector,
node documentation, docked code editor) save after a typing pause, on blur and on
close, and navigation waits for them. Leaving with drafts that need an explicit
save, or after a failed autosave, requires confirmation; reloads use
`beforeunload`. Responses from an old worktree cannot replace the current snapshot.

FastAPI's final route serves the application shell for direct navigation. API
routes, `/assets` and the optional `/site` documentation mount precede it.

## Save and capture

A UI save includes its base revision. The writer compares that revision, current
files and the proposal. Disjoint fields merge; conflicting edits retain all three
versions in SQLite for resolution. Invalid saves are still committed and diagnosed.
A save reports the commit it created. Canvas undo posts that commit to
`/revert`, which saves its inverse with the same three-way merge (base: the
commit, proposal: its parent), so later independent edits remain; reverting the
undo commit redoes the change. The page keeps these commits per session.
Computation conflicts block affected execution scopes; metadata-only conflicts do
not. Resolution rechecks current files before writing.

The watcher batches external edits after 500 ms of inactivity. UI saves suppress
duplicate watcher commits. Workspace launches first save pending editor drafts;
the backend finalizes external batches and captures committed files through
`git archive`. A failed save prevents launch.

Static comparisons and computation fingerprints share the node inputs defined in
`processing.py`: executable code, parameters, enabled extensions, partition plans,
and Python modules, dependency manifests and lockfiles for Python nodes. Fingerprints
also include input results, the Python runtime and non-secret connection settings.
Layout, labels and documentation do not count.
Variables count by their resolved type and value in the selected environment.
Credential rotation preserves validity; missing secret references block connection
use without marking its existing results stale. Edits never start a run.

The project file registry maps each supported path to its bundle section, merge
strategy and comparison entity. Structural errors identify the affected file before
graph expansion; validation preserves independent manifest and module diagnostics.
Malformed optional JSON stays editable without changing its original text. Computed
variable graph diagnostics belong to `value_sources.py`; validation runs expansion,
partition planning, variable checks and shared view checks in that order.

Save callers choose an explicit commit context (workspace, external, import or
conflict resolution). A supplied commit message overrides the semantic summary,
including dependency locking and documentation pruning. Compiled statements carry
one `sql` field through filtering, execution and the run log.

## Execution service

The engine reserves the worktree before preparation and keeps it reserved through
execution, cancellation and cleanup. A second launch, including in another
environment, receives 409; it is not queued. Other worktrees can run concurrently.
Jobs own separate read-only worktrees and use the same execution machinery.

Accepted runs capture the commit, graph, parameters, variables, environment and
connection settings. Requested ancestors run once in dependency order, including
sources with valid prior results. A launch can ask to keep valid results instead
(`reuse`), as the interface does: a node then keeps its outputs when they are
valid for the captured definitions and were computed from the kept outputs of all
its inputs. The requested node and nodes without outputs always run. A kept node
runs after all when a value calculated by the run changes its definition; what
reads it then turns stale. A partitioned node keeps its keys instead: unless the
launch chooses keys, only those whose result is missing, failed, stale or computed
from another generation of an input run, and what collects the keys is kept when
none ran. Computed variables and partition manifests have
a value phase before their consumers. Independent branches continue after failure;
descendants of a failed node are blocked.

Each node stages its outputs and publishes them together after all queries and
error checks pass. Failure or cancellation retains its previous successful set as
stale; descendants cannot consume it as a fallback. Publication rechecks current
fingerprints, so an edit during execution cannot make outdated results valid.

The compiler checks each query or write against the node's declared inputs,
resources and connections. It resolves CTE names in their scope, as DuckDB does,
so a CTE declared in one subquery never makes the same name local elsewhere, and
`COPY` writes only to a declared destination or file parameter, or into a
declared connection. A node without outputs can write externally; run records
mark it with `writes_external` to track the write outcome.

### Connection changes

Saving connection settings or granting a connection preserves results. At the
next run, the engine compares the worker's attached setup with current settings,
including resolved secrets. A changed setup requires a replacement worker.
Tables and views transfer through a temporary DuckDB file, preserving row IDs.
Readers interrupted by the transfer must reload; readers that start while the new
worker loads the tables wait for them, and status requests do not wait.

A worker sets up each granted connection separately. A connection that fails, such
as an unreachable server or a wrong password, blocks only the nodes that use it,
with its error; the next run that uses it tries it again in a new worker. A worker
that has not started after 300 seconds is stopped, and PostgreSQL connections wait
at most 30 seconds for their server unless their options set `connect_timeout`
(or the server's environment sets `PGCONNECT_TIMEOUT`). If the replacement worker
cannot start, the launch is refused and the prior results remain. Attached
database files require releasing their locks first. A failure while loading
transferred tables can reset the context without results. Deleting a connection or revoking a
grant closes affected workers and requires idle projects. Extension imports and
environment changes can also clear contexts.

### Cancellation and recovery

Stop sets a cancellation token and interrupts the active cursor. No later node
starts; admission remains locked until cleanup finishes. During preparation, Stop
also stops a worker that is still starting and interrupts the copy of results
from the replaced worker. Completed external writes
remain completed, and interrupted writes can have partial or unknown outcomes.

Run records persist at admission and node/status transitions with SQL, timings,
redacted configuration and write outcomes. The record is synced to disk at
admission, whenever a node that writes outside Duckpad starts or ends, and when
the run ends. Other progress updates commit without waiting for the disk: an
operating system crash or a power loss can undo the latest of them, never an
external write outcome. Startup marks unfinished records interrupted; it never
resumes computations or repeats exports automatically.

### Scheduling decision

[Jobs and the automation API](AUTOMATION.md) support external schedulers.
[Scenarios](JOBS.md#scenarios) add an in-process scheduler: a thread checks the
stored next occurrence of each enabled schedule every 10 seconds and launches
through the same admission as a manual run. Webhook deliveries use the versioned
API. There is no persistent execution queue: a busy trigger is refused and
recorded, and a scenario run interrupted by a restart is not resumed.
Unimplemented automation proposals are tracked separately in the
[design record](../docs/design/JOB_AUTOMATION.md#delivery-plan).

## Lineage concurrency

Public views expose the original query columns. Private tables retain stable row
identities, input witnesses and grouping keys where supported.
Unsupported lineage never changes query results; the
[coverage matrix](LINEAGE.md) lists the limits.

Each lineage request registers its generation and dependencies. Recalculation
interrupts affected readers and waits for them before retiring tables. The browser
discards late responses and requires selecting a new result explicitly. Unrelated
lineage requests remain active.

## HTTP surface

The stable `/api/v1` contract covers Job discovery, launch, waiting, cancellation,
partitions and text logs. Its schema is `/api/v1/openapi.json`.
`duckpad run` uses this contract without importing the server or DuckDB.
Other `/api` routes are internal UI contracts; request shapes live in `schemas.py`
and the `api/` routers. Each router accepts a shared `Context` and declares its
resource permissions through dependencies in `api/security.py`. Authentication
and origin checks run before dispatch; blocking authentication and authorization
use the thread pool. `tests/test_access.py` inventories the access level of every
internal route outside the assistant router, and of every automation route.

`api/http.py` owns cookies, error responses, upload names and security headers;
`uploads.py` admits bounded upload bodies before multipart parsing.
The export download route explicitly permits same-origin framing, including its
JSON errors. Other responses deny framing. `api/deps.py` holds the partition query
of result routes and the requester identity shared with the automation API.
Structural project edits use `Projects.transform` to check and write one revision
under the same lock.

Protected routes accept session authentication or a bearer API token. API tokens
use their owner's current permissions and cannot manage SSH keys or perform
network Git. Browser mutations reject a mismatched Origin. Login and OIDC
handshake routes are public, as are the OAuth registration, token and revocation
endpoints, where apps present their own credentials. Access tokens that apps
receive through OAuth (`dpo_`) are refused outside `/api/agent` and on any other
origin than the one they were issued for; see [external agents](MCP.md#web-apps-and-oauth).
API tokens created with the agent-only or catalog-only access are refused outside
`/api/agent` too, where `catalog` ones only open the tools of `assistant/catalog.py`.
The runs that agents request there are stored by `run_approvals.py`, and decided by
a signed-in Editor of the branch through `/api/run-approvals`, which no token can
call.

The SQL that agents write on published datasets, and the SQL that computes measures,
pass two independent barriers.
`catalog_sql.py` reads it with DuckDB's own parser and accepts one `SELECT` whose
relations, functions and clauses are all on its lists. Each accepted query then runs
in a worker of its own, which opens only the copies it names, read-only, with
external access off and its configuration locked, under limits on time, memory and
response size.

A run that updates datasets ends without waiting for their
[verified questions](CATALOG.md#verified-questions): `verified_questions.py` queues the
datasets, and one thread checks their questions, then those of the datasets that read
them, through the same workers as agents. No model is called. When agents fill the
workers, the check waits and tries again. A check that a restart interrupted, or new
definitions without new data, are caught up when someone opens the dataset.

Worktree execution and result operations require an explicit environment:

```http
POST /api/worktrees/{worktree}/runs
Content-Type: application/json

{"environment": "prod"}
```

Read results with
`GET /api/worktrees/{worktree}/preview/{node}?environment=prod`.
Export downloads also require `run={run}`. Missing environments return 422;
unknown ones return 404. The initial `dev` and `prod` entries are editable catalog
values, not API defaults.

## Error codes

Clients act on a stable code, never on the English text. An error response is
`{"error": "<English message>", "detail": {"code": "<snake_case_code>", ...}}`:
the parameters sit beside `code`, and the message stays readable on its own.
Server code raises it as `Problem(message, status, {"code": ..., ...})`.

Failed runs, nodes and partition attempts keep the same pair in their records:
`error` holds the English text and `error_detail` its code with parameters, or
null when the error has none. Records written before codes existed have no
`error_detail`, so the interface shows their text as is. Validation problems
carry `code` and, for Python contract problems, `line` beside `file` and `message`.

DuckDB catalog errors are classified once, when the node fails:
`missing_extension` names the `extension` and the missing `name`, and
`unknown_function` names the `function` that no loaded extension provides.

`frontend/src/errorCodes.json` lists every code the server emits with its
parameters, and `tests/test_error_codes.py` checks the list against the server
source. Translated codes show the `error_<code>` locale key, with `{parameter}`
placeholders filled from the detail. The interface keeps the English message of
untranslated codes, because it carries a DuckDB, Python, worker or validation
cause that no translation could restate; the interface still acts on their code.
`frontend/src/problems.ts` maps codes to text and falls back to the English
message for unknown codes. A new code goes into that list, with a key in every
locale when it is translated.

| Area | Translated codes | Untranslated codes |
| --- | --- | --- |
| Runs | `run_active` (`run`), `run_not_found`, `upstream_failed` (`nodes`), `confirmation_required` (`environments`, `variables`), `python_disabled`, `missing_extension` (`extension`, `name`) | `missing_inputs` (`inputs`), `project_extensions_failed` (`extensions`), `unknown_function` (`function`) |
| Previews | `python_preview`, `partitioned_preview` | `inputs_not_materialized` (`missing`), `preview_failed` (`diagnostic`) |
| Partitions | `partition_not_calculated` (`node`), `partition_not_retained`, `partition_none_retained`, `partition_incomplete` (`node`, `port`, `keys`), `partition_column_missing` (`column`), `partition_column_lossy` (`column`), `partition_not_found` | `partition_definition`, `partition_destination`, `partition_duplicate`, `partition_execution`, `partition_null`, `partition_schema`, `partition_selection`, `partition_storage`, `partition_type`, `invalid_value_source` |
| Saves and Git | `edit_conflict` (`id`), `revision_unavailable`, `branch_exists`, `invalid_branch_name`, `ssh_key_required`, `ssh_consent_required` (`url`) | `python_contract` (`line`) |
| Catalog | `connection_exists`, `connection_missing`, `connector_exists` | |
| Published datasets | `published_access_admin_only`, `published_columns_missing`, `published_columns_unknown`, `published_copy_failed`, `published_copy_missing`, `published_dataset_busy`, `published_dataset_not_found`, `published_dataset_waiting`, `published_identifier_taken` (`id`), `published_output_exists` (`id`), `published_output_partitioned` (`collectors`), `published_output_unmerged`, `published_rewrite_failed` | |
| Measures and relationships | `formula_bare_column` (`column`), `formula_construct`, `formula_excluded_column` (`column`), `formula_function` (`function`), `formula_not_aggregate`, `formula_unknown_column` (`column`), `relationship_repeats_rows` (`dataset`, `columns`, `count`), `relationship_types` (`column`, `type`, `other`, `other_type`), `relationship_unknown_column` (`dataset`, `column`) | `formula_refused`, `unknown_column`, `unknown_measure` |
| Verified questions | `question_answer_changed`, `question_answer_large`, `question_exists`, `question_not_found`, `question_other_dataset` (`dataset`), `published_output_missing` | |
| Jobs and scenarios | `job_busy` (`run`), `job_in_use` (`scenarios`), `job_not_found`, `target_unavailable`, `scenario_busy` (`run`), `scenario_disabled`, `scenario_not_found`, `scenario_run_not_found`, `webhook_disabled` | `invalid_project` (`errors`), `invalid_request` |

The automation API reuses these codes; see [error handling](AUTOMATION.md#handle-errors)
for the codes it documents.

## Authorization and execution isolation

The API checks the account and project role on every request. Invisible projects,
worktrees and runs return 404. Imports also require access to the source project.
Job result worktrees reject edits even by administrators.

An isolated SQL worker receives only authorized connections and enabled
extension requirements over JSON RPC. It inherits neither the API's environment
credentials nor SQLite descriptors. Before DuckDB starts threads, Linux Landlock
limits files to project resources/exports, granted storage roots, granted
database directories and read-only runtime libraries. Roots and database
directories are writable only when their connector declares `write`; read-only
roots stay read-only at the OS layer even if SQL names another connection.
Database journals require directory access, so each database and environment
should have a dedicated directory. Instance metadata, project Git metadata and
other projects stay outside the allowlist.

DuckDB then locks its configuration: external access is limited to allowed
paths, automatic extension loading/installing is disabled, and secrets are
temporary. Missing Landlock ABI 2+ causes an execution error with no
unrestricted fallback. Extensions remain trusted administrator-installed native
code. Remote connections act with their configured credentials; scope those
credentials and network egress accordingly. This is not a tenant resource quota
or a complete hostile-code hosting boundary.

The explicit [trusted local mode](INSTALLATION.md#trusted-local-mode) runs DuckDB
in a worker with the user's OS permissions. It retains HTTP authorization but has
no SQL filesystem isolation and must remain a single-user loopback installation.

Enabled [Python nodes](PYTHON.md) share that worker and its DuckDB connection,
using a locked project interpreter and a lightweight injected SDK. Only control
messages, schemas and preview pages cross the process pipes; tabular relations
stay in the worker. Native failures discard that context, and the next run
recomputes it. Linux workers prefer OOM termination via `oom_score_adj=1000`;
Python allocations have no separate quota. Network and same-user signals are
unconfined. Python is an opaque lineage boundary retaining captured parents.

Network Git uses the requesting account's key, trusted host configuration and
URL-bound consent. It never borrows the server account's credentials; see
[network credentials](GIT.md#network-credentials).

## Assistant boundary

Assistant tools recheck session, project access and configuration revision;
result tools also check connection grants. Writes use the project writer and
inverse merges for Undo. Runs require persisted approval bound to the proposed
configuration. There is no arbitrary SQL or network tool.

Each tool is a function registered with `@tool` (`assistant/registry.py`); its
options alone decide when a response offers it. `needs` is `read` (every page),
`data` (the instance's data-reading policy) or `write` (an open branch its user
can edit); `approval` defers every call to the user. A conversation is tied to
no page: each turn carries the page context it was sent from, and its
`Dependencies` hold who asks, from which page and under which policy. A reading
tool resolves the `Branch` it reads on every call, the open one or another the
user can open, so no tool reaches a branch without that check; editing and run
tools take no branch and act on the open one. Each tool call records what it
read on its chat card: later turns recheck those reads before earlier results
return to a provider. Once a conversation holds content of another project than
the open one, or connection details, an editing tool defers its save until the
user confirms its exact file changes, so planted text cannot move that content
into the open branch unseen.

Conversations belong to their author, without an administrator read override.
They store Pydantic AI message history in SQLite; simultaneous turns return 409.
Provider errors omit SDK response bodies. Tests disable real model requests.
See the [assistant guide](ASSISTANT.md) and its
[provider data contract](../docs/SPEC.md#ai-assistant).
