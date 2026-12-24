import { resolveNodePath } from "./graph";
import type { Translate } from "./i18n";
import type { NodeName } from "./nodeNames";
import type { QuestionState, SavedQuestion } from "./questions";
import type { Bundle, Column, ComponentDefinition, Json } from "./types";
import { unknownFields } from "./unknownFields";

// The limits of src/duckpad/semantics.py, which refuses definitions beyond them.
export const MAX_NAME_LENGTH = 100;
export const MAX_FORMULA_LENGTH = 2_000;
export const MAX_TEXT_LENGTH = 4_000;
export const SEMANTICS_FILE = "semantics.json";

/** An aggregate formula with a name, which people and agents ask for. */
export interface Measure {
  name: string;
  formula: string;
  description?: string;
  /** `number`, `percent` or the code of a currency such as `EUR`. */
  format?: string;
  synonyms?: string[];
}

/** How rows of a dataset find the one row of another that describes them. */
export interface Relationship {
  name: string;
  dataset: string;
  /** The columns of this dataset, each with the one it equals in the other. */
  columns: Record<string, string>;
}

/** What semantics.json holds for one output. */
export interface Semantics {
  measures: Measure[];
  relationships: Relationship[];
  grain: string[];
  date: string;
  synonyms: string[];
  notes: string;
  /** The keys of the suggestions someone dismissed. */
  dismissed: string[];
  questions: SavedQuestion[];
}

/** The definitions of a dataset as the catalog sends them to an account. */
export interface PublishedSemantics {
  measures: Required<Measure>[];
  relationships: (Relationship & { dataset_name: string })[];
  grain: string[];
  date: string;
  synonyms: string[];
  notes: string;
}

export interface SuggestedMeasure extends Measure {
  key: string;
  /** The node that computes it, unless it counts the rows of a relationship. */
  node?: string;
  node_name?: NodeName;
  /** The relationship whose column it counts. */
  relationship?: string;
  column?: string;
}
export interface SuggestedRelationship {
  key: string;
  dataset: string;
  dataset_name: string;
  columns: Record<string, string>;
  node: string;
  node_name: NodeName;
}
/** Columns that a test of the output proves unique together. */
export interface TestedKey {
  columns: string[];
  test: string;
  passed: boolean;
}
export interface SemanticsProblem {
  /** What is wrong with a question shows with its state. */
  kind: "measure" | "relationship" | "grain" | "date" | "question";
  name: string;
  column: string | null;
  reason:
    | "missing"
    | "excluded"
    | "formula"
    | "dataset"
    | "target"
    | "measure_changed"
    | "measure_missing";
  text: string;
}

/** What the Semantics tab needs besides the project files. */
export interface SemanticsContext {
  /** The dataset, with the time of the copy readers get. */
  dataset: { id: string; name: string; updated: string | null };
  /** Whether this branch is the published one. */
  main: boolean;
  columns: Column[];
  /** The columns that readers do not get until someone shows them, by measure reading them. */
  waiting: Record<string, string[]>;
  problems: SemanticsProblem[];
  /** What the last check of each verified question found. */
  questions: { question: string; state: QuestionState; measure: string }[];
  suggestions: {
    measures: SuggestedMeasure[];
    relationships: SuggestedRelationship[];
    grain: ({ key: string } & TestedKey) | null;
  };
  /** The nodes that compute declared measures in the same way. */
  computed: { node: string; node_name: NodeName; measures: string[] }[];
  /** The node that joins both datasets like a relationship, by its name. */
  joined: Record<string, { node: string; node_name: NodeName }>;
  tested: TestedKey | null;
}

/** What a formula reads and gives, and its value on the copy when asked for. */
export interface MeasureCheck {
  columns: string[];
  type: string | null;
  /** The columns among them that readers do not get until someone shows them. */
  new: string[];
  value?: Json;
  rows?: number;
  updated?: string;
}
export interface RelationshipCheck {
  rows: number;
  matched: number;
  updated: string;
}

const isRecord = (value: unknown): value is Record<string, Json> =>
  !!value && typeof value === "object" && !Array.isArray(value);
const texts = (value: unknown) =>
  Array.isArray(value)
    ? value.filter((item): item is string => typeof item === "string")
    : [];
const text = (value: unknown) => (typeof value === "string" ? value : "");

/** The keys that can define an output, from its own to the inner node of its component. */
function outputKeys(bundle: Bundle, node: string, port: string) {
  const keys = [`${node}:${port}`];
  const seen = new Set<string>();
  let current = resolveNodePath(bundle, node)?.node;
  while (current?.component && !seen.has(current.component)) {
    seen.add(current.component);
    const definition: ComponentDefinition | undefined =
      bundle.components[current.component];
    const inner = definition?.outputs?.[port];
    if (!inner) break;
    node += "::" + inner.node;
    port = inner.port;
    keys.push(`${node}:${port}`);
    current = definition.nodes.find((item) => item.id === inner.node);
  }
  return keys;
}

/**
 * The definitions of an output with the key that holds them, or its own key
 * when nothing defines it. Entries that the server would refuse are skipped.
 */
export function outputSemantics(
  bundle: Bundle | null | undefined,
  { node, port }: { node: string; port: string },
): { key: string; semantics: Semantics } {
  const entries = bundle && isRecord(bundle.semantics) ? bundle.semantics : {};
  const key =
    (bundle &&
      outputKeys(bundle, node, port).find((item) =>
        Object.hasOwn(entries, item),
      )) ||
    `${node}:${port}`;
  return { key, semantics: readSemantics(entries[key]) };
}

function readSemantics(value: Json | undefined): Semantics {
  const entry = isRecord(value) ? value : {};
  const named = (section: string) =>
    Array.isArray(entry[section])
      ? entry[section].filter(isRecord).filter((item) => text(item.name))
      : [];
  return {
    measures: named("measures").filter((item) =>
      text(item.formula),
    ) as unknown as Measure[],
    relationships: named("relationships").filter(
      (item) => text(item.dataset) && isRecord(item.columns),
    ) as unknown as Relationship[],
    grain: texts(entry.grain),
    date: text(entry.date),
    synonyms: texts(entry.synonyms),
    notes: text(entry.notes),
    dismissed: texts(entry.dismissed),
    questions: (Array.isArray(entry.questions) ? entry.questions : [])
      .filter(isRecord)
      .filter(
        (item) => text(item.question) && isRecord(item.query),
      ) as unknown as SavedQuestion[],
  };
}

const FIELDS = [
  "measures",
  "relationships",
  "grain",
  "date",
  "synonyms",
  "notes",
  "dismissed",
  "questions",
];

/** Change the definitions of an output, keeping what this release does not know. */
export function editSemantics(
  bundle: Bundle,
  key: string,
  change: (semantics: Semantics) => void,
) {
  if (typeof bundle.semantics === "string")
    // The server refuses to save over a file it cannot read: say why at once.
    throw new Error(`${SEMANTICS_FILE} is not valid JSON`);
  const all = (bundle.semantics ??= {}) as Record<string, Json>;
  const semantics = structuredClone(readSemantics(all[key]));
  change(semantics);
  const written = Object.fromEntries(
    Object.entries(semantics).filter(([, value]) => value.length),
  );
  const entry = { ...unknownFields(all[key], FIELDS), ...written };
  if (Object.keys(entry).length) all[key] = entry as unknown as Json;
  else delete all[key];
  if (!Object.keys(all).length) bundle.semantics = null;
}

/** A definition without its empty fields, keeping the fields of `previous` it does not know. */
export const storedMeasure = (
  { name, formula, description, format, synonyms }: Measure,
  previous?: Measure,
): Measure => ({
  ...unknownFields(previous, [
    "name",
    "formula",
    "description",
    "format",
    "synonyms",
  ]),
  name: name.trim(),
  formula: formula.trim(),
  ...(description?.trim() && { description: description.trim() }),
  ...(format && format !== "number" && { format }),
  ...(synonyms?.length && { synonyms }),
});

export const storedRelationship = (
  { name, dataset, columns }: Relationship,
  previous?: Relationship,
): Relationship => ({
  ...unknownFields(previous, ["name", "dataset", "columns"]),
  name: name.trim(),
  dataset,
  columns,
});

/** Put a definition where `previous` was, or after the others. */
export const withDefinition = <T extends { name: string }>(
  list: readonly T[],
  item: T,
  previous?: string,
) =>
  list.some(({ name }) => name === previous)
    ? list.map((other) => (other.name === previous ? item : other))
    : [...list, item];

const NAME = /^[A-Za-z_][A-Za-z0-9_]*$/;

/** Whether SQL can use a name as is, and no other definition has it whatever its case. */
export const nameProblem = (
  name: string,
  others: readonly { name: string }[],
) =>
  !NAME.test(name) || name.length > MAX_NAME_LENGTH
    ? "semanticsNameInvalid"
    : others.some((item) => item.name.toLowerCase() === name.toLowerCase())
      ? "semanticsNameTaken"
      : null;

/** A name for a relationship to a dataset that no other one uses. */
export function relationshipName(
  dataset: string,
  others: readonly { name: string }[],
) {
  const taken = new Set(others.map(({ name }) => name.toLowerCase()));
  for (let index = 1; ; index++) {
    const name = index === 1 ? dataset : `${dataset}_${index}`;
    if (!taken.has(name.toLowerCase())) return name;
  }
}

/** The name of a format, in the interface language. */
export const formatLabel = (format: string | undefined, t: Translate) =>
  !format || format === "number"
    ? t("formatNumber")
    : format === "percent"
      ? t("formatPercent")
      : format;

export const isCurrency = (format: string) => /^[A-Z]{3}$/.test(format);

/** A value as its measure formats it; one that is not a number stays as it is. */
export function formatMeasure(value: Json, format: string, language: string) {
  if (value === null) return "—";
  const number = typeof value === "string" ? Number(value) : value;
  if (typeof number !== "number" || !Number.isFinite(number) || value === "")
    return typeof value === "string" ? value : JSON.stringify(value);
  const options: Intl.NumberFormatOptions =
    format === "percent"
      ? { style: "percent", maximumFractionDigits: 2 }
      : isCurrency(format)
        ? { style: "currency", currency: format }
        : { maximumFractionDigits: 4 };
  return new Intl.NumberFormat(language, options).format(number);
}

const TEMPORAL = /^(DATE|TIMESTAMP)/i;
export const isTemporal = ({ type }: Column) => TEMPORAL.test(type);

/** Whether a passed test proves that no two rows share these columns. */
export const provesUnique = (
  tested: TestedKey | null,
  columns: readonly string[],
) =>
  !!tested?.passed &&
  columns.length > 0 &&
  tested.columns.every((name) => columns.includes(name));
