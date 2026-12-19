/**
 * Read a Duckpad SQL template as the editor sees it, without Monaco: its
 * declarations, the names a line can reference, the problems the server would
 * refuse and what the text before the cursor expects next.
 *
 * The rules mirror `parse_template` and `validate_interface` in
 * `src/duckpad/templates.py`: an error reported here is always one there.
 */
import { knownAppearance, type AppearanceKey } from "./nodeAppearance";
import {
  isParameterType,
  PARAMETER_TYPES,
  parseDeclaration,
  WORD,
  type ParameterType,
  type ParsedParameter,
} from "./parameterType";
import { RESERVED_KEYWORDS } from "./samples";

const DIRECTIVE = new RegExp(
  String.raw`^(\s*--\s*@)(${WORD}[\p{L}\p{N}_-]*)\s*(.*?)\s*$`,
  "u",
);
/** `-- @x-name ...` is reserved for other tools, which Duckpad ignores. */
const TOOL_DIRECTIVE = "x-";
const REFERENCE = new RegExp(String.raw`\{\{\s*(${WORD}+)\s*\}\}`, "gu");
const IDENTIFIER = new RegExp(String.raw`^[A-Za-z_]${WORD}*$`, "u");

export const DIRECTIVES = [
  "label",
  "description",
  "icon",
  "color",
  "input",
  "param",
  "output",
  "test",
  "message",
] as const;
export type DirectiveName = (typeof DIRECTIVES)[number];

export type DeclarationKind = "input" | "parameter" | "output";
export interface Declaration {
  kind: DeclarationKind;
  name: string;
  /** 1-based line and columns of the name. */
  line: number;
  column: number;
  /** Parameters only: the declaration as the server reads it, unless it refuses it. */
  parameter?: ParsedParameter;
}
export interface TemplateBlock {
  /** The directive that opens it; null for statements before any of them. */
  kind: "output" | "test" | "message" | null;
  name: string | null;
  /** The line of its directive, or 1. */
  line: number;
  /** The last line before the next block. */
  end: number;
}
export interface TemplateOutline {
  declarations: Declaration[];
  blocks: TemplateBlock[];
  label?: string;
  description?: string;
}

interface DirectiveLine {
  key: string;
  value: string;
  /** 1-based column of the key and of the value. */
  keyColumn: number;
  valueColumn: number;
}

/** `-- @param limit: number` on a line, or null for SQL. */
export function readDirective(line: string): DirectiveLine | null {
  const match = DIRECTIVE.exec(line);
  if (!match) return null;
  const [, lead, key, value] = match;
  const rest = line.slice(lead.length + key.length);
  return {
    key,
    value,
    keyColumn: lead.length + 1,
    valueColumn: lead.length + key.length + rest.search(/\S|$/) + 1,
  };
}

export function outlineTemplate(text: string): TemplateOutline {
  const outline: TemplateOutline = { declarations: [], blocks: [] };
  const lines = text.split(/\r?\n/);
  let block: TemplateBlock = { kind: null, name: null, line: 1, end: 1 };
  lines.forEach((line, index) => {
    const number = index + 1;
    const found = readDirective(line);
    if (!found) return;
    const { key, value, valueColumn } = found;
    if (key === "label" || key === "description") outline[key] = value;
    else if (key === "input" || key === "output")
      outline.declarations.push({
        kind: key,
        name: value,
        line: number,
        column: valueColumn,
      });
    else if (key === "param") {
      // A refused declaration still declares its name, so references to it are not reported too.
      const parsed = parseDeclaration(value);
      if (parsed.name !== undefined)
        outline.declarations.push({
          kind: "parameter",
          name: parsed.name,
          line: number,
          column: valueColumn,
          ...("error" in parsed ? {} : { parameter: parsed }),
        });
    }
    if (key === "output" || key === "test" || key === "message") {
      block.end = number - 1;
      outline.blocks.push(block);
      block = {
        kind: key,
        name: key === "message" ? null : value.split(":")[0].trim(),
        line: number,
        end: number,
      };
    }
  });
  block.end = lines.length;
  outline.blocks.push(block);
  return outline;
}

/** The block holding a line. */
export const blockAt = (outline: TemplateOutline, line: number) =>
  outline.blocks.find((block) => line >= block.line && line <= block.end) ??
  outline.blocks[outline.blocks.length - 1];

/**
 * The names a reference on this line can use: inputs and parameters, then
 * outputs computed before its block. Checks and writes run after every output.
 */
export function referencesAt(
  outline: TemplateOutline,
  line: number,
): Declaration[] {
  const block = blockAt(outline, line);
  const available = outline.declarations.filter((d) => d.kind !== "output");
  const outputs = outline.declarations.filter((d) => d.kind === "output");
  if (block.kind !== "output") return [...available, ...outputs];
  const earlier = outline.blocks
    .filter((b) => b.kind === "output" && b.line < block.line)
    .map((b) => b.name);
  return [...available, ...outputs.filter((d) => earlier.includes(d.name))];
}

export type TemplateProblemCode =
  | "unknownDirective"
  | "invalidParameter"
  | "unknownParameterType"
  | "invalidName"
  | "duplicateName"
  | "parameterArgument"
  | "undeclaredReference"
  | "invalidTestName"
  | "duplicateTestName"
  | "invalidTestSeverity"
  | "messageArguments"
  | "emptyCheck"
  | "invalidDefault"
  | "quotedReference"
  | "unknownIcon"
  | "unknownColor";
export interface TemplateProblem {
  code: TemplateProblemCode;
  /** The name, type or directive the message is about. */
  subject: string;
  severity: "error" | "warning";
  line: number;
  column: number;
  endColumn: number;
}

/**
 * Line breaks or spaces for Python but not for the browser, or the reverse
 * (the byte order mark): with them, lines and names could differ from the
 * server's reading, so the checks stay silent.
 */
const AMBIGUOUS = /[\v\f\x85\u2028\u2029\ufeff]/;
const ambiguous = (text: string) =>
  AMBIGUOUS.test(text) ||
  // The file, group, record and unit separators.
  [...text].some((char) => char >= "\u001c" && char <= "\u001f");

/** The problems of a SQL template that the server reports on save. */
export function lintTemplate(text: string): TemplateProblem[] {
  if (ambiguous(text)) return [];
  const problems: TemplateProblem[] = [];
  const lines = text.split(/\r?\n/);
  const at = (
    code: TemplateProblemCode,
    subject: string,
    line: number,
    column: number,
    length = subject.length,
    severity: TemplateProblem["severity"] = "error",
  ) =>
    problems.push({
      code,
      subject,
      severity,
      line,
      column,
      endColumn: column + Math.max(length, 1),
    });
  const tests = new Set<string>();
  const appearance = new Map<
    AppearanceKey,
    { value: string; line: number; column: number }
  >();
  // Checks need a query before the next block.
  let check: { line: number; column: number; key: string } | null = null;
  let checkHasQuery = false;
  const closeCheck = () => {
    if (check && !checkHasQuery)
      at("emptyCheck", check.key, check.line, check.column, check.key.length);
    check = null;
  };
  lines.forEach((line, index) => {
    const number = index + 1;
    const found = readDirective(line);
    if (!found) {
      if (line.trim()) checkHasQuery = true;
      return;
    }
    const { key, value, keyColumn, valueColumn } = found;
    if (key.startsWith(TOOL_DIRECTIVE)) return;
    if (!(DIRECTIVES as readonly string[]).includes(key))
      return at("unknownDirective", key, number, keyColumn);
    if (key === "icon" || key === "color") {
      // Like the server, only the last directive of each kind counts.
      appearance.set(key, { value, line: number, column: valueColumn });
      return;
    }
    if (key === "param") {
      const parsed = parseDeclaration(value);
      if (!("error" in parsed)) return;
      const { error, name = value, start, end } = parsed;
      // Argument problems are reported on the name, as those of the template below.
      if (error === "parameterArgument") at(error, name, number, valueColumn);
      else
        at(
          error,
          error === "unknownParameterType" ? value.slice(start, end) : name,
          number,
          valueColumn + start,
          end - start,
        );
      return;
    }
    if (key === "output" || key === "test" || key === "message") {
      closeCheck();
      checkHasQuery = false;
    }
    if (key === "message") {
      if (value)
        at("messageArguments", value, number, valueColumn, value.length);
      check = { line: number, column: keyColumn, key };
    } else if (key === "test") {
      const [rawName, ...rest] = value.split(":");
      const name = rawName.trim();
      const severity = rest.length ? rest.join(":").trim() : "error";
      if (!IDENTIFIER.test(name))
        at("invalidTestName", name, number, valueColumn, rawName.length);
      else if (tests.has(name))
        at("duplicateTestName", name, number, valueColumn, name.length);
      tests.add(name);
      if (severity !== "warning" && severity !== "error")
        at(
          "invalidTestSeverity",
          severity,
          number,
          valueColumn + value.lastIndexOf(severity),
          severity.length,
        );
      check = { line: number, column: keyColumn, key };
    }
  });
  closeCheck();
  // The server keeps any name: one Duckpad cannot show leaves the default look.
  for (const [key, { value, line, column }] of appearance)
    if (value && !knownAppearance(key, value))
      at(
        key === "icon" ? "unknownIcon" : "unknownColor",
        value,
        line,
        column,
        value.length,
        "warning",
      );

  const outline = outlineTemplate(text);
  const seen = new Map<string, number>();
  for (const declaration of outline.declarations) {
    seen.set(declaration.name, (seen.get(declaration.name) ?? 0) + 1);
    if (!IDENTIFIER.test(declaration.name))
      at("invalidName", declaration.name, declaration.line, declaration.column);
  }
  for (const declaration of outline.declarations)
    if ((seen.get(declaration.name) ?? 0) > 1)
      at(
        "duplicateName",
        declaration.name,
        declaration.line,
        declaration.column,
      );
  const parameters = new Map(
    outline.declarations
      .filter((d) => d.kind === "parameter")
      .map((d) => [d.name, d]),
  );
  const inputs = outline.declarations
    .filter((d) => d.kind === "input")
    .map((d) => d.name);
  for (const declaration of parameters.values())
    if (
      declaration.parameter &&
      !argumentAccepted(declaration.parameter, inputs, parameters)
    )
      at(
        "parameterArgument",
        declaration.name,
        declaration.line,
        declaration.column,
      );

  // References, checked against what each block can read.
  const readable = new Map<TemplateBlock, Set<string>>();
  lines.forEach((line, index) => {
    const number = index + 1;
    if (readDirective(line) || !line.includes("{{")) return;
    const block = blockAt(outline, number);
    let allowed = readable.get(block);
    if (!allowed) {
      allowed = new Set(referencesAt(outline, number).map((d) => d.name));
      readable.set(block, allowed);
    }
    for (const match of line.matchAll(REFERENCE))
      if (!allowed.has(match[1]))
        at(
          "undeclaredReference",
          match[1],
          number,
          match.index + 1,
          match[0].length,
        );
  });
  for (const block of outline.blocks)
    for (const { name, line, column, length } of quotedReferences(lines, block))
      at("quotedReference", name, line, column, length);
  return problems.sort((a, b) => a.line - b.line || a.column - b.column);
}

/**
 * Whether the server accepts what the argument of a parameter's type names,
 * as `validate_interface` checks it: declared inputs, a connection parameter,
 * or a schema_name parameter.
 */
function argumentAccepted(
  parameter: ParsedParameter,
  inputs: string[],
  parameters: Map<string, Declaration>,
) {
  const { base, argument, ports = [] } = parameter;
  if (ports.some((port) => !inputs.includes(port))) return false;
  const named = argument === undefined ? undefined : parameters.get(argument);
  // A named declaration that the server refuses reports its own problem.
  if (named && !named.parameter) return true;
  if (base === "table_name") return named?.parameter?.base === "schema_name";
  if (base === "schema_name" && argument === undefined) return false;
  if (
    PARAMETER_TYPES[base as ParameterType] !== "connection" ||
    (argument === undefined && base !== "secret")
  )
    return true;
  return named?.parameter?.type === "connection";
}

/**
 * The references a block writes inside quotes, where SQL reads them as text:
 * the server refuses them. The block's SQL is its lines without directives.
 */
function quotedReferences(lines: string[], block: TemplateBlock) {
  const starts: number[] = [];
  const numbers: number[] = [];
  let sql = "";
  for (let number = block.line; number <= block.end; number++) {
    const line = lines[number - 1] ?? "";
    if (readDirective(line)) continue;
    starts.push(sql.length);
    numbers.push(number);
    sql += line + "\n";
  }
  const spans = quotedSpans(sql);
  if (!spans) return [];
  const found = [];
  for (const match of sql.matchAll(REFERENCE)) {
    const span = spans.find(
      ([start, end]) => start <= match.index && match.index < end,
    );
    if (!span) continue;
    // A reference that is the whole quoted text is marked with its quotes, which a quick fix removes.
    const whole =
      span[0] === match.index - 1 &&
      span[1] === match.index + match[0].length + 1;
    const offset = whole ? span[0] : match.index;
    let index = starts.length - 1;
    while (starts[index] > offset) index--;
    found.push({
      name: match[1],
      line: numbers[index],
      column: offset - starts[index] + 1,
      length: match[0].length + (whole ? 2 : 0),
    });
  }
  return found;
}

/** Characters of an unquoted name, which may continue with a dollar sign. */
const NAME_CHARACTER = /[\p{L}\p{N}_$]/u;
/** The opening of a dollar-quoted string, as in `$$...$$` or `$tag$...$tag$`. */
const DOLLAR_TAG =
  /\$(?:[A-Za-z_\u0080-\u{10ffff}][A-Za-z_0-9\u0080-\u{10ffff}]*)?\$/uy;

/**
 * Where SQL reads text literally, as DuckDB's tokenizer in the server finds
 * it: strings ('…', or E'…' with backslash escapes), quoted identifiers and
 * dollar-quoted strings, as [start, end) offsets. `--` and nested block
 * comments are skipped. Null when one is not closed: the server then reports
 * no quoted reference, and compiling the SQL explains the problem.
 */
export function quotedSpans(sql: string): [number, number][] | null {
  const spans: [number, number][] = [];
  // Where the unquoted name or number being read starts, or -1.
  let word = -1;
  let index = 0;
  while (index < sql.length) {
    const char = sql[index];
    const start = index;
    // A dollar sign continues a name, not a number: `a$b`, but `1$$x$$`.
    const inName = word >= 0 && !/\d/.test(sql[word]);
    if (sql.startsWith("--", index)) {
      const end = sql.indexOf("\n", index);
      index = end < 0 ? sql.length : end + 1;
    } else if (sql.startsWith("/*", index)) {
      let depth = 1;
      index += 2;
      while (depth && index < sql.length) {
        if (sql.startsWith("/*", index)) depth++;
        else if (sql.startsWith("*/", index)) depth--;
        else {
          index++;
          continue;
        }
        index += 2;
      }
      if (depth) return null;
    } else if (char === "'" || char === '"') {
      // E'…' reads backslash escapes when the `e` starts its own word.
      const escapes =
        char === "'" && word === index - 1 && /[eE]/.test(sql[word]);
      index++;
      for (;;) {
        if (index >= sql.length) return null;
        if (escapes && sql[index] === "\\") index += 2;
        else if (sql[index] !== char) index++;
        // A doubled quote is a quote inside the text.
        else if (sql[index + 1] === char) index += 2;
        else break;
      }
      index++;
      spans.push([escapes ? word : start, index]);
    } else if (char === "$" && !inName) {
      DOLLAR_TAG.lastIndex = index;
      const tag = DOLLAR_TAG.exec(sql)?.[0];
      // Otherwise a parameter, such as `$1`.
      index++;
      if (tag) {
        const end = sql.indexOf(tag, start + tag.length);
        if (end < 0) return null;
        index = end + tag.length;
        spans.push([start, index]);
      }
    } else {
      word = NAME_CHARACTER.test(char) ? (word < 0 ? index : word) : -1;
      index++;
      continue;
    }
    word = -1;
  }
  return spans;
}

/** What the text before the cursor, on its line, is about to complete. */
export type SqlCursor =
  | { kind: "directive"; prefix: string }
  | { kind: "parameterType"; prefix: string }
  | {
      kind: "typeArgument";
      type: ParameterType;
      prefix: string;
    }
  | { kind: "parameterDefault"; type: string; prefix: string; quoted: boolean }
  | { kind: "testSeverity"; prefix: string }
  | { kind: "appearance"; key: AppearanceKey; prefix: string }
  | { kind: "declaration" }
  | { kind: "reference"; prefix: string; spaced: boolean }
  | { kind: "member"; owner: string; prefix: string }
  | { kind: "comment" }
  | { kind: "string" }
  | { kind: "cast"; prefix: string }
  | { kind: "sql"; prefix: string };

export function sqlCursor(before: string): SqlCursor {
  const directive = /^\s*--\s*@(\p{L}*)$/u.exec(before);
  if (directive) return { kind: "directive", prefix: directive[1] };
  // The text after the directive keeps its trailing spaces, unlike readDirective.
  const directiveLine = /^\s*--\s*@(\w+)(?:\s+(.*))?$/.exec(before);
  if (directiveLine) {
    const [, key, value = ""] = directiveLine;
    if (key === "param") {
      const declared = /^\w+\s*:\s*([^=]*)$/.exec(value);
      if (declared) {
        const argument = /^(\w+)\s*[(<]\s*([^)>|]*)$/.exec(declared[1]);
        if (argument && isParameterType(argument[1]))
          return {
            kind: "typeArgument",
            type: argument[1],
            prefix: argument[2],
          };
        if (/^\w*$/.test(declared[1]))
          return { kind: "parameterType", prefix: declared[1] };
        return { kind: "declaration" };
      }
      const valued = /^\w+\s*:\s*([^=]+?)\s*=\s*("?)((?:\\.|[^"\\])*)$/.exec(
        value,
      );
      if (valued)
        return {
          kind: "parameterDefault",
          type: valued[1].trim(),
          quoted: valued[2] === '"',
          prefix: valued[3],
        };
      return { kind: "declaration" };
    }
    if (key === "icon" || key === "color")
      return { kind: "appearance", key, prefix: value };
    if (key === "test") {
      const severity = /^\w+\s*:\s*(\w*)$/.exec(value);
      return severity
        ? { kind: "testSeverity", prefix: severity[1] }
        : { kind: "declaration" };
    }
    return { kind: "declaration" };
  }
  // Text after a line comment, or inside a string, completes nothing.
  let quote: string | null = null;
  for (let index = 0; index < before.length; index++) {
    const char = before[index];
    if (quote) {
      if (char === quote) quote = null;
    } else if (char === "'" || char === '"') quote = char;
    else if (char === "-" && before[index + 1] === "-")
      return { kind: "comment" };
  }
  if (quote === "'") return { kind: "string" };
  const reference = /{{(\s*)(\w*)$/.exec(before);
  if (reference)
    return { kind: "reference", prefix: reference[2], spaced: !!reference[1] };
  const member = /(?:{{\s*(\w+)\s*}}|("?)(\w+)\2)\.(\w*)$/.exec(before);
  if (member)
    return { kind: "member", owner: member[1] ?? member[3], prefix: member[4] };
  const cast = /::\s*(\w*)$/.exec(before);
  if (cast) return { kind: "cast", prefix: cast[1] };
  return { kind: "sql", prefix: /\w*$/.exec(before)![0] };
}

/**
 * The inputs that names refer to in a block: `{{ orders }} o` or
 * `{{ orders }} AS o` makes `o` an alias of `orders`.
 */
export function inputAliases(block: string): Map<string, string> {
  const aliases = new Map<string, string>();
  for (const match of block.matchAll(
    /{{\s*(\w+)\s*}}(?:\s+(?:AS\s+)?([A-Za-z_]\w*))?/gi,
  )) {
    aliases.set(match[1], match[1]);
    if (match[2] && !RESERVED_KEYWORDS.has(match[2].toLowerCase()))
      aliases.set(match[2], match[1]);
  }
  return aliases;
}

/** The function call around the cursor, with the index of its current argument. */
export function enclosingCall(
  before: string,
): { name: string; argument: number; named: string[] } | null {
  let depth = 0;
  let commas = 0;
  let quote: string | null = null;
  const named: string[] = [];
  for (let index = before.length - 1; index >= 0; index--) {
    const char = before[index];
    if (quote) {
      if (char === quote) quote = null;
      continue;
    }
    if (char === "'" || char === '"') quote = char;
    else if (char === ")" || char === "]") depth++;
    else if (char === "(" || char === "[") {
      if (depth === 0) {
        if (char === "[") return null;
        const name = /(\w+)\s*$/.exec(before.slice(0, index));
        if (!name) return null;
        // Named options already given: `header = true`.
        const args = before.slice(index + 1);
        for (const option of args.matchAll(/(?:^|,)\s*(\w+)\s*:?=/g))
          named.push(option[1]);
        return { name: name[1].toLowerCase(), argument: commas, named };
      }
      depth--;
    } else if (char === "," && depth === 0) commas++;
    else if (char === ";") return null;
  }
  return null;
}
