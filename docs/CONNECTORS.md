# Connections and connector compatibility

Use **Project files** to upload files and write local exports without configuring
any connection. For a guided first import, follow [Use your own data](YOUR_DATA.md).
A connection is needed when the data lives in a server folder, object storage or
a database. Instance administrators configure it and grant it to your project.

## Project files and storage locations

Every file node (Load CSV, Load Parquet, Load XLSX, Load JSON, Load Delta, Export CSV and Export XLSX) has a **Location** field. It defaults to **Project files**: the project's uploads and its exports, available in every environment without a connection or a grant. Drop one or more CSV, Parquet, XLSX or JSON files onto the canvas to upload them: each becomes a configured reader node, named after its file, at the drop position. Other dropped files are skipped and named in a notice. XLSX drops enable the project's `excel` extension; an instance administrator must have installed it first if it is not built in.

The `file` field selects one of the project's uploaded files, and **Upload file** adds one. New file readers start empty. Uploads are stored as project-relative references, so node parameters and project ZIP exports contain no server path. **Relative path or expression** accepts a resource path or a variable expression. Paths resolve as follows:

- A relative source path resolves under the project's resources, where uploads land.
- A relative destination resolves under `exports/<worktree>/<environment>/`, so each branch and environment writes its own files.
- An absolute path must fall within the project's resources or exports, or within the root of a connection granted to the project. Uploads are scoped to the active project.

![Load XLSX reads a workbook from project files, without a connection](images/project-files.png)

The Location field also lists every file storage connection granted to the project, custom storage types included. Database connections are not locations. Each storage connection has a `root` per environment, either a folder on the server or a URI prefix:

- A relative path is appended to the root. A URI root is kept as written: with the root `s3://bucket/landing` or `s3://bucket/landing/`, the path `inbox/a.csv` reads `s3://bucket/landing/inbox/a.csv`.
- An absolute path or a full URI is used as is; a local path must still fall within the project files or a granted folder root.
- A connection without a root in the selected environment accepts only absolute paths. Relative paths never fall back to project files once a location is chosen.

To read a shared folder, an instance admin creates a **Server folder** connection, for example *Finance share* with `/srv/finance-dev` in dev and `/srv/finance` in prod, and grants it to the project. A member selects *Finance share* as the Location of Load CSV or Load XLSX and enters `inbox/budget.xlsx`. A dev run reads `/srv/finance-dev/inbox/budget.xlsx`, a prod run `/srv/finance/inbox/budget.xlsx`, without any project change. Folder roots must exist on the server and exclude instance metadata, other projects and the places where the server keeps secrets: the master key file, the [server secrets directory](#secrets-from-the-server), `/proc`, and the home directory and hidden folders, such as `~/.ssh`, of the account that runs Duckpad. A connection that is not granted to the project is refused.

![Load XLSX reads inbox/budget.xlsx from the Finance share Server folder](images/server-folder-location.png)

With a storage connection as the Location, **Browse** next to the file field lists the folders and files below the root of the selected environment. Open a folder, type to filter it, then choose a file, an **All CSV files** pattern (`*.csv`) when a folder holds several files of one format, or **Use this folder** for a table folder such as Delta. The path is written relative to the root, so the node keeps working in every environment. Server folders are listed on the Duckpad server, without hidden files or links leaving the root. S3-compatible roots (`s3://`) are listed through the storage's own API, with the endpoint and credentials of the connection's S3 secret, custom storage types included; the credentials need the `s3:ListBucket` permission. A level shows its first 1,000 names, and typing the beginning of a name finds the others. Without the listing permission, or for other storage types, type the path.

With project files, the inspector previews a reader's first 20 rows before any run; a preview neither runs the flow nor publishes results. Choosing or dropping a CSV fills its delimiter and header from DuckDB's `sniff_csv`. The preview's column table overrides CSV types, and **Auto** keeps the detected type; an invalid conversion shows an error and leaves every column editable. Changing the delimiter or header clears the overrides, since the columns change. Without overrides, CSV keeps DuckDB's native inference. Parquet uses native types.

A CSV export replaces its destination file on each run, following DuckDB's native `COPY` behavior.

## File formats and extensions

A file format is a node and extension concern, not a connection: every file node
works with project files and with the file connections granted to the project. CSV, Parquet
and JSON are built into every DuckDB build Duckpad supports. XLSX needs DuckDB's
`excel` extension, which Duckpad's container image links but the PyPI wheel
installed by `pip install duckpad` does not. Formats whose extension the runtime
does not link, such as XLSX on a `pip` installation, Avro or spatial files, need
their extension enabled in the **Project settings → Extensions** section.

A node that uses a format, function or type of an extension that is neither built
into the runtime nor enabled in the project fails with an error naming the
extension to enable:

```text
Catalog Error: Table Function with name "read_xlsx" is not in the catalog, but it exists in the excel extension.
Enable the excel extension in the Project settings → Extensions section; an instance administrator may need to import it first.
```

Add the extension with origin **DuckDB core** in **Project settings → Extensions** and tick
**Activate for this project**. If it shows **Import required**, an instance
administrator imports its binary first; see the
[extension activation guide](OFFLINE_EXTENSIONS.md#activate-a-project-capability).
Extensions needed to reach a system, such as `httpfs` for S3 or `oraduck` for
Oracle, stay declared by its connector and load with the connection.

## XLSX workbooks

**Load XLSX** and **Export XLSX** read and write `.xlsx` workbooks with DuckDB's
`excel` extension. Like CSV and Parquet nodes, they use project files by
default: no connection or administrator is needed.

1. In a project, add **Load XLSX**, upload a workbook or enter its path, then
   choose a worksheet with `sheet`. Leave `sheet` blank for the first worksheet.
   `header=true` treats the first row as column names; turn it off for headerless
   sheets. `all_varchar=true` reads mixed columns as text instead of inferring types.
2. Connect a result to **Export XLSX**, choose a destination and sheet name, and
   run the pipeline. `header` controls whether column names are written.

To read or write workbooks in a server folder, select a granted Server folder
connection as the Location, as for CSV and Parquet.

See [File formats and extensions](#file-formats-and-extensions) for enabling
`excel` when it is not linked into the runtime.

Imports use native DuckDB inference: numbers generally become `DOUBLE`, while
formatted dates, times and booleans retain their inferred types. Inconsistent cells
fail the node; Duckpad does not silently discard conversion errors. Empty cells
become nulls. Without an explicit range, DuckDB infers the table and stops at an
empty row. For sheets with title rows or gaps, edit the source SQL to add options
such as `range='A3:F100'` and `stop_at_empty=false` to `read_xlsx`.

Exports replace the entire destination workbook on every run, including any
existing sheets. They create one sheet of values; formatting, formulas and other
workbook features are not preserved. Excel's numeric representation can lose
precision for large integers and decimals; cast these to text before exporting
when exact digits matter.

Validated with DuckDB 2.0.0 and its matching `excel` on Linux x86_64, in embedded
and isolated execution: project files and server folders, uploads, types, lineage,
repeated export and environment separation. Legacy `.xls`, encrypted workbooks,
formula recalculation and remote XLSX storage are outside the validated scope.

Source lineage identifies the imported
dataset row and column, not an Excel cell address. Missing files, missing sheets
and malformed workbooks report execution errors and retain the last result as
stale. See the [DuckDB Excel extension documentation](https://duckdb.org/docs/stable/core_extensions/excel.html)
for native format behavior and limits.

## Delta Lake tables

**Load Delta** reads the current version of a Delta Lake table with DuckDB's
`delta` extension. A Delta table is a folder that holds Parquet files and a
`_delta_log` directory: enter that folder's path in the **Table folder** field (the `file` parameter), relative
to the Location, for example `lake/orders`. An upload is a single file, so the
field selects no project file: choose a granted Server folder or S3 connection
as the Location, as for Parquet; S3 tables reuse the connection's credentials.

Adding a Load Delta node enables the project's `delta` extension in the same
save. An instance administrator must have installed it first; see
[File formats and extensions](#file-formats-and-extensions). Until then, every
run of the project fails and asks to import `delta`: disable it in
**Project settings → Extensions** to keep running the other nodes. Load Delta
only reads: Duckpad does not write Delta tables.

Tested with DuckDB 2.0.0 and its matching `delta` extension on local folders, in
embedded and isolated execution. S3, other object stores, time travel and Unity
Catalog are outside the validated scope. See the
[DuckDB Delta extension documentation](https://duckdb.org/docs/stable/core_extensions/delta.html).

## Database tables

**Load table** reads a table or view of a database connection granted to the project, built-in or custom, and **Export table** inserts rows into an existing table. Both address the connection's attachment as `{{ connection }}.{{ schema }}.{{ table }}`:

```sql
SELECT * FROM {{ connection }}.{{ schema }}.{{ table }};
INSERT INTO {{ connection }}.{{ schema }}.{{ table }} BY NAME SELECT * FROM {{ source }};
```

Select a connection, then a schema and a table of the selected environment; Load table previews their columns, types and first 20 rows before any run. When no database connection is authorized for the project, instance administrators can choose **Create a connection**: saving it authorizes it for this project and returns to the source node. They can also authorize an existing connection from project settings. Other members can choose **Ask an administrator** to see the project's participants and their roles. The schema defaults to `public`, PostgreSQL's default. DuckDB and SQLite files use `main`, and MySQL the database name.

![Load table reads public.orders from a PostgreSQL connection](images/load-table.png)

**Browse** next to the table opens the same browser over the database: its schemas, then their tables and views. Typing searches the tables of every schema, and choosing one sets both the schema and the table.

Export table matches columns by name: every input column must exist in the destination, and destination columns absent from the input take their default value, such as `NULL`. Each run appends its rows. Duckpad never truncates, creates or replaces the table; prepare or clear it in the database itself. Oracle keeps **Export Oracle**, whose OraDuck `COPY` is not an `INSERT`; Load table reads Oracle like any other database.

Template authors declare the same fields with the `schema_name(connection)` and `table_name(schema)` parameter types, described in the [SQL templates guide](SQL.md#parameter-values).

### Database comments

When Duckpad reads a database table's schema — during a source run, a table
preview in the inspector, or browsing database objects — it also reads any
table, view, and column comments exposed by DuckDB's catalog metadata and caches
them per environment in the instance database. Displaying pages never queries
external databases. See [Shared descriptions and database comments](DOCUMENTATION.md#shared-descriptions-and-database-comments)
for how database comments combine with shared and project descriptions.

| Connector family | Database comments (`COMMENT ON`) |
| --- | --- |
| Attached DuckDB files | Supported: table, view, and column comments are read via `duckdb_tables()`, `duckdb_views()`, and `duckdb_columns()`. |
| PostgreSQL (`postgres`) | Supported: DuckDB's `postgres` extension loads table, view, and column comments from PostgreSQL's `pg_description` catalog into `duckdb_tables()` and `duckdb_columns()` (servers falling back to `information_schema.columns` return none). |
| Oracle · OraDuck (`oraduck`) | Not exposed by the extension: OraDuck does not currently query `ALL_TAB_COMMENTS` or `ALL_COL_COMMENTS`. Duckpad shows no database comment rather than an error; shared descriptions still apply normally. |
| SQLite and connectors without comment metadata | None returned; Duckpad displays no database comment and raises no error. |

## Configure and grant a connection

A connector defines how to reach a type of storage. A connection is a named
instance of that type, with separate values per environment. Both live outside
project Git; projects store references to their connections.

1. As an instance admin, open **Instance settings → Connections → New connection**.
2. Choose a connector, give the connection an identifier and display name, and
   enter its values for the environment you want to use.
3. Choose **Test connection** for that environment, then save the connection.
4. Open **Project settings** and authorize it for the project. For a database,
   the [Load table shortcut](#database-tables) combines these steps.
5. In the node, select the connection and resource, then run. Configure and test
   each additional [environment](ENVIRONMENTS.md) before using it.

**Databases and warehouses** provide tables to Load table and Export table.
**File storage** provides locations to file nodes.

![Connections and connector definitions grouped by family, with a customized built-in](images/connections.png)

The instance-admin-only `PUT /api/catalog/connector` and `PUT /api/catalog/connection` endpoints accept those same JSON objects, so an administrator can submit declarative files without changing application code. Secret fields are encrypted in the instance database and masked in public catalog responses and execution records; they can also [come from the server](#secrets-from-the-server). Definition snapshots and non-secret settings used by each run remain in its history: members see each connection a run used by its name and family, and only instance admins see its settings. Instance admins grant each project access to connections in **Project settings**. Members see only the names and capabilities of granted connections, not the global catalog.

Connection identifiers are fixed after creation; edit the display name to rename
a connection without changing project references. The editor rejects duplicate
identifiers and updates to connections that have been deleted. Changing connectors
keeps only parameters declared by the selected connector, in every environment.

To create a connection, use `PUT /api/catalog/connection?create=true` (409 if the
identifier exists). For updates, use `?create=false` or omit `create` (404 if the
connection does not exist). Masked secrets in an update retain their stored values.

Each connection also configures **Who can edit shared descriptions**
(`description_editors`): **Editors of authorized projects** (`"editors"`, the
default) or **Instance administrators only** (`"admins"`). Shared descriptions,
their edit history, and cached database comments live with the connection in the
instance database; deleting a connection removes them too, and the confirmation
dialog notes this before deleting.

![Create a server folder connection with separate development and production settings](images/connection.png)

## Test a connection

**Test connection**, in the connection form, runs the setup of the selected environment with the values in the form, saved or not, in a separate process. It reports what would otherwise fail the first run that uses the connection, without stopping the Duckpad server:

- a wrong password, an unknown database or an unreachable host, with the driver's message;
- an extension that cannot load, or that stops its process, such as a binary built for a newer processor;
- a Server folder root that does not exist on the server.

A database connection then lists the schemas and tables it attached; a storage connection reports that its setup succeeded. Masked secrets of a saved connection keep their stored values, and errors never show secret values. A test stops after 30 seconds; add `connect_timeout=5` to a PostgreSQL connection's Additional options to fail sooner on an unreachable host.

When a run's SQL session cannot set up a connection, only the nodes that use it are blocked, with the driver's message; the other nodes of the project still run. A PostgreSQL server that does not answer fails after 30 seconds, unless the connection's options set another `connect_timeout`. The next run that uses the connection tries it again.

![Test a PostgreSQL connection in production before saving it](images/connection-test.png)

Runs get the same protection: a connector extension that crashes fails the node, or the start of the isolated session, instead of stopping Duckpad.

## S3

Configure a root, access key ID, secret access key, region and endpoint per environment. The preset loads `httpfs` and creates a temporary S3 secret. Set `root` to a bucket prefix such as `s3://landing/raw/` and select the connection as a file node's Location: relative paths are appended to it. Full `s3://bucket/key.csv` URIs also work, with or without a root. `use_ssl` defaults to true and `url_style` to `vhost`; a local S3-compatible endpoint can use false and `path` respectively.

S3 checks use a local Moto emulator; live AWS credentials, IAM policies and
provider-specific behavior require separate validation. Reproduce the check with:

```sh
uv sync --group integration
uv run python scripts/integration.py s3 --output docs/validation/s3.json
```

## PostgreSQL

Configure a host, port, database, user and password per environment. The built-in definition loads DuckDB's `postgres` extension, creates a temporary secret and attaches the database. Point dev and prod at different databases or servers with the same schemas and tables, and a project reads and writes each environment without any change.

**Additional options** take libpq connection keywords separated by spaces, passed to the driver as written, for each environment. A production server that requires certificate validation gets `sslmode=verify-full sslrootcert=/etc/ssl/certs/company-ca.pem` in its prod values; other common keywords are `connect_timeout=5` and `application_name=duckpad`. The options take precedence over the fields above. Keep the password in its own field, which Duckpad masks: options are displayed to instance administrators and recorded in run history. A setting that libpq does not accept as a keyword needs an edit of the built-in definition, which then shows **Customized**.

Duckpad's container image links `postgres` statically, built for x86-64 processors without AVX2 or BMI2, so nothing is downloaded. Other DuckDB builds, such as the PyPI wheel of `pip install duckpad`, install the extension from DuckDB's core repository on first use; air-gapped instances [import it](OFFLINE_EXTENSIONS.md) like any other extension.

The integration script uses disposable schemas in dev and prod, checking reads,
appends, lineage, listing, authentication and TLS failures. It drops only its
own schemas:

```sh
# Credentials of a disposable test server, never a production one.
export DUCKPAD_POSTGRES_HOST=127.0.0.1 DUCKPAD_POSTGRES_PORT=5432
export DUCKPAD_POSTGRES_USER=... DUCKPAD_POSTGRES_PASSWORD=...
export DUCKPAD_POSTGRES_DEV_DATABASE=sales_dev DUCKPAD_POSTGRES_PROD_DATABASE=sales_prod
export DUCKPAD_POSTGRES_SSL=1  # when the server accepts TLS
uv run python scripts/integration.py postgres --output docs/validation/postgres.json
```

## Oracle / OraDuck

Install Oracle Instant Client 19 or newer, Basic or Basic Light, compatible with the extension and platform. On Linux, make its shared libraries discoverable and install the platform's `libaio`/`libnsl` prerequisites. The extension build must match the exact DuckDB ABI.

OraDuck is available signed from the community repository. Leave **Allow unsigned
extensions** disabled for its signed binary. On an offline server, use the
[standard extension import](OFFLINE_EXTENSIONS.md), as for any other extension.

The preset creates a temporary secret with `TYPE oraduck`, `USER`, `PASSWORD` and `DSN`, then uses `ATTACH` for read-only access. Load table selects a connection, schema and table. Export Oracle nodes emit `COPY (SELECT ...) TO ... (FORMAT oraduck, CONNECTION ...)` targeting the existing Oracle table its `table` parameter names, as `SCHEMA.TABLE`; the columns expression supports explicit mapping. The destination table must already exist and be compatible with the selected columns.

Before each manual run, relevant attachments are recreated to refresh schema metadata. Materialized Duckpad results remain independent of those attachments. Export behavior is native OraDuck behavior: there is no hidden truncate, table recreation or extra write.

```sh
# Supply credentials through the environment; do not put them in project files.
export ORADUCK_ORACLE_USER=...
export ORADUCK_ORACLE_PASSWORD=...
export ORADUCK_ORACLE_DSN=host:1521/service
uv run python scripts/integration.py oracle --output docs/validation/oracle.json
```

The script creates uniquely named disposable test tables and drops only those tables in its cleanup. Credentials are never included in its report. See the [OraDuck documentation](https://raw.githubusercontent.com/hugues31/oraduck/main/README.md) for deployment prerequisites.

## Secrets from the server

A secret parameter can name an environment variable or a file of the server
instead of holding a value. The instance database then never contains that
secret, and connection files submitted to the API can be versioned without it.
In the connection form, choose **Environment variable** or **Secret file** next to
a secret field. In JSON, write a reference in place of the value:

```json
{
  "id": "warehouse",
  "name": "Warehouse",
  "connector": "postgres",
  "environments": {
    "prod": {
      "host": "db.internal",
      "database": "sales",
      "user": "duckpad",
      "password": {"from": "file", "name": "pg_prod_password"}
    },
    "dev": {
      "host": "localhost",
      "database": "sales_dev",
      "user": "duckpad",
      "password": {"from": "env", "name": "DUCKPAD_SECRET_PG_DEV_PASSWORD"}
    }
  }
}
```

- An environment variable must start with `DUCKPAD_SECRET_` and contain only
  upper case letters, digits and underscores. Git commands never inherit these
  variables, and SQL workers never inherit the server environment.
- A secret file is named without a slash, in the directory `DUCKPAD_SECRETS_DIR`
  (`/run/secrets` by default, where Docker mounts secrets). After symbolic links
  are resolved, it must be a regular file inside that directory: Kubernetes
  secret volumes qualify, while their service account token, in a subdirectory,
  stays out of reach, and so does the master key file. Files are limited to
  64 KiB; trailing line breaks are removed.

These limits keep instance administrators from reading other variables or files
of the server, such as the master key or cloud credentials, through a connection.

The server reads a reference at each run, connection test and session start;
SQL workers only receive the value. A rotated file therefore applies at the next
run, without restarting Duckpad or losing results. References are displayed as
they are, since they say where a secret is rather than what it is, and values
read from the server are masked in messages like stored secrets. When the server
does not provide a referenced secret, nodes that use the connection are blocked
with a message such as `Connection warehouse: DUCKPAD_SECRET_PG_DEV_PASSWORD is
not set on the server (dev)`. Their results stay valid: secrets never count in
fingerprints, and fingerprints never read references. See
[Installation](INSTALLATION.md#secrets-from-docker-or-kubernetes) for Docker
Compose and Kubernetes examples.

## Built-in and custom connector types

Server folder, Amazon S3, PostgreSQL and Oracle · OraDuck are built in: their definitions come with each Duckpad release and show a **Built-in** badge. An unedited built-in always matches the running release.

- **Edit** opens a built-in's JSON definition. Saving a change stores your version as an override: the definition shows **Customized**, keeps your edit across upgrades, and no longer follows the release. Saving it unchanged keeps it built-in.
- **Reset to built-in** deletes the override. The definition matches the running release again; connections keep their values.
- **Duplicate** opens a copy under a new identifier, `<id>_copy` by default. Saving creates a custom type, which never follows a built-in.
- **New connector definition** creates a custom type. Custom types are grouped, listed and offered as locations exactly like built-in ones.

New definitions and duplicates use `PUT /api/catalog/connector?create=true`, which refuses an existing identifier with 409. Without `create`, the same endpoint creates or replaces a definition. `POST /api/catalog/connector/<id>/reset` resets a built-in, and `DELETE /api/catalog/connector/<id>` deletes a custom type once no connection uses it; built-ins cannot be deleted.

## Add another connector

Every definition declares its `family`, `database` or `storage`; definitions without one are rejected. A database connector attaches its system as `{{ alias }}`:

```json
{
  "id": "warehouse",
  "name": "Attached DuckDB warehouse",
  "family": "database",
  "description": "An existing DuckDB file",
  "parameters": [{"name": "database", "type": "file"}],
  "extensions": [],
  "capabilities": ["read", "write"],
  "init_sql": "ATTACH {{ database }} AS {{ alias }};",
  "compatibility": "Validate with the installed DuckDB version"
}
```

Create a named connection pointing to different database files in `dev` and `prod`, grant it, and read and write it with [Load table and Export table](#database-tables), schema `main`: no template or code change is needed. Custom source and export templates can also read `{{ connection }}.{{ resource }}` or explicitly `INSERT INTO` a declared attached destination.

Database files work in isolated execution, including attached DuckDB files and SQLite. For each granted database connection, the worker opens the parent directory of every local parameter declared with `"type": "file"` in the selected environment. The directory is readable, and writable when the connector declares the `write` capability: DuckDB WAL files and SQLite journals are created beside the database.

**Keep each database, and each environment's database, in its own dedicated directory.** Granting the connection gives the project's SQL access to every file in that directory and its subdirectories. A read-only connector should omit `write` and attach its database read-only, for example `ATTACH {{ database }} AS {{ alias }} (READ_ONLY)` for DuckDB.

Paths resolve on the Duckpad server, including relative paths, `~` and symlinks. The directory must exist outside the instance directory and its parent directories, with the same exclusions as Server folder roots; Test connection checks this before attaching the database. The one exception is a database among a project's own files, which only that project's runs can open. Empty paths, `:memory:` and remote URIs open no directory. The server account still needs filesystem permissions on the database and, for writes, permission to create files in its directory.

A storage connector declares a `root` parameter, a folder or a URI prefix, and any setup its location needs. This one reaches Google Cloud Storage through `httpfs` with HMAC keys:

```json
{
  "id": "gcs",
  "name": "Google Cloud Storage",
  "family": "storage",
  "description": "A bucket prefix and HMAC keys for each environment",
  "parameters": [
    {"name": "root", "type": "text"},
    {"name": "key_id", "type": "text", "secret": true},
    {"name": "secret", "type": "text", "secret": true}
  ],
  "extensions": [{"name": "httpfs"}],
  "capabilities": ["read", "write"],
  "init_sql": "CREATE OR REPLACE TEMPORARY SECRET {{ secret_name }} (TYPE GCS, KEY_ID {{ key_id }}, SECRET {{ secret }});",
  "compatibility": "Validate with the installed DuckDB version and httpfs"
}
```

A connection with the root `gs://landing/raw/` in dev appears under **File storage** and as a Location of every file node in the projects it is granted to. In isolated execution, the worker may read the URI prefixes of the secret types it creates (`s3://`, `gcs://`, `gs://`, `r2://`) and below the URI roots of granted storage connections. A storage type whose root is `https://data.example.com/landing/` therefore needs no secret, only the `httpfs` extension, and cannot read `https://data.example.com/landing-archive/`.

Connection parameter types are text, file, number, boolean and choice. A choice lists its values, as S3's `{"name": "url_style", "type": "choice", "choices": ["vhost", "path"], "default": "vhost"}`; a default must be one of them, and the connection form offers them in a list. Secret parameters add `"secret": true`. A secret only authenticates: changing it never makes results stale, so keep what selects data, such as a host, a database or a root, in non-secret parameters. Saving a connection keeps the results of every project; a running project keeps its settings until its next run, which then attaches the new ones without losing results. An optional `label` replaces the name in the connection form and an optional `description` explains the field there, as PostgreSQL's `options` parameter shows **Additional options**; neither changes what setup does or makes results stale. Setup placeholders use type-aware SQL escaping; `alias` and `secret_name` are reserved runtime identifiers. Setup permits declared extension loading, `CREATE OR REPLACE TEMPORARY SECRET {{ secret_name }}` and `ATTACH ... AS {{ alias }}`. Data queries and writes belong in source/export nodes and are rejected in initialization. Extensions are installed and loaded from the declared repository when needed.

## Published examples: MySQL and SQLite

These definitions reach databases that Duckpad does not ship, through DuckDB's `mysql` and `sqlite` extensions. Paste one into **New connector definition**, then create connections and read them with Load table, as you would read PostgreSQL. The files are also in `docs/connectors/`, and their validation records in `docs/validation/`.

A community contribution follows the same shape: a definition plus a validation record produced by `scripts/integration.py`, the evidence the built-ins have.

### MySQL

```json
{
  "id": "mysql",
  "name": "MySQL",
  "family": "database",
  "description": "A MySQL database, with its server and credentials for each environment.",
  "parameters": [
    {"name": "host", "type": "text"},
    {"name": "port", "type": "number", "default": 3306},
    {"name": "database", "type": "text"},
    {"name": "user", "type": "text"},
    {"name": "password", "type": "text", "secret": true},
    {
      "name": "options",
      "type": "text",
      "default": "",
      "label": "Additional options",
      "description": "Connection settings passed to the driver as is, such as ssl_mode=required."
    }
  ],
  "extensions": [{"name": "mysql"}],
  "capabilities": ["read", "write"],
  "init_sql": "CREATE OR REPLACE TEMPORARY SECRET {{ secret_name }} (TYPE mysql, HOST {{ host }}, PORT {{ port }}, DATABASE {{ database }}, USER {{ user }}, PASSWORD {{ password }}); ATTACH {{ options }} AS {{ alias }} (TYPE mysql, SECRET {{ secret_name }});",
  "compatibility": "Validated on DuckDB 2.0.0 with its matching mysql extension, MySQL 8.4, Linux x86_64. Other versions require validation."
}
```

A MySQL schema is a database: Load table's schema is the database name. Keep the same database name in every environment, on a dev and a prod server, so that the project's schema does not change between environments.

### SQLite

```json
{
  "id": "sqlite",
  "name": "SQLite",
  "family": "database",
  "description": "A SQLite database file on the Duckpad server, for each environment.",
  "parameters": [{"name": "path", "type": "file"}],
  "extensions": [{"name": "sqlite"}],
  "capabilities": ["read", "write"],
  "init_sql": "ATTACH {{ path }} AS {{ alias }} (TYPE sqlite);",
  "compatibility": "Validated on DuckDB 2.0.0 with its matching sqlite extension, Linux x86_64, in embedded and isolated execution. Other versions require validation."
}
```

Set `path` to a SQLite file per environment, in a dedicated directory as described
above, and use the schema `main`.

On x86-64 processors without AVX2, the `mysql` and `sqlite` binaries published for DuckDB 2.0.0 stop their process when they load. Test connection reports it; such a server needs a compatible build of the extension, as Duckpad's container image provides for `postgres`.

## Validated scope

| Preset | Required operations | Recorded validation |
| --- | --- | --- |
| Server folder | CSV and Parquet read; CSV export | DuckDB 2.0.0, Python 3.13.12, Linux x86_64; unit/native-equivalence tests, browser example and million-row benchmark |
| S3 | CSV and Parquet read; CSV export; relative paths under a bucket prefix | DuckDB 2.0.0 with matching `httpfs`, Linux x86_64; Moto S3 emulator on localhost; repeated native destination replacement |
| PostgreSQL | Load table and Export table; Additional options; Test connection | DuckDB 2.0.0 with its `postgres` extension linked statically, PostgreSQL 16, Linux x86_64 without AVX2, in embedded and isolated execution; CI with the PyPI wheel and downloaded extension |
| Oracle | Read attached tables; export to an existing table with OraDuck | DuckDB 2.0.0, signed community OraDuck 0.4.0, Oracle 19.3, Oracle Instant Client 19.32, Linux x86_64 |
| MySQL and SQLite examples | Load table and Export table through [published definitions](#published-examples-mysql-and-sqlite) | DuckDB 2.0.0 with matching `mysql` and `sqlite` extensions, MySQL 8.4, Linux x86_64 (CI) |

These are recorded combinations, not validation of every newer build or provider.
Use an extension matching the installed DuckDB version. Isolated execution also
requires Linux Landlock; validate remote deployments with their network policy.
See [XLSX limits](#xlsx-workbooks) and the raw reports in `docs/validation/`.
