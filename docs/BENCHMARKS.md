# Scaling and cell-lineage benchmarks

`scripts/benchmark_scaling.py` measures 10,000, 100,000, 1,000,000 and 10,000,000
synthetic fact rows. It validates results against native DuckDB and, optionally,
PostgreSQL. It measures the embedded execution service, not browser latency or
the isolated HTTP SQL worker.

## Reproduce

After [development setup](../CONTRIBUTING.md#set-up-a-development-environment) on Linux:

```sh
uv run python scripts/benchmark_scaling.py
uv run python scripts/benchmark_scaling.py --rows 10000 --repeats 1
```

The default output is `.duckpad-dev/benchmark-scaling.json`, outside tracked
files. The full matrix uses three fresh processes per size and source, one
DuckDB thread and a 2 GiB DuckDB memory limit. Change these with `--repeats`,
`--threads` and `--memory-limit`. `--timeout` bounds each worker (600 seconds by
default). Run with assertions enabled. Use a quiet machine with sufficient free
disk for fixtures and spill; run this manually, not on every CI change.

For PostgreSQL, use a disposable database. Set `DUCKPAD_BENCHMARK_POSTGRES_DSN`
privately to a libpq connection string with permission to create schemas, then:

```sh
uv run --with 'psycopg[binary]>=3.2,<4' python scripts/benchmark_scaling.py --postgres
```

The driver is a benchmark-only dependency. DuckDB also needs its `postgres`
extension, installed using the normal extension setup for your build. The script
creates a uniquely named schema per size, generates and analyzes ordinary tables
without indexes, and drops only that schema in `finally`. A killed parent process
can leave its temporary schema behind. It does not modify existing application
tables. No DSN, password, host, schema identifier or runtime path is included in
the report. Raw failure diagnostics are private and must not be published.

## Workload and boundaries

The eight fact columns are an ordered BIGINT id, INTEGER customer key, nullable
BIGINT amount in cents, INTEGER category, BOOLEAN flag, DATE, 16-character text
code and INTEGER quantity. Fixed arithmetic generates identical data in both
engines, without Faker or a random seed. Every 97th amount is NULL. There are
10,000 uniformly distributed keys and 12,000 dimension rows: keys 0–1999 have
two matches. The join expands N facts to 1.2N rows in eight regions.

The Duckpad pipeline materializes both sources, their join, grouped SUM,
COUNT(amount), COUNT(*) and COUNT(DISTINCT customer_id), plus a separate SUM over
the first 1% of fact ids. The latter applies its predicate after the full source
has been materialized. Sources are Parquet or the actual PostgreSQL Load table
connector; lineage always reads retained DuckDB data.

The report distinguishes:

- `pipeline_seconds`: launch through run-thread completion, including source
  reads, materialization, lineage witness capture and durable run bookkeeping.
- `duckdb_staged_seconds`: the same five materializations without Duckpad
  orchestration or row witnesses, read from Parquet.
- `duckdb_fused_seconds` / `postgres_fused_seconds`: one native join/aggregate
  SELECT returning eight rows. These omit intermediate storage and lineage;
  they are optimization references, not equivalent services.
- `*_filter_at_source_seconds`: one SUM with `id < N/100` at the source, without
  materializing all columns or all facts first.
- `lineage_first_seconds`, `lineage_next_seconds`, `lineage_last_seconds`: five
  contributions plus the exact count and selection context. The last page has
  offset `total - 5`, exposing deep pagination cost.
- `lineage_drill_five_seconds`: ten sequential requests tracing the first five
  contributions through their join to source cells, as a simplified graph load.
- `lineage_distinct_seconds` / `lineage_distinct_group_seconds`: the first five
  distinct groups and the first page inside the first group.

Each sample checks exact aggregate values and cardinalities, NULL exclusion,
disjoint lineage pages, source-cell values, distinct-group totals and native
equivalence. Profiles run **after** latency measurements on the last repetition:
DuckDB operator timing/cardinality, Python cumulative application time, and a
PostgreSQL plan with buffers. Profiling overhead is excluded from measured
latencies. Operator times can overlap or accumulate across threads; Python
cumulative times are nested and must not be summed.

Fixture generation, PostgreSQL load/ANALYZE, project creation and process startup
are excluded from pipeline timing. Native baselines run before Duckpad, and
filesystem/PostgreSQL caches are never flushed. Fresh process does not mean cold
disk. Samples and min/median/max are retained, with no percentile claim from
three observations. Peak RSS is the entire benchmark worker's high-water mark,
including native baselines and diagnostic profiles; it excludes the PostgreSQL
server and fixture generator. The DuckDB memory limit is not a process RSS cap.

PostgreSQL native queries use no parallel workers, 64 MB `work_mem` and no JIT;
the report records server version and selected settings. Native PostgreSQL
execution and DuckDB transfer through its PostgreSQL scanner have different
costs. This is an analytical, unindexed workload, not an OLTP engine ranking.

## Interpreting profiles

Use `page_statements` in `src/duckpad/lineage.py` to locate count, DISTINCT and
ordered-page work. `Lineage.page` runs the page statement, then the count
statement only when more records follow the page, for the contributions and
again for the selection context. Records are deduplicated only when a cell can
repeat: a step joining relations, or two branches reading the same column of one
relation (`Cells.exact` in `src/duckpad/trace/step.py`). Otherwise a page reads
the first rows of each branch in row order, up to `BRANCH_ROWS` rows. A deeper
page, and any page that deduplicates, sorts cell identities only, then formats
the values of that page. Large groups and deep OFFSETs are intentional stress
cases. `TraceQuery` in `src/duckpad/trace/query.py` constructs the queries;
`AggregateVisitor` in `src/duckpad/trace/aggregate.py` selects the group and
excludes NULL amounts.

A row-preserving step with captured witnesses joins the explained row once to
its few candidate rows. Without witnesses every candidate row is compared with
one scalar subquery per column: DuckDB plans that form more slowly, but filters
many rows faster.

Candidate experiments include caching counts/candidate identities for an
immutable dataset generation, and selecting the rows of a joined step by
identity so that its records need no deduplication. Invalidate any cache on
recomputation and preserve context, NULL and duplicate semantics. Compare deep
OFFSET with the first page before prioritizing keyset pagination: sorting the
identities dominates a deep page.

For small inputs, inspect Python profiles as well as SQL: once the statements
are short, parsing the step and building its queries take about as long as
executing them. Partition annotation looks up run metadata for each
contribution/context cell of partitioned data; request-local reuse is a separate
candidate from SQL work.

Source-level filtering and projection are hypotheses to test against the full
materialization pipeline. Fusing flow nodes changes which intermediate outputs
and lineage witnesses are retained, so an optimization must preserve those
contracts. A filter in a downstream node cannot be pushed through already
materialized data back into the original external read.

DuckDB's [profiling documentation](https://duckdb.org/docs/current/dev/profiling)
describes operator measurements. Its [PostgreSQL extension documentation](https://duckdb.org/docs/current/core_extensions/postgres.html)
describes scanner filtering; do not assume a source predicate executes remotely
without inspecting its plan. PostgreSQL documents [EXPLAIN's instrumentation overhead](https://www.postgresql.org/docs/16/sql-explain.html),
which is why the ordinary SELECT timings are recorded separately.

## Polling and history

Run `uv run python scripts/benchmark_polling.py --output polling.json` to create
an isolated instance and measure HTTP responses. The report includes elapsed time,
response bytes and actual Git subprocess counts. Set `PYTHONPATH` to another
revision's `src` directory when comparing the same fixture against that revision.
The script never connects to external data sources.

`frontend/e2e/polling.spec.ts` checks on a 105-node canvas that another
workspace poll renders no node again.

## Python nodes

`uv run python scripts/benchmark_python.py --rows 1000000` runs a SQL → Python
relation filter → SQL aggregate and reports elapsed time and API/worker RSS,
excluding environment installation. Its reference budget, 30 seconds and 512 MiB
of incremental RSS for this narrow three-column fixture, is a regression check,
not a limit or promise for arbitrary Python.

## Set-operation lineage

`uv run python scripts/benchmark_set_lineage.py` runs a five-node pipeline with
eight DuckDB threads at 100,000, 1,000,000 and 10,000,000 total input rows. Two
equally sized ranges overlap on half their rows; three consumers compute
UNION BY NAME, INTERSECT ALL and EXCEPT ALL. It prints, per run, the pipeline
time, the retained DuckDB memory and the witness bytes, then the time to explain
one cell per consumer. Use `--rows` and `--repeats` for a shorter run, and
`PYTHONPATH` to compare another revision.

Pass `--composed` to append the first eighth of the input range to the left
operand in a CTE, project and filter the right operand in a derived table,
and sort each result. The benchmark times opening the cell and following
every value contribution through intermediate stages to the original input
tables. It reports an incomplete path as `null`.

The following measurements used DuckDB 2.0.1 and eight threads. Three
alternating pairs, without and with occurrence capture, ran at each size, each with a fresh project
and one warm-up run. Run times and retained memory are medians. Trace times
are the slowest observed across the three operators and measured runs.

| Input rows | Run without capture (s) | Run with capture (s) | Retained without / with capture (MiB) | Stored witness bytes | Open cell (s) | Through inputs (s) |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 100,000 | 1.496 | 1.605 | 5.04 / 6.30 | 700,000 | 0.036 | 0.157 |
| 1,000,000 | 2.134 | 2.338 | 33.62 / 41.16 | 7,000,000 | 0.039 | 0.140 |
| 10,000,000 | 4.622 | 4.615 | 330.40 / 407.44 | 70,000,000 | 0.076 | 0.177 |

In this workload each INTERSECT ALL row carries two 8-byte row IDs, and
each EXCEPT ALL row carries one. The intermediate append and deterministic
projections use views over the captured inputs. The retained column payload
at 10M is 70 MB. DuckDB's total retained allocation grew by 77.03 MiB,
including allocation overhead. The 100k and 1M runs took 0.11 s and 0.20 s
longer with capture. The 10M run medians differed by 0.007 s.

The `id` column is a unique integer key, so this workload skips occurrence
numbering. With repeated tuples and no unique key, the numbered pairing took
0.5 to 0.65 s at 10M rows, against 0.4 to 0.5 s for the native INTERSECT ALL
and EXCEPT ALL.

## Reshape lineage

`uv run python scripts/benchmark_reshape_lineage.py --rows 10000000` runs one
source and two consumers with eight DuckDB threads. PIVOT groups 16 rows at a
time into two categories and computes SUM of an expression and ordered FIRST.
UNPIVOT selects two columns with COLUMNS and emits two rows per input. The
script warms the pipeline once, times its next run and opens a cell halfway
through each output for each of the three calculations.

Three alternating pairs per size used DuckDB 2.0.1 and separate fresh projects.
The same script and dependencies ran against the revision before reshape capture
and the current one, selecting each revision's `src` with `PYTHONPATH`. Times and
retained allocations are medians. Cell latency is the slowest of the nine
explanations at each size. The baseline reported incomplete coverage for all three.

| Input rows | Baseline run (s) | With capture (s) | Retained baseline / capture (MiB) | Witness bytes | Slowest cell (s) |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 100,000 | 0.979 | 0.986 | 7.29 / 8.30 | 850,000 | 0.050 |
| 1,000,000 | 1.084 | 1.048 | 62.89 / 71.68 | 8,500,000 | 0.052 |
| 10,000,000 | 1.779 | 2.122 | 624.05 / 713.40 | 85,000,000 | 0.088 |

At 10M the median run took 0.342 s longer with capture, but the three pairs
differed by −0.02, +0.37 and +0.76 s: most of that gap is run-to-run noise.
The unpivoted rows carry 80 MB of input identities and the FIRST results carry
5 MB. SUM uses no row witness. The identities occupy four bytes when the
largest physical input row ID fits a signed 32-bit integer, and eight bytes
otherwise. DuckDB's measured retained allocation includes validity masks and
allocation overhead.

## Window lineage

`uv run python scripts/benchmark_window_lineage.py --rows 10000000` ranks
32-row partitions, retains their first two rows with QUALIFY, and reads
the previous non-null amount. Pass `--ties` for two peers per ordering key.
Each fresh project runs once to warm up and once for timing. The script then
explains a carried column, a rank and a neighboring value from the middle
partition.

Three alternating pairs per size and ordering used DuckDB 2.0.1 with eight
threads. The table gives median pipeline time and retained DuckDB memory.
Cell latency is the slowest of the nine explanations in each row. The
baseline returned incomplete coverage for all three selected columns.

| Input rows | Order | Baseline run (s) | With lineage (s) | Retained baseline / with lineage (MiB) | Witness bytes | Slowest cell (s) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 100,000 | Unique | 2.225 | 1.130 | 2.03 / 2.03 | 50,000 | 0.159 |
| 100,000 | Tied | 1.114 | 1.092 | 2.03 / 2.29 | 100,000 | 0.272 |
| 1,000,000 | Unique | 1.419 | 1.782 | 16.03 / 16.53 | 500,000 | 0.230 |
| 1,000,000 | Tied | 2.478 | 1.811 | 16.03 / 17.04 | 1,000,000 | 0.080 |
| 10,000,000 | Unique | 2.455 | 2.849 | 158.32 / 164.34 | 5,000,000 | 0.116 |
| 10,000,000 | Tied | 2.926 | 3.265 | 157.57 / 170.61 | 10,000,000 | 0.306 |

Each retained output carries an eight-byte input row ID. With peers, LAG also
carries the selected neighbor's eight-byte ID, including across skipped nulls.
A streaming scan can prove uniqueness for strictly increasing integer
partition/order tuples in a single input. In that case the saved result needs
only the current row ID, and a trace reads the selected partition to recover
the neighbor. At 10M inputs the 625,000 retained rows use 5 MB or 10 MB of
witness payload. The measured allocation also includes DuckDB's storage overhead.

At 10M inputs the median run took 0.39 s longer with unique ordering and
0.34 s longer with ties. The slowest measured cell trace took 0.31 s.

## Group lineage

`uv run python scripts/benchmark_group_lineage.py --rows 10000000` groups 1,024
rows per region into four categories with ROLLUP, SUM and COUNT of a distinct
tuple. Add `--project-mask` to include GROUPING_ID in the public output. Each
fresh project warms the pipeline once and times the next run. It then traces
a distinct tuple count in the middle region, a regional subtotal and the
grand total over every input row.

Three alternating baseline/candidate pairs per size and query used the same
script and DuckDB 2.0.1 with eight threads. Pipeline time and retained DuckDB
memory are medians. Cell time is the slowest of the nine explanations in each
row. The baseline returned incomplete coverage for all three cells.

| Input rows | Mask | Baseline run (s) | With lineage (s) | Retained baseline / with lineage (MiB) | Private witness bytes | Slowest cell (s) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 100,000 | Private | 0.707 | 0.627 | 2.03 / 2.03 | 3,928 | 0.060 |
| 100,000 | Projected | 0.690 | 0.734 | 2.03 / 2.03 | 0 | 0.057 |
| 1,000,000 | Private | 0.803 | 1.125 | 14.78 / 15.03 | 39,088 | 0.048 |
| 1,000,000 | Projected | 0.845 | 0.799 | 15.03 / 15.03 | 0 | 0.056 |
| 10,000,000 | Private | 1.535 | 1.519 | 144.78 / 145.28 | 390,648 | 0.058 |
| 10,000,000 | Projected | 1.644 | 1.577 | 145.28 / 145.28 | 0 | 0.057 |

At 10M inputs ROLLUP produces 48,831 output rows. Both queries reuse the
projected integer dimensions. A private BIGINT mask costs eight bytes per
output row, or 390,648 bytes before allocation overhead. Projecting the mask
also removes that private column. Neither case stores input-row lists.
