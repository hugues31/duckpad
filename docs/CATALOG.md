# Data Catalog

The **Catalog** page gives everyone on the instance one place to browse the
tables, views, and files of shared connections, see how well their columns are
documented, check which projects read them, and maintain shared descriptions.

Open **Catalog** from the top navigation rail, or follow **Open in catalog**
from the shared table banner in **Results → Columns**.

## Catalog environment

The catalog reads schemas from the single environment marked **Feeds the
catalog** in **Instance settings → Environments**:

- Only one environment can carry this setting at a time. Enabling it on another
  environment automatically removes it from the previous one.
- Fresh instances and upgrades assign it to `prod` when `prod` exists. When no
  environment carries it, the Catalog page prompts an administrator to pick one.
- Deleting the environment that feeds the catalog warns that the catalog will no
  longer have an active source environment until another one is chosen.

See [Environments](ENVIRONMENTS.md) for environment settings.

## Tables, views, and file storage

- **Database connections** show their latest cached schemas, tables, views,
  columns, data types, and database comments (`COMMENT ON`), together with the
  date of the last refresh. Viewing the Catalog never queries external databases
  and never runs scheduled background scans.
- Select the refresh button beside a database connection to fetch its current
  schema on demand (up to 5,000 tables per database). If the database is
  unreachable, Duckpad keeps the last cached table list and refresh date and
  displays the refresh error alongside it.
- **File storage connections** never scan an entire folder tree or bucket. The
  sidebar shows files already read by a project on `main`, already described, or
  already inspected. Select **Browse folders…** to walk directories one level
  at a time (with prefix filtering) and choose a file, then select **Inspect
  schema** to cache its columns on demand.

## Inspecting and editing a table or file

Selecting a table, view, or file shows:

- its description, column names, types, and the origin of each text (**Shared**
  or **Comment in the database**);
- column description coverage (`described / total`) and the last person who
  edited a shared description;
- **History**, listing every change with author, timestamp, previous text, and
  new text, with one-click restoration of any earlier text;
- **Read by**, listing projects and source nodes that read the resource on their
  `main` branch (clicking a chip opens that node on the canvas);
- a project override notice whenever one or more projects replace a description
  for themselves on `main`, with **Compare** to inspect the catalog text next to
  each project override.

## Search

The search box in the header filters tables, views, and files by resource name,
column name, and description text (both shared descriptions and cached database
comments), ignoring case and accents.

## Visibility and permissions

- Every signed-in account can open **Catalog**.
- Instance administrators see all connections. Members only see connections
  granted to projects they can open.
- **Read by** and project override notices name only projects the account can
  open and report the count of any additional projects without disclosing their
  names.
- Editing shared descriptions, restoring from history, and importing files
  follow each connection's **Who can edit shared descriptions** setting:
  authorized project **Editors** (default) or instance administrators only.
  Readers have read-only access. See [Document a project](DOCUMENTATION.md#shared-descriptions-and-database-comments)
  and [Connections](CONNECTORS.md).

## CSV and XLSX export and import

Select **Export** to download column descriptions as **XLSX** (formatted
workbook with a Guide sheet) or **CSV**, either for the selected table/file or
for the entire connection. Each file contains one row per column:

- Database connections: `schema`, `table`, `column`, `type`, `description`,
  `origin`
- File storage connections: `file`, `column`, `type`, `description`, `origin`

Select **Import…** to upload a CSV or XLSX file for the selected resource or the
whole connection:

- Duckpad parses the file and previews every addition, change, cleared value,
  warning, and validation error before saving anything.
- Rows omitted from the file never erase existing descriptions.
- Unchanged database comments stay untouched during round-trip export and
  re-import.
- Applying an import saves all changes atomically and records every change in
  **History**.
