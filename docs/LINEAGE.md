# Lineage coverage

Value lineage explains the materialized execution, not today's external resource. A result identifies its execution, dataset generation, column and stable storage row. Sorting, filtering or sampling the displayed rows does not change those identities or restrict the provenance search. Table and column lineage analyze saved definitions in the selected environment.

The **Lineage** side panel replaces the inspector while it is open. The canvas and Data grid remain usable; clicking another cell updates the explanation. Selecting another node on the canvas shows the lineage of that node, in the direction already shown; the browser Back button returns to the previous one. Escape closes the panel wherever the focus is, and keeps the selected node. Its table › column › value breadcrumb returns to either higher level. Until a value is explained, its column level lists the columns of the output: choose one there, or switch to another one, in the direction already shown. Its last level names the explained value, and brings it back in Data after other rows or nodes were opened. The canvas brings the traced path into view when a part of it is hidden. Origin and Impact are available at all three levels.

**Table Origin** lists source files or tables and connections, followed by the upstream path: the first input of a node continues it, and each other input forks beside it like a branch of a Git graph, with its own line. Two levels of forks are open; a deeper fork, or a branch of more than six nodes, waits folded behind a button naming how many nodes it holds and the sources it ends on. **Impact** lists downstream nodes and exports, including dependencies through computed variables. This analysis reads saved definitions and works before any run. Open it from a node's inspector actions or canvas context menu.

**Column Origin** opens from the table's column list, a **Lineage** button in **Columns**, or the column breadcrumb above a value. An export has no output of its own: like its results, its columns are those of its input, which it carries unchanged, and their Impact states that nothing reads them downstream. It separates value inputs from conditions that select rows: filters, joins, grouping, windows, ordering, DISTINCT and set membership. Every calculation and transport node remains visible, including nested components and side branches. Source steps include the column type, resource and description. Canvas badges show column names, with **ƒ** for calculations.

The analysis uses compiled saved SQL, with the selected environment's parameters and variables. It reuses the schemas of valid results; without a result, or once the definitions changed, it describes the saved code against empty typed relations in a database with external access disabled. Expressions are shown as written: a column is qualified by its input only when two inputs share its name. Column names keep their written case. A join whose inputs share column names needs one run, since the stored names of the duplicates exist only then. It never reads source files or output rows, runs a node, or changes results. If a schema cannot be determined, the panel names the node to run. Analysis is cached by definitions, environment, computed variable metadata and schemas; configuration edits invalidate it.

Static coverage includes qualified joins, aliases, SELECT stars with EXCLUDE/REPLACE, CTEs, derived tables, scalar subqueries and positional UNION, INTERSECT and EXCEPT. UNION BY NAME aligns branch columns by DuckDB identifier spelling and includes right-only columns in composed queries. Correlation resolves references in the enclosing SELECT. Linear recursion follows column dependencies across iterations. Other recursive forms, named windows and materialized table aliases with column lists (`FROM t AS x(a, b)`) are explicitly incomplete. Python is opaque and lists its input tables. These static limits are separate from the value replay limits below. The assistant's `explain_column` tool returns bounded pages of the same analysis, including when data reading is disabled.

**Column Impact** lists references to edit, outputs that carry the name, derived columns and exports. It includes SQL outputs, tests, messages, expression parameters, saved views, chart fields, computed variable sources, partition keys, and the measures, relationships, grain, default date and verified questions of [published datasets](CATALOG.md#say-what-a-dataset-means). Unaffected downstream nodes and documentation mentions appear separately. The canvas highlights affected nodes with edit, follows, calculation and file badges. The assistant's `column_impact` tool returns the same groups without reading data, including when assistant data access is disabled.

**Rename…** and **Simulate a type change…** open one at a time, under the summary of Column Impact. **Rename…** previews every changed file before applying one save, which the existing **Undo** reverses. SQL edits replace identifier tokens and preserve comments, directives and formatting. The defining alias and downstream references change together, including the uses of that alias in its own query (WHERE, GROUP BY, HAVING, ORDER BY and later projections); an output read from an input, a CTE or a subquery without an alias receives one. Renaming a source column updates project references and warns that the source must supply the new name. Documentation keys follow the rename, and so do the measures, relationships, grain, default date and verified questions of `semantics.json`, including the relationships of other datasets of the project that lead to the renamed column. A relationship declared in another project is not rewritten: it appears in the problems of that project once the dataset is updated. Shared definitions remain shared when their instances need identical edits; otherwise the affected instances receive separate definitions, keeping unrelated branches unchanged.

**Simulate a type change…** in Column Impact compiles downstream outputs, tests,
messages and export queries against empty typed inputs. It lists DuckDB errors
with links to the code, before/after output types and affected exports. Nothing
is saved, no run starts, and no result rows or external sources are read. Source
schemas must already be known unless the source is a literal SQL query. Python,
unsupported statements and outputs blocked by an unknown or failed upstream
schema are listed separately. Compilation does not prove that existing values
can be converted to the chosen type, or validate an export destination.

In a merge review, **Schema impact** checks the proposed merged definitions
in the selected environment, including conflict choices, without running either
branch. It reports added, removed, renamed and retyped columns, downstream
compilation failures (including consumers unchanged by the branch), and exports
whose input columns or row selection are affected. A rename is reported only
when an unchanged expression uniquely identifies the old and new column;
otherwise it remains an addition and removal. Unknown schemas are not treated
as empty outputs. Existing failures are distinguished from new ones. Changed
external source definitions need fresh schema metadata; their old schemas are
not assumed to describe the proposed source. Resolve conflicts before checking.

Invalid names and collisions in affected outputs are rejected before writing. Every rename is then verified without reading data: the edited definitions are analyzed again, and the rename is refused, naming the node, unless each downstream output keeps its columns, computed and selected from the same inputs. This covers a new name that another joined input already has, and outputs named by a set operation. A changed revision or schema requires another preview. Python, unsupported SQL, JOIN USING/NATURAL, affected star modifiers and expressions bound through variables are listed for manual review and are not automatically rewritten. A partition filter does not prevent static analysis, but unresolved partition expressions remain incomplete. Renaming invalidates affected retained results just like editing SQL; run the flow again before explaining their values.

**Value Origin** keeps every node on the path, including unchanged projections, filters and joins. The path appears step by step as it is traced, starting with the selected value. A value read from a source has nothing upstream: the panel offers to follow its row downstream instead. Each calculation shows its formula, captured operands and result. A transport step also shows the condition selecting its row. Components and nested components have named headers; **Open on the canvas** opens their contents while retaining the trace. A trace started inside a component continues through its external inputs.

Aggregates initially show five contributing values and the full result. **Show the N values** loads further pages, and **Open the N rows in Data** opens the contributing rows in the upstream node's grid, with search and pagination. These rows are recomputed from captured witnesses, never stored or read again from an external source. Distinct groups first open the corresponding original cells.

Only one contributing value is followed after an aggregate, initially the first. Selecting another value replaces that path. Mixed expressions such as `net_revenue / SUM(net_revenue) OVER ()` show the scalar operand and the complete window total separately, each with its own contributions. Other branches with at most three nodes open automatically; longer branches load on demand. Shared ancestors appear once with links back to them.

The canvas highlights the path, dims unrelated nodes and shows captured values. Fractional numbers are rounded for display; hover shows the exact value. Integers show every digit, even beyond ±(2^53 − 1), where they [arrive as strings](RESULTS.md#data-and-samples). **Copy** exports the explanation as text with exact values, run, commit and environment. The URL preserves the node, output, generation and selected cell, so it can be shared and navigated with browser Back. Reopening an invalidated generation asks for a new selection rather than explaining a different result row.

![Northstar value lineage through nested components and a channel-fee branch](images/lineage.png)

An output that reads an external resource is a lineage source. Explanations stop at its captured rows. A standalone range or list expansion shows the function that generated the value. To trace a calculation through external rows joined with an input, load them into an earlier output first.

## Validated baseline

### Downstream row impact

Select a source or intermediate cell and choose **Impact** to find where its row
stops or which outputs it reaches. The verdict names the stopping node and its
evaluated condition. Each consumer path shows kept, discarded, grouped, duplicated,
written, not reached or cannot follow steps. Component internals stay visible.
The canvas marks traversed nodes green, rejection nodes with a red cross, and
unreached nodes dimly.

Forward tracing searches captured row witnesses for projections, filters, joins
and row-preserving windows. It evaluates filter and HAVING conditions over the
captured input rows. A discarded join occurrence shows its failed comparison and
links to the stored input cells. A missing ASOF occurrence can satisfy the
comparison and still lose the nearest-match selection. Grouped windows carry
each row to its own retained group. Global aggregates include all rows
selected by their input clauses. DISTINCT uses exact value tuples with NULL-safe
matching. Single-input DISTINCT ON follows the source row that DuckDB
kept. A duplicated row lists five outputs per page; selecting a different
output changes the single row followed downstream. Only successful plain full-row
COPY/INSERT exports from the captured input generation are reported as written.

For a plain two-table UNION ALL, by position or by name, the captured append
boundary locates each input occurrence in the result. Appending an input to
itself gives two output rows. Guided Deduplicate uses the captured winner to
identify kept and discarded rows, including ties. Direct Unpivot follows its
input row to each emitted output row.

Python, nested query mappings outside the validated matrices below, partitions
and other unsupported forward mappings show **Cannot follow**. After an unknown
mapping, downstream membership remains unknown rather than being called absent.
An ordered page reports the rank range of the first eligible candidate, including
ties at the cutoff. The captured occurrences identify the peers DuckDB retained. These forward coverage limits are separate
from Origin coverage below. No source is reopened, no export is replayed and no
result is changed. The assistant's `trace_row` tool returns the same verdict and
steps, subject to its data-reading permission and row budget.

### Guided transformation coverage

**Upstream value origin covers 14 of 14 guided transformations (100%)**, up from
**10 of 14 (71%)**. Each row counts one verified cell-origin case. The Union case requires
all four form modes. The executable matrix compiles the shipped templates and
checks the input columns returned by the tracer in
`tests/test_trace.py::test_guided_value_origin_matrix`.

| Transformation | Before | Now | Cell checked |
| --- | --- | --- | --- |
| Join | Yes | Yes | Selected column from the joined input |
| Filter | Yes | Yes | Value on a retained row |
| Select columns | Yes | Yes | Renamed column |
| Clean values | Yes | Yes | Trimmed text |
| Aggregate | Yes | Yes | Values in a sum |
| Sort | Yes | Yes | Row identity after sorting |
| Calculated columns | Yes | Yes | Arithmetic operand |
| Sample | Yes | Yes | Value on a sampled row |
| Rank | Yes | Yes | Ordering column |
| Running total | Yes | Yes | Values in the window frame |
| Union | Partial | Yes | Input occurrence for ALL, matching input cells for DISTINCT, by name or position |
| Pivot | No | Yes | Measure cells in the selected group and category |
| Unpivot | No | Yes | Original row and column of a reshaped value, including a stored null |
| Deduplicate | No | Yes | Value on the actual winning row, with sort and key cells available as context |

The denominator covers the guided transformation forms. Loaders are origins,
exports consume their input, and the SQL editor accepts an open-ended language.
Advanced SQL expressions can reach the limitations below. Exact coverage for
every possible query would require evidence for each intermediate decision.

Row Impact and static Column Origin have separate coverage for the four forms added here.

| Transformation | Downstream row Impact | Static Column Origin |
| --- | --- | --- |
| Union | All four modes on two complete inputs | All four modes on two complete inputs |
| Pivot | Source row to its retained group | Measure, grouping and category inputs |
| Unpivot | Source row to each emitted row | Carried columns, value inputs and null selection |
| Deduplicate | Retained and discarded occurrences with a captured winner | Carried column and QUALIFY selection |

Pivot runs its native query and looks up the selected group and category on
request. SUM, AVG and COUNT skip null measures. MIN and MAX retain every tied
cell. A missing category has no contributing cell. Unpivot and Deduplicate
carry one private input row ID per output row to distinguish equal occurrences.
An unpivoted column label comes from the SQL definition.

For a plain append of two materialized tables, Duckpad records one integer per
result generation, the number of rows in the left input. With insertion-order
preservation enabled, a selected occurrence maps directly to its original
input and row. This works even when both branches contain identical values.
A null introduced for a missing BY NAME column has no source cell. Distinct
unions compare whole aligned rows using the output types.
[DuckDB order preservation](https://duckdb.org/docs/2.0/sql/dialect/order_preservation)

### Free SQL coverage by construct

The inventory follows the DuckDB 2.0 SELECT clauses, join kinds and the SQL
families exercised below. A case counts once per dimension when its fixture
recovers the exact value cells, follows the input occurrences, or identifies
the static column inputs. Cases that return a coverage warning stay in the
denominator. Python is excluded because its nodes supply no SQL expression
or input-cell mapping. Guided templates are counted separately.
[DuckDB 2.0 SELECT syntax](https://duckdb.org/docs/2.0/sql/statements/select)

| Executable inventory | Cases | Value Origin | Row Impact | Static Column Origin |
| --- | ---: | ---: | ---: | ---: |
| [Basic clauses and joins](#basic-select-clauses-and-joins) | 16 | 16 | 16 | 16 |
| [Set operations](#set-operations) | 8 | 8 | 8 | 8 |
| [PIVOT and UNPIVOT](#pivot-and-unpivot) | 5 | 5 | 5 | 5 |
| [QUALIFY and windows](#qualify-and-windows) | 6 | 6 | 6 | 6 |
| [Grouping sets and aggregates](#grouping-sets-and-aggregates) | 10 | 8 | 10 | 10 |
| [CTEs and subqueries](#cte-and-subquery-lineage) | 30 | 30 | 30 | 30 |
| [SEMI and ANTI joins](#semi-and-anti-join-lineage) | 9 | 8 | 8 | 9 |
| [Table functions and expanding projections](#table-functions-and-expanding-projections) | 10 | 9 | 9 | 10 |
| [Volatile projections](#volatile-projections) | 8 | 7 | 7 | 8 |
| **Total** | **102** | **97/102 (95.1%)** | **99/102 (97.06%)** | **102/102 (100%)** |

Each family has its own native DuckDB comparisons. These percentages measure
the listed fixtures. Combinations of clauses can introduce further limits,
especially when a calculation needs an intermediate occurrence or a decision
that was never retained.

#### Extended differential inventory

The 224 additional SELECTs in `tests/lineage_inventory.py` run with distinct
inputs and with exact duplicate occurrences. Each construction counts once.
An exact dimension must pass both datasets wherever DuckDB returns rows.
A duplicated scalar lookup that raises a cardinality error must raise the same
error on both execution paths. Standalone DESCRIBE, SHOW and SUMMARIZE are
outside the SELECT template contract. The SELECT over DESCRIBE is included.

| Inventory | Dimension | Exact / all (raw) | Ambiguous | Outside cell lineage | Exact / eligible |
| --- | --- | ---: | ---: | ---: | ---: |
| Construct fixtures | Origin | 93/98 (94.9%) | 2 | 3 | 93/93 (100.0%) |
| Construct fixtures | Impact | 95/98 (96.9%) | 0 | 3 | 95/95 (100.0%) |
| Construct fixtures | Column | 98/98 (100.0%) | 0 | 0 | 98/98 (100.0%) |
| Extended | Origin | 220/224 (98.2%) | 3 | 1 | 220/220 (100.0%) |
| Extended | Impact | 223/224 (99.6%) | 0 | 1 | 223/223 (100.0%) |
| Extended | Column | 223/224 (99.6%) | 0 | 1 | 223/223 (100.0%) |
| Combined | Origin | 313/322 (97.2%) | 5 | 4 | 313/313 (100.0%) |
| Combined | Impact | 318/322 (98.8%) | 0 | 4 | 318/318 (100.0%) |
| Combined | Column | 321/322 (99.7%) | 0 | 1 | 321/321 (100.0%) |

An incomplete response includes a machine-readable `coverage_category` and a panel
message. A **not_covered** operation stays in the eligible denominator. An **ambiguous**
operation has several possible occurrence assignments consistent with the stored
result. **outside_cell_lineage** covers schema metadata and legacy generations
missing evidence now retained on a new run. The three legacy fixtures cover
SEMI/ANTI joins, expanding projections and volatile operands. An
**internal_error** is a Duckpad failure, not a SQL limitation; the server logs
it as a warning with its traceback.

The following Origin fixtures still admit several assignments. Impact and Column
have no ambiguous fixtures in this inventory.

| Fixture | Why the stored result cannot identify the contributing occurrence |
| --- | --- |
| Group selector at a tied cutoff | When a top-N cell takes only some equal occurrences of the same value with the same rank, the list cannot distinguish them. Capturing all N row IDs would require N identities per group. |
| Partial reservoir | DuckDB keeps a random subset internally when eligible rows exceed the reservoir capacity. A quantile cell does not store that subset. If the population fits, every non-null input participates. |
| `aggregates-06` | Two independent arg-min selectors can choose different occurrences. Capturing both exceeds the one-identity budget. |
| `windows-10` | Equal winning ordering keys and equal FIRST values leave several possible source occurrences. |
| `windows-13` | Duplicate observations at the same interpolation coordinate can supply the same FILL result. |

Single-input DISTINCT ON, output pages and row samples carry their input
identity. A scalar subquery with an uncorrelated LIMIT 1 stores its selected
row once. For a single direct ANY_VALUE, FIRST, LAST, arg_min/arg_max or
single-element top-N over a column, DuckDB aggregates a pair containing the
value and its row ID. ANY_VALUE skips null arguments. Larger top-N results
can use the multiplicity of each stored value to resolve a cutoff on demand.

#### Basic SELECT clauses and joins

`tests/test_select_lineage.py` compares the published rows with native SQL
and checks both directions of the mapping. The projection and join cases
also compare column names and types.

| Construct | Value Origin | Row Impact | Static Column Origin |
| --- | --- | --- | --- |
| VALUES as an input relation | Source cell | Yes | Source column |
| Scalar projection with arithmetic and alias | Yes | Yes | Yes |
| WHERE with ORDER BY | Yes | Yes | Yes |
| ORDER BY with LIMIT and OFFSET | Yes | Yes | Yes |
| DISTINCT over equal values | All contributing occurrences | Yes | Yes |
| GROUP BY with HAVING | Group cells | Yes | Yes |
| USING SAMPLE | Captured occurrence | Yes | Yes |
| INNER, LEFT, RIGHT, FULL, CROSS, ASOF and POSITIONAL joins (7 cases) | Joined occurrences | Yes | Yes |
| Single-input DISTINCT ON with indistinguishable candidates | Winning occurrence | Yes | Yes |
| Correlated LATERAL scalar projection | Yes | Yes | Yes |

A sample follows the stored input identity even when a fresh draw would pick
other rows. With a single input, a missing witness match can establish that
a sample or an output page omitted the row. When several clauses could have
discarded it, Impact needs separate evidence to attribute the rejection. A
group or window over a sample needs all sampled input occurrences.
Single-input DISTINCT ON stores its winning row ID in the result projection.
A CROSS JOIN LATERAL containing a scalar SELECT without a FROM clause
uses the outer occurrence directly. Table-reading LATERAL relations are covered
in the [CTE and subquery matrix](#cte-and-subquery-lineage).

#### Set operations

The set-operation matrix checks each operator on two complete inputs and on
three branches with scalar projections, filters, sorting, a nonrecursive CTE
and a derived table. The percentages count operators that pass both fixtures.
[DuckDB set operations](https://duckdb.org/docs/2.0/sql/query_syntax/setops)

| Free SQL construct | Value Origin | Row Impact | Static Column Origin |
| --- | --- | --- | --- |
| UNION | Yes | Yes | Yes |
| UNION ALL | Yes | Yes | Yes |
| UNION BY NAME | Yes | Yes | Yes |
| UNION ALL BY NAME | Yes | Yes | Yes |
| INTERSECT | Yes | Yes | Yes |
| INTERSECT ALL | Yes | Yes | Yes |
| EXCEPT | Yes | Yes | Yes |
| EXCEPT ALL | Yes | Yes | Yes |
| **Fully covered forms in these fixtures** | **8/8 (100%)** | **8/8 (100%)** | **8/8 (100%)** |

The executable matrices in `tests/test_set_lineage.py` compare the public
schema, values and multiplicities with native DuckDB, follow output cells to
their inputs, and check the reverse mapping for every input occurrence.
They also verify static column references for values and row selection.
The cases include duplicates, public `RowID`, real and padded nulls, numeric
coercion, case-insensitive comparison and right-only columns. The browser test
in `frontend/e2e/lineage.spec.ts` selects between equal values in a composed
intersection and checks the displayed input and membership condition.

Distinct operations compare whole aligned tuples. EXCEPT uses the right
input as exclusion context. INTERSECT ALL and EXCEPT ALL store their native
result. Equal occurrences are interchangeable, so tracing pairs them by
a fixed rule, in row ID order within each equal tuple. The k-th output
occurrence is the k-th left occurrence and, for INTERSECT ALL, the k-th right
occurrence. For EXCEPT ALL, right occurrences cancel the first left
occurrences and the output keeps the last ones. With LIMIT, the occurrences
left in the output keep this pairing: the first ones for INTERSECT ALL, the
last ones for EXCEPT ALL. Origin and Impact read only the rows equal to the
traced tuple. DuckDB aligns types and collations before comparing tuples. An
output row keeps the spelling of its left occurrence, so the left input is
paired by exact value. When the paired right text has a different spelling
from the output, it appears as selection context. A sorted or multi-branch
append carries the selected input identity through the sort.

Each captured operand belongs to its result generation. Deterministic
projections and filters can read retained inputs through private views that
preserve their physical row IDs. An intermediate append assigns disjoint row
ID ranges to its branches. Other captured stages materialize their rows.
[Set-operation lineage benchmark](BENCHMARKS.md#set-operation-lineage)
and [capture cost](BENCHMARKS.md#lineage-capture-cost)

#### PIVOT and UNPIVOT

The matrix in `tests/test_reshape_lineage.py` compares the published names,
types, values and multiplicities with native DuckDB. It follows cells to their
source occurrences, follows each source row forward, and checks column inputs
and selection conditions through the saved-definition API.

| Free SQL construct | Value Origin | Row Impact | Static Column Origin |
| --- | --- | --- | --- |
| Standard PIVOT with explicit categories and multiple measures | Yes | Yes | Yes |
| Simplified PIVOT with dynamic categories and GROUP BY | Yes | Yes | Yes, after category discovery |
| Standard UNPIVOT with INCLUDE NULLS and aliased expressions | Yes | Yes | Yes |
| Simplified UNPIVOT with COLUMNS | Yes | Yes | Yes |
| PIVOT and UNPIVOT statements ending with ORDER BY, LIMIT and OFFSET | Yes | Yes | Yes |
| **Covered forms in these fixtures** | **5/5 (100%)** | **5/5 (100%)** | **5/5 (100%)** |

| Additional reshape fixture | Value Origin | Row Impact | Static Column Origin |
| --- | --- | --- | --- |
| `pivot-00` with MEDIAN | Middle values of the matching bucket | Exact | Exact |
| `pivot-01` with two axes | Matching category tuple | Exact | Exact |
| Multiple UNPIVOT value fields | Expression for the selected field | Captured input row | Inputs of the corresponding tuple position |
| Repeated UNPIVOT label | Match emitted values on the captured input row. Equal alternatives are ambiguous. | Captured input row | All possible inputs for the field |

Additional regression fixtures cover MEDIAN, multiple category axes and UNPIVOT
with several value fields. A pivot bucket uses the tuple of native axis labels in
DuckDB's column order, including empty combinations and colliding generated names.
Multi-axis Origin reads distinct labels on demand from the retained input. Static analysis
uses the public output ordinal and references every axis in the selection predicate.
An unpivoted tuple maps each value field to its own input expression. Repeated labels
are resolved against all emitted values on the captured input row. Identical alternatives
report ambiguous occurrence coverage. The extended inventory counts the median and
multi-axis pivot cases in its totals above.

The fixtures include a CTE and a derived table, a category expression, arithmetic
inside SUM, and FIRST with tied values and a selected NULL. An input row reaches
its pivot group even when a particular measure skips its value. FIRST carries
the winning input row ID alongside its value during aggregation. This distinguishes
a selected NULL from a missing category. Dynamic category labels belong to the
executed generation. Static analysis uses that schema metadata to resolve the
generated columns without reading source rows. Before discovery it requests a run.
A PIVOT or UNPIVOT statement can end with ORDER BY, LIMIT and OFFSET. Duckpad
reads it as the same query over the reshaped result, as DuckDB does.

UNPIVOT resolves stars, exclusions, regular expressions, lists of column names
and simple name predicates against the public input columns. A generated label
is a literal. Its value leads back to the original row and the expression for
that label. The browser test in `frontend/e2e/lineage.spec.ts` checks the pivot
formula, category, result and contributing values, and the original unpivoted cell.
[DuckDB pivot internals](https://duckdb.org/docs/2.0/internals/pivot)
and [reshape lineage benchmark](BENCHMARKS.md#reshape-lineage).

#### QUALIFY and windows

The executable matrix in `tests/test_window_lineage.py` compares the public
schema, values and multiplicities with native DuckDB, checks the source cells
of window results, and follows input occurrences forward. Row Impact follows
the input row carried into each output. A row can supply a neighboring value
to a different output even if QUALIFY discards its own row.

| Free SQL construct | Value Origin | Row Impact | Static Column Origin |
| --- | --- | --- | --- |
| RANK and DENSE_RANK predicates with SELECT aliases | Yes | Yes | Yes |
| Qualified and computed partition keys, including NULL keys | Yes | Yes | Yes |
| Unordered windows and tied ROW_NUMBER winners | Yes | Yes | Yes |
| Named and inherited window specifications | Yes | Yes | Yes |
| LAG, LEAD, FIRST_VALUE, LAST_VALUE and NTH_VALUE with IGNORE NULLS | Yes | Yes | Yes |
| Aggregate and navigation arguments spanning joined inputs | Yes | Yes | Yes |
| **Covered forms in these fixtures** | **6/6 (100%)** | **6/6 (100%)** | **6/6 (100%)** |

| Additional window fixtures | Origin rule |
| --- | --- |
| LIST and STRING_AGG | Page the frame members in aggregate order. LIST includes nulls. STRING_AGG skips them. Equal keys with identical values retain all occurrences. When equal keys hold different values, the sequence is unknown: every member is listed in row order. |
| MIN, MAX, discrete quantiles and MODE | Keep the occurrences of the selected value, including equal values. |
| MEDIAN and continuous quantiles | Keep the selected order statistic or both interpolation endpoints, including their equal values. Ordinal medians take the lower middle. |
| FIRST, LAST and arg-min/max | Apply the argument ordering and null policy inside the frame. Equal winning occurrences need execution evidence. |
| FILL | A non-null input supplies its own cell. Interpolation uses the neighboring observations. Extrapolation uses the closest two observations on the available side. |
| Non-ranking QUALIFY | The predicate's window contributes frame cells to selection context. |
| Paired DISTINCT aggregate arguments | Both arguments supply value cells on eligible rows. |
| Row-dependent navigation | The selected neighbor supplies the value. An out-of-range default reads the current row. The offset is selection context. |

GROUP BY, windows and PIVOT use the same aggregate families. Origin computes membership
inside the selected group, frame or category. The first page carries an exact total.
Large LIST results display their first 256 elements, and STRING_AGG results their first
4,096 characters. The response includes the full `value_length` for abbreviated values.

QUALIFY retains the identities of the input rows actually selected. Rank
origins show their partition's ordering cells, including peers. Navigation
can select a NULL cell, skip it or return a literal default with no source
cell. When peer order could change the answer, the window selects a struct
holding its value and input identities together. A proven unique ordering
allows Duckpad to replay the navigation within the selected partition instead.

The browser test in `frontend/e2e/lineage.spec.ts` checks the displayed rank
predicate, navigation formula, value and original input row.
[DuckDB window functions](https://duckdb.org/docs/2.0/sql/functions/window_functions)
and [window lineage benchmark](BENCHMARKS.md#window-lineage).

#### Grouping sets and aggregates

The matrix in `tests/test_group_lineage.py` compares public names, types, values
and row multiplicities with native DuckDB, then checks source cells, downstream
row identities and saved column dependencies. The percentages count the fixture
families listed here.

| Free SQL construct | Value Origin | Row Impact | Static Column Origin |
| --- | --- | --- | --- |
| GROUPING SETS, including a repeated set | Yes | Yes | Yes |
| ROLLUP with named or positional keys | Yes | Yes | Yes |
| CUBE with nullable dimensions | Yes | Yes | Yes |
| DISTINCT tuples in COUNT and DISTINCT pairs in statistical aggregates | Yes | Yes | Yes |
| Numeric, bitwise, boolean, weighted, list, string and histogram aggregates | Yes | Yes | Yes |
| Statistical, approximate distinct and approximate quantile aggregates | Yes | Yes | Yes |
| Ordered-set mode and percentile | Yes | Yes | Yes |
| FIRST, LAST, arg_max and top-N with identifiable winners | Yes | Yes | Yes |
| Selection ties crossing a cutoff with indistinguishable winners | Incomplete | Yes | Yes |
| Reservoir sampling without retained sample identities | Incomplete | Yes | Yes |
| **Fully covered fixture families** | **8/10 (80%)** | **10/10 (100%)** | **10/10 (100%)** |

Each result group retains its grouping keys and, for grouping sets, the
`GROUPING_ID` bit mask. An exact public projection supplies its own witness
for both ordinary groups and grouping sets. A private mask uses one byte for
up to eight keys, two for up to 16, four for up to 32 and eight for up to 63.
For a detail row, `region IS NULL` selects input rows with a null region. For
a subtotal, `GROUPING(region) = 1` removes the region restriction and the
generated null has no source cell. In `ROLLUP(year(d), d)`, the active year
still traces its source dates when the finer date key is rolled up. Impact follows each input occurrence to
all its surviving detail and subtotal rows, including repeated grouping sets.

The unit of value lineage is the entire output cell. LIST includes null members.
Statistical aggregates show the eligible population and binary statistics skip
incomplete pairs. Selection aggregates trace the winning value and keep ranking
inputs as context. COUNT of a distinct tuple opens the original cells for every
matching occurrence, including tuples containing null fields. Drilldown compares
typed values in DuckDB and preserves duplicate NaNs and high-precision decimals.
The existing `COUNT(DISTINCT a,b)` and `LIST(DISTINCT a,b)` shorthand maps
an incomplete pair to a single null. COUNT skips it and LIST retains it.
Use `COUNT(DISTINCT (a,b))` to count tuples containing null fields.
The browser test in `frontend/e2e/lineage.spec.ts` checks both kinds of null,
the nested year subtotal and tuple and NaN drilldown.
[DuckDB grouping sets](https://duckdb.org/docs/2.0/sql/query_syntax/grouping_sets),
[aggregate functions](https://duckdb.org/docs/2.0/sql/functions/aggregates)
and [group lineage benchmark](BENCHMARKS.md#group-lineage).

### CTE and subquery lineage

The executable fixtures in `tests/test_subquery_lineage.py` compare the public
result with DuckDB, walk value cells to their input occurrences, and trace
each input row forward. The matrix includes data-dependent recursive UNION
DISTINCT and USING KEY forms.

| Fixture | Value Origin | Row Impact | Static Column Origin |
| --- | --- | --- | --- |
| CTE projection with equal values | Yes | Yes | Yes |
| Derived projection with equal values | Yes | Yes | Yes |
| Linear recursive UNION ALL with duplicate seeds | Yes | Yes | Yes |
| WHERE IN with duplicate and NULL keys | Yes | Yes | Yes |
| Correlated WHERE EXISTS with multiple matches | Yes | Yes | Yes |
| Uncorrelated scalar aggregate | Yes | Yes | Yes |
| Correlated scalar SUM with missing and NULL keys | Yes | Yes | Yes |
| Single-row scalar lookup through a renamed CTE | Yes | Yes | Yes |
| Scalar with a non-equality correlation | Yes | Yes | Yes |
| Uncorrelated scalar LIMIT 1 with tied ordering | Winning occurrence | Yes | Yes |
| Recursive UNION DISTINCT repeating the seed tuple | Yes | Yes | Yes |
| ARRAY subquery with ordered elements | Yes | Yes | Yes |
| NOT IN and correlated NOT EXISTS (2 cases) | Yes | Yes | Yes |
| Equality ANY and greater-than ALL (2 cases) | Yes | Yes | Yes |
| EXISTS and IN as projected booleans (2 cases) | Yes | Yes | Yes |
| IN over a key with GROUP BY and HAVING | Yes | Yes | Yes |
| LATERAL page, LEFT page, ungrouped aggregate and unrestricted projection (4 cases) | Yes | Yes | Yes |
| Scalar lookup correlated on an expression | Yes | Yes | Yes |
| Collated VARCHAR, DECIMAL, TIMESTAMP and UUID lookups (4 cases) | Yes | Yes | Yes |
| Data-dependent recursive UNION DISTINCT introducing new tuples | Yes | Yes | Yes |
| Data-dependent recursive USING KEY replacing tuples | Yes | Yes | Yes |
| **Covered fixtures** | **30/30** | **30/30** | **30/30** |

Each retained stage belongs to the output generation. A deterministic scalar
projection can expose the previous row ID through a view. Joins record an ID
per participating input. When the outer WHERE filters a ranking output of a
CTE or derived table read once, such as `rn <= 3`, the stage also evaluates
that filter as QUALIFY and keeps only the selected rows. Positive IN and
EXISTS filters group the matching inner occurrences so repeated keys keep one outer row. Membership evidence
opens as selection context. A scalar aggregate opens its own group of inputs,
including duplicate cells. The browser test in `frontend/e2e/lineage.spec.ts`
opens both source rows of a correlated SUM, follows the second equal occurrence
through derived, recursive and membership stages, and opens the captured winner of a tied scalar lookup.

For the single-input nested projections in the matrix, a retained outer identity
pins the selected output to its source. DuckDB performs the comparison on the
original key types, including collations, decimal precision, timestamps and UUIDs.
A true IN opens the matching inner occurrences. A false IN compares all eligible
keys. UNKNOWN opens the comparisons that yielded NULL. When the inner relation
is empty, NOT IN and ALL are true even for an outer NULL. ARRAY reads its elements
from the immutable inner input and applies the inner ordering when tracing.
No membership pairs or lists of input identities are stored.

For a correlated LATERAL projection over one materialized table, each output
retains a four-byte outer row ID. A multi-row projection breaks ties in an inner
LIMIT with the inner physical row ID; the output keeps DuckDB's order. A trace
replays the page for the selected outer occurrences and pairs equal results by
position: the nth stored row with a given result stands for the nth inner row,
by physical ID, producing that result. Results are compared by their text
spelling, so collated strings, -0.0 and intervals that compare equal stay apart.
Impact first finds candidate outer occurrences and ranks only their retained results.
A padded LEFT JOIN row has no inner cells. An ungrouped SUM, AVG, MIN, MAX or
COUNT reads its matching members on demand. The occurrence mapping requires
distinct relation aliases and an outer identity that fits an INTEGER. Grouped
LATERAL relations, volatile projections and additional join predicates still
lack an exact mapping.

For an ordinary
scalar lookup, capture checks uniqueness before replacing the subquery with a
join. An empty lookup returns NULL. A correlated aggregate without a matching row
returns its value over an empty input: zero for count-like aggregates such as
COUNT, approx_count_distinct and regr_count, and NULL otherwise. A subquery
without a FROM clause, such as `IN (SELECT 7)`, is a constant and keeps its
direct lineage.

Recursive capture retains the seed and each linear iteration separately, with
the witnesses of its rows. The step must read the preceding iteration once and
preserve its column types. Capture falls back to native recursion for
short-circuit LIMIT queries or when the working table still has rows after 32
iterations. A constant-only linear UNION DISTINCT or USING KEY recursion has no
external input cells.

UNION DISTINCT stores only the candidates of tuples that no earlier iteration
produced, so a result tuple traces to its first iteration. Equal occurrences
within that iteration all trace. USING KEY forwards the last candidate of each
key and, under UNION, only when it is new or changes the key's row. Each key's
result row is its last forwarded row, found once after the last iteration. No
parent IDs or survivor history are stored. A key that receives different rows
in one iteration runs natively: DuckDB keeps the last of them in the order of
its working table and key table, which stored iterations cannot reproduce.
Equal candidates of a key are interchangeable and all trace. Under USING KEY
with UNION ALL, equal candidates still present in the key's last iteration run
natively, because the result row keeps a single identity. Text compared
under a collation also runs natively, because DuckDB compares the working
table's tuples by bytes. [Recursive survivors benchmark](BENCHMARKS.md#recursive-survivors)

Static analysis computes the transitive column dependencies for up to 32
explicit recursive output columns. [Nested SQL benchmark](BENCHMARKS.md#nested-sql-lineage)

### SEMI and ANTI join lineage

The executable matrix in `tests/test_filtering_join_lineage.py` checks the native
DuckDB columns, types and ordered rows. A separate inner join enumerates the
true pairs of input occurrences for checking value cells, selection context and
forward output IDs. Each of the first four fixtures runs for both join kinds.

| Fixture | Value Origin | Row Impact | Static Column Origin |
| --- | --- | --- | --- |
| USING with duplicate, missing and NULL keys (2 cases) | Yes | Yes | Yes |
| NATURAL join on shared keys (2 cases) | Yes | Yes | Yes |
| ON with IS NOT DISTINCT FROM, including two NULL keys (2 cases) | Yes | Yes | Yes |
| ON with a less-than comparison (2 cases) | Yes | Yes | Yes |
| Earlier generation missing its left occurrence witness | Incomplete | Incomplete | Yes |
| **Covered fixture cases** | **8/9 (89%)** | **8/9 (89%)** | **9/9 (100%)** |

Each returned row stores one left occurrence ID. A SEMI result lists all
matching right occurrences as selection evidence. An ANTI result lists the
right comparison columns whose values establish absence, including NULLs.
An empty right input contributes zero comparison cells. Both joins take their
projected values from the left. The panel shows the selection total and pages
through the cells, each of which opens its original row.

From the right input, Impact follows a SEMI match to every surviving left
occurrence. For ANTI it reports whether the comparison row excluded matching
left rows or matched none. Conditions use DuckDB's native three-valued logic.
WHERE, ORDER BY and LIMIT can further narrow the surviving left rows.
[Filtering join benchmark](BENCHMARKS.md#filtering-join-lineage)

### Table functions and expanding projections

The executable matrix in `tests/test_projection_lineage.py` compares schemas
and rows with DuckDB. Its inputs include equal list elements from separate
occurrences, empty and NULL lists, a NULL element, and a NULL struct.
For standalone generators, Impact starts at a generated row and follows it
into a downstream filter.

| Fixture family | Value Origin | Row Impact | Static Column Origin |
| --- | --- | --- | --- |
| Standalone range and literal UNNEST | Generator formula | Yes | Generator formula |
| CROSS JOIN range with constant or input-dependent bounds | Yes | Yes | Yes |
| UNNEST of a list column in SELECT or CROSS JOIN | List cell | Yes | List column |
| COLUMNS with a pattern, name predicate or EXCLUDE | Selected cell | Yes | Selected column |
| Struct star, UNNEST of a struct, field access and struct_extract | Struct cell | Yes | Struct column |
| Side-by-side list expansions with NULL padding | List cell or padding | Yes | List columns |
| List constructed from multiple cells | Selected element expression | Yes | Element columns |
| Recursive UNNEST of nested lists | Nested element path | Yes | List columns |
| Whole-row reference or star pattern | Public fields | Yes | Public columns |
| Result stored without its input witness | Incomplete | Incomplete | Yes |

For a materialized input, each emitted row carries its input occurrence ID.
A constant range supplies its own values. A correlated range identifies the
cells used for its bounds. Expanding one list identifies the whole list cell,
including for a NULL member. Impact can return zero, one or several output
rows for the same input. A standalone generator stores no private witness.
A computed single-cell list such as `string_split(s, ',')` needs only the
input occurrence. Zipped lists share one output position. An input NULL at
that position points to the list cell. Padding beyond the length of that
list has no contributing cell. For an array constructor or concatenation,
the position identifies the contributing element expression. A recursive
list expands in depth-first order. The panel displays its one-based path.
Older results missing a required position need a new run.

Duckpad resolves COLUMNS name predicates, unpacked function arguments,
aggregates over COLUMNS and ORDER BY ALL against the public schema. Ordering
excludes private fields. A filter, join predicate or group can consume an
internal expansion stage within the same SQL node. The extended inventory
checks each combination against native DuckDB. The browser test in
`frontend/e2e/lineage.spec.ts` exercises the list cell, generated range
and padded element in the panel.
[Expansion benchmark](BENCHMARKS.md#table-functions-and-expanding-projections)

### Volatile projections

A bare random, UUID or clock call supplies the value already stored in the
public cell. In an arithmetic expression such as `k + random() - random()`,
each call occupies a separate slot during execution. The public calculation
and its private operand columns read those same slots. The panel substitutes
the stored draws and the actual input cell into the formula on every visit.
Duplicate values and public columns named `rowid` keep their occurrence IDs.
A projection that reads one table without a filter, join, ordering or limit
stores input row i at output row i. Its own row ID then identifies the input
occurrence, and only nested draws occupy private columns.

| Fixture family | Value Origin | Row Impact | Static Column Origin |
| --- | --- | --- | --- |
| Direct random draw | Stored value | Yes | Formula |
| UUID generation, including v4 and v7 | Stored value | Yes | Formula |
| Transaction timestamp, current date, local and zoned times | Stored value | Yes | Formula |
| Arithmetic with multiple draws or a clock and an interval | Stored operands | Yes | Formula and input columns |
| Volatile WHERE predicate | Retained input occurrence | Original membership | Yes |
| Volatile CASE branch | Selected expression | Yes | Yes |
| Volatile evaluation inside a CTE | Stored stage value | Yes | Yes |
| Generation missing its captured operands or input occurrences | Incomplete | Incomplete | Yes |

`tests/test_volatile_lineage.py` compares a seeded pair of draws and a
transaction clock with native DuckDB in the same transaction, including the native draw order across
projections. For UUIDs it
checks native types and versions, then compares each explanation with that
execution's stored UUID. It also checks native arithmetic on the individual
draws, input and selection cells, Impact and the saved column definitions.
The browser test reopens the mixed expression after visiting a UUID, verifies
the same equation and source row, and opens an original volatile selection.

For a scalar CASE, IF, COALESCE (including IFNULL) or NULLIF on a witnessed row,
Origin follows the selected expression. Context identifies the cells tested up
to that branch. DuckDB checks deterministic conditions on the captured input
tuple. A volatile WHEN stores its branch position as a UTINYINT. An ELSE arm
has its own position even when two arms return identical values. Without a
row witness, such as after DISTINCT, Origin cites every operand of a
deterministic branch.

A random ordering uses the retained input row ID. With LIMIT or OFFSET that
membership also identifies occurrences outside the original page. For a
volatile WHERE on a single input, a failing deterministic conjunct explains
the rejection. Otherwise the original predicate rejected the occurrence.
Comparison results keep the public boolean. For SUM(random()), the group
members appear in selection context because each supplied one draw. Neither
operation stores the individual random values. A single projection CTE can
retain a volatile stage and pass its evaluated columns to the outer SELECT.
[Volatile projection benchmark](BENCHMARKS.md#volatile-projections)

### Upstream value origin

| Construct | Status | Behavior |
| --- | --- | --- |
| Selected columns, arithmetic and scalar projections | Supported | Captured witnesses distinguish equal output values from separate input rows |
| Filters | Supported | Returned values retain their source cells; condition columns appear as context |
| Inner, left, right and full joins | Supported | Contributing cells retain the identities of their joined inputs; unmatched rows do not invent source cells |
| Grouping, including `GROUP BY ALL`; `SUM`, `AVG`, `COUNT`, `COUNT(*)` | Supported | All participating cells are searched, with null-exclusion rules and captured group keys |
| `MIN`, `MAX` | Supported | All tied extrema appear first; the full examined group remains accessible |
| `COUNT(DISTINCT expression)` | Supported | Counted value groups first, then every original cell in a chosen group; both levels are paginated |
| Aggregate `FILTER (WHERE ...)` | Supported | Predicate inputs are context and excluded rows are not counted as contributions |
| `SELECT DISTINCT` | Supported | All rows contributing to the surviving value remain traceable |
| `UNION`, `INTERSECT`, `EXCEPT` (distinct semantics) | Supported | Both operands are explainable stages; `EXCEPT` separates the compared right side as context |
| Window `SUM`, `AVG`, `MIN`, `MAX`, `COUNT` | Supported | Frame membership is replayed over materialized inputs; extrema retain ties and aggregate null rules |
| Mixed scalar expressions and independent aggregate/window operands | Supported | Every operand has its own complete value and contribution page |
| Window `COUNT(DISTINCT ...)` | Supported | Distinct groups preserve duplicate source identities |
| `ROW_NUMBER`, `RANK`, `DENSE_RANK`, `PERCENT_RANK`, `CUME_DIST`, `NTILE` | Supported | Ordering and partition inputs explain the ranking |
| `LAG`, `LEAD`, `FIRST_VALUE`, `LAST_VALUE`, `NTH_VALUE` | Supported | The selected neighboring/frame cell is traced |
| Aggregate followed by a window | Supported | Grouping becomes an explainable intermediate relation before window evaluation |
| Ordered outputs and nested component compositions | Supported | Each step links to the actual earlier output from the same execution |
| CTEs and derived tables | See the nested SQL matrix | Captured stages preserve equal occurrences and link to inputs from the same execution. |

Native-equivalence tests compare values, types and multiplicities with
uninstrumented DuckDB. The matrix describes verified coverage, not all SQL.

A captured row ID takes four bytes per output row when every row ID of its
input fits a signed 32-bit integer, and eight bytes otherwise. This applies to
filters, joins and other row-preserving SELECTs, window navigation, Deduplicate, Unpivot, ordered
FIRST in Pivot, appends and composed stages. A sparse intermediate view states
its row ID bound; other inputs are checked by reading their largest row ID.

## Explicit limitations

These constructs remain executable when they satisfy the template contract, but exact lineage is not claimed:

- Older UNION ALL results can lack an append boundary or occurrence witnesses: Origin and Impact then report `complete: false`, and a new execution captures them. Distinct operations that collapse different spellings under a collation can lack evidence for the selected spelling.
- Recursive forms outside the nested SQL matrix, USING KEY iterations that give one key different rows, and recursions over collated text. A window over grouping sets needs a separate grouped step.
  Older grouping-set generations may lack the mask that identifies subtotal
  keys. Rerunning the node captures it.
- A tied selector or top-N cutoff can leave the chosen occurrence ambiguous.
  Add a unique aggregate ordering key. Partial reservoir aggregates and LTTB downsampling
  lack captured member identities.
- `PIVOT … ON k - 5 IN (…)`: DuckDB reads an unparenthesized operator expression
  and its IN list as one true/false category. Write `ON (k - 5) IN (…)` to trace it.
- Reshapes with unbound column selectors or intermediate schemas can lack an exact mapping. Older FIRST and UNPIVOT generations can lack the
  row witness needed to distinguish equal occurrences. Dynamic column lineage
  needs the captured category layout; multiple dynamic reshapes in one statement
  can leave the static layout ambiguous.
- SEMI/ANTI joins need an occurrence witness for the returned side. Recompute
  an older generation to capture it. Chains of joins, grouping, DISTINCT and
  functions outside the supported scalar comparisons can require a separate
  filtering join step. These shapes report incomplete row and cell coverage.
- Older windows may lack input, peer-order or neighboring-row witnesses. A QUALIFY name that
  could bind to a USING or NATURAL key or an unexpanded input star needs an unambiguous binding.
- A tied ROWS frame uses a captured four-byte position when all input occurrences survive.
  A proven unique ordering uses the retained input identities. A post-window filter can
  discard positions needed to identify the frame. Use a separate pipeline node for that filter.
  Only one independent unproven frame ordering fits the four-byte budget.
- Navigation with ordering inside its argument or a subquery in its offset/default can
  require separate execution evidence. Uncaptured nested selectors and duplicate FILL
  neighbors can leave more than one assignment.
- A volatile WHERE combined with another cutoff can discard a row at either
  step. The final membership alone cannot distinguish the reasons. A nested
  volatile decision or a CASE with more than 255 WHEN arms can require
  additional evidence.
  Nested queries, aggregates, windows and expanding projections over an input
  can require a draw per intermediate occurrence, as can the expanding
  `generate_subscripts` and `regexp_split_to_table` macros. Capture covers standalone
  calls, simple scalar arithmetic, casts and concatenation over materialized
  inputs, plus temporal extraction, truncation and formatting. A constant NULL
  can eliminate a draw during optimization and needs the native query.
  Whole-row references, positional columns and ORDER BY ALL need the
  public-only layout when adding private fields.
  Project a draw in its own node to reuse the materialized value in later SQL.
- Multiple table functions, recursive struct expansion, and multiple recursive
  lists in one projection need further field or occurrence mappings. A
  computed list whose elements read different cells needs a resolvable
  constructor or concatenation. An older result can lack its occurrence or
  element position.
- Indistinguishable duplicate occurrences in a composed CTE/derived projection when no original row witness was captured. Rerunning a supported shape captures its witnesses.

The response sets `complete: false` and identifies the unsupported step. The UI shows a coverage warning instead of presenting a partial search as complete. An unsupported construct does not modify the computed query values.

## Responses and vocabularies

Lineage and impact responses have declared models in
`src/duckpad/lineage_models.py`. The panel, the assistant and the MCP tools read
the same fields. Fields whose values are listed below take no other value: a
client can switch on them. Cell values, contribution values and distinct values
are JSON values, encoded like [result rows](RESULTS.md#data-and-samples).

### Explained cells

`POST /api/worktrees/{worktree}/lineage` explains one cell, one step upstream.
`kind` names the SQL construct of that step. It is null when an incomplete
explanation stopped before identifying the step.

| `kind` | Step |
| --- | --- |
| `source` | Rows read from an external resource. Nothing is upstream. |
| `python` | An opaque Python step. `parents` pages its captured parent results. |
| `partition_origin` | A partitioned or assembled row, with the partition generation it comes from |
| `projection` | Selected columns and scalar expressions |
| `expression` | An expression over aggregate or window operands, each listed in `operands` |
| `filter` | WHERE or QUALIFY |
| `join`, `semi`, `anti` | A join, or a SEMI or ANTI join that returns one side |
| `distinct` | SELECT DISTINCT |
| `aggregate` | Grouping |
| `window` | A window function |
| `union`, `intersect`, `except` | A set operation |
| `pivot`, `unpivot` | A reshape |

`calculation.operation`, and the `operation` of each operand, says how the value
is computed from its contributions:

- `column`: an input column carried unchanged by a set operation, a reshape or an
  expanding projection.
- `literal`: a constant, such as an UNPIVOT label or the NULL of a column missing
  from one UNION BY NAME branch.
- An aggregate function name, when the function reads one input column, or
  `count(*)`: the listed contributions are then its operands. The name is the
  DuckDB function written, in lower case, such as `sum`, `count`, `min`,
  `product`, `entropy`, `bool_and`, `string_agg`, `list` or `arg_max`.
- `count_distinct`: COUNT(DISTINCT ...).
- `aggregate`: an aggregate function Duckpad has no stable name for. A SQLGlot
  upgrade that renames an aggregate class fails Duckpad's tests instead of
  changing a name.
- `expression`: any other calculation, including an aggregate over an
  expression, such as `sum(amount * 2)`, a DISTINCT aggregate other than COUNT,
  and functions Duckpad does not read as aggregates, such as `mean`.

An alias reports the function DuckDB documents it as an alias of:
`group_concat` and `listagg` report `string_agg`, `array_agg` reports `list`,
`max_by` and `min_by` report `arg_max` and `arg_min`, `stddev` and `variance`
report `stddev_samp` and `var_samp`, `quantile` reports `quantile_disc`,
`arbitrary` reports `first`, `fsum` and `sumkahan` report `kahan_sum`,
`geometric_mean` reports `geomean` and `wavg` reports `weighted_avg`. An ordered
set aggregate reports its DuckDB function: `percentile_cont(0.5) WITHIN GROUP
(ORDER BY v)` reports `quantile_cont`. `tests/test_lineage_models.py` pins the
complete list.

`contributions` pages the input cells of the value, and `total` counts them. A
COUNT(DISTINCT ...) value, or operand, first lists its distinct values in
`groups`, with how many rows hold each one, and `group_total` counts them. Its
`total` is then 0 and `contributions` is empty. Pass one `groups[].key` as
`group` to page the contributions of that value. The response echoes it in
`group`.

`POST /api/worktrees/{worktree}/lineage/rows` takes the same request with
`input_dataset` and an optional `search`. It answers a page of the whole input
rows contributing to the value: `dataset`, `node`, `port`, `columns`, `rows`
with their `id`, `count` and `filtered_count`, the rows matching the search.

### Row impact

Each step of a row impact has a `state`: `kept`, `discarded`, `grouped`,
`duplicated`, `written`, `unreached` or `unknown`. A discarded step gives its
`reason`, and a kept step the `conditions` its row satisfied. `reason.kind` is one of:

| `reason.kind` | The row is missing because |
| --- | --- |
| `where` | Its WHERE condition is false or NULL. |
| `having` | Its group fails HAVING. |
| `qualify` | It fails QUALIFY. |
| `join` | Its join condition is false, or no row of the input named by `missing_node` and `missing_port` matches. |
| `filtering_join` | A SEMI or ANTI join discards it. |
| `selection` | It is outside the rows LIMIT, OFFSET, a sample, DISTINCT ON or a nested query retains. |
| `expansion` | Its expansion produces no retained row. |
| `reshape` | It reaches no retained PIVOT or UNPIVOT output. |
| `set` | No occurrence reaches the result of a composed set operation. |
| `intersect`, `except` | INTERSECT finds no partner for it in the other input, or EXCEPT removes it. |
| `rejection` | A nested query or a LATERAL join rejects it. `cells` holds the cells that decided. |

`condition` is the clause, `evaluated` the statement evaluated for the followed
row, and `result` its value, null for NULL.

### Columns and tables

A column step has a `kind` (`source`, `carried` or `computed`) and a `status`
(`complete`, `incomplete`, `needs_run` or `python`). Its `selection` lists the
clauses that select its rows, by `kind`: `where`, `join`, `group`, `having`,
`qualify`, `window`, `aggregate_filter`, `order`, `limit`, `offset`,
`distinct`, `union`, `intersect`, `except`, `values` or `expansion`.

An incomplete response gives its `coverage_category`: `not_covered`,
`ambiguous`, `outside_cell_lineage` or `internal_error` (see
[Free SQL coverage by construct](#free-sql-coverage-by-construct)).

The `resource` of a table lineage node, a column source step, an export in
Column Impact or Schema impact names what the node reads or writes. Its fields
come from parameter types, whatever the parameters are named:

| Field | Parameter type |
| --- | --- |
| `connection` | `connection` |
| `file` | `file` or `file(connection)` |
| `destination` | `destination` or `destination(connection)` |
| `schema` | `schema_name(connection)` |
| `table` | `table_name(schema)` |

A PostgreSQL source has `connection`, `schema` and `table`; a CSV export has its
`connection` and `destination`. When several parameters have one type, the
first declared fills the field. Values are the node's parameter values, which
table lineage resolves for project variables in the selected environment.
Secrets and connection settings never appear.

## Recalculation and stale results

A configuration edit or a manual recomputation invalidates the affected old generation. Pending lineage is interrupted and answers 409, late responses are discarded, and further navigation is disabled. Recalculation does not automatically replay an explanation on the same row number. Select a cell explicitly after a valid replacement appears.

Failed recomputation retains the previous preview as stale, with its original SQL and execution metadata. It has no lineage.

A Value Origin or Row Impact request stops after 120 seconds and answers 422.
