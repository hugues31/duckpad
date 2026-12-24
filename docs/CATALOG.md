# Data Catalog

The **Catalog** page gives everyone on the instance one place to read the
datasets that projects publish, browse the tables, views, and files of shared
connections, see how well their columns are documented, check which projects read
them, and maintain shared descriptions.

Open **Catalog** from the top navigation rail, follow **Open in catalog** from
the shared table banner in **Results → Columns**, or select the **Published**
badge of an output in **Results**.

## Catalog environment

The catalog reads schemas, and takes the data of published datasets, from the
single environment marked **Feeds the catalog** in **Instance settings →
Environments**:

- Only one environment can carry this setting at a time. Enabling it on another
  environment automatically removes it from the previous one.
- Fresh instances and upgrades assign it to `prod` when `prod` exists. When no
  environment carries it, the Catalog page prompts an administrator to pick one.
- Deleting the environment that feeds the catalog warns that the catalog will no
  longer have an active source environment until another one is chosen.

See [Environments](ENVIRONMENTS.md) for environment settings.

## Publish an output

An ordinary result lives in memory for one branch and environment, and disappears
when the server restarts. Publishing an output gives its readers a durable copy.

Select the node on the canvas, then **Publish** in **Results**:

- **Name** also gives the identifier, such as `order_margin` for *Order margin*.
  The identifier is unique on the instance and never changes; the name can.
- **Access** is **Project members**, or **Everyone on this instance**: every
  account then reads the shown columns, but nothing else of the project.
- **Description** is saved with the project on `main`, like any
  [output description](DOCUMENTATION.md).
- **Columns** are all shown by default. A column you untick is never written to
  the copy.
- **Ready for readers who cannot ask you** lists what a reader would miss: a
  description, described columns, a passing test that proves what identifies a
  row, a successful run and [measures](#say-what-a-dataset-means). It never prevents
  publishing. **Review after publishing** opens the measures that the flow suggests.

The output must exist on `main`: from another branch, the dialog asks to merge
first. An output split into [partitions](PARTITIONS.md) has no single result; the
dialog names the node that collects them, which can be published.

If `main` already holds a valid result that would count, it is copied at once.
Otherwise the page reads **Waiting for the next prod run**.

### Which runs update a dataset

A run replaces the copy only if all of this is true:

1. It runs in the environment that feeds the catalog.
2. It runs a version of `main`: from the `main` branch, or by a [Job](JOBS.md)
   that targets `main` or a tag whose commit is in its history. A run or a Job of
   another branch never counts, even on the same commit.
3. It succeeded. Warnings are accepted; a failed, partially failed or canceled
   run leaves every copy and its date unchanged.
4. It computed the output, or kept its valid result.
5. It started after the run that produced the current copy.

When the environment asks for a confirmation, it names the datasets that the run
would replace, for the flow, a Job, a scenario and the run request of an agent.

Readers see the previous copy until the new one is complete; a page or an export
in progress finishes on the copy it started with. If a copy cannot be written, the
run still succeeds and readers keep the previous data: the failure appears on the
dataset page, in the node's **Log** and in the server log.

### Columns over time

- Excluding a column rewrites the copy before the change is confirmed. If that
  fails, nothing changes.
- A column that appears after the publication stays excluded. The dataset page
  names it to project members, who can show it in **Publication**.
- A column shown again comes back at once if the result is still in memory, or
  with the next update.

A corrected description shows immediately while `main` still computes the data in
the same way. If the computation changed too, the new descriptions wait for the
next update, so that readers never see them beside older data.

### Say what a dataset means

Two people who write their own formula for the margin rate rarely get the same
figure. The **Semantics** tab, in the **Results** of a published output, holds the
definitions that every reader and agent then shares:

- **Measures** are named figures: an aggregate formula such as
  `SUM(margin) / SUM(amount)`, its meaning, its format (a number, a percentage or a
  currency) and the other names people give it.
- **Relationships** lead to another published dataset, even of another project, by
  matching columns. **Count matching rows** tells how many rows of the dataset find
  theirs in the two copies.
- **One row per** and **Default date** say what a row is, and which column “last
  month” or “in Q3” is about.
- **Also called** and **Notes for agents** hold what a reader would otherwise have
  to ask you.

A formula is one SQL aggregate on the columns that the dataset shows. It cannot
read another table, an excluded column or a subquery. The editor checks it as you
type, and **Compute on the published data** shows its value on the current copy.
A ratio is a ratio of sums: `SUM(margin) / SUM(amount)` stays right for any group,
while the average of a rate per row does not.

A relationship points to a dataset that has at most one row per value of the
matching columns, so that following it never counts a row twice. Duckpad checks it
in the copies and refuses the others, with the number of values that repeat. It
also refuses columns whose types cannot be compared without a lossy conversion.
Rows without a match stay in the totals, in a group of their own. A relationship to
a dataset that has no data yet is saved, then checked when it is used.

**Suggested** lines come from the flow, without AI: an Aggregate step after the
output suggests measures, a join with another published dataset suggests a
relationship, and a test that proves unique values suggests what a row is. **Accept**
adds the definition; **Dismiss** removes the suggestion for good, for everyone.

The definitions are saved in [`semantics.json`](AUTHORING.md#semantics), with the
flow: they have a history, follow branches and [merges](GIT.md#published-datasets),
and are part of project ZIPs, copied nodes and shared components. Readers get
those of `main`, by the same rule as descriptions: at once while `main` still
computes the data in the same way, otherwise with the next update.

A measure or a relationship on a column that no longer exists appears in the
problems of the project and in the tab. Readers no longer receive it. To avoid
that, rename the column with [**Rename…**](LINEAGE.md) in Column Impact, which
updates the definitions.

### Try a question

**Try a question**, on the page of a dataset, shows what an agent makes of your
definitions. Your question goes to the default model of the
[AI assistant](ASSISTANT.md) with the instructions and the four tools that an
external agent receives [over MCP](MCP.md#answer-business-questions-from-the-catalog),
and nothing else: it knows neither the page you are on nor your projects.

![A question on the page of a dataset, with its answer and how it was computed](images/catalog-question.png)

The answer holds a sentence, its rows and **How this was computed**: the measures and
their formulas, the groups, the filters, the date of the data and its tests.
**View SQL** shows the query that ran. When no measure fits, the model writes the SQL
itself: the answer says so, since nobody defined what it computes. A wrong answer
often points to a missing description, measure or note.

Anyone who can read the dataset can ask. The question reads the datasets that the
account can read, whichever page it is asked from, and it has the
[limits of an assistant turn](ASSISTANT.md#ask-about-the-current-page). **Stop**, a
new question or leaving the page cancels it. Duckpad keeps nothing of the exchange.
Without a provider, or when the assistant may not read data, the panel says what an
administrator has to set.

### Verified questions

An **Editor** of the project who has checked an answer can select **Save as verified
question**. The question and its query join `semantics.json` on `main`, with the
author and the date; its answer never does, because it holds data. The page of the
dataset and the **Semantics** tab list the verified questions, and
[agents](#agents-and-chatbots) receive them as examples: a verified question
teaches them how the business words and the columns go together.

Turn on **Its period is over** when the answer must not change any more, as for
“in Q3 2026”, and leave it off for “this month”. The instance keeps the answer you
checked, out of Git. After each update of a dataset that a question reads, Duckpad
runs its query again in the background, once the run has finished and without calling
a model. A query that takes too long is tried a second time:

| Question | Meaning |
| --- | --- |
| **still gives the same answer** | Its period is over, and the rows are those you checked |
| **still runs** | Its period is not over: a new answer is normal |
| **the answer changed** | Its period is over, but the rows differ |
| **the measure … changed since** | The formula of a measure is no longer the one it was verified with |
| **the measure … is gone**, **no longer runs** | The query cannot be computed any more |
| **no reference answer on this instance** | The question came with the project files, or its query was edited or follows a renamed column; an Editor can check it here |

Open a question to see its current answer, beside the one you checked when they
differ. **Accept the new answer** makes it the reference. **Correct** asks the question
again, in other words if you like, and the answer you save takes the place of the
previous one. Until then, agents no longer receive the question.

A question saved on a branch, or copied with a project ZIP, is checked once it is on
the `main` branch of the project that publishes the dataset. Readers outside the
project see the questions that still hold and their current answer, without their
author or the answer that was checked.

### Rename, remove or unpublish

Renaming the node changes nothing. Deleting it, or renaming its output in the
code, shows a warning. Once the output no longer exists on `main`, the dataset
keeps its last copy and its page says that no run updates it any more.

Closing a dataset opened to everyone takes effect at once, even while a run
updates it. **Publication → Unpublish** deletes the copy at once, along with the
readers' access. Deleting the project deletes the copies of its datasets.

## Read a published dataset

**Published datasets** lists what you can read, above the connections. A dataset
page shows its description, measures, relationships, columns, data, tests and
[verified questions](#verified-questions), and the origin of its last update: date,
run, version, Job and launch values. [**Try a question**](#try-a-question) answers in
plain words. **Export** downloads the whole
copy as CSV, or as Parquet to keep the column types.

Project members also find **Open in Flow**, the reason of a failed update and the
columns that are excluded. Other accounts never receive the project name, its
flow, SQL, lineage, node names or the names of excluded columns; a test named after
an excluded column, such as `email_present`, is left out of their page. A relationship
to a dataset that an account cannot read is left out of its page and of its agents'
answers. A launch
value is visible to every reader: do not use one to pass confidential information.

### Agents and chatbots

The assistant and external agents answer business questions from the same
datasets, with the rights of the account they use. They find them, read what they
mean, then ask for [measures](#say-what-a-dataset-means): Duckpad writes the query,
follows the relationships, and the answer names the measures and their formulas.
When no measure fits, they can run read-only SQL of their own, which the answer
says. Each answer cites the datasets with the date of their data. Good
descriptions, measures and [verified questions](#verified-questions) are what makes
these answers right. To give a chatbot the catalog and
nothing else, see [Connect an external chatbot](MCP.md#connect-an-external-chatbot).
Administrators can turn the SQL off for the whole instance; see
[Answer business questions from the catalog](MCP.md#answer-business-questions-from-the-catalog).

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

The search box in the header filters published datasets, tables, views, and files
by name, column name, and description text (both shared descriptions and cached
database comments), ignoring case and accents. Published datasets are also found by
their measures, other names and notes. An excluded column of a dataset is
never searched.

## Visibility and permissions

- Every signed-in account can open **Catalog**.
- A published dataset is visible to the members of its project, and to every
  account once it is open to everyone. For anyone else, its page and its API
  answer as if it did not exist.
- Project **Editors** publish, unpublish, rename, choose columns and verify
  questions, including on a dataset open to everyone. Only a project **Admin** opens one to everyone.
- These settings belong to the instance, not to the project files: merging a
  branch never opens data or shows a column.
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
