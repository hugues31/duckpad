import type { Translate } from "./i18n";
import { detachNode, nodeCode, nodeGraph, setNodeCode } from "./nodeCode";
import type { Bundle, Json } from "./types";
import { unknownFields } from "./unknownFields";
import { fill } from "./variables";

// The limits of MAX_SAMPLE_ROWS, MAX_SEED and MAX_FILTER_LENGTH in
// src/duckpad/views.py, which refuses views beyond them.
/** Samples show at most this many rows, like a preview page. */
export const MAX_SAMPLE_ROWS = 10_000;
/** Random samples take a seed in [0, MAX_SEED). */
export const MAX_SEED = 2 ** 31;
export const MAX_FILTER_LENGTH = 4_000;
export type SortDirection = "asc" | "desc";

/**
 * Which retained rows the results panel shows. A sample never changes what
 * runs compute: it only filters, sorts and limits the displayed rows.
 */
export interface Sample {
  method: "first" | "random";
  /** The number of rows, or all matching rows when absent. */
  rows?: number;
  seed?: number;
  /** A SQL condition on the dataset's columns, written without WHERE. */
  filter?: string;
  order?: [string, SortDirection][];
}

/** A sample shared with the project in views.json. */
export interface View extends Sample {
  name: string;
}

export const ALL_ROWS: Sample = { method: "first" };

/** The sample without its default settings, as stored and compared. */
export function normalizedSample(sample: Sample): Sample {
  const result: Sample = { method: sample.method };
  if (sample.rows) result.rows = sample.rows;
  if (sample.method === "random") result.seed = sample.seed ?? 0;
  if (sample.filter?.trim()) result.filter = sample.filter.trim();
  if (sample.order?.length) result.order = sample.order;
  return result;
}

/** Why views.json and the preview would refuse a sample, as messages. */
export function sampleProblems(sample: Sample, t: Translate) {
  const { rows, seed = 0 } = sample;
  const length = sample.filter?.trim().length ?? 0;
  return [
    // No rows, or 0, shows every matching row.
    !!rows &&
      !(Number.isInteger(rows) && rows >= 1 && rows <= MAX_SAMPLE_ROWS) &&
      fill(t("sampleRowsInvalid"), { max: MAX_SAMPLE_ROWS.toLocaleString() }),
    sample.method === "random" &&
      !(Number.isInteger(seed) && seed >= 0 && seed < MAX_SEED) &&
      fill(t("sampleSeedInvalid"), { max: (MAX_SEED - 1).toLocaleString() }),
    length > MAX_FILTER_LENGTH &&
      fill(t("sampleFilterTooLong"), {
        max: MAX_FILTER_LENGTH.toLocaleString(),
        count: length.toLocaleString(),
      }),
  ].filter((problem): problem is string => !!problem);
}

export const sameSample = (a: Sample, b: Sample) =>
  JSON.stringify(normalizedSample(a)) === JSON.stringify(normalizedSample(b));

/** The query parameters of the preview API for a sample. */
export function sampleQuery(sample: Sample) {
  return {
    method: sample.method,
    rows: sample.rows,
    seed: sample.method === "random" ? (sample.seed ?? 0) : undefined,
    filter: sample.filter?.trim() || undefined,
    order: sample.order?.length ? JSON.stringify(sample.order) : undefined,
  };
}

/** Whether another dataset has the columns needed to carry this sample safely. */
export function sampleFits(
  sample: Sample,
  columns: string[],
  sourceColumns?: string[],
) {
  // SQL filters can reference any source column. Without parsing SQL in the UI,
  // carry them only when the destination retains the complete source schema.
  const keepsFilter =
    !sample.filter?.trim() ||
    (!!sourceColumns &&
      sourceColumns.every((column) => columns.includes(column)));
  return (
    keepsFilter &&
    (sample.order || []).every(([column]) => columns.includes(column))
  );
}

const VARIABLE = /{{\s*var\.\w+\s*}}/;

/** Whether a filter uses project variables, which node code cannot reference. */
export const usesVariables = (filter: string) => VARIABLE.test(filter);

/**
 * The SQL of a sample, written with the `{{ port }}` reference of node code
 * rather than internal table names.
 */
export function sampleSql(port: string, sample: Sample) {
  const random = sample.method === "random" && !!sample.rows;
  const select = [`SELECT * FROM {{ ${port} }}`];
  const filter = sample.filter?.trim();
  if (filter) select.push(`WHERE ${filter}`);
  // DuckDB samples the FROM relation before applying WHERE in the same SELECT.
  const lines =
    random && filter
      ? ["SELECT * FROM (", ...select.map((line) => `  ${line}`), ")"]
      : select;
  if (random)
    lines.push(
      `USING SAMPLE reservoir(${sample.rows} ROWS) REPEATABLE (${sample.seed ?? 0})`,
    );
  const order = (sample.order || [])
    .map(
      ([column, direction]) =>
        `${quoteIdentifier(column)} ${direction.toUpperCase()}`,
    )
    .join(", ");
  if (order) lines.push(`ORDER BY ${order}`);
  if (sample.rows && !random) lines.push(`LIMIT ${sample.rows}`);
  return lines.join("\n") + ";";
}

// DuckDB keywords that a column reference must quote: duckdb_keywords() of the
// "reserved" and "type_function" categories.
export const RESERVED_KEYWORDS = new Set(
  (
    "all analyse analyze and anti any array as asc asof asymmetric at " +
    "authorization binary both by case cast check collate collation column " +
    "concurrently constraint create cross default deferrable desc describe " +
    "distinct do else end except false fetch for foreign freeze from full " +
    "glob group having ilike in initially inner intersect into is isnull join " +
    "lambda lateral leading left like limit natural not notnull null offset " +
    "on only or order outer overlaps pivot pivot_longer pivot_wider placing " +
    "positional primary qualify references returning right select semi show " +
    "similar some summarize symmetric table tablesample then to trailing true " +
    "union unique unpack unpivot using variadic verbose when where window with"
  ).split(" "),
);

/** A DuckDB identifier, quoted only when it needs to be. */
export function quoteIdentifier(name: string) {
  return /^[A-Za-z_][A-Za-z0-9_]*$/.test(name) &&
    !RESERVED_KEYWORDS.has(name.toLowerCase())
    ? name
    : `"${name.replaceAll('"', '""')}"`;
}

/** The `-- @test` block that turns a filter into a data test of an output. */
export function testBlock(
  name: string,
  severity: "warning" | "error",
  port: string,
  filter: string,
) {
  return `-- @test ${name}: ${severity}\nSELECT * FROM {{ ${port} }} WHERE ${filter.trim()};\n`;
}

/** Append a block to node code, separated by a blank line. */
export function appendBlock(code: string, block: string) {
  const trimmed = code.replace(/\s+$/, "");
  return trimmed ? `${trimmed}\n\n${block}` : block;
}

/** The source of a named `-- @test` block in node code, up to the next block. */
export function testSource(code: string, name: string) {
  const lines = code.split("\n");
  const start = lines.findIndex((line) =>
    new RegExp(`^\\s*--\\s*@test\\s+${name}\\b`).test(line),
  );
  if (start < 0) return null;
  let end = start + 1;
  while (
    end < lines.length &&
    !/^\s*--\s*@(test|message|output)\b/.test(lines[end])
  )
    end++;
  return lines.slice(start, end).join("\n").trim();
}

/** The line of Python node code that declares a `self.check`, as written. */
export function pythonCheckSource(code: string, name: string) {
  const calls = [`self.check("${name}"`, `self.check('${name}'`];
  return (
    code
      .split("\n")
      .find((line) => calls.some((call) => line.includes(call)))
      ?.trim() ?? null
  );
}

export const TEST_NAME = /^[A-Za-z_][A-Za-z0-9_]*$/;

/** A test name derived from a filter, such as `amount_above_300`. */
export function suggestedTestName(filter: string) {
  const words = filter
    .toLowerCase()
    .replace(/'[^']*'/g, " ")
    .replace(/>=?/g, " above ")
    .replace(/<=?/g, " below ")
    .split(/[^a-z0-9]+/)
    .filter(
      (word) => word && !["and", "or", "not", "is", "null"].includes(word),
    )
    .slice(0, 4);
  const name = words.join("_").replace(/^[0-9_]+/, "");
  return name || "custom_check";
}

/** Personal samples are remembered in this browser, per user, node and output. */
const STORAGE_PREFIX = "duckpad-sample:";

export function sampleKey(
  user: string,
  project: string,
  node: string,
  port: string,
) {
  return `${STORAGE_PREFIX}${JSON.stringify([user, project, node, port])}`;
}

export function loadSample(key: string): { sample: Sample; view?: string } {
  try {
    const saved = JSON.parse(localStorage.getItem(key) || "null");
    if (
      saved &&
      (saved.sample?.method === "first" || saved.sample?.method === "random")
    )
      return saved;
  } catch {
    // An unreadable entry falls back to all rows.
  }
  return { sample: ALL_ROWS };
}

export function storeSample(key: string, sample: Sample, view?: string) {
  if (sameSample(sample, ALL_ROWS) && !view) localStorage.removeItem(key);
  else
    localStorage.setItem(
      key,
      JSON.stringify({ sample: normalizedSample(sample), view }),
    );
}

/** The views of `views.json` saved for one node output, when the file is valid. */
export function outputViews(
  views: Record<string, Json> | string | null | undefined,
  key: string,
): View[] {
  if (!views || typeof views !== "object") return [];
  const list = views[key];
  return Array.isArray(list)
    ? (
        list.filter(
          (view) =>
            !!view &&
            typeof view === "object" &&
            !Array.isArray(view) &&
            typeof view.name === "string",
        ) as unknown as View[]
      ).map((view) => ({
        ...view,
        method: view.method === "random" ? "random" : "first",
      }))
    : [];
}

/** The fields of a view in views.json, as `views.py` knows them. */
const VIEW_FIELDS = ["name", "rows", "method", "seed", "filter", "order"];

/** A view as views.json stores it. */
export function storedView(name: string, sample: Sample): Json {
  return { name, ...normalizedSample(sample) } as unknown as Json;
}

/** Save or replace one named view without changing the other outputs. */
export function saveView(
  bundle: Bundle,
  key: string,
  name: string,
  sample: Sample,
  t: Translate,
) {
  if (typeof bundle.views === "string") throw new Error(t("invalidViewsFile"));
  const all = (bundle.views ||= {}) as Record<string, Json>;
  const views = outputViews(all, key);
  const previous = views.find((view) => view.name === name);
  all[key] = [
    ...views.filter((view) => view.name !== name),
    {
      ...unknownFields(previous, VIEW_FIELDS),
      ...(storedView(name, sample) as Record<string, Json>),
    },
  ] as unknown as Json;
}
export function deleteView(bundle: Bundle, key: string, name: string) {
  if (!bundle.views || typeof bundle.views === "string") return;
  const all = bundle.views;
  const remaining = outputViews(all, key).filter((view) => view.name !== name);
  if (remaining.length) all[key] = remaining as unknown as Json;
  else delete all[key];
  if (!Object.keys(all).length) bundle.views = null;
}
/** Append a data test to owned or shared code, optionally detaching the node first. */
export function appendTest(
  bundle: Bundle,
  id: string,
  parent: string | undefined,
  block: string,
  detach: boolean,
  t: Translate,
) {
  const current = nodeGraph(bundle, parent).nodes.find(
    (node) => node.id === id,
  );
  if (!current) throw new Error(t("nodeRemoved"));
  if (current.language === "python") throw new Error(t("pythonTestHint"));
  if (current.template && detach) detachNode(bundle, current, parent);
  setNodeCode(
    bundle,
    current,
    appendBlock(nodeCode(bundle, current, parent), block),
    parent,
  );
}
