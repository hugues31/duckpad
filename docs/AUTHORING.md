# Authoring projects

A project holds a graph, SQL, reusable components and documentation. Start with
the [quickstart](QUICKSTART.md) to build a pipeline; this guide covers its files
and code ownership.

## Edit and share project files

The **Code** tab displays the worktree's files beside an editor. Choose a file,
edit it, then **Save changes**. Drafts survive switching files or workspace tabs.
External editors are also supported. Every completed save is committed, including
invalid content; fix the reported errors before running affected nodes. SQL and
Python files get the [completion, hovers and checks](SQL.md#completion-hovers-and-problems)
of the docked editor, and in `flow.json` a `"$var": "` reference suggests the
project variables.

To edit locally, choose **Open in VS Code** beside **Download project ZIP**
and select a folder for the clone. If the project has no remote yet, a project
administrator can connect one through **Git synchronization** in the Code tab.
In VS Code, check out the mapped remote branch, commit your edits and push.
In Duckpad, open **Git synchronization → Pull…** on the corresponding worktree
to review and apply those edits. See the [Git guide](GIT.md#clone-the-project-in-vs-code).

**Download project ZIP** exports the saved declarative files below. Save or
discard pending edits first. Readers can download; editing requires Editor access.
The archive excludes Git history, source data, results, virtual environments and
instance connection settings.

To import, choose **New project → Import a project ZIP**. Leave the name empty to
use the one in `flow.json`. A single enclosing folder, as in a Git repository
download, is accepted. The import creates a new project and Git history, with you
as administrator. Upload source files again and ask an instance administrator to
grant any required connections. The import reports missing connections and
absolute source paths that need attention.

Archives over 16 MiB (64 MiB extracted), without `flow.json`, or containing invalid
JSON or non-UTF-8 declarative files are rejected. Non-project entries are ignored.

![Project files and the SQL template editor in the Code workspace](images/code.png)

## Project layout and Python dependencies

```text
README.md              Project overview
pyproject.toml         Python version and dependencies
uv.lock                Locked Python dependencies (when Python is enabled)
flow.json              Pipeline graph and partition declarations
documentation.json     Node, output and column descriptions
variables.json         Ordinary and computed variable declarations (optional)
extensions.json        Project extension requirements (optional)
views.json             Shared result views (optional)
charts.json            Vega-Lite charts of node outputs (optional)
semantics.json         Measures, relationships and verified questions of published datasets (optional)
templates/*.sql        Project SQL templates (optional)
nodes/*.sql            Code owned by normal nodes
components/*.json      Reusable sub-flows
components/<id>/*.sql   Code owned by nodes inside a component
nodes/*.py             Python node code
templates/*.py         Project Python templates (optional)
components/<id>/*.py    Python code inside a component
modules/**/*.py        Shared Python helper modules
```

Project prose belongs in `README.md`; `documentation.json` rejects a `project`
entry. A missing or empty README means no project overview. A shape problem in
`documentation.json`, such as a description that is not text, is reported on
the file without stopping runs: descriptions never change a result.

### Project format

`flow.json` records the format of the project's files, as `"format": 1`. Saves
from the editor write the format of the running release. A project from an
earlier release, without the marker or with a lower one, opens and runs
normally: Duckpad migrates its files when it reads them, and the next save from
the editor writes them in the current format. Read-only worktrees, such as tags,
stay as they are and are migrated each time they are read. Projects written
before format 1 get these changes:

- `pyproject.toml` loses the DuckDB requirement, `requires-python` and the
  runtime source, which the server now supplies;
- a `project` entry in `documentation.json` moves to an empty `README.md`;
- edges name their ports `source_handle` and `target_handle`;
- a `-- @param` default that is not JSON, which they read as text, is written
  as a JSON string: `= EU` becomes `= "EU"`;
- a Python node's `python_contract` keeps only its signature.

A project whose format is newer than the running release can read is refused
when it is opened, imported, pulled or saved, with a message asking for a newer
Duckpad: an older release never drops or misreads what a newer one wrote.

Fields that a release does not know, in `flow.json`, components,
`documentation.json`, `variables.json`, `extensions.json`, `views.json`,
`charts.json` or `semantics.json`, are kept as written and reported as warnings above the canvas;
they change nothing. SQL directives starting with `-- @x-` are reserved for
other tools (see [SQL](SQL.md#declarations)). The
[compatibility policy](COMPATIBILITY.md) says which surfaces each release keeps.

### IDs, ports and parameters

Node, edge, component and template IDs use 1 to 100 ASCII letters, digits, `_`
and `-`, and do not start with `-`. Node, template and component IDs name files,
so they must also be unique ignoring case within their folder: the nodes of one
graph, the project's templates, the project's components. `nodes/Orders.sql`
and `nodes/orders.sql` are one file on macOS and Windows. A template's ID is its
file name under `templates/` without the default `.sql`: `templates/join.sql` is
the template `join`, while a Python template keeps its extension
(`templates/clean.py` is `clean.py`).

Ports and parameter names, including the ports and parameters a component
exposes, start with a letter or `_`, followed by letters, digits or `_`, as SQL
and Python identifiers do. An edge names the ports it joins in `source_handle`
and `target_handle`. Saving or opening a project reports any other name as a
project structure problem, with its location in the file.

The palette's built-in templates come from the running Duckpad release, not from
project files: a new project has no `templates/` folder. That folder holds the
project's own templates and the built-ins it depends on. Linking a node to a
built-in writes `templates/<id>.sql` with the release's SQL in the same save, so a
Duckpad update never changes the code of linked nodes. A project file named after
a built-in replaces it in the palette, at the same place. The palette details say
**Built-in, linked copy** while that file holds a released version of the
built-in, unchanged, and **Customized** once it is edited. Template IDs that
start with `duckpad_`, in any case, are kept for built-ins added by later
releases: a project template cannot take one, so a new built-in never meets a
project template of the same ID.

New projects declare their SDK contract and business dependencies in
`pyproject.toml`; the server supplies Python and DuckDB. Edit
`project.dependencies` to add business packages; comments and custom TOML tables
survive UI saves. Malformed TOML remains editable with a diagnostic.

The manifest sets `tool.uv.package = false` because the project is a pipeline.
See [Python nodes](PYTHON.md) for activation, locking, runtime compatibility and
authoring.

## Editing node code

Palette entries, **Add a connected node** and **Duplicate node** copy SQL into
independent nodes. The **SQL** entry in the palette list starts with a `source`
input and `result` output. **Edit code** changes only that node. Its `-- @param`
declarations generate the form; guided controls remain while their supporting
parameters are present.

The **SQL** and **Python** buttons at the bottom of the palette create reusable
templates. Python requires administrator activation in the project settings.
The template is saved as you edit it and appears in the palette; drag
the entry to create independent nodes. **Import** copies a reusable definition from
another project into this palette.

To share a template, right-click its palette entry and choose
**Add linked**. Linked nodes show a badge and template name. **Edit template
(N nodes)** opens the shared template in the code editor; editing it changes
every linked instance in the branch. The other actions below are icons under
that button in the inspector, and entries of the node's right-click menu. **Detach
from template** copies the SQL while retaining parameters and connections.

**Convert to template** names a new shared definition and links the node to it.
**Link to original template**, offered for nodes that come from a project
template, asks before discarding local code. Detaching or converting preserves
valid results; relinking to different executable SQL makes results stale.
Linked code has no partial overrides.

![A normal node owns its code and offers explicit template conversions](images/node-code.png)

The inspector's **Info** tab shows the node's ID, code file, creator, contributors
and last change, including whether it touched processing, documentation or layout.
Linked nodes also show the template's last change. **View change history** opens
its element history in the [Git workspace](GIT.md).

## Saved views

The results panel saves shared samples in `views.json`. External editors can
use the same format:

```json
{
  "validated:orders": [
    {
      "name": "Partner orders above 300",
      "rows": 100,
      "method": "first",
      "filter": "channel = 'Partner' AND amount > 300",
      "order": [["amount", "desc"]]
    }
  ]
}
```

Views are keyed by `node:port`, like dataset documentation. A view has a `name`,
unique for its output, and optionally `rows` (1 to 10,000), `method` (`first` or
`random`), `seed`, `filter` and `order` (`[column, "asc" | "desc"]` pairs).

See [results and samples](RESULTS.md#data-and-samples) to create one in the UI.

## Charts

`charts.json` declares named Vega-Lite charts per node output, keyed like
views. The [charts guide](CHARTS.md) describes its format, the allowed specs and
how the Chart tab draws them.

## Semantics

`semantics.json` says what [published datasets](CATALOG.md#say-what-a-dataset-means)
mean. The **Semantics** tab writes it, keyed by `node:port` like views:

```json
{
  "order_margin:result": {
    "measures": [
      {
        "name": "margin_rate",
        "formula": "SUM(margin) / SUM(amount)",
        "description": "Share of revenue kept after product cost.",
        "format": "percent",
        "synonyms": ["margin %"]
      }
    ],
    "relationships": [
      {
        "name": "customers",
        "dataset": "customers",
        "columns": { "customer_id": "customer_id" }
      }
    ],
    "grain": ["order_id"],
    "date": "order_date",
    "synonyms": ["order profitability"],
    "notes": "Paid orders only. Amounts are in EUR, VAT excluded.",
    "questions": [
      {
        "question": "Margin rate by customer segment in Q3 2026?",
        "query": {
          "measures": ["margin_rate"],
          "group_by": ["customers.segment"],
          "period": { "start": "2026-07-01", "end": "2026-09-30" }
        },
        "formulas": { "margin_rate": "SUM(margin) / SUM(amount)" },
        "author": "camille",
        "verified": "2026-12-12",
        "closed": true
      }
    ]
  }
}
```

Every field is optional, except the `name` and `formula` of a measure and the
`name`, `dataset` and `columns` of a relationship. Names hold letters, digits and
underscores, and are unique in their list whatever their case. `format` is `number`,
`percent` or a currency code. `dataset` is the identifier of a published dataset, and
`columns` matches columns of the output with columns of that dataset. `dismissed`
lists the suggestions that someone dismissed. `questions` are the
[verified questions](CATALOG.md#verified-questions): `query` holds the arguments of
[`query_catalog`](MCP.md#answer-business-questions-from-the-catalog), or `sql` alone,
`formulas` the formulas of its measures when someone verified it, and `closed` tells that
its answer must not change any more. The answer is never in this file. A component file has its own
`semantics` object, keyed by its inner nodes, which new instances start with.

## Related guides

- [SQL syntax](SQL.md): declarations, parameters, sources and exports.
- [Components](COMPONENTS.md): grouping and sharing multiple steps.
- [Variables](VARIABLES.md) and [partitions](PARTITIONS.md): shared values and batches.
- [Data preparation](DATA_PREPARATION.md): guided column and value operations.
- [Documentation](DOCUMENTATION.md), [Git](GIT.md) and [Jobs](JOBS.md): explain,
  review and run saved versions.
