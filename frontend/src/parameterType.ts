/**
 * The grammar of parameter types and `-- @param` declarations, read as
 * `parameter_type` and `parse_parameter` read them in
 * `src/duckpad/templates.py`. Every other module reads types through it.
 */
import TYPES from "./parameterTypes.json";
import type { Json } from "./types";

/** Python's `\w`, which matches any Unicode letter or digit. */
export const WORD = String.raw`[\p{L}\p{N}_]`;
// `name: type`, then an optional `= default` and options; see parseDeclaration.
const DECLARATION = new RegExp(String.raw`(${WORD}+)\s*:\s*`, "uy");
const TYPE = new RegExp(
  String.raw`(${WORD}+)(?:\s*\(([^()]*)\)|\s*<([^<>]*)>)?`,
  "uy",
);
const OPTION = new RegExp(String.raw`(${WORD}+)\s*=\s*`, "uy");
const IDENTIFIER = new RegExp(String.raw`^[A-Za-z_]${WORD}*$`, "u");
const KEYWORD = /^[A-Za-z]+(?: [A-Za-z]+)*$/;
const LEADING_WORD = new RegExp(String.raw`^\s*(${WORD}*)`, "u");
/** Options that document a parameter in the node's form, as Python's keywords do. */
const OPTIONS = ["label", "description"] as const;

export type ParameterType = keyof typeof TYPES.types;
/**
 * What the argument of a type names: options, a connection parameter, one or
 * two declared inputs, a schema_name parameter or the item type of a list.
 */
export type ArgumentKind =
  "options" | "connection" | "input" | "inputs" | "schema" | "item" | null;
export const PARAMETER_TYPES = TYPES.types as Record<
  ParameterType,
  ArgumentKind
>;
/** Whether a name is a parameter type, not an inherited object key such as `constructor`. */
export const isParameterType = (name: string): name is ParameterType =>
  Object.hasOwn(PARAMETER_TYPES, name);
export const LIST_ITEM_TYPES = TYPES.listItems;
/** Types edited with a guided form, and with a column preparation form. */
export const GUIDED_TYPES = TYPES.guided;
export const PREPARATION_TYPES = TYPES.preparation;
const OPTIONAL_ARGUMENT = TYPES.optionalArgument;

/** A type in canonical form, such as `choice(a|b)`, with its parts. */
export interface TypeParts {
  type: string;
  base: string;
  argument?: string;
  /** The declared inputs that an input-bound type reads. */
  ports?: string[];
  options?: string[];
  /** The item type of a list. */
  item?: string;
}
export type TypeProblem =
  "invalidParameter" | "unknownParameterType" | "parameterArgument";
export interface ParsedParameter extends TypeParts {
  name: string;
  default?: Json;
  label?: string;
  description?: string;
}
export interface DeclarationError {
  error: TypeProblem | "invalidDefault";
  /** The parameter's name, once the declaration starts with `name:`. */
  name?: string;
  /** Offsets of the text at fault. */
  start: number;
  end: number;
}

const sticky = (pattern: RegExp, text: string, index: number) => {
  pattern.lastIndex = index;
  return pattern.exec(text);
};
const isRecord = (value: unknown): value is Record<string, Json> =>
  !!value && typeof value === "object" && !Array.isArray(value);

/** A type in canonical form with its parts, or why the server refuses it. */
export function parseType(text: string): TypeParts | { error: TypeProblem } {
  const type = text.trim();
  const found = sticky(TYPE, type, 0);
  return found && found[0].length === type.length
    ? typeOf(found)
    : { error: "invalidParameter" };
}

function typeOf([, base, argument, item]: RegExpExecArray):
  TypeParts | { error: TypeProblem } {
  if (!isParameterType(base)) return { error: "unknownParameterType" };
  const kind = PARAMETER_TYPES[base];
  if (base === "list" || item !== undefined) {
    const name = (item ?? "").trim();
    return base === "list" && LIST_ITEM_TYPES.includes(name)
      ? { type: `list<${name}>`, base, item: name }
      : { error: "parameterArgument" };
  }
  const input = kind === "input" || kind === "inputs";
  if (!argument?.trim()) {
    // Empty parentheses are always an error; options and most forms need an argument.
    const required =
      kind === "options" || (input && !OPTIONAL_ARGUMENT.includes(base));
    return argument !== undefined || required
      ? { error: "parameterArgument" }
      : { type: base, base };
  }
  if (kind === null) return { error: "parameterArgument" };
  const options = kind === "options";
  const parts = argument.split(options ? "|" : ",").map((part) => part.trim());
  const valid = options
    ? parts.every(Boolean) &&
      new Set(parts).size === parts.length &&
      (base !== "keyword" || parts.every((part) => KEYWORD.test(part)))
    : parts.length === (kind === "inputs" ? 2 : 1) &&
      parts.every((part) => IDENTIFIER.test(part));
  if (!valid) return { error: "parameterArgument" };
  const joined = parts.join(options ? "|" : ",");
  return {
    type: `${base}(${joined})`,
    base,
    argument: joined,
    ...(options ? { options: parts } : input ? { ports: parts } : {}),
  };
}

/**
 * The parts of a parameter's type: those the server sent with it, else read
 * from its type, as for component definitions and variables. An invalid type
 * keeps its leading word as base, so a form or a variable draft knows its kind.
 */
export function typeParts(
  parameter: string | (Partial<TypeParts> & { type: string }),
): TypeParts {
  if (typeof parameter !== "string" && parameter.base !== undefined)
    return parameter as TypeParts;
  const type = typeof parameter === "string" ? parameter : parameter.type;
  const parsed = parseType(type);
  return "error" in parsed
    ? {
        type: type.trim(),
        base: LEADING_WORD.exec(type)![1],
      }
    : parsed;
}

/**
 * Read `name: type [= default] [label="..."] [description="..."] [-- comment]`
 * as the server does: the type in canonical form with its parts, the default
 * a JSON value of that type. A trailing SQL comment is for readers only.
 */
export function parseDeclaration(
  text: string,
): ParsedParameter | DeclarationError {
  const declared = sticky(DECLARATION, text, 0);
  const found = declared && sticky(TYPE, text, declared[0].length);
  if (!declared || !found)
    return {
      error: "invalidParameter",
      name: declared?.[1],
      start: 0,
      end: text.length,
    };
  const name = declared[1];
  const fail = (
    error: DeclarationError["error"],
    start: number,
    end = text.length,
  ): DeclarationError => ({ error, name, start, end });
  const typeStart = declared[0].length;
  let index = skipSpaces(text, typeStart + found[0].length);
  if (text[index] === "(" || text[index] === "<")
    return fail("invalidParameter", index);
  const type = typeOf(found);
  if ("error" in type)
    return fail(type.error, typeStart, typeStart + found[0].length);
  const parameter: ParsedParameter = { name, ...type };
  if (text[index] === "=") {
    const start = skipSpaces(text, index + 1);
    const value = jsonValue(text, start);
    if (!value || !validDefault(parameter, value.value))
      return fail("invalidDefault", start, value?.end);
    parameter.default = value.value;
    index = value.end;
  }
  while ((index = skipSpaces(text, index)) < text.length) {
    if (text.startsWith("--", index)) break;
    const option = sticky(OPTION, text, index);
    const key = option?.[1] as (typeof OPTIONS)[number] | undefined;
    if (!option || !key || !OPTIONS.includes(key) || key in parameter)
      return fail("invalidParameter", index);
    const value = jsonValue(text, index + option[0].length);
    if (!value || typeof value.value !== "string")
      return fail("invalidParameter", index, value?.end);
    parameter[key] = value.value;
    index = value.end;
  }
  return parameter;
}

function skipSpaces(text: string, index: number) {
  while (index < text.length && /\s/u.test(text[index])) index++;
  return index;
}

/**
 * The JSON value starting at `index` and the offset after it, as Python's
 * `raw_decode` reads it. The end is found in one pass, so a value still being
 * typed (`[1, 2,`) costs one failed parse; numbers must be finite, as the
 * server requires.
 */
function jsonValue(text: string, index: number) {
  const end = jsonEnd(text, index);
  if (end === null) return null;
  try {
    const value = JSON.parse(text.slice(index, end), (_key, item: Json) => {
      if (typeof item === "number" && !Number.isFinite(item))
        throw new RangeError("not a finite double");
      return item;
    }) as Json;
    return { value, end };
  } catch {
    return null;
  }
}

const SCALAR = /-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null/y;

/** Where the JSON value starting at `index` ends: after its closing quote or bracket. */
function jsonEnd(text: string, index: number) {
  if (!'"[{'.includes(text[index] ?? "-")) {
    SCALAR.lastIndex = index;
    return SCALAR.test(text) ? SCALAR.lastIndex : null;
  }
  let depth = 0;
  let quoted = false;
  for (let at = index; at < text.length; at++) {
    const char = text[at];
    if (quoted) {
      if (char === "\\") at++;
      else if (char === '"') {
        quoted = false;
        if (depth === 0) return at + 1;
      }
    } else if (char === '"') quoted = true;
    else if (char === "[" || char === "{") depth++;
    else if ((char === "]" || char === "}") && --depth === 0) return at + 1;
  }
  return null;
}

/** Whether a default could ever be a value of its parameter, as `check_default` decides. */
function validDefault(parameter: TypeParts, value: Json) {
  const { base, options, item } = parameter;
  // The server explains that a template cannot depend on a project variable.
  if (isRecord(value) && "$var" in value) return true;
  if (options) return typeof value === "string" && options.includes(value);
  if (base === "list")
    return Array.isArray(value) && value.every((x) => validItem(item!, x));
  if (base === "number" || base === "boolean") return validItem(base, value);
  if (base === "date") return isDate(value);
  if (base === "expressions")
    return (
      typeof value === "string" ||
      (Array.isArray(value) && value.every((x) => typeof x === "string"))
    );
  if (base === "schema")
    return (
      isRecord(value) &&
      Object.values(value).every((x) => typeof x === "string")
    );
  // Form settings depend on the input columns: rendering checks them.
  if (GUIDED_TYPES.includes(base) || PREPARATION_TYPES.includes(base))
    return true;
  return typeof value === "string";
}

/** Whether a value has a list item type: text and column items are text. */
export function validItem(kind: string, value: unknown) {
  if (kind === "boolean") return typeof value === "boolean";
  if (kind === "number")
    return typeof value === "number" && Number.isFinite(value);
  return typeof value === "string";
}

/** A `YYYY-MM-DD` date that exists, as Python's `date.fromisoformat` reads it. */
export function isDate(value: unknown): value is string {
  const match =
    typeof value === "string" && /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  if (!match) return false;
  const [year, month, day] = match.slice(1).map(Number);
  // Years below 100 land in the 1900s, which have the same leap years.
  const date = new Date(Date.UTC(year, month - 1, day));
  return (
    year >= 1 && date.getUTCMonth() === month - 1 && date.getUTCDate() === day
  );
}
