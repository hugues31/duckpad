import type { Translate } from "./i18n";
import { displayNodeName } from "./nodeNames";
import { baseType, typeOptions } from "./parameterType";
import type {
  Bundle,
  Json,
  Snapshot,
  VariableSummary,
  VariableUsage,
  VariableValue,
} from "./types";

/** The file that declares the project variables of a branch. */
export const VARIABLES_FILE = "variables.json";
/** Variable names: lowercase letters, digits and underscores, starting with a letter. */
const VARIABLE_NAME = /^[a-z][a-z0-9_]*$/;
/** The types a variable can declare; `choice` takes its options in parentheses. */
export const VARIABLE_TYPES = [
  "text",
  "number",
  "boolean",
  "date",
  "choice",
  "identifier",
  "list<text>",
  "list<number>",
] as const;
const SECRET_HINTS = [
  "password",
  "passwd",
  "secret",
  "token",
  "apikey",
  "api_key",
  "credential",
  "private_key",
];
// Parameter types each variable type binds to, as the engine checks them.
const BINDABLE: Record<string, string[]> = {
  text: ["text", "file", "destination"],
  number: ["number"],
  boolean: ["boolean"],
  date: ["date"],
  identifier: ["identifier", "column"],
  choice: ["text"],
};

/** A declaration as stored in variables.json. */
export type Declaration = {
  from?: { node: string; port?: string; column: string };
  type: string;
  description?: string;
  default?: Json;
  environments?: Record<string, Json>;
};

/** The variable named by a parameter value such as `{"$var": "order_status"}`. */
export function variableReference(value: unknown): string | null {
  if (
    value === null ||
    typeof value !== "object" ||
    Array.isArray(value) ||
    Object.keys(value).length !== 1
  )
    return null;
  const name = (value as Record<string, unknown>).$var;
  return typeof name === "string" ? name : null;
}

export const bindTo = (name: string) => ({ $var: name });

/** Whether a variable type can be bound to a parameter type. */
export function compatible(variableType: string, parameterType: string) {
  const kind = baseType(variableType);
  const target = baseType(parameterType);
  if (kind === "list")
    return parameterType.replace(/\s+/g, "") === variableType;
  if (BINDABLE[kind]?.includes(target)) return true;
  if (kind === "choice" && (target === "choice" || target === "keyword")) {
    const offered = typeOptions(parameterType);
    return (
      (target === "choice" && !offered.length) ||
      typeOptions(variableType).every((option) => offered.includes(option))
    );
  }
  return false;
}

/** The variable type that holds a parameter's value, or null when the parameter cannot be bound. */
export function variableTypeFor(parameterType: string): string | null {
  const type = parameterType.trim();
  const target = baseType(type);
  if (["text", "file", "destination"].includes(target)) return "text";
  if (["number", "boolean", "date"].includes(target)) return target;
  if (["identifier", "column"].includes(target)) return "identifier";
  const list = type.replace(/\s+/g, "");
  if (list === "list<text>" || list === "list<number>") return list;
  if ((target === "choice" || target === "keyword") && typeOptions(type).length)
    return `choice(${typeOptions(type).join("|")})`;
  return null;
}

const isDate = (value: unknown) =>
  typeof value === "string" &&
  /^\d{4}-\d{2}-\d{2}$/.test(value) &&
  !Number.isNaN(Date.parse(value)) &&
  new Date(value).toISOString().startsWith(value);

/** Whether a value matches a variable type. */
export function validValue(type: string, value: unknown): boolean {
  const kind = baseType(type);
  if (kind === "text") return typeof value === "string";
  if (kind === "identifier")
    return typeof value === "string" && value.trim() !== "";
  if (kind === "number")
    return typeof value === "number" && Number.isFinite(value);
  if (kind === "boolean") return typeof value === "boolean";
  if (kind === "date") return isDate(value);
  if (kind === "choice")
    return typeof value === "string" && typeOptions(type).includes(value);
  const item = type === "list<text>" ? "text" : "number";
  return Array.isArray(value) && value.every((x) => validValue(item, x));
}

/** A starting value of a type, for an environment that stops using the default. */
export function initialValue(type: string): Json | undefined {
  const kind = baseType(type);
  if (kind === "number") return 0;
  if (kind === "boolean") return false;
  if (kind === "date") return new Date().toISOString().slice(0, 10);
  if (kind === "choice") return typeOptions(type)[0];
  if (kind === "list") return [];
  return "";
}

/** A value as the interface shows it. */
export function formatVariableValue(value: unknown): string {
  if (value === undefined) return "—";
  if (Array.isArray(value)) return value.map(formatVariableValue).join(", ");
  return typeof value === "string" ? value : JSON.stringify(value);
}

export const sameValue = (a: unknown, b: unknown) =>
  JSON.stringify(a) === JSON.stringify(b);

/** A declaration's value in an environment: its value there, otherwise its default. */
export function resolveValue(
  declaration: Declaration | undefined,
  environment: string,
): VariableValue {
  if (!declaration || declaration.from) return {};
  if (declaration.environments && environment in declaration.environments)
    return {
      value: declaration.environments[environment],
      source: "environment",
    };
  return "default" in declaration
    ? { value: declaration.default, source: "default" }
    : {};
}

/** Whether a name looks like a credential, which belongs to a connection instead. */
export const looksSecret = (name: string) =>
  SECRET_HINTS.some((hint) => name.includes(hint));

/** The declarations of a bundle, or null when variables.json cannot be read. */
export function declarations(
  bundle: Bundle | null,
): Record<string, Declaration> | null {
  const value = bundle?.variables;
  if (value === undefined || value === null) return {};
  return typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, Declaration>)
    : null;
}

/** The summary of a declared variable, if the snapshot has one. */
export const variableSummary = (
  snapshot: Snapshot,
  name: string,
): VariableSummary | undefined => {
  const declared = snapshot.variables?.declarations;
  return declared && Object.hasOwn(declared, name) ? declared[name] : undefined;
};

/**
 * The node parameters among a variable's usages. Shared view filters only change which
 * retained rows are shown, so they never make a result stale.
 */
export const parameterUsages = (usages: VariableUsage[]) =>
  usages.filter((usage) => usage.view === undefined);

/** What a usage reads in the variable: its parameter, or the shared view filtering with it. */
export const usageDetail = (usage: VariableUsage, t: Translate) =>
  usage.view === undefined
    ? usage.param || ""
    : fill(t("variableViewUsage"), { view: usage.view });

/** "Node (parameter)" or "Node (view Name)", for lists of usages. */
export const usageText = (usage: VariableUsage, t: Translate) =>
  `${displayNodeName(usage.name, usage.label, t)} (${usageDetail(usage, t)})`;

/** Root flow nodes downstream of the given ones, excluding them. */
export function descendants(bundle: Bundle, nodes: string[]) {
  const found = new Set<string>();
  const queue = [...nodes];
  while (queue.length) {
    const node = queue.shift()!;
    for (const edge of bundle.flow.edges)
      if (
        edge.source === node &&
        !nodes.includes(edge.target) &&
        !found.has(edge.target)
      ) {
        found.add(edge.target);
        queue.push(edge.target);
      }
  }
  return found;
}

/** Whether two value sources read the same cell; an omitted port matches any. */
const sameSource = (a: Declaration["from"], b: Declaration["from"]) =>
  !a || !b
    ? a === b
    : a.node === b.node &&
      a.column === b.column &&
      (!a.port || !b.port || a.port === b.port);

/** The environments in which a declaration change gives a different value. */
export const changedEnvironments = (
  before: Declaration | undefined,
  after: Declaration,
  environments: string[],
) =>
  environments.filter(
    (environment) =>
      !sameSource(before?.from, after.from) ||
      // A computed value is retained for its declared type only.
      (!!after.from && before?.type !== after.type) ||
      !sameValue(
        resolveValue(before, environment).value,
        resolveValue(after, environment).value,
      ),
  );

/** Replace `{name}` placeholders of a translated text. */
export const fill = (text: string, values: Record<string, string | number>) =>
  text.replace(/\{(\w+)\}/g, (match, key: string) =>
    key in values ? String(values[key]) : match,
  );

/** A merge path inside variables.json, named after its variable and field, else null. */
export function conflictLabel(path: string, t: Translate) {
  const prefix = VARIABLES_FILE + "/";
  if (!path.startsWith(prefix)) return null;
  const [name, field, environment] = path
    .slice(prefix.length)
    .split("/")
    .map((part) => part.replaceAll("~1", "/").replaceAll("~0", "~"));
  const detail =
    field === "environments" && environment
      ? fill(t("environmentValue"), { environment })
      : field === "default"
        ? t("defaultValue")
        : field === "description"
          ? t("variableDescription")
          : field === "type"
            ? t("variableType")
            : field;
  return `${t("variable")} ${name}${detail ? ` · ${detail}` : ""}`;
}

/** Variable types an expression can reference, each bound as a typed DuckDB parameter. */
const EXPRESSION_TYPES = ["text", "number", "boolean", "date", "choice"];
export const usableInExpressions = (type: string) =>
  EXPRESSION_TYPES.includes(baseType(type));

/** How an expression references a variable. */
export const expressionReference = (name: string) => `{{ var.${name} }}`;

/** Variable names referenced as `{{ var.name }}` in an expression, each once, in order. */
export function referencedVariables(text: string): string[] {
  const names = [...text.matchAll(/\{\{\s*var\.(\w+)\s*\}\}/g)].map(
    (match) => match[1],
  );
  return [...new Set(names)];
}

/** The reference being typed just before the caret, such as `{{ var.thr`, or null. */
export function partialReference(before: string) {
  const match = /\{\{\s*var\.(\w*)$/.exec(before);
  return match ? { start: match.index, prefix: match[1] } : null;
}

/**
 * Complete the reference typed before the caret with a variable name, replacing
 * the rest of a name and closing braces already written after the caret.
 */
export function completeReference(text: string, caret: number, name: string) {
  const partial = partialReference(text.slice(0, caret));
  if (!partial) return null;
  const after = text.slice(caret);
  const rest = /^\w*(\s*\}\})?/.exec(after)![0];
  const inserted = expressionReference(name);
  return {
    text: text.slice(0, partial.start) + inserted + after.slice(rest.length),
    caret: partial.start + inserted.length,
  };
}

/** Localized meaning of a stable computed-value diagnostic code. */
export function computedDiagnostic(
  code: string | undefined,
  t: Translate,
): string {
  switch (code) {
    case "value_not_calculated":
      return t("valueNotCalculated");
    case "invalid_value_source":
      return t("invalidValueSource");
    case "value_cardinality":
      return t("valueCardinality");
    case "value_null":
      return t("valueNull");
    case "value_type":
      return t("valueTypeMismatch");
    case "value_dependency_cycle":
      return t("valueDependencyCycle");
    case "value_chain":
      return t("valueChain");
    case "value_source_failed":
      return t("valueSourceFailed");
    default:
      return "";
  }
}

/** Naming and value validation shared by declaration editors and quick creation. */
export function variableNameError(name: string, taken: string[], t: Translate) {
  return !VARIABLE_NAME.test(name)
    ? t("invalidVariableName")
    : taken.includes(name)
      ? t("variableExists")
      : "";
}

/**
 * Whether a value holds an integer beyond ±(2^53 − 1). JavaScript numbers round
 * those (9007199254740993 reads as 9007199254740992), so the interface cannot
 * enter them exactly.
 */
export const hasUnsafeInteger = (value: unknown) =>
  unsafeIntegers(value).length > 0;

const unsafeIntegers = (value: unknown): number[] =>
  Array.isArray(value)
    ? value.flatMap(unsafeIntegers)
    : typeof value === "number" &&
        Number.isInteger(value) &&
        !Number.isSafeInteger(value)
      ? [value]
      : [];

/**
 * Whether a value holds an integer beyond ±(2^53 − 1) that `kept`, the value it
 * replaces, does not hold. Saves keep the exact integers the file holds, in a
 * list whatever their position, so only an entered one loses digits.
 */
export function addsUnsafeInteger(value: unknown, kept: unknown) {
  const loaded = new Set(unsafeIntegers(kept));
  return unsafeIntegers(value).some((integer) => !loaded.has(integer));
}

/**
 * Why a value entered for a variable cannot be saved, or an empty string.
 * `kept` is the value it replaces: an integer left as it was loaded is not
 * refused, because saves keep the exact integer the file holds.
 */
export function variableValueError(
  type: string,
  value: Json | undefined,
  t: Translate,
  kept?: Json,
) {
  if (value === undefined) return "";
  if (addsUnsafeInteger(value, kept))
    return fill(t("unsafeIntegerValue"), { limit: Number.MAX_SAFE_INTEGER });
  return validValue(type, value)
    ? ""
    : fill(t("invalidVariableValue"), { type });
}

export function variableDefaultError(
  type: string,
  value: Json | undefined,
  t: Translate,
  kept?: Json,
) {
  const error = variableValueError(type, value, t, kept);
  return error && `${t("defaultValue")}: ${error}`;
}

/** What prevents saving a declaration; `saved` is the declaration it replaces. */
export function variableProblems(
  draft: Declaration & { name: string },
  name: string | null,
  taken: string[],
  t: Translate,
  saved?: Declaration,
) {
  const kind = baseType(draft.type);
  const choices = typeOptions(draft.type);
  const values = draft.environments || {};
  return [
    draft.from &&
      (!draft.from.node || !draft.from.column) &&
      t("valueSourceRequired"),
    !name && draft.name && variableNameError(draft.name, taken, t),
    kind === "choice" &&
      (!choices.length ||
        choices.some((option) => !option || /[()]/.test(option)) ||
        new Set(choices).size !== choices.length) &&
      t("choiceOptionsRequired"),
    !draft.from &&
      variableDefaultError(draft.type, draft.default, t, saved?.default),
    ...Object.entries(draft.from ? {} : values).map(([key, item]) => {
      const error = variableValueError(
        draft.type,
        item,
        t,
        saved?.environments?.[key],
      );
      return error && `${key}: ${error}`;
    }),
  ].filter(Boolean) as string[];
}
