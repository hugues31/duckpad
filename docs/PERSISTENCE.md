# Instance persistence

Duckpad stores instance metadata in SQLite through SQLModel. Alembic applies the
packaged revisions in `src/duckpad/migrations/versions/` before the application
starts serving requests. The `0001_v0_run_approvals` revision, released with
0.30.0, creates the business tables, including assistant conversations, API
tokens, the OAuth apps, authorizations, codes and tokens of agent connectors, the
run requests of agents, Jobs, idempotency keys, scenarios and their runs,
partitions and explicit artifact storage locations. It seeds the `dev` and `prod`
environments, but no connector or connection. `0002_text_timestamps_passwords`
drops the tables and columns that 0.30.0 no longer used, converts the
timestamps it stored as seconds since the epoch to text and the password hashes
to strings that name their parameters. `0003_scenario_idempotency` moves the
webhook delivery identifiers of scenario runs to `scenario_idempotency`, so that
webhooks and scenario launches follow the replay rule of Job idempotency keys.
`0004_shared_descriptions` stores the shared descriptions of connection
resources and who may edit them, `0005_data_catalog` the environment that feeds
the catalog and the cached schemas, `0006_published_datasets` the
[published datasets](#published-datasets), `0007_catalog_tokens` lets API
tokens open only the catalog tools of the agent API, and `0008_verified_answers`
stores the answers of [verified questions](#published-datasets).

Startup upgrades the database of an earlier release to the current revision, in
one transaction. Before that, it copies the database with SQLite's backup API to
`upgrade-copies/<time>-<revision>.sqlite` in the instance directory, named after
the revision the database was at, keeps the three newest copies and logs the new
one's path. Nothing is copied for a new database or one already current.
`duckpad backup` leaves the copies out of its archives.

Startup refuses a database whose revision this release does not know, without
changing it: a newer release upgraded it. It also refuses a nonempty database
without a revision, and one at a baseline of a 0.x release before 0.29.0: those
baselines were rewritten in place, so no release upgrades them. Start a new
instance for those, as described in [Installation](INSTALLATION.md#upgrade). Do
not stamp an old database with the current revision: its schema and data were
never converted.

Private assistant conversations belong to their author and are deleted with the
account; the `setting` table retains write-only provider configuration. Neither
is part of project export.

`job_idempotency`, keyed by Job and the hash of an idempotency key, stores a
canonical request hash, the accepted run and its seven-day expiry. Admission
serializes retries per Job, and the initial run and key are persisted in the
same transaction before starting the execution thread. Expired entries are
ignored on lookup and removed when another accepted key is written. Deleting
a Job removes its keys while retaining its run history.

`scenario`, keyed by its instance-wide slug, belongs to a project and stores its
steps, launch values, schedules with their next occurrence, webhook switch and
notification rules as JSON; steps name Jobs without foreign keys, and deleting a
used Job is refused. `scenario_run` cascades from its scenario; its snapshot
holds the trigger, requester, launch values, steps and notification deliveries.
Each scenario keeps its 500 most recent runs, and the runs that unexpired keys
admitted. `scenario_idempotency` follows `job_idempotency`: keyed by scenario,
source (`api` for an `Idempotency-Key`, `webhook` for a `Webhook-Id`) and the hash
of the key, it stores the request hash, the accepted run and the seven-day
expiry, and cascades from both. A refused webhook delivery stores no key: its
retries find the rejected run they update through the delivery identifier in its
trigger.

`oauth_client` holds the apps that registered dynamically, with their redirect
URIs and the hash of their secret if they have one, and cached copies of client
metadata documents, keyed by the document's address. `oauth_grant` is one
account's authorization of one app; it cascades from both, and its sliding
expiry follows refresh-token use. `oauth_token` stores access and refresh tokens
by hash and cascades from the grant, so revoking an authorization or
deactivating the account removes them; a rotated refresh token stays, marked
used, to detect its replay. `oauth_code` stores single-use authorization codes by
hash, with their PKCE challenge, until they expire. Expired rows are removed when
codes are exchanged and apps register; apps idle for 30 days without an
authorization are deleted, and a full table evicts the least recently used app
without one.

`api_token.scope` is `full`, `agent` or `catalog`; the last two are refused
outside `/api/agent`, where a `catalog` token only opens the tools that read
published datasets, as an app does whose `oauth_grant.scope` holds `catalog`.
The `agent_sql` settings record holds whether agents may write SQL on published
datasets. `run_approval` stores each run that an agent requests: the branch and
commit, the requesting account, the name and owner key of its token or app
authorization, the reviewed plan, the decision with its reviewer and time, and
the launched run. It cascades from the worktree and the requesting account;
deleting the reviewer or the run only clears the reference. Requests without an
answer are deleted once expired, and answered ones 30 days after their expiry,
when another request is made. The run snapshot keeps the request identifier and
the approver's name for the execution history.

Built-in connector definitions come with the release and are not stored: the
`connector` table holds custom connector types and administrators' overrides of
built-in ones. A connection can name a built-in connector without a stored row,
so its connector identifier has no database foreign key.

## Published datasets

`published_dataset`, keyed by its instance-wide identifier, belongs to a project
and names one output of its `main` branch by node and port. It stores what must
not travel with a merge: the name, the access and the lists of shown and hidden
columns. `data` describes the current copy: its file, row count, columns and
types, and the run, commit, branch or tag, Job, launch values and test results it
comes from, so that the page stays complete once that run has expired from the
history. `failure` holds the last update that failed. Descriptions stay in the
project files.

`verified_answer` holds, for a dataset and the digest of a query, what
[verified questions](CATALOG.md#verified-questions) must not write in Git: `reference`,
the rows that an Editor checked with who and when, and `state`, what the last check of the
query found, without any value of the data. `read` names the columns that both read, by
dataset: excluding one of them, unpublishing one of these datasets or deleting its project
deletes the answer. The question itself is in the project files. A reference holds 1 MB at
most.

Each copy is one immutable DuckDB file, `published/<project>/copy_<id>.duckdb` in
the instance directory, with only the shown columns, their exact types and the row
order of the result. Files are readable by the server account only, and outside
the paths granted to the [isolated workers](ARCHITECTURE.md#authorization-and-execution-isolation)
that run the SQL and Python of projects.

- **Update.** At the end of a successful run, its worker writes the shown columns
  to a file of its own temporary directory. The server copies that file, waits for
  the disk to hold it (`fsync`) and renames it into place. Once the run is stored
  as finished, one transaction switches all its datasets to their new copies; if
  it fails, they all keep the previous ones. A replaced file is deleted after its
  last reader.
- **Restart.** Copies are read again after a restart. Startup deletes the files
  that no row names, left by a server that stopped during an update.
- **Reading.** A separate worker, started for the first reader of a project, opens
  only the copies of that project, read-only, and stops after five idle minutes.
- **Size.** An instance holds one compressed copy of each dataset, and a second
  one for as long as an update or a reader needs it.
- **Backup.** `duckpad backup` includes the copies, and `duckpad restore` brings
  them back with the database that names them.

## Data model

```mermaid
erDiagram
    user ||--o{ session : authenticates
    user ||--o| ssh_key : owns
    user ||--o{ project_member : joins
    user ||--o{ git_consent : authorizes
    user ||--o{ oauth_grant : authorizes
    user ||--o{ api_token : creates
    user ||--o{ run_approval : requests
    worktree ||--o{ run_approval : reviews
    run |o--o| run_approval : launched_by
    oauth_client ||--o{ oauth_grant : receives
    oauth_grant ||--o{ oauth_token : issues
    oauth_client ||--o{ oauth_code : redeems
    project ||--o{ project_member : grants
    project ||--o{ project_connection : allows
    project ||--|{ worktree : contains
    project ||--o| git_remote : configures
    project ||--o{ git_consent : requires
    connector |o--o{ connection : defines
    connection ||--o{ project_connection : shared_with
    connection ||--o{ connection_environment : configures
    environment ||--o{ connection_environment : selects
    worktree ||--o{ conflict : retains
    worktree ||--o{ run : executes
    project ||--o{ scenario : schedules
    project ||--o{ published_dataset : publishes
    published_dataset ||--o{ verified_answer : answers
    scenario ||--o{ scenario_run : records
    scenario ||--o{ scenario_idempotency : replays
    scenario_run ||--o{ scenario_idempotency : admitted_by
    run ||--o{ artifact : captures
    run ||--o{ export_result : updates
    artifact |o--o{ export_result : downloadable

    user {
        string id PK
        string username
        string username_key UK
        string role
        boolean active
        string oidc_issuer
        string oidc_subject
        string password_hash
        int session_version
        json commit_identity
    }
    project {
        string id PK
        string name
        string main FK
        string created
    }
    worktree {
        string id PK
        string project FK
        string branch
        string path UK
    }
    run {
        string id PK
        string project FK
        string worktree FK
        string environment
        string status
        string started
        string finished
        float duration
        json snapshot
    }
    scenario {
        string id PK
        string project FK
        string name
        boolean enabled
        json steps
        json parameters
        json schedules
        boolean webhook
        json notifications
        string revision
    }
    scenario_run {
        string id PK
        string scenario FK
        string status
        string started
        string finished
        json snapshot
    }
    scenario_idempotency {
        string scenario PK, FK
        string source PK
        string key PK
        string request_hash
        string run FK
        string expires
    }
    published_dataset {
        string id PK
        string project FK
        string node
        string port
        string name
        string access
        json shown
        json hidden
        string created
        string revision
        json data
        json failure
    }
    verified_answer {
        string dataset PK
        string query PK
        json state
        json read
        json reference
    }
    setting {
        string id PK
        json value
    }
    oauth_client {
        string id PK
        string name
        json redirect_uris
        string auth_method
        string secret_hash
        boolean document
        string last_used
    }
    oauth_grant {
        string id PK
        string user FK
        string client FK
        string scope
        string resource
        string expires
    }
    oauth_token {
        string id PK
        string grant FK
        string kind
        string expires
        string used
    }
    api_token {
        string id PK
        string user FK
        string name
        string scope
        string expires
        string last_used
    }
    run_approval {
        string id PK
        string worktree FK
        string commit
        string requester FK
        string token_name
        json plan
        string expires
        boolean decision
        string reviewer FK
        boolean consumed
        string run FK
    }
```

Timestamps are ISO 8601 text in UTC with microseconds, such as
`2026-12-18T09:30:00.000000+00:00`: every value has the same width, so comparing
the text compares the instants, and SQL filters, sorts and run cursors work on
the column as is. The API returns stored timestamps as they are. Durations,
such as `run.duration`, are seconds.

The project `main` reference is a deferred composite foreign key to a worktree
of that same project. Project and main worktree are inserted in one transaction.
The `(project, branch)` pair is unique. A run's `(worktree, project)` pair must
match its owning worktree. Membership and connection grants have composite
primary keys; membership roles are constrained to reader, operator, editor or admin.
Usernames have a unique case-folded key, and `(oidc_issuer, oidc_subject)` is
unique. Local credentials and OIDC identities are mutually exclusive. Service
accounts have neither and must have the member role.

A local password is stored as one scrypt hash that names its parameters, in the
PHC string format: `$scrypt$ln=17,r=8,p=1$<salt>$<key>`, with salt and key in
base64 without padding. New hashes follow the OWASP parameters (N = 2^17, r = 8,
p = 1, so 128 MiB per derivation; at most four derivations run at once).
Verification reads the parameters from the stored hash, so older hashes keep
working, and a successful sign-in replaces a hash made with other parameters.
Sessions record the account's `session_version`, which deactivating the account
or setting a new password increments: every session of the account then ends.

Project/worktree deletion cascades to owned metadata, including conflicts, runs,
artifacts, latest export results and access links. Project deletion also removes
its remote, consents and published datasets with their copies. Shared connections and accounts
survive. Deleting a user cascades to sessions, keys, tokens, memberships,
consents, app authorizations and the run requests of its agents.
Updating a row uses ORM updates rather than SQLite `INSERT OR REPLACE`, which
would inadvertently cascade deletions. The catalog refuses to delete a custom
connector with connections until those connections have been removed; built-in
connectors cannot be deleted, only reset by deleting their override.

Environments and connection parameters are separate tables. Removing an
environment deletes its live connection parameters; historical run, artifact
and export environment names remain snapshots without foreign keys to live
environments. Recreating an environment starts with empty parameters.

An export result names only the latest run of its node in an environment. When a
new run replaces it, the download copy of the previous run and its artifact record
are deleted.

JSON columns hold variable connector definitions, connection parameters,
conflict/run snapshots, Git mappings and settings. Secrets remain private instance configuration. `Store` encrypts them on
write and decrypts them on read: secret connection parameters, the `oidc` client
secret, `assistant` provider API keys, the `notifications` SMTP password and
webhook destination URLs, and `ssh_key.private_key`. A sealed value
reads `dpenc:1:<key id>:<data>`. Public responses are
assembled and redacted by the existing service/API schemas, never by returning
database models containing credentials. Empty values and references to server
secrets are stored as is; startup rejects any other unencrypted value.

## Transactions and queries

`Store.transaction()` defines a metadata unit of work; nested operations use
savepoints. Each unit owns a SQLModel session on the calling thread. Requests,
watchers and execution workers never share a session. An instance lock serializes
short metadata operations; WAL and a busy timeout are enabled. Foreign keys are
enabled on every application connection.

Project creation, environment creation and each run/export-state update commit
their rows together. Filesystem and Git actions are outside SQLite's guarantees;
their cleanup remains explicit in the project services. Account lookup, expiration cleanup
and run visibility/filtering use SQL predicates and indexed columns.

A commit waits for the disk to hold it (`synchronous=FULL`), with one exception:
the progress updates of a run. A run rewrites its record several times per node,
and on a disk where a sync takes tens of milliseconds those waits can exceed the
computation itself. `Store.transaction(durable=False)` commits such an update
with `synchronous=NORMAL`: it survives a stopped or killed server, while an
operating system crash or a power loss can undo the latest of these updates. The
database stays consistent, and no earlier commit is lost. A run's record is
still synced when the run is admitted, each time a node that writes outside
Duckpad starts or ends, and when the run ends. After a power loss, an unfinished
run is therefore closed as interrupted from a record that names every external
write that may have happened; only the progress of its other nodes can be older
than what the interface last displayed. JSON columns are written compactly;
earlier indented values are read the same way.

## Evolving the schema

A revision is frozen once a release ships it: never edit, reorder or remove it,
not even to reformat it. Change the schema with a new revision after the last
one; it may convert data as well as tables. JSON values stored in columns, such
as run snapshots, settings and connection parameters, are converted by revisions
too, so that the code only reads their current shape. Never reuse the identifier
of a retired 0.x baseline (`RETIRED` in `duckpad.migrations`).

`src/duckpad/migrations/released.json` records each released revision with the
SHA-256 of its file. A test fails when a recorded file changes or disappears, or
when a new revision does not come after every recorded one, and the release
validation refuses a tag whose tree holds an unrecorded revision.

Write revisions against a stopped, disposable development instance:

```sh
uv run python -m duckpad.migrations current --home .duckpad-dev
uv run python -m duckpad.migrations check --home .duckpad-dev
# Generate the operations of a new revision, then review them:
uv run python -m duckpad.migrations revision --home .duckpad-dev --message "Add metadata field"
uv run python -m duckpad.migrations upgrade --home .duckpad-dev
```

SQLite batch rebuilds run inside an explicit transaction with foreign-key
enforcement disabled on that migration connection before `BEGIN`;
`foreign_key_check` must pass before commit, and enforcement is restored
afterward. This prevents a parent-table rebuild from cascading into its
children. Failed DDL and data changes roll back together. The migration runner
serializes Alembic's process-global environment.

Upgrade tests use one fixture per released schema: `tests/fixtures/instances/<version>/`
holds an instance recorded by a release with that schema, archived by its own
`duckpad backup`, and the passwords, tokens and identifiers it holds.
`tests/test_instance_upgrades.py` starts the current code on it, directly and
after `duckpad restore`, and checks that accounts, tokens, projects, runs, Jobs,
scenarios, run approvals, app authorizations, secrets and conversations are all
readable, and that the project opens without problems and runs. In the release pull request, freeze the revisions and, when `freeze`
records a new one, add the fixture of that release:

```sh
uv run python -m duckpad.migrations freeze
uv run python scripts/instance_fixture.py tests/fixtures/instances/<version>
```

`freeze` refuses a changed or missing released revision. The fixture script
fills the instance through the API of the code it runs with; update it when that
API changes, and read its docstring to record a release that is already tagged.

Migration scripts and their template ship inside the wheel and sdist.

## Execution history retention

Duckpad retains the newest 1,000 completed runs per working branch and environment.
Older runs expire in batches: when a run finishes and more than 1,100 completed runs
exist, the oldest beyond 1,000 are deleted. Active runs and evidence still referenced
by live results, exports, partition results, retained manifests or Job idempotency
keys are exempt, so the retained total can exceed 1,000. Deleting an expired run
also deletes its partition attempts and unreferenced manifests through the
database's ownership constraints. Retention runs outside the engine's admission lock.

A partition manifest is reused when its ordered typed keys, attributes, source,
schema and partition definition are unchanged. Its IDs and original provenance
remain immutable; each new run stores separate attempts against those IDs.
Changed values or ordering create a new manifest.

The internal API serves views of a run, never its stored record:

| Route | Content |
| --- | --- |
| `GET /api/runs`, `GET /api/jobs/{slug}/runs` | Summaries: who ran what, where, when and with which outcome |
| `GET /api/runs/{id}` | The summary with phase, variables, partition progress and selection, Python preparation, the status, timings and results of each node, and the connections used |
| `GET /api/runs/{id}/nodes/{node}` | The summary and one node's Log: the rows each input held, its outputs with row and column counts, executed statements with secrets masked, and whether a download copy exists |
| `GET /api/runs/{id}/definitions` | The flow, templates, node code and components the run executed |

Connections appear by name and family; only instance administrators also
receive the non-secret settings the run used. Readers of a project can read
every route. The lists default to 50 records and accept `limit` from 1 to 100.
When another page exists, `X-Next-Cursor` contains the opaque value to pass as
`cursor` on the next request, with the same filters. Ordering uses start time and
run ID, so equal timestamps and concurrent new runs do not duplicate records.
The History and Jobs pages load older records explicitly and fetch details when
a run is opened.
