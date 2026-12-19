import type { Translate, TranslationKey } from "./i18n";
import type { Column, Json, VariableValue } from "./types";
import type {
  PartitionContext,
  PartitionEntry,
  PartitionLaunchOptions,
} from "./partitions";

type Origin = { partition: PartitionEntry; run: string; row: number };

export type CoverageCategory =
  "not_covered" | "ambiguous" | "outside_cell_lineage" | "internal_error";

export const coverageMessage = {
  not_covered: "lineageNotCovered",
  ambiguous: "lineageAmbiguous",
  outside_cell_lineage: "lineageOutsideCell",
  internal_error: "lineageInternalError",
} as const satisfies Record<CoverageCategory, TranslationKey>;

/** The SQL construct of the step that computed an explained cell (docs/LINEAGE.md). */
export type CellKind =
  | "source"
  | "python"
  | "partition_origin"
  | "projection"
  | "expression"
  | "filter"
  | "join"
  | "semi"
  | "anti"
  | "distinct"
  | "aggregate"
  | "window"
  | "union"
  | "intersect"
  | "except"
  | "pivot"
  | "unpivot";

export type Cell = {
  dataset: string;
  row: number;
  column: string;
  node?: string;
  port?: string;
  partition_context?: PartitionContext;
  origin?: Origin;
};
export type Input = Cell & { value: unknown; source?: boolean };
export type Query = Cell & {
  offset?: number;
  operand?: string;
  page_size?: number;
  group?: string;
  context?: boolean;
};
/** One distinct value counted by COUNT(DISTINCT ...); its `key` reads its contributions. */
export type DistinctGroup = { key: string; value: unknown; rows: number };
export type Operand = {
  id: string;
  formula: string;
  value: unknown;
  aggregate: boolean;
  /** A stable operation name: the DuckDB function written, `expression`, `column`… */
  operation: string;
  total: number;
  contributions: Input[];
  /** A COUNT(DISTINCT ...) lists its distinct values; `group_total` counts them. */
  groups?: DistinctGroup[];
  group_total?: number;
};
export type Explanation = Input & {
  value_length?: number;
  offset?: number;
  execution?: string;
  commit?: string;
  operands?: Operand[];
  first_inputs?: Input[];
  input_order?: { dataset: string; column: string }[];
  parents?: {
    dataset: string;
    node: string;
    port: string;
    run: string;
    count: number;
    columns: { name: string; type: string }[];
    rows: { row: number; values: unknown[] }[];
  }[];
  partition_groups?: { partition: PartitionEntry; run: string; rows: number }[];
  replay?: {
    node: string;
    partitions: NonNullable<PartitionLaunchOptions["partitions"]>;
  };
  variables?: Record<string, VariableValue>;
  environment?: string;
  /** Null when the explanation stopped before identifying the step. */
  kind?: CellKind | null;
  expression?: string;
  calculation?: {
    /** A stable operation name: the DuckDB function written, `expression`, `column`… */
    operation: string;
    formula: string;
    evaluated?: string;
    selection?: string[];
    selection_evaluated?: string[];
    /** The list element selected by each expansion, or its NULL padding position. */
    elements?: ({ path: number[] } | { padding: number })[];
    context_role?: "selection" | "draws";
    passthrough: boolean;
  };
  complete: boolean;
  warnings: string[];
  coverage_category?: CoverageCategory;
  total: number;
  page_size: number;
  contributions: Input[];
  context_total: number;
  context?: Input[];
  /**
   * A COUNT(DISTINCT ...) value lists its distinct values first, without contributions;
   * `group_total` counts them. Its contributions are read with a chosen `key`.
   */
  groups?: DistinctGroup[];
  group_total?: number;
  /** The distinct value whose contributions are paged. */
  group?: unknown;
};
/** A page of the whole input rows contributing to an explained value. */
export type ContributingRowsPage = {
  dataset: string;
  node: string;
  port: string;
  columns: Column[];
  count: number;
  filtered_count: number;
  rows: { id: number; values: Json[] }[];
};
/** What a node reads or writes, from its typed parameters. Credentials never appear. */
export type Resource = {
  connection?: unknown;
  file?: unknown;
  destination?: unknown;
  schema?: unknown;
  table?: unknown;
};
/** A resource on one line: its connection by name, then its file, schema or table. */
export const resourceText = (
  resource: Resource,
  connections: { id: string; name: string }[],
) =>
  Object.entries(resource)
    .map(([field, value]) => {
      if (value === null || value === undefined || value === "") return null;
      if (field === "connection")
        return connections.find((c) => c.id === value)?.name || String(value);
      return typeof value === "object" ? JSON.stringify(value) : String(value);
    })
    .filter(Boolean)
    .join(" · ");

export type TableLineage = {
  node: string;
  seeds: string[];
  nodes: Record<
    string,
    {
      id: string;
      source: boolean;
      export: boolean;
      resource: Resource;
      variables: { name: string; node?: string }[];
      error?: string;
    }
  >;
  edges: { source: string; target: string; variable?: string }[];
};
export type LineageTarget = {
  node: string;
  port?: string;
  column?: string;
  direction: "origin" | "impact";
  cell?: Cell;
};
export type ContributingRows = { query: Query; input: Input };
export type Entry = {
  id: string;
  query: Query;
  result: Explanation;
  children: { id: string; input: Input; deferred: boolean }[];
};
export type LineageGraph = {
  root: string;
  original: Explanation;
  entries: Entry[];
  /** False while steps are still being read: the entries then hold the path traced so far. */
  complete: boolean;
};
/** The evaluated selection of a cell, with each expanded element described. */
export const evaluatedSelection = (
  t: Translate,
  calculation: Explanation["calculation"],
) => [
  ...(calculation?.selection_evaluated || []),
  ...(calculation?.elements || []).map((e) =>
    "path" in e
      ? t("lineageListElement").replace(
          "{path}",
          e.path.map((i) => `[${i}]`).join(""),
        )
      : t("lineageNullPadding").replace("{position}", String(e.padding)),
  ),
];

export const cellId = (cell: Cell) =>
  JSON.stringify([cell.dataset, cell.row, cell.column]);
export const requestId = (query: Query) =>
  JSON.stringify([
    cellId(query),
    query.offset || 0,
    query.group,
    query.operand,
    query.page_size,
    !!query.context,
    query.partition_context,
  ]);

/**
 * Follow one row per input, keeping transport steps and loading long side branches on demand.
 * Each step is reported as soon as it is read, so that a long path shows as it is traced.
 */
export async function buildLineageGraph(
  cell: Cell,
  choices: Record<string, Input>,
  opened: Set<string>,
  read: (query: Query) => Promise<Explanation>,
  tables: TableLineage,
  onStep?: (graph: LineageGraph) => void,
): Promise<LineageGraph> {
  const entries = new Map<string, Entry>();
  const depth = (node: string, seen = new Set<string>()): number => {
    if (seen.has(node)) return 0;
    if (seen.size >= 3) return 1;
    const next = new Set([...seen, node]);
    return (
      1 +
      Math.max(
        0,
        ...tables.edges
          .filter((e) => e.target === node && !e.variable)
          .map((e) => depth(e.source, next)),
      )
    );
  };
  const original = await read(cell);
  const root = cellId(original);
  const visit = async (input: Input, ancestors: Set<string>): Promise<void> => {
    const id = cellId(input);
    if (ancestors.has(id)) throw new Error("Circular lineage reference");
    if (entries.has(id)) return;
    const query: Query = {
      dataset: input.dataset,
      row: input.row,
      column: input.column,
      partition_context: input.partition_context,
    };
    const result: Explanation = input.source
      ? {
          ...input,
          kind: "source",
          complete: true,
          warnings: [],
          total: 0,
          contributions: [],
          context_total: 0,
          page_size: 5,
        }
      : await read(query);
    const entry: Entry = { id, query, result, children: [] };
    if (
      result.complete &&
      result.kind !== "source" &&
      result.kind !== "python"
    ) {
      // Scalar operands identify the selected row; a window's other rows are explored on click.
      const operands = result.operands;
      const scalar =
        operands?.filter((p) => !p.aggregate).flatMap((p) => p.contributions) ||
        [];
      const firstGroup = result.groups?.[0];
      const contributions =
        firstGroup && !choices[id]
          ? (await read({ ...query, group: firstGroup.key })).contributions
          : result.contributions;
      const inputs = choices[id]
        ? [choices[id]]
        : scalar.length
          ? scalar
          : operands?.[0]?.contributions ||
            (firstGroup ? contributions : result.first_inputs || contributions);
      const groups = new Map<string, Input>();
      const ordered = [...inputs].sort((a, b) => {
        const order = (item: Input) =>
          result.input_order?.findIndex(
            (c) => c.dataset === item.dataset && c.column === item.column,
          ) ?? 0;
        return order(a) - order(b);
      });
      for (const item of ordered) {
        const key = JSON.stringify([item.dataset, item.column]);
        if (!groups.has(key)) groups.set(key, item);
      }
      entry.children = [...groups.values()].map((item, index) => {
        const child = cellId(item);
        return {
          id: child,
          input: item,
          deferred:
            index > 0 &&
            !item.source &&
            depth(item.node || "") > 3 &&
            !opened.has(child),
        };
      });
    }
    // A reported step is complete: its inputs are known before they are traced in turn.
    entries.set(id, entry);
    onStep?.({
      root,
      original,
      entries: [...entries.values()],
      complete: false,
    });
    for (const child of entry.children)
      if (!child.deferred)
        await visit(child.input, new Set([...ancestors, id]));
  };
  await visit(original, new Set());
  return { root, original, entries: [...entries.values()], complete: true };
}

export function readLineageTarget(
  params: URLSearchParams,
): LineageTarget | null {
  const node = params.get("lineage");
  if (!node) return null;
  const dataset = params.get("dataset"),
    column = params.get("column"),
    row = Number(params.get("row"));
  let partition_context: Cell["partition_context"];
  try {
    partition_context =
      JSON.parse(params.get("partition") || "null") || undefined;
  } catch {
    /* Ignore malformed optional context. */
  }
  const cell =
    dataset &&
    column &&
    params.has("row") &&
    Number.isSafeInteger(row) &&
    row >= 0
      ? {
          dataset,
          column,
          row,
          node,
          port: params.get("output") || undefined,
          partition_context,
        }
      : undefined;
  return {
    node,
    port: params.get("output") || undefined,
    column: !cell ? column || undefined : undefined,
    direction: params.get("direction") === "impact" ? "impact" : "origin",
    cell,
  };
}

export function writeLineageTarget(
  params: URLSearchParams,
  target: LineageTarget | null,
) {
  const next = new URLSearchParams(params);
  for (const key of [
    "lineage",
    "output",
    "direction",
    "dataset",
    "column",
    "row",
    "partition",
  ])
    next.delete(key);
  if (target) {
    next.set("lineage", target.node);
    next.set("node", target.node);
    if (target.port) next.set("output", target.port);
    if (target.column) next.set("column", target.column);
    if (target.direction === "impact") next.set("direction", "impact");
    if (target.cell) {
      next.set("dataset", target.cell.dataset);
      next.set("column", target.cell.column);
      next.set("row", String(target.cell.row));
      if (target.cell.partition_context)
        next.set("partition", JSON.stringify(target.cell.partition_context));
    }
  }
  return next;
}
