"""Response models of lineage and impact, with their closed vocabularies.

Routes serialize the records they build directly, without validating large pages twice,
and declare these models as their OpenAPI schema. Tests validate the real responses of
every lineage test against them (tests/conftest.py), so a field added or renamed in a
response must be declared here. docs/LINEAGE.md describes the vocabularies.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

CoverageCategory = Literal["not_covered", "ambiguous", "outside_cell_lineage", "internal_error"]

# The SQL construct of the step that computed an explained cell.
CellKind = Literal[
    "source",
    "python",
    "partition_origin",
    "projection",
    "expression",
    "filter",
    "join",
    "semi",
    "anti",
    "distinct",
    "aggregate",
    "window",
    "union",
    "intersect",
    "except",
    "pivot",
    "unpivot",
]

# How an explained value is computed from its contributions (see sql_operations).
Operation = Literal[
    "column",
    "literal",
    "expression",
    "aggregate",
    "count_distinct",
    "any_value",
    "approx_count_distinct",
    "approx_quantile",
    "approx_top_k",
    "arg_max",
    "arg_max_null",
    "arg_max_nulls_last",
    "arg_min",
    "arg_min_null",
    "arg_min_nulls_last",
    "avg",
    "bit_and",
    "bit_or",
    "bit_xor",
    "bitstring_agg",
    "bool_and",
    "bool_or",
    "corr",
    "count",
    "count_if",
    "covar_pop",
    "covar_samp",
    "decimal_average",
    "entropy",
    "favg",
    "first",
    "geomean",
    "histogram",
    "histogram_exact",
    "kahan_sum",
    "kurtosis",
    "kurtosis_pop",
    "last",
    "list",
    "lttb",
    "mad",
    "max",
    "median",
    "min",
    "mode",
    "product",
    "quantile_cont",
    "quantile_disc",
    "regr_avgx",
    "regr_avgy",
    "regr_count",
    "regr_intercept",
    "regr_r2",
    "regr_slope",
    "regr_sxx",
    "regr_sxy",
    "regr_syy",
    "reservoir_quantile",
    "skewness",
    "stddev_pop",
    "stddev_samp",
    "string_agg",
    "sum",
    "var_pop",
    "var_samp",
    "weighted_avg",
]

# A clause selecting the rows a column is computed from.
ConditionKind = Literal[
    "where",
    "join",
    "group",
    "having",
    "qualify",
    "window",
    "aggregate_filter",
    "order",
    "limit",
    "offset",
    "distinct",
    "union",
    "intersect",
    "except",
    "values",
    "expansion",
]

# Why a followed row is missing from a step's output.
ReasonKind = Literal[
    "where",
    "having",
    "qualify",
    "join",
    "filtering_join",
    "selection",
    "expansion",
    "reshape",
    "set",
    "intersect",
    "except",
    "rejection",
]

StepState = Literal["kept", "discarded", "grouped", "duplicated", "written", "unreached", "unknown"]
ColumnKind = Literal["source", "carried", "computed"]
ColumnStatus = Literal["complete", "incomplete", "needs_run", "python"]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Resource(Model):
    """The external resource a node reads or writes, from its typed parameters (templates.resource_parameters).

    Values are the node's parameter values; table lineage resolves project variables.
    Credentials and the contents of connections are never included.
    """

    connection: JsonValue = None
    file: JsonValue = None
    destination: JsonValue = None
    schema_: JsonValue = Field(default=None, alias="schema")
    table: JsonValue = None


class Column(Model):
    name: str
    type: str


class PartitionContext(Model):
    manifest: str
    partition_id: str


class PartitionOrigin(Model):
    """The partition generation an assembled or partitioned row comes from."""

    partition: dict[str, JsonValue]
    run: str
    row: int
    node: str
    dataset: str


class CellRef(Model):
    dataset: str
    node: str
    port: str
    row: int
    column: str


class Contribution(CellRef):
    """One input cell of an explained value, with the value it holds."""

    value: JsonValue
    source: bool
    origin: PartitionOrigin | None = None
    partition_context: PartitionContext | None = None


class DistinctGroup(Model):
    """One distinct value counted by COUNT(DISTINCT ...), and how many rows hold it."""

    key: str = Field(description="Pass as `group` to read the contributions holding this value.")
    value: JsonValue
    rows: int


class Calculation(Model):
    operation: Operation
    formula: str
    passthrough: bool
    evaluated: str | None = None
    selection: list[str] | None = None
    selection_evaluated: list[str] | None = None
    elements: list[dict[str, JsonValue]] | None = Field(
        default=None,
        description="The list element each expansion selected, as {path}, or its NULL padding, as {padding}.",
    )
    context_role: Literal["selection", "draws"] | None = None


class Operand(Model):
    """An aggregate or window inside a larger expression, with its own contributions."""

    id: str
    formula: str
    value: JsonValue
    aggregate: bool
    operation: Operation
    total: int
    contributions: list[Contribution]
    groups: list[DistinctGroup] | None = None
    group_total: int | None = None


class InputTable(Model):
    dataset: str
    node: str
    port: str
    columns: list[Column]


class InputColumn(Model):
    dataset: str
    column: str


class RowValues(Model):
    row: int
    values: list[JsonValue]


class PythonParent(Model):
    """A page of a captured parent result of an opaque Python step."""

    dataset: str
    node: str
    port: str
    run: str | None
    count: int
    columns: list[Column]
    rows: list[RowValues]


class PartitionGroup(Model):
    partition: dict[str, JsonValue]
    run: str
    rows: int


class PartitionReplay(Model):
    node: str
    partitions: dict[str, JsonValue]


class CellExplanation(Model):
    """Where one cell of a materialized result comes from, one step upstream.

    `contributions` pages the input cells of the value (`total` counts them). A COUNT(DISTINCT
    ...) value first lists its distinct values in `groups` (`group_total` counts them) with
    no contributions: request one with `group` to page its contributions.
    """

    request: str
    environment: str
    variables: dict[str, JsonValue]
    dataset: str
    execution: str | None
    commit: str | None
    node: str
    port: str
    row: int
    column: str
    value: JsonValue = None
    value_length: int | None = Field(
        default=None, description="The full length of a list or text value shown by its prefix."
    )
    sql: str | None = None
    partition_context: dict[str, JsonValue] | None = Field(
        default=None, description="The partition context of the request."
    )
    kind: CellKind | None = Field(
        default=None, description="Null when the explanation stopped before identifying the step."
    )
    expression: str | None = None
    complete: bool
    warnings: list[str]
    coverage_category: CoverageCategory | None = None
    coverage_message: str | None = None
    offset: int
    page_size: int
    total: int
    contributions: list[Contribution]
    groups: list[DistinctGroup] | None = None
    group_total: int | None = None
    group: JsonValue = Field(default=None, description="The distinct value whose contributions are paged.")
    first_inputs: list[Contribution] | None = None
    input_order: list[InputColumn] | None = None
    context_total: int
    context: list[Contribution]
    tables: list[InputTable] | None = None
    calculation: Calculation | None = None
    operands: list[Operand] | None = None
    partition_groups: list[PartitionGroup] | None = None
    parents: list[PythonParent] | None = None
    origin: PartitionOrigin | None = None
    replay: PartitionReplay | None = None


class ContributingRow(Model):
    id: int
    values: list[JsonValue]


class ContributingRows(Model):
    """A page of the whole input rows contributing to an explained value, recomputed from witnesses."""

    dataset: str
    node: str
    port: str
    columns: list[Column]
    count: int = Field(description="Contributing rows of this input.")
    filtered_count: int = Field(description="Contributing rows matching the search.")
    rows: list[ContributingRow]


class Reason(Model):
    """Why a followed row is missing from a step, or a condition a kept row satisfied."""

    kind: ReasonKind
    condition: str
    evaluated: str
    result: bool | None
    cells: list[CellRef] | None = None
    missing_node: str | None = None
    missing_port: str | None = None


class GroupKey(Model):
    expression: str
    value: JsonValue


class RowImpactStep(Model):
    id: str
    node: str
    name: str
    port: str | None
    state: StepState
    children: list[str]
    dataset: str | None = None
    row: int | None = None
    total: int | None = None
    offset: int | None = None
    next_offset: int | None = None
    columns: list[str] | None = None
    rows: list[RowValues] | None = None
    group: list[GroupKey] | None = None
    other_rows: int | None = None
    conditions: list[Reason | None] | None = None
    reason: Reason | None = None
    destinations: list[str] | None = None
    warning: str | None = None
    coverage_category: CoverageCategory | None = None
    coverage_message: str | None = None


class RowImpactResult(Model):
    """Where one captured row goes downstream: the steps that keep, group or discard it."""

    dataset: str
    node: str
    row: int
    environment: str
    execution: str | None
    commit: str | None
    roots: list[str]
    steps: list[RowImpactStep]
    complete: bool
    coverage_category: CoverageCategory | None = None
    coverage_message: str | None = None
    stops: list[str]
    reached: list[str]
    verdict: str


class ColumnRef(Model):
    id: str
    node: str
    port: str
    column: str


class Condition(Model):
    kind: ConditionKind
    expression: str
    inputs: list[ColumnRef]


class OutputRef(Model):
    node: str
    port: str


class ColumnStep(Model):
    """How one column of one output is computed from the columns of its inputs."""

    id: str
    node: str
    port: str
    column: str
    type: str
    kind: ColumnKind
    status: ColumnStatus
    coverage_category: CoverageCategory | None = None
    coverage_message: str | None = None
    expression: str | None
    inputs: list[ColumnRef]
    selection: list[Condition]
    tables: list[OutputRef]
    description: str
    resource: Resource
    run_nodes: list[str]


class ColumnOrigin(Model):
    node: str
    port: str
    column: str
    kind: ColumnKind
    status: ColumnStatus


class OutputColumn(Model):
    id: str
    name: str
    type: str
    kind: ColumnKind
    status: ColumnStatus
    origin: ColumnOrigin


class ColumnOutput(Model):
    port: str
    columns: list[OutputColumn]
    status: ColumnStatus
    coverage_category: CoverageCategory | None = None
    coverage_message: str | None = None
    run_nodes: list[str]
    tables: list[OutputRef]


class ColumnLineage(Model):
    """The columns of a node's outputs, and with a column, every step it is computed from."""

    node: str
    outputs: list[ColumnOutput]
    root: str | None = None
    steps: list[ColumnStep] | None = None
    complete: bool | None = None
    coverage_category: CoverageCategory | None = None
    coverage_message: str | None = None


class TableVariable(Model):
    name: str
    node: str | None


class TableNode(Model):
    id: str
    source: bool
    export: bool
    resource: Resource
    variables: list[TableVariable]
    error: str | None


class TableEdge(Model):
    source: str
    target: str
    id: str | None = None
    source_handle: str | None = None
    target_handle: str | None = None
    variable: str | None = Field(default=None, description="The computed variable the target reads.")


class TableLineage(Model):
    """The nodes upstream (origin) or downstream (impact) of a node, from saved definitions."""

    node: str
    seeds: list[str]
    nodes: dict[str, TableNode]
    edges: list[TableEdge]


class ImpactEdit(Model):
    node: str
    kind: Literal["sql", "parameter", "setting"]
    label: str
    file: str
    excerpt: str
    port: str | None = None
    instances: int | None = None
    parameters: list[str] | None = None
    after: str | None = None
    # What the entry defines about a published dataset, when it is not code.
    definition: Literal["measure", "relationship", "grain", "date", "question"] | None = None


class ImpactColumn(Model):
    node: str
    port: str
    column: str
    expression: str | None


class ImpactExport(Model):
    node: str
    resource: Resource


class ManualReview(Model):
    node: str
    reason: Literal["python", "incomplete"]
    label: str | None = None


class NodeRef(Model):
    node: str


class Mention(Model):
    node: str
    port: str
    column: str
    excerpt: str


class FileChange(Model):
    file: str
    before: str
    after: str
    removed: bool


class ColumnImpact(Model):
    """What renaming or retyping a column affects; with a new name, the files a rename changes."""

    node: str
    port: str
    column: str
    revision: str
    edit: list[ImpactEdit]
    follows: list[ImpactColumn]
    derived: list[ImpactColumn]
    exports: list[ImpactExport]
    manual: list[ManualReview]
    unaffected: list[NodeRef]
    mentions: list[Mention]
    source: bool
    complete: bool
    affected_columns: int
    changes: list[FileChange] | None = None
    token: str | None = None


class RenamedColumn(Model):
    before: str
    after: str


class RetypedColumn(Model):
    name: str
    before: str
    after: str


class SchemaChange(Model):
    node: str
    port: str
    added: list[str]
    removed: list[str]
    renamed: list[RenamedColumn]
    retyped: list[RetypedColumn]


class ReviewedSchemaChange(SchemaChange):
    name: str
    file: str
    direct: bool = Field(description="Whether the reviewed branch changes this node itself.")


class CompileFailure(Model):
    node: str
    name: str
    file: str
    port: str | None
    label: str
    error: str
    existing: bool
    direct: bool | None = None


class UnknownSchema(Model):
    node: str
    name: str
    file: str
    reason: Literal["python", "incomplete", "needs_run", "upstream", "extension"]
    port: str | None = None
    label: str | None = None
    error: str | None = None
    upstream: list[str] | None = None


class ExportLocation(Model):
    node: str
    name: str
    file: str
    resource: Resource


class BrokenDefinition(Model):
    """A measure, a relationship, the grain or the default date naming a column the merge removes."""

    kind: Literal["measure", "relationship", "grain", "date", "question"]
    name: str
    column: str


class PublishedReminder(Model):
    """What a merge into the main branch leaves to check on a published dataset. It blocks nothing."""

    id: str
    name: str
    node: str
    port: str
    # The merge removes the output: readers keep its last copy.
    removed: bool
    # Its calculation changes, while its description and its semantics do not.
    outdated: bool
    broken: list[BrokenDefinition]
    # Columns that readers do not get until someone shows them.
    new_columns: list[str]


class SchemaImpact(Model):
    """Output schema changes, compilation failures and exports affected by proposed definitions."""

    changes: list[ReviewedSchemaChange]
    failures: list[CompileFailure]
    unknown: list[UnknownSchema]
    exports: list[ExportLocation]
    datasets: list[PublishedReminder]


class TypeChangeImpact(Model):
    """What changing a column's type would change downstream, compiled without reading data."""

    revision: str
    before: str
    after: str
    changes: list[SchemaChange]
    failures: list[CompileFailure]
    unknown: list[UnknownSchema]
    exports: list[ExportLocation]
