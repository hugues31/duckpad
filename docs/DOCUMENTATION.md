# Document a project

**Documentation** presents the project as one document. Duckpad generates it
from the project files and the latest results in the current environment, so it
stays current without extra work:

- the project name, its description and its key figures;
- the **Overview**, written by you in `README.md`;
- a drawing of the **Pipeline**: select a node to jump to its section;
- **Sources**, **Transformations** and **Exports**, in execution order. Each
  node shows its description, the nodes it reads from and feeds, the parameters
  it sets, its data tests with their latest result, and its outputs with their
  rows, columns, types, descriptions, charts and shared views. A component
  lists the nodes it contains, with the values it gives them;
- reference tables of **Variables**, **Data tests** and **Connections**.

The **Contents** outline follows your reading position. **Open in Flow** on a
node shows it on the canvas.

![Northstar documented automatically: key figures, the overview and the outline](images/project-documentation.png)

## Write the overview

Select **Edit overview** to write `README.md`, also available in **Code**. The
editor includes buttons for headings, bold, italic, links, lists, quotes and
code blocks. Select text before applying a format, or insert a placeholder at
the cursor. Use Ctrl/Cmd+B or Ctrl/Cmd+I for bold and italic. **Save changes**
commits the text. **Done** returns to the rendered overview, where unsaved
changes can still be saved. Documentation is versioned with the project.

## Describe nodes, outputs and columns

Describe a node in the inspector's **Documentation** tab. In **Documentation**
or **Results → Columns**, select the pencil beside an output or column to edit
its description. Duckpad saves these descriptions
in `documentation.json` and includes them in component imports.
A node without a description shows the one of its template or component.

![Business documentation for Paid orders alongside its result table](images/node-documentation.png)

Columns come from the latest retained results in the current environment, or
from documented columns before a run. Stale schemas are marked; run an output to
discover its schema. An output with more than 50 columns starts folded: open it
to read its columns, and use **Filter column names** to find one. Exporting the
document includes every column, even with a filter active. Python checks
appear after they have executed.

**Documentation coverage**, shown to editors, counts the nodes that have a
description of their own, and the columns that have a description, stating how
many of them are inherited.

![Paid orders in the generated reference: links, parameters, tests and columns](images/project-documentation-node.png)

A confirmed schema removal deletes the missing column's description in a
versioned save. A column renamed by editing its code starts without the
description written on that output; **Rename…** in
[Column Impact](LINEAGE.md) carries the description to the new name. Invalid
SQL, failed runs and backend restarts do not delete descriptions. Earlier
versions remain in [Git history](GIT.md).

When a query selects a column unchanged, its output inherits the nearest
upstream description. This follows aliases, stars, filters and component
outputs wherever column lineage can identify the field. For example, if
`amount` is described as “Gross order amount in EUR”, `amount AS gross_eur`
shows that definition and **Inherited from amount in Orders**: select the node
name to open it. An expression such as `amount * 100`, a cast or a column
combined from several inputs needs its own description. For file-backed inputs,
run the source if its schema is still unknown.

Edit the child's description to give it a more specific meaning. Clear that
override to use the upstream text again. Inherited text follows upstream edits
without a run or an extra Git commit.

## Shared descriptions and database comments

Descriptions for connection-backed sources follow the table or file across
projects instead of being rewritten in every project. This applies to:

- **Load table** and file loaders (**Load CSV**, **Load Parquet**, **Load XLSX**,
  **Load JSON**, **Load Delta**) that read through a granted connection;
- custom SQL source nodes that read a single identifiable connection resource,
  for columns that pass through unchanged.

Uploaded **Project files** have no connection and keep their descriptions in the
project files.

For a connection-backed source table, file, or passthrough column, Duckpad
resolves the displayed text in this order:

1. the text written in the current project (`documentation.json`);
2. the shared description kept with the connection in the instance database;
3. the comment stored in the source database (`COMMENT ON`), read when Duckpad
   discovers the schema (source runs, table previews, and database browsing) and
   cached in the instance. Viewing pages never queries external databases.

An origin line beneath each description states where it comes from (**Comment in
the database**, **Shared description**, or **Written in this project**).
Downstream inheritance (**Inherited from …**) starts from this resolved text.
Resolved descriptions appear across **Results → Columns**, the
**Documentation** tab, **Export PDF**, the **Inspector**, column lineage, the
**Assistant**, and the MCP `read_documentation` and `read_schemas` tools.

When editing a table, file, or passthrough column description, choose where to
save it:

- **Every project that reads this table** (default): stores the description with
  the connection so every authorized project reading the same resource sees it
  immediately without a run or Git commit. The option names other projects you
  can open that read the resource and counts any remaining ones. Every shared
  edit keeps its previous text, author, and timestamp in the instance database.
- **This project only**: saves an override in the current project's
  `documentation.json`. Select **Use the shared one** (or **Use the database
  comment**) to remove the project override and return to the shared or database
  text.

If a connection restricts shared description edits to instance administrators,
non-admin project editors only see the project scope along with the reason.
Readers cannot edit project or shared descriptions, and accounts without access
to a connection cannot read or modify its shared descriptions.

When a project already has local descriptions for a connection-backed source,
the table banner in **Results → Columns** offers **Share project descriptions**
to move them to the connection in one step. If a different shared description
already exists, Duckpad displays both texts side by side and leaves them
unchanged unless you explicitly choose to replace or adopt the shared one.

## Export as PDF

**Export PDF** opens the browser's print dialog with a layout made for paper:
choose **Save as PDF** as the destination. The PDF holds the whole document,
with every section unfolded and working links between sections. Its first page
states the branch, commit, environment and date; each page carries the project
name and its number. It prints on white in both themes, and printing the tab
from the browser menu gives the same result. Readers can export too.
