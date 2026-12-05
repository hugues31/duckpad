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

## Run time by node and activity

`uv run python scripts/benchmark_run.py --orders 10000000` runs the Northstar
example on a 10M-row `orders.csv` (395 MiB) and one million customers, the way
a server does: isolated SQL worker with DuckDB's default resources, metadata
database on disk and project file watcher. After one warm-up it times three
runs of the sixteen nodes and prints elapsed and CPU seconds by node and by
activity; the script's docstring defines the activities. `--tour` adds the
fifteen nodes of the Preparation tour component, and `--no-capture` runs every
node without lineage capture. The temporary instance lives under `--home`. The
run journal waits for that disk, so use the kind of disk a server would.
Select another revision's `src` with `PYTHONPATH` to compare two revisions.

The first profile showed that a run spent a third to a half of its duration
outside SQL, waiting for the metadata database. Each node rewrote the run
record about five times, and every commit waited for a disk sync: 60 ms on
the mirrored hard disks of the test machine, more when other processes write.
Progress updates now commit without that wait;
`docs/PERSISTENCE.md` describes which writes still do. The server process also
used CPU that the run did not need: the file watcher resolved every project
file ten times per second, the run record went through the pure-Python JSON
encoder, and each node expanded the components and fingerprinted the project
files to check for removed columns.

Two alternating rounds compared the revision before these changes with the one
after them, three timed runs per process, with DuckDB 2.0.1 on eight cores.
A last process ran without capture. Other workloads shared the machine, with
a load average of 8 to 21, so durations are given with their range and the
comparison relies on CPU times.

| Northstar, 10M orders | Before | After | After, no capture |
| --- | ---: | ---: | ---: |
| Duration (s), median (range) | 32.1 (22.1 to 42.2) | 14.4 (12.7 to 40.2) | 11.2 (11.2 to 16.0) |
| CPU time of the server process (s) | 7.0 | 1.8 | 1.5 |
| CPU time of the SQL worker (s) | 44.2 | 43.7 | 40.0 |
| Peak worker memory (MiB) | 6,000 | 6,118 | 6,102 |
| Retained worker memory (MiB) | 4,786 | 4,924 | 4,699 |

Seconds inside the nodes, by activity (medians):

| Activity | Elapsed before | Elapsed after | CPU before | CPU after |
| --- | ---: | ---: | ---: | ---: |
| read | 2.84 | 2.00 | 9.23 | 9.13 |
| compute | 12.34 | 7.33 | 29.89 | 29.56 |
| tests, messages | 0.98 | 0.70 | 3.56 | 3.62 |
| plan, count | 0.75 | 0.49 | 1.43 | 1.41 |
| export | 0.22 | 0.53 | 0.02 | 0.02 |
| view, drop, other | 0.38 | 0.20 | 0.30 | 0.24 |
| journal | 10.98 | 2.14 | 0.83 | 0.31 |
| docs | 0.71 | 0.19 | 0.66 | 0.17 |
| publish | 0.35 | 0.18 | 0.19 | 0.15 |
| compile, python | 0.29 | 0.20 | 0.23 | 0.19 |

The run writes its record 83 times. All of them waited for the disk before;
seven still do: the admission, the node list, the start and the end of each
of the two exports, and the end of the run. Those seven syncs are the 2.1 s
that remain; in the 40 s run they took 21 s behind other processes' writes.
On a disk that syncs in a millisecond the journal costs little either way;
the CPU savings do not depend on the disk.

The SQL work is unchanged: the worker uses the same CPU time, and its elapsed
time follows the load of the machine. The worker now accounts for 96 % of the
CPU time of a run, against 86 % before. Reading the CSV file takes 9.1 s of
it. Then come the `validated` filter (5.9 s), the two joins (4.6 and 3.9 s)
and the two `eligible` filters of the report components, which copy 8.9M and
3.7M rows (3.5 and 2.9 s). The data tests take 3.6 s.

Lineage capture costs 3.7 s of worker CPU on this flow (+9 %) and 225 MiB of
retained memory (+5 %): about 2 s in the statements that store witnesses,
0.8 s to count the staged inputs of the set operations of `reach`, and 0.4 s
of planning.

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

These measurements predate trace-time pairing; see
[Lineage capture cost](#lineage-capture-cost) for the current storage. In this
workload each INTERSECT ALL row then carried two 8-byte row IDs, and
each EXCEPT ALL row carried one. The intermediate append and deterministic
projections use views over the captured inputs. The retained column payload
at 10M is 70 MB. DuckDB's total retained allocation grew by 77.03 MiB,
including allocation overhead. The 100k and 1M runs took 0.11 s and 0.20 s
longer with capture. The 10M run medians differed by 0.007 s.

The `id` column is a unique integer key, so this workload skipped occurrence
numbering. With repeated tuples and no unique key, the numbered pairing took
0.5 to 0.65 s at 10M rows, against 0.4 to 0.5 s for the native INTERSECT ALL
and EXCEPT ALL. Both operators now store their native result, and tracing
pairs their occurrences.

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

### Median pivot over two axes

The reshape benchmark also pivots the category and the amount modulo three,
using MEDIAN within each region. Four fresh eight-thread pairs at each size
alternated main (`2ff3737f`) and the change. The timed run followed a warmup.
Worker CPU sums user and system time of the SQL worker processes. Retained
memory is the DuckDB allocation after execution. Each node's allocation was
measured by releasing its relations in reverse dependency order.

| Input rows | Pipeline | Worker CPU, main / change (s) | Retained, main / change (MiB) | Slowest change Origin (s) |
| ---: | --- | ---: | ---: | ---: |
| 100,000 | Reshape | 0.20 / 0.22 | 8.83 / 8.83 | 0.084 |
| 1,000,000 | Reshape | 1.41 / 1.34 | 75.21 / 75.21 | 0.090 |
| 10,000,000 | Reshape | 12.79 / 12.80 | 750.76 / 751.63 | 0.244 |

The new pivot retains zero additional row witnesses or axis labels. Opening a
cell reconstructs the native category tuple from the immutable input. The
older FIRST and UNPIVOT fixtures still retain their original occurrence IDs.

## Lineage capture cost

`python scripts/benchmark_lineage_capture.py <on|off> --rows 10000000` runs
a twelve-node pipeline with eight DuckDB threads. A 10M-row source and
a 1,000-row dimension feed a filtered join, GROUP BY, Deduplicate and two
filters. The two filtered results feed UNION ALL, INTERSECT ALL and EXCEPT ALL.
The source also feeds PIVOT with SUM and ordered FIRST, and UNPIVOT. `off` runs
every node without lineage capture. Each process warms the pipeline once, then
times three runs. For each node it records the duration and the CPU time of
the process and its SQL worker. It then opens one cell halfway through each
output and follows one row of each set-operation input with Impact. Last, it
drops each node's relations to measure the memory they retain.

Five alternating rounds compared three processes each with DuckDB 2.0.1:
capture before this change, on the PIVOT and UNPIVOT lineage revision,
capture after it, and no capture.
The same script selected each revision's `src` with `PYTHONPATH`. Run and CPU
times are medians of 15 timed runs per variant. Memory and latency are
medians of five processes. Other workloads shared the machine, with a load
average of 6 to 13 on eight cores. Durations varied by up to five times
between runs, so compare CPU times rather than durations.

| Pipeline | Capture before | Capture after | No capture |
| --- | ---: | ---: | ---: |
| CPU time (s) | 23.39 (+18.6 %) | 21.10 (+7.0 %) | 19.72 |
| Retained memory (MiB) | 1,951.6 (+32.4 %) | 1,700.8 (+15.4 %) | 1,474.4 |
| Duration (s) | 11.54 | 10.79 | 8.23 |
| Slowest Origin in any process (s) | 0.78 | 0.49 | — |

The paired CPU overhead of capture went from 3.92 s to 1.60 s per run (median of the
pairs within each round; interquartile range 1.08 to 2.11 s after the change).
This confirms the estimate of about +7 % in time. Memory improved beyond the
estimated +18 %.

| Node | Duration before / after / off (s) | CPU before / after / off (s) | Retained before / after / off (MiB) | Origin before / after (s) |
| --- | ---: | ---: | ---: | ---: |
| facts | 1.32 / 1.23 / 1.27 | 1.17 / 1.14 / 1.18 | 316.0 / 316.0 / 316.0 | — / — |
| dim | 0.16 / 0.21 / 0.15 | 0.05 / 0.05 / 0.06 | 0.3 / 0.3 / 0.3 | — / — |
| joined | 0.37 / 0.38 / 0.27 | 1.04 / 1.09 / 0.84 | 443.7 / 373.5 / 302.7 | 0.070 / 0.059 |
| grouped | 0.38 / 0.32 / 0.22 | 0.61 / 0.59 / 0.58 | 0.3 / 0.3 / 0.3 | 0.411 / 0.407 |
| dedup | 0.36 / 0.39 / 0.30 | 0.94 / 0.98 / 0.90 | 29.1 / 26.3 / 24.1 | 0.033 / 0.051 |
| a | 0.27 / 0.29 / 0.24 | 0.62 / 0.65 / 0.49 | 122.3 / 88.8 / 61.2 | 0.032 / 0.036 |
| b | 0.38 / 0.36 / 0.22 | 0.67 / 0.71 / 0.51 | 146.7 / 110.4 / 73.4 | 0.032 / 0.033 |
| stacked | 0.20 / 0.22 / 0.17 | 0.31 / 0.31 / 0.29 | 150.2 / 150.2 / 150.2 | 0.012 / 0.012 |
| common | 1.42 / 1.19 / 1.30 | 6.90 / 5.62 / 5.68 | 144.9 / 50.8 / 50.6 | 0.024 / 0.079 |
| remaining | 1.30 / 1.26 / 1.17 | 6.48 / 5.33 / 5.43 | 28.1 / 13.8 / 14.1 | 0.033 / 0.054 |
| wide | 0.61 / 0.66 / 0.43 | 2.17 / 2.10 / 1.53 | 39.9 / 40.1 / 32.3 | 0.040 / 0.038 |
| long | 0.66 / 0.60 / 0.50 | 2.26 / 2.20 / 1.98 | 530.5 / 530.5 / 448.7 | 0.024 / 0.024 |

INTERSECT ALL (`common`) and EXCEPT ALL (`remaining`) now store their native
result. Their capture overhead of 1.0 to 1.2 s of CPU and of 94 and 14 MiB is
gone. Opening one of their cells pairs the occurrences on request, which adds
20 to 55 ms.
The Impact of a row of `a` through the three set operations took 0.11 s,
against 0.04 s before.

Witnesses use four bytes per row and input. They halved the overhead of the
join (two witnesses, 141 to 71 MiB), the filters `a` and `b` (61 to 28 MiB and
73 to 37 MiB) and Deduplicate. Their CPU cost did not change: reading
`max(rowid)` and narrowing the type cost about as much as writing four fewer
bytes saves. UNPIVOT and FIRST already used four-byte witnesses before this
change. UNION ALL keeps its append boundary and stores no witness. GROUP BY
stores its group keys. The slowest Origin, on the GROUP BY result, stayed
under 0.5 s.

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

Each retained output carried an eight-byte input row ID. With peers, LAG also
carried the selected neighbor's eight-byte ID, including across skipped nulls.
Both IDs now take four bytes when the input's row IDs fit 32 bits, as described
in [Lineage capture cost](#lineage-capture-cost).
A streaming scan can prove uniqueness for strictly increasing integer
partition/order tuples in a single input. In that case the saved result needs
only the current row ID, and a trace reads the selected partition to recover
the neighbor. At 10M inputs the 625,000 retained rows use 5 MB or 10 MB of
witness payload. The measured allocation also includes DuckDB's storage overhead.

At 10M inputs the median run took 0.39 s longer with unique ordering and
0.34 s longer with ties. The slowest measured cell trace took 0.31 s.

### Frame membership and ordered contributions

The extended benchmark adds a three-row frame with MEDIAN and STRING_AGG to
the ranked pipeline. Its input has 32 rows per partition. The dedicated
`--unbounded` case opens LIST and STRING_AGG over the entire input, ordered by
descending region and sequence. LIMIT retains one result. Each complete trace checks the
total and the first five input identities against native DuckDB. Main could
run these queries but returned incomplete traces for the added aggregates.

Four alternating pairs per size used eight threads and the same benchmark
script for both revisions. CPU and memory are medians. Latency is the maximum
over every completed candidate Origin call in the four runs.

| Input rows | Pipeline | Worker CPU, main / change (s) | Retained, main / change (MiB) | Slowest change Origin (s) |
| ---: | --- | ---: | ---: | ---: |
| 100,000 | Unique | 0.28 / 0.29 | 6.30 / 6.05 | 0.076 |
| 100,000 | Tied | 0.34 / 0.32 | 6.05 / 6.68 | 0.074 |
| 100,000 | Unbounded | 0.10 / 0.10 | 2.97 / 2.97 | 0.054 |
| 100,000 | Reference | 0.47 / 0.45 | 22.43 / 22.43 | 0.091 |
| 1,000,000 | Unique | 2.59 / 2.65 | 53.66 / 52.93 | 0.082 |
| 1,000,000 | Tied | 2.69 / 2.74 | 53.04 / 57.57 | 0.090 |
| 1,000,000 | Unbounded | 0.73 / 0.72 | 24.16 / 24.16 | 0.060 |
| 1,000,000 | Reference | 2.13 / 2.06 | 175.01 / 175.01 | 0.102 |
| 10,000,000 | Unique | 25.87 / 26.06 | 513.37 / 513.12 | 0.090 |
| 10,000,000 | Tied | 26.57 / 26.75 | 516.64 / 559.92 | 0.261 |
| 10,000,000 | Unbounded | 7.65 / 7.49 | 245.64 / 245.64 | 0.246 |
| 10,000,000 | Reference | 21.11 / 20.84 | 1701.03 / 1701.18 | 0.258 |

Unique frame ordering adds zero witness bytes. The tied framed node adds one
four-byte position per retained row, shared by both aggregates. For a default
ordered RANGE prefix, selecting rows through the current key avoids building
an identity list for every input. With 4,096 rows and 2,048 matches, DuckDB
EXPLAIN ANALYZE measured 2.0 ms for the predicate and 161 ms for the
list-and-unnest replay (four timed profiles after a warmup).

Four additional alternating 10M reference rounds included capture disabled.
Median worker CPU was 19.36 s disabled, 21.35 s on main and 21.28 s on the
change. Retained memory was 1,474.81, 1,699.78 and 1,702.04 MiB respectively.
The change measured 9.9% CPU and 15.4% memory overhead against the disabled
control. Main measured 10.3% and 15.3% in the same series. The reference pipeline's
hidden column widths and counts are identical on both revisions.

A single unpartitioned partition is the worst case for replaying a frame. At
10M rows ordered by a unique integer key, a three-row frame with MEDIAN and
STRING_AGG traced in 2.97 s per Origin when the window was replayed over every
row. With a unique order, the frame instead reads the nearest rows on each side
with a top-N per side and filters the scan by their literal row IDs. Both
Origins then took 0.09 s (one run each, load average 6 to 9).

## Group lineage

Run `uv run python scripts/benchmark_group_lineage.py --rows 10000000 --case joined-cube`
to follow one dimension row through a join into a CUBE. The benchmark warms a
fresh project once, runs the pipeline again and records the grouped node's
process CPU time, the pipeline's wall time and retained DuckDB memory across
all materialized inputs and outputs. Origin and Impact time the first page of
a complete explanation. Each run uses DuckDB 2.0.1 with eight threads.

The same script ran against the baseline (`94eaf9e8`), the first implementation
(`d7d5856a`) and the revision, in forward and reverse order for each workload
and size. Triples below are medians in that order. A dash indicates missing coverage.
Local tests overlapped part of the run. Pipeline wall time includes scheduling
and source creation. Node CPU measures the work of the grouped node itself.

### ROLLUP with a private or projected mask

The query groups 1,024 sales per region into four categories and calculates SUM
and COUNT of a distinct tuple. Origin checks a detail, a subtotal and the grand
total. `--project-mask` includes GROUPING_ID in the public output.

| Sales | Mask | Node CPU, main / first / revised (s) | Pipeline, main / first / revised (s) | Retained, main / first / revised (MiB) | Revised private bytes | Slowest revised Origin or Impact (s) |
| ---: | --- | --- | --- | --- | ---: | ---: |
| 100,000 | Private | 0.09 / 0.05 / 0.05 | 0.787 / 0.711 / 1.230 | 2.03 / 2.03 / 2.03 | 491 | 0.054 |
| 100,000 | Projected | 0.07 / 0.08 / 0.07 | 0.704 / 0.708 / 0.705 | 2.03 / 2.03 / 2.03 | 0 | 0.059 |
| 1,000,000 | Private | 0.28 / 0.27 / 0.24 | 0.757 / 0.815 / 0.788 | 14.78 / 15.03 / 14.78 | 4,886 | 0.057 |
| 1,000,000 | Projected | 0.29 / 0.29 / 0.28 | 0.811 / 0.789 / 1.006 | 15.03 / 15.03 / 15.03 | 0 | 0.055 |
| 10,000,000 | Private | 2.34 / 2.40 / 2.33 | 3.088 / 2.099 / 2.703 | 144.78 / 145.28 / 145.03 | 48,831 | 0.071 |
| 10,000,000 | Projected | 2.30 / 2.38 / 2.38 | 2.508 / 2.314 / 2.558 | 145.28 / 145.28 / 145.28 | 0 | 0.059 |

At 10M inputs both variants produce 48,831 rows. The private mask now costs
one byte per row (48,831 bytes, previously 390,648). Projecting it uses zero
additional bytes. Ordinary GROUP BY also reuses exact public key projections.

### High-cardinality groups and selectors

The customer/day workloads use 5,000 customers and one day per 50,000 sales.
At 10M sales the ordinary GROUP BY produces 1M groups. The joined CUBE uses
an active-customer filter and follows one dimension occurrence across its
matching sales. The selector workloads trace a unique arg_max, an ordered
FIRST and a top-three arg_max, over all sales or four category groups.

| Workload at 10M sales | Output rows | Node CPU, main / first / revised (s) | Retained, main / first / revised (MiB) | Impact, main / first / revised (s) | Origin, first / revised (s) |
| --- | ---: | --- | --- | --- | --- |
| GROUP BY | 1,000,000 | 0.71 / 0.74 / 0.70 | 304.2 / 302.4 / 293.9 | 0.040 / 0.194 / 0.047 | 0.041 / 0.042 |
| CUBE | 1,005,201 | 0.87 / 0.90 / 0.88 | 294.0 / 301.8 / 294.0 | — / 0.162 / 0.052 | 0.049 / 0.048 |
| Join → CUBE | 985,101 | 0.96 / 0.96 / 0.96 | 292.6 / 302.9 / 294.3 | — / 10.434 / 0.083 | 0.103 / 0.106 |
| Grouped selectors | 4 | 1.05 / 1.05 / 1.04 | 265.0 / 265.0 / 265.0 | 0.039 / 0.058 / 0.057 | 0.481 / 0.183 |
| Global selectors | 1 | 0.98 / 0.98 / 0.96 | 265.0 / 265.0 / 265.0 | 0.026 / 0.034 / 0.027 | 1.079 / 0.063 |

Origin in the table traces the detail sum or the top-three selection. Across
all seven workloads at 10M, the slowest individual revised Origin or Impact
request took 0.199 s.

### Quantiles over one large group

`quantile_disc` and `quantile_cont` select order statistics. Ranking every
eligible value with ROW_NUMBER sorts the whole group: over one 10M-row group
with 37 distinct amounts, MEDIAN and `quantile_disc(amount, 0.9)` Origins took
3.1 and 3.3 s, and `quantile_cont(id, 0.3)` took 0.99 s. DuckDB's own
`quantile_disc` selects the same values in linear time. A continuous quantile
asks it for the two positions it interpolates. The same Origins took 0.27,
0.27 and 0.14 s (one run each, load average 8 to 10).

## Nested SQL lineage

### Table-reading LATERAL relations

`uv run python scripts/benchmark_subquery_lineage.py --case lateral --rows N` runs a LEFT
LATERAL page ordered by value with LIMIT 2 and a CROSS LATERAL SUM. The
inner input has one tenth as many rows as the outer input, with three values
per populated key. Repeated outer keys include matches and empty lookups.
Four alternating main/change pairs per size used DuckDB 2.0.1, eight threads,
a fresh process per revision and one warm-up per process. CPU is the median
worker user plus system time measured by psutil for each query node. Trace
times are the slowest of the four changed runs. Each Impact request visits
both downstream queries. Main (`fc3e3919`) reported incomplete traces.

| Outer / inner rows | Page CPU, main / change (s) | SUM CPU, main / change (s) | Origin, page / SUM (s) | Impact, outer / inner (s) | Retained memory, main / change (MiB) |
| --- | ---: | ---: | ---: | ---: | ---: |
| 100k / 10k | 0.020 / 0.030 | 0.035 / 0.035 | 0.047 / 0.023 | 0.037 / 0.059 | 5.28 / 6.54 |
| 1M / 100k | 0.105 / 0.145 | 0.245 / 0.275 | 0.080 / 0.029 | 0.049 / 0.078 | 47.75 / 60.42 |
| 10M / 1M | 1.270 / 1.435 | 2.825 / 3.115 | 0.157 / 0.046 | 0.071 / 0.451 | 440.52 / 554.08 |

At 10M outer rows, inner occurrence 500,000 falls outside the page and belongs
to ten SUM outputs. An additional Impact request for occurrence 499,999 found
ten page outputs and ten SUM outputs in 0.40 to 0.86 s across two runs. Each
output stores a single INTEGER outer ID and keeps DuckDB's output order. An
earlier version sorted the page output by outer and inner ID so that a trace
could pair equal occurrences by position; that sort raised the page CPU to
4.395 s at 10M in the same alternating runs. Pairing equal results at trace
time removed it. Native and instrumented EXPLAIN plans in the occurrence
tests have the same join operators, including DuckDB's decorrelated hash joins.

### CTEs and scalar subqueries

Run `uv run python scripts/benchmark_subquery_lineage.py --case cte --rows 10000000`
or choose `--case scalar`, `join` or `window`. The first two pipelines keep one
row in five. The CTE and
derived table project duplicate values from 37 buckets. The correlated scalar
sums the values in each of 100,003 lookup buckets. Origin opens one cell and
follows the first contributing occurrence through every stage to its source.
Impact starts from source row zero.

Each size ran in fresh processes in main/change/change/main order, with
DuckDB 2.0.1 and eight threads. Each process warmed the pipeline once. Run time
is the median of two recomputations per revision, including source creation.
Origin and Impact are the slower of the two changed-revision measurements.
Main (`434b2803`) returned incomplete traces for both workloads.

| Input rows | Query | Pipeline, main / change (s) | Origin (s) | Impact (s) | DuckDB memory, main / change (MiB) | Private row IDs (bytes) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 100,000 | CTE | 1.261 / 1.339 | 0.136 | 0.055 | 2.01 / 2.02 | 80,000 |
| 100,000 | Scalar | 2.096 / 2.216 | 0.154 | 0.099 | 2.77 / 5.78 | 160,000 |
| 1,000,000 | CTE | 5.411 / 3.275 | 0.255 | 0.159 | 14.76 / 15.77 | 800,000 |
| 1,000,000 | Scalar | 2.451 / 3.493 | 0.103 | 0.062 | 22.64 / 27.28 | 1,600,000 |
| 10,000,000 | CTE | 2.185 / 2.386 | 0.659 | 0.410 | 144.31 / 152.61 | 8,000,000 |
| 10,000,000 | Scalar | 3.160 / 3.306 | 0.293 | 0.139 | 218.42 / 239.53 | 16,000,000 |

At 10M inputs the measured pipeline medians increased by 0.201 s and 0.146 s.
Other work shared the host during the measurements. The CTE stores one four-byte
identity per output row and the scalar join stores two. Intermediate projection
views reuse the input identity. DuckDB memory also includes public columns,
group results and allocation overhead.

A stage that joins or computes a window is stored as a table, because a view
would compute it again when traced. The `join` CTE joins the input to itself
before a GROUP BY into 37 rows. The `window` CTE numbers the rows of each of 37
buckets before a top-three filter. Node CPU sums the user and system time of
the nested node, DuckDB threads included, and averages the two processes of
each revision. The other columns follow the conventions above.

| Input rows | Query | Node CPU, main / change (s) | Origin, main / change (s) | Impact (s) | DuckDB memory, main / change (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: |
| 10,000,000 | Join | 2.77 / 3.55 | 2.409 / 0.136 | 0.214 | 183.52 / 448.68 |
| 10,000,000 | Window | 0.27 / 0.36 | 1.105 / 0.103 | 0.027 | 132.52 / 132.54 |

Main traced Origin by recomputing the CTE and returned incomplete Impact. The
join stage retains every joined row, about 265 MiB here, while the node outputs
37 rows. The outer `rn <= 3` filter is also evaluated as QUALIFY in the window
stage, so DuckDB keeps its top-N plan and the stage retains only the 111 output
rows. Stored before the filter, the same stage retained 10M rows and used 13
times more CPU.

### Nested membership and recursive survivors

`--case membership` runs a native IN projection against one inner key per ten
outer rows. The trace filters the immutable inputs using the output's four-byte
outer row ID. Four fresh A/B pairs per size alternated the order of main
(`9a8c91de`) and the candidate, using eight DuckDB threads and one warm-up per
process. CPU sums user and system time of the worker children with psutil.
The table reports median worker CPU and retained DuckDB allocations, and the
slowest candidate Origin and Impact. Main returned incomplete membership traces.
Reference runs used the twelve-node capture pipeline.

| Workload | Outer rows | Worker CPU, main / candidate (s) | Retained, main / candidate (MiB) | Candidate Origin / Impact (s) |
| --- | ---: | ---: | ---: | ---: |
| Membership | 100,000 | 0.040 / 0.045 | 2.27 / 2.77 | 0.025 / 0.052 |
| Membership | 1,000,000 | 0.130 / 0.150 | 16.32 / 22.36 | 0.022 / 0.055 |
| Membership | 10,000,000 | 1.600 / 1.825 | 157.82 / 200.36 | 0.027 / 0.093 |
| Reference | 100,000 | 0.390 / 0.395 | 22.43 / 22.43 | 0.100 / 0.066 |
| Reference | 1,000,000 | 2.090 / 2.080 | 175.00 / 175.26 | 0.104 / 0.091 |
| Reference | 10,000,000 | 21.945 / 21.620 | 1702.02 / 1699.52 | 0.312 / 0.253 |

At 10M rows the membership node retained 103.84 MiB, including 40,000,000
logical witness bytes. The two sources retained 91.76 and 4.75 MiB.
`--case membership-plan` profiles each CTAS with EXPLAIN ANALYZE. Native
MARK used a HASH_JOIN with 1.53 s of operator CPU. Adding the outer identity
kept that plan at 1.55 s. Pre-grouping the keys and joining NULL/empty
statistics used 1.99 s. At trace time, one correlated predicate covering all
three truth values took 2.45 s for an inner key. Filtering to that occurrence
before separate semi joins for the three truth values took 0.070 s.

`--case survivors --rows 1000000` advances one million keys through 32
iterations, replacing each key in every iteration. The benchmark checks the
final level against native USING KEY. Retaining the level tables used 330.24
MiB. Adding a 32-bit parent ID per survivor used 467.36 MiB, an extra 137.12
MiB for 128,000,000 logical witness bytes. That amounts to 128 bytes per final
key. This separate parent list was not adopted: see
[recursive survivors](#recursive-survivors).

### Recursive survivors

`--case recursion-key` runs the same replacement of every key in 31 iterations
with `USING KEY`. `--case recursion-walk` follows the two out-edges of each
input node with UNION DISTINCT, from 1,000 start nodes.
`--case recursion-all` writes the key recursion with UNION ALL, which main
already captured. Origin follows one output cell through every iteration to the
source, and Impact starts from source row zero. Three fresh A/B rounds per size
alternated main (`9a8c91de`) and the candidate with eight DuckDB threads, at a
load average of 3 to 4 on 8 cores. Node CPU sums the user and system time of the
node and its SQL worker. The table gives medians, and the slowest Origin and
Impact. Main ran both recursions natively, without lineage.

| Workload | Input rows | Node CPU, main / candidate (s) | Run, main / candidate (s) | Retained, main / candidate (MiB) | Candidate Origin (s, hops) / Impact (s) |
| --- | ---: | ---: | ---: | ---: | ---: |
| USING KEY | 100,000 | 0.46 / 1.66 | 1.11 / 2.24 | 1.3 / 59.9 | 1.261, 35 / 0.173 |
| USING KEY | 1,000,000 | 5.31 / 5.57 | 5.46 / 2.86 | 9.3 / 496.6 | 1.795, 35 / 0.457 |
| UNION walk | 100,000 | 0.11 / 0.66 | 0.81 / 1.24 | 0.8 / 7.7 | 0.140, 4 / 0.183 |
| UNION walk | 1,000,000 | 0.94 / 1.89 | 1.12 / 2.09 | 4.8 / 39.4 | 0.207, 4 / 0.226 |

Each iteration is stored once with its rows' four-byte witnesses, as UNION ALL
capture stores it: 33M stage rows for the key recursion at 1M keys. No parent
list or survivor history is added. A UNION iteration keeps only the candidates
of tuples that no earlier iteration produced, in the same statement as the
step, through an anti join on the earlier iterations. A USING KEY iteration
stores a second dataset only when DuckDB forwards fewer rows than the step
produced. Each key's result row is chosen once after the last iteration.

Native USING KEY spends most of its time maintaining the key table. The
candidate replaces it for single integer keys with bitmaps of keys, which hash
nothing. With the same capture and hash-based checks (GROUP BY for repeated
keys, `arg_max_null` for the last row of each key), the 1M key recursion used
17.30 s of node CPU instead of 5.58 s. A bitmap of the tuples already seen was
also tried for the UNION walk: at 1M rows it used 3.93 and 8.45 s against 2.06
and 2.47 s for the anti join under a load of 14, and was removed. Value ranges
per column skip the comparison with the key's current row when no candidate
can equal an earlier row. Below 1M rows, about 40 ms of planning and small
queries per iteration dominate.

The same 32-iteration chain under UNION ALL retained 934.7 MiB on both
revisions, because its output has 32M rows. Its Impact took 15.557 s on main
and 0.239 s with the candidate, which evaluates each stage once instead of
inlining the iteration chain. The twelve-node reference pipeline used 2.58 s
and 2.67 s of median node CPU at 1M rows over four runs per revision, within
run-to-run variation. Retained memory, Origin and Impact did not change.

## Filtering join lineage

Run `uv run python scripts/benchmark_subquery_lineage.py --case semi --rows 10000000`
or choose `--case anti`. The two sides read the same source. Each even ID matches
once and each odd ID has no match. Both projections return half the input rows.
The projected value repeats across IDs, so matching on that value alone would
leave its origin ambiguous.

Each size runs in fresh processes in main/change/change/main order, with
eight DuckDB threads and one warmup per process. Pipeline time includes source
creation. The table gives the median pipeline time and retained DuckDB memory
per revision and the slower Origin and Impact time on the change. Main
(`055fd21e`) reported incomplete coverage for both traces.

| Input rows | Join | Pipeline, main / change (s) | Origin (s) | Impact (s) | DuckDB memory, main / change (MiB) | Witness bytes |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 100,000 | SEMI | 1.070 / 0.918 | 0.037 | 0.054 | 2.26 / 2.52 | 200,000 |
| 100,000 | ANTI | 1.019 / 0.788 | 0.023 | 0.029 | 2.26 / 2.52 | 200,000 |
| 1,000,000 | SEMI | 0.879 / 0.934 | 0.040 | 0.107 | 16.52 / 18.54 | 2,000,000 |
| 1,000,000 | ANTI | 0.811 / 0.794 | 0.037 | 0.073 | 16.52 / 18.54 | 2,000,000 |
| 10,000,000 | SEMI | 1.272 / 1.300 | 0.036 | 0.861 | 156.91 / 179.45 | 20,000,000 |
| 10,000,000 | ANTI | 1.380 / 1.323 | 0.039 | 0.342 | 156.79 / 179.07 | 20,000,000 |

At 10M inputs the five million returned occurrences use 20 MB of private
row IDs. Each ID uses four bytes here and widens to eight if the left input
requires it. The comparison side adds no stored IDs or pairs. Retained memory
also includes public data and DuckDB allocation overhead.

### Tracing one rejected occurrence

`scripts/benchmark_rejection_lineage.py --rows 10000000` follows a single
probe into two empty join results. One equality key matches a comparison row
that fails a residual predicate. A disjunction matches no comparison row.
The comparison input contains permuted integer keys. A separate inline CTE
filters the same input, orders its result and retains one in ten rows.

DuckDB 2.0.1 used eight threads and four alternating pairs per size against
`1c713d81`. Each process warmed the pipeline before the measured execution.
CPU sums user and system time of the SQL worker processes. Memory comes from
`duckdb_memory()` before tracing. Times and allocations below are medians.
The last two columns give the slowest candidate Impact in the four runs.

| Pipeline | Input rows | Worker CPU, main / candidate (s) | Retained, main / candidate (MiB) | Equality Impact (ms) | Disjunction Impact (ms) |
| --- | ---: | ---: | ---: | ---: | ---: |
| Reference | 100,000 | 0.39 / 0.40 | 22.43 / 22.43 | — | — |
| Reference | 1,000,000 | 2.10 / 2.19 | 175.38 / 174.88 | — | — |
| Reference | 10,000,000 | 21.77 / 22.17 | 1702.74 / 1702.62 | — | — |
| Rejection and CTE | 100,000 | 0.08 / 0.10 | 1.53 / 1.54 | 27 | 30 |
| Rejection and CTE | 1,000,000 | 0.16 / 0.19 | 10.53 / 11.04 | 26 | 28 |
| Rejection and CTE | 10,000,000 | 0.92 / 1.14 | 102.09 / 106.38 | 30 | 25 |

All twelve reference nodes produced identical physical EXPLAIN plans at
100,000 rows after normalizing generated names. Join, expansion, grouped-window
and page explanations add zero bytes to capture. The ordered CTE is the one
exception. Its native result lacks the identity of equal occurrences. The
filtered stage reads an immutable projection view. The final result stores
one INTEGER identity per retained row in this benchmark, or 4 MB for the one
million rows retained from ten million inputs.

EXPLAIN ANALYZE at ten million rows took a median 7.8 ms with the equality
key in WHERE and the residual in a filtered aggregate. Moving both tests
into aggregate filters took 25.5 ms. The equality filter still visited all
82 row groups on the unordered heap. A DuckDB ART index visited one row in
3.1 ms, used 82.3 MB and cost 4.76 s of CPU to build. Sorting 32-bit row
IDs by key took 2.31 s of CPU and increased retained allocation by 64.6 MB.
The measured candidate uses the filtered scan. Key pruning on this storage
depends on the range of values in each row group.

## Table functions and expanding projections

Run `uv run python scripts/benchmark_subquery_lineage.py --case expansion --rows 10000000`.
The source contains a struct with a repeating integer. A struct star projects
its field and a cross join with `range(2)` emits two output rows per source.
Origin follows the struct field of the middle output row to its input cell.
Impact finds both outputs of the first source occurrence.

Each size ran in fresh processes in main/change/change/main order on eight
DuckDB threads, with one warmup per process. Pipeline and retained DuckDB
memory figures are medians. Trace figures give the slower of the two measured
calls on the change. Main (`ecd78a1b`) treated this mixed range query as a
source and could not follow either direction to the other dataset.

| Input rows | Pipeline, main / change (s) | Origin (s) | Impact (s) | DuckDB memory, main / change (MiB) | Witness bytes |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 100,000 | 1.312 / 1.244 | 0.024 | 0.026 | 4.01 / 5.02 | 800,000 |
| 1,000,000 | 1.185 / 1.335 | 0.019 | 0.029 | 34.08 / 42.36 | 8,000,000 |
| 10,000,000 | 1.516 / 1.895 | 0.020 | 0.025 | 333.39 / 415.21 | 80,000,000 |

At 10M inputs each of the 20M outputs stores a four-byte occurrence ID. The
generator requires no private column of its own. Larger input identities use
eight bytes when they exceed the signed 32-bit range.

### Element positions and downstream stages

Pass `--case expansion --factor 1` or `--factor 10` to
`scripts/benchmark_subquery_lineage.py`. The `--rows` argument counts input
occurrences. A source feeds three SQL nodes. One expands a two-cell array,
one zips a range with a one-element list, and one groups expanded values
into lists by input ID. For these expansion pipelines, the size below is the
number of zipped rows. The two-cell constructor always emits twice the
input count. The grouped output has one row per input. The reference pipeline
uses the input size and the twelve nodes in `scripts/benchmark_lineage_capture.py`.

Four main/change pairs at each size alternate execution order on eight DuckDB
threads. Each process warms the pipeline before measuring it. CPU is the sum
of child processes' user and system time from psutil. The table gives median
run CPU, median retained DuckDB memory and the slowest successful candidate
Origin and Impact. Origin opens an output cell. Expansion Impact follows the
middle input occurrence through all three consumers. Main (`94ab99c8`)
reported incomplete traces for these expansion nodes.

| Pipeline | Size | Worker CPU, main / change (s) | Retained, main / change (MiB) | Candidate Origin / Impact (s) |
| --- | ---: | ---: | ---: | ---: |
| Expansion ×1 | 100,000 | 0.20 / 0.24 | 7.03 / 11.81 | 0.327 / 0.353 |
| Expansion ×1 | 1,000,000 | 0.68 / 1.56 | 60.46 / 101.40 | 0.421 / 0.761 |
| Expansion ×1 | 10,000,000 | 12.48 / 10.84 | 568.43 / 959.68 | 0.265 / 0.500 |
| Expansion ×10 | 100,000 | 0.13 / 0.22 | 3.78 / 7.06 | 0.403 / 0.420 |
| Expansion ×10 | 1,000,000 | 0.37 / 0.52 | 25.78 / 54.49 | 0.096 / 0.170 |
| Expansion ×10 | 10,000,000 | 1.93 / 2.83 | 248.18 / 520.30 | 0.100 / 0.202 |
| Reference | 100,000 | 0.51 / 0.77 | 22.43 / 22.43 | 0.434 / 0.309 |
| Reference | 1,000,000 | 3.42 / 2.36 | 175.02 / 175.00 | 0.555 / 0.386 |
| Reference | 10,000,000 | 24.81 / 22.52 | 1,700.80 / 1,700.53 | 2.015 / 0.900 |

At 10M zipped outputs, the retained allocations were measured by releasing
each node's relations in reverse order. The grouped node includes its
expansion stage.

| Factor | Node | Worker CPU, main / change (s) | Retained, main / change (MiB) |
| --- | --- | ---: | ---: |
| ×1 | facts | 1.04 / 0.49 | 91.76 / 91.76 |
| ×1 | position | 1.42 / 2.12 | 102.32 / 245.46 |
| ×1 | side_by_side | 1.54 / 1.92 | 143.39 / 205.03 |
| ×1 | grouped | 8.48 / 6.33 | 230.97 / 417.44 |
| ×10 | facts | 0.05 / 0.06 | 9.26 / 9.26 |
| ×10 | position | 0.09 / 0.23 | 10.29 / 24.86 |
| ×10 | side_by_side | 0.44 / 0.82 | 132.57 / 203.89 |
| ×10 | grouped | 1.35 / 1.71 | 96.06 / 282.29 |

The zipped node stores a four-byte source occurrence and a two-byte position
for each output in both workloads. The positions therefore occupy 20,000,000
logical bytes at 10M outputs for both 10M ×1 and 1M ×10 inputs. A maximum
length of 32,768 selects INTEGER. A single list cell, including a string split
from one cell, stores only its source occurrence. For a ten-row expansion,
Impact returned ten as its total and five rows on the first page. In a separate
run, one occurrence emitted 10M rows through `UNNEST(range(n))`. Origin took
0.352 s. Impact returned the total and the first five rows in 0.472 s.

On a 200-column input, compiling the two-name IN predicate, unpacked COALESCE
and MIN over 199 selected names took median 0.23, 1.09 and 3.31 ms respectively
over 21 compilations of each parsed SELECT (maximum 26.56 ms).
The names bind in input order. For an aligned scalar projection or the MIN
aggregate the materialization uses the native public query with zero private
column bytes.

EXPLAIN ANALYZE at 1M inputs and 10M outputs compared slicing a shared vector
of SMALLINT ordinals alongside native SELECT-list UNNEST with a lateral
UNNEST WITH ORDINALITY. The summed operator times were 6.09 and 108.82 s,
respectively. The sliced vector keeps DuckDB's native zip and padding order.

The capture-disabled 10M reference control used 23.26 s of worker CPU and
1,474.95 MiB. Relative to that control, capture used +6.7% CPU on main and
-3.2% on the change. Memory overhead was +15.3% and +15.3%.
All twelve reference nodes produced identical physical plans on main and
the change in a separate 100k-row EXPLAIN comparison. The slowest Origin on
the 10M reference pipeline was the existing grouped aggregate at 1.194 s
on main and 2.015 s on the change. The shared host's CPU timings varied
between runs.

## Volatile projections

Run `uv run python scripts/benchmark_subquery_lineage.py --case volatile --rows 10000000`.
The original workload projected `k + random()`, `uuid()` and `now()` for each input row.
Origin opens the mixed cell in the middle of the output and follows its input
occurrence. Impact follows input row zero. Main (`3a5f9127`) returned an
incomplete explanation in both directions.

Each size ran four times in alternating main/change order in fresh processes
on eight DuckDB 2.0.1 threads, with one warmup per process. Pipeline wall
times varied by up to 60% with machine load, so the table reports the median
CPU time of the projection node. Retained DuckDB memory is a median. Trace
times are the slowest of four calls.

| Rows | Projection CPU, main / change (s) | Origin (s) | Impact (s) | Retained memory, main / change (MiB) | Private bytes |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 100,000 | 0.06 / 0.07 | 0.034 | 0.033 | 5.77 / 6.77 | 800,000 |
| 1,000,000 | 0.19 / 0.19 | 0.030 | 0.028 | 48.86 / 57.15 | 8,000,000 |
| 10,000,000 | 1.01 / 1.21 | 0.027 | 0.024 | 479.71 / 561.53 | 80,000,000 |

Each row adds an eight-byte DOUBLE for the nested draw. A direct UUID or
clock reuses its public cell. This projection reads one table without a
filter, join or ordering, so output row i is input row i and its own row ID
identifies the input occurrence. Other volatile projections store a four-byte
input identity per row, or eight bytes above the signed 32-bit range. Storing
that identity here would raise the 10M projection to 1.33 s CPU and 623.10 MiB:
it costs about 0.1 s of CPU per 10M rows.

### Branch decisions and group draws

The volatile workload now also computes one and three boolean comparisons,
a conditional with a random test, an ordered random page, a volatile filter
and a grouped sum of draws. Each run uses eight DuckDB threads, warms the
pipeline, then measures one execution. Four fresh pairs at each input size
alternated main (`2d766e97`) and the candidate. Worker CPU sums the user and
system time of the SQL worker processes reported by psutil. Memory is the
DuckDB allocation after execution. Each node's allocation is measured by
releasing its relations in reverse dependency order. The table gives medians
for CPU and memory and the slowest candidate trace across the four runs.
Impact on the volatile source visits all seven consumers in one request.

| Pipeline | Input rows | Worker CPU, main / candidate (s) | Retained, main / candidate (MiB) | Candidate Origin / Impact (s) |
| --- | ---: | ---: | ---: | ---: |
| Volatile | 100,000 | 0.16 / 0.20 | 9.06 / 9.07 | 0.026 / 0.099 |
| Volatile | 1,000,000 | 0.59 / 0.67 | 75.34 / 78.63 | 0.134 / 0.430 |
| Volatile | 10,000,000 | 5.07 / 5.46 | 739.68 / 772.28 | 0.242 / 0.701 |
| Reference | 100,000 | 0.47 / 0.43 | 22.43 / 22.43 | 0.109 / 0.058 |
| Reference | 1,000,000 | 2.07 / 2.12 | 175.13 / 175.00 | 0.087 / 0.064 |
| Reference | 10,000,000 | 21.03 / 20.70 | 1701.73 / 1702.14 | 0.458 / 0.226 |

| Volatile node at 10M rows | Worker CPU, main / candidate (s) | Retained, main / candidate (MiB) |
| --- | ---: | ---: |
| facts | 0.49 / 0.40 | 132.51 / 132.51 |
| draws | 1.24 / 1.23 | 429.03 / 429.03 |
| comparison | 0.39 / 0.43 | 20.82 / 20.82 |
| three | 1.10 / 1.12 | 41.71 / 41.71 |
| branch | 0.51 / 0.71 | 102.32 / 122.89 |
| ordering | 0.38 / 0.46 | 0.00 / 0.01 |
| predicate | 0.62 / 0.71 | 13.29 / 25.31 |
| grouped | 0.41 / 0.45 | 0.01 / 0.01 |

A volatile CASE with two equal-valued arms still needs the branch identity.
Each chosen arm produces a pair containing its typed value and its UTINYINT
index. Only the index is private, one logical byte per output row. Evaluating
all WHEN tests in a separate projection changed 9,975 of 10,000 seeded values
in a multi-arm CASE with volatile result expressions. Keeping each draw inside
its original arm preserved all 10,000 native values.

A comparison displays its formula and recorded boolean. A grouped SUM of
draws displays the formula and the input occurrences that supplied draws.
Both use zero private draw bytes. At 10M rows, four EXPLAIN ANALYZE runs of
CTAS on a shared random projection compared keeping just the boolean results
with also retaining their DOUBLE operands. Summed operator time was 0.40 vs
0.62 s for one draw and 1.25 vs 2.30 s for three. Retained memory was 20.82
vs 122.89 MiB and 41.71 vs 328.16 MiB, respectively.

Neither random ordering nor a volatile WHERE stores a draw or predicate bit.
Each uses the ordinary output-to-input row witness, four bytes per retained
row at these sizes. Main previously skipped that witness on these queries.
It is necessary to distinguish otherwise identical input occurrences. Aligned
projections use the output row ID and store zero witness bytes.

All twelve physical reference plans matched after normalizing generated names.
At 10M rows, the capture-disabled control used 18.92 s of worker CPU and
1,474.30 MiB. Capture used 20.70 s (+9.4%) on the candidate and 21.03 s
(+11.2%) on main. Memory overhead was +15.5% and +15.4%, respectively, with
a 0.41 MiB difference between the two capture medians. These controls exceeded
the historical +7.0% CPU measurement on both revisions.

## Capturing selected occurrences

DuckDB 2.0.1 used eight threads. Each size used four alternating main/candidate
pairs, one warmup and one measured execution per process. CPU sums user and
system time in the driver and its SQL worker process tree. Retained memory
comes from `duckdb_memory()`. Dropping each node's relations after tracing
attributes the retained allocation to that node. The reference workload is
the twelve-node capture pipeline. Pass `--choices` to
`scripts/benchmark_lineage_capture.py` for DISTINCT ON, ANY_VALUE, single-element
arg_max, a tied page, an uncorrelated scalar LIMIT and a reservoir row sample.

| Pipeline | Input rows | Median CPU, main / candidate (s) | Median retained, main / candidate (MiB) | Slowest candidate Origin / Impact (s) |
| --- | ---: | ---: | ---: | ---: |
| Reference | 100,000 | 1.06 / 1.07 | 22.4 / 22.4 | 0.112 / 0.062 |
| Reference | 1,000,000 | 2.69 / 2.61 | 175.5 / 175.0 | 0.095 / 0.066 |
| Reference | 10,000,000 | 21.76 / 22.53 | 1,701.4 / 1,701.0 | 0.755 / 0.159 |
| Choices | 100,000 | 0.50 / 0.51 | 2.1 / 2.1 | 0.086 / 0.131 |
| Choices | 1,000,000 | 0.58 / 0.85 | 10.1 / 10.1 | 0.038 / 0.079 |
| Choices | 10,000,000 | 1.73 / 2.95 | 92.6 / 92.6 | 0.139 / 0.139 |

At 10M, four more interleaved reference rounds included capture disabled.
Median CPU was 18.88 s disabled, 21.39 s on main (+13.3%) and 21.00 s on the
candidate (+11.2%). Retained memory was 1,474.7, 1,701.0 and 1,700.8 MiB
(+15.3% on both revisions). The earlier +7.0% CPU measurement and these
contemporaneous controls used different runs. The direction of the CPU
difference between revisions reversed across the two batches. All twelve
reference nodes returned the same JSON physical EXPLAIN plans on both
revisions after normalizing generated relation and column names.

At 10M rows, DISTINCT ON took 0.72 s of CPU against 0.47 s on main, ANY_VALUE
0.44 s against 0.18 s, and single-element arg_max 0.88 s against 0.26 s.
Only 1,024 selected group rows per aggregate store an additional INTEGER.
The output page and reservoir row sample already carried their selected
identities. EXPLAIN ANALYZE on 10M rows and 1,024 groups gave a median 0.34 s
summed operator time for ANY_VALUE over a nullable (value, row ID) pair.
Ranking every group by nullness and row ID with ROW_NUMBER and filtering to
one row took 3.70 s. The aggregate preserves the execution's selection
without sorting every candidate.

The 224-query differential suite ran both datasets in 38 s locally with the
Python job's four workers and work-stealing distribution. Each worker reuses
its DuckDB connections and the materialized input relations across cases.
