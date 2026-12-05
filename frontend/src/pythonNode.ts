/**
 * Read a Python node as the editor sees it, without Monaco: the names its
 * code declares and what the text before the cursor expects next. The
 * contract itself is read on the server by `python_contract.py`.
 */

export interface PythonParameter {
  name: string;
  /** The annotation as written, such as `int` or `dp.Column`. */
  annotation: string;
  line: number;
}
export interface PythonOutline {
  /** The name `duckpad` is imported as. */
  sdk: string | null;
  /** The names `duckdb` is imported as. */
  duckdb: string[];
  parameters: PythonParameter[];
  /** The named arguments of `run`, each a tabular input. */
  inputs: string[];
  outputs: string[];
}

const indentation = (line: string) => /^\s*/.exec(line)![0].length;

export function outlinePython(text: string): PythonOutline {
  const lines = text.split(/\r?\n/);
  const outline: PythonOutline = {
    sdk: null,
    duckdb: [],
    parameters: [],
    inputs: [],
    outputs: [],
  };
  for (const line of lines) {
    const sdk = /^\s*import\s+duckpad(?:\s+as\s+(\w+))?\s*$/.exec(line);
    if (sdk) outline.sdk = sdk[1] ?? "duckpad";
    const duckdb = /^\s*import\s+duckdb(?:\s+as\s+(\w+))?\s*$/.exec(line);
    if (duckdb) outline.duckdb.push(duckdb[1] ?? "duckdb");
  }
  const sdk = outline.sdk;
  if (!sdk) return outline;
  const header = nodeHeader(text, sdk);
  if (!header) return outline;
  // The body starts after the line that closes the header, however long it is.
  const node = text.slice(0, header.close).split(/\r?\n/).length - 1;
  // The class body ends at the next line indented like the class or less.
  let body = -1;
  // A class nested in the node, such as Outputs, with the indentation of its body.
  let nested: { name: string; indent: number } | null = null;
  const declared: Record<string, string[]> = {};
  // Docstrings and other multi-line strings hold text, not declarations.
  let quoted = false;
  for (let index = node + 1; index < lines.length; index++) {
    const line = lines[index];
    const quotes = (line.match(/"""|'''/g) || []).length;
    const inString = quoted || quotes > 0;
    if (quotes % 2) quoted = !quoted;
    if (!line.trim() || line.trim().startsWith("#")) continue;
    if (inString) continue;
    const indent = indentation(line);
    if (indent === 0) break;
    if (body < 0) body = indent;
    if (indent === body) {
      const inner = /^\s*class\s+(\w+)\s*\(/.exec(line);
      nested = inner ? { name: inner[1], indent: -1 } : null;
      if (inner) declared[inner[1]] = [];
      const attribute = /^\s*(\w+)\s*:\s*([^=]+?)\s*(?:=.*)?$/.exec(line);
      if (attribute && !/^ClassVar\b|\.ClassVar\b/.test(attribute[2]))
        outline.parameters.push({
          name: attribute[1],
          annotation: attribute[2],
          line: index + 1,
        });
    } else if (nested && indent > body) {
      if (nested.indent < 0) nested.indent = indent;
      const attribute = /^\s*(\w+)\s*:/.exec(line);
      if (attribute && indent === nested.indent)
        declared[nested.name].push(attribute[1]);
    }
  }
  const run = /\bdef\s+run\s*\(([^)]*)\)\s*(?:->\s*([^:]+))?:/.exec(
    lines.slice(node).join("\n"),
  );
  if (run) {
    outline.inputs = topLevel(run[1])
      .map((argument) => /^\s*(\w+)/.exec(argument)?.[1] ?? "")
      .filter((name) => name && name !== "self");
    const returned = (run[2] ?? "").trim();
    outline.outputs =
      returned === "None"
        ? []
        : returned.endsWith("Relation")
          ? ["result"]
          : (declared[returned.split(".").pop()!] ?? []);
  }
  return outline;
}

/** Arguments separated by commas outside brackets: `a: dict[str, int], b`. */
function topLevel(text: string) {
  const parts = [""];
  let depth = 0;
  for (const char of text) {
    if ("([{".includes(char)) depth++;
    else if (")]}".includes(char)) depth--;
    if (char === "," && depth === 0) parts.push("");
    else parts[parts.length - 1] += char;
  }
  return parts;
}

/** What the text before the cursor, on its line, is about to complete. */
export type PythonCursor =
  | { kind: "member"; owner: string; prefix: string }
  | { kind: "keyword"; call: string; prefix: string; given: string[] }
  | { kind: "string"; context: string; prefix: string }
  | { kind: "comment" }
  | { kind: "code"; prefix: string };

export function pythonCursor(before: string): PythonCursor {
  let quote: string | null = null;
  let start = 0;
  for (let index = 0; index < before.length; index++) {
    const char = before[index];
    if (quote) {
      if (char === "\\") index++;
      else if (char === quote) quote = null;
    } else if (char === "'" || char === '"') {
      quote = char;
      start = index;
    } else if (char === "#") return { kind: "comment" };
  }
  if (quote)
    return {
      kind: "string",
      context: before.slice(0, start).replace(/\b[rbfu]+$/i, ""),
      prefix: before.slice(start + 1),
    };
  const member = /((?:\w+\.)*\w+)\.(\w*)$/.exec(before);
  if (member) return { kind: "member", owner: member[1], prefix: member[2] };
  const call = callAround(before);
  const keyword = /(?:^|[(,])\s*(\w*)$/.exec(before.slice(call?.start ?? 0));
  if (call && keyword)
    return {
      kind: "keyword",
      call: call.name,
      prefix: keyword[1],
      given: call.given,
    };
  return { kind: "code", prefix: /\w*$/.exec(before)![0] };
}

/** The dotted name of the call around the end of a line, and the keywords given. */
function callAround(
  before: string,
): { name: string; start: number; given: string[] } | null {
  let depth = 0;
  for (let index = before.length - 1; index >= 0; index--) {
    const char = before[index];
    if (char === ")" || char === "]" || char === "}") depth++;
    else if (char === "(" || char === "[" || char === "{") {
      if (depth === 0) {
        if (char !== "(") return null;
        const name = /((?:\w+\.)*\w+)\s*$/.exec(before.slice(0, index));
        if (!name) return null;
        const given = [
          ...before.slice(index + 1).matchAll(/(?:^|,)\s*(\w+)\s*=(?!=)/g),
        ].map((match) => match[1]);
        return { name: name[1], start: index, given };
      }
      depth--;
    }
  }
  return null;
}

/** The context before a string literal asks for: an input, a binding, a level. */
export function stringPurpose(
  context: string,
  sdk: string | null,
):
  | "input"
  | "connection"
  | "schema"
  | "level"
  | "severity"
  | "name"
  | "column"
  | "expression" {
  if (/\binput\s*=\s*$/.test(context)) return "input";
  if (/\bconnection\s*=\s*$/.test(context)) return "connection";
  if (/\bschema\s*=\s*$/.test(context)) return "schema";
  if (/\bseverity\s*=\s*$/.test(context)) return "severity";
  if (/\bself\.message\(\s*$/.test(context)) return "level";
  // A new check, artifact or label names something; nothing to suggest.
  if (
    /\bself\.(?:check|artifact)\(\s*$/.test(context) ||
    /\b(?:label|description)\s*=\s*$/.test(context) ||
    (sdk && new RegExp(String.raw`\b${sdk}\.param\(\s*$`).test(context))
  )
    return "name";
  // These DuckDB methods accept SQL inside Python strings. Complete the
  // current identifier without replacing the expression before it.
  if (
    /\.(?:filter|project|select|order|aggregate|sql|query)\(\s*$/.test(context)
  )
    return "expression";
  return "column";
}

// ---- The class header: `class Split(dp.Node, label="…", icon="…", color="…")`

/** A token between the parentheses of a class header. */
export interface HeaderToken {
  kind: "name" | "string" | "op";
  text: string;
  /** Offsets in the code. */
  start: number;
  end: number;
  /** Brackets open around it, inside the header's parentheses. */
  depth: number;
  /** Where the text of a string starts and ends, inside its quotes. */
  content?: { start: number; end: number };
  /** What a closed string literal holds, unless an f-string or bytes. */
  value?: string;
}

/** A base or a keyword of the header, without the comma that follows it. */
export interface HeaderArgument {
  start: number;
  end: number;
  tokens: HeaderToken[];
  /** The name of a keyword argument, such as `icon`. */
  keyword?: string;
  /** The tokens of a keyword's value. */
  value: HeaderToken[];
}

export interface NodeHeader {
  /** The class name. */
  name: string;
  /** Offsets of the parentheses around the bases and keywords. */
  open: number;
  close: number;
  tokens: HeaderToken[];
  /** The base first, then the keywords. */
  args: HeaderArgument[];
}

// Python names, before NFKC normalization: letters, combining marks, digits.
const NAME = /[\p{XID_Start}_]\p{XID_Continue}*/uy;
const STRING_PREFIX = /^(?:[rubf]|rb|br|rf|fr)$/i;
const ESCAPES: Record<string, string> = {
  "\n": "",
  "\\": "\\",
  "'": "'",
  '"': '"',
  a: "\x07",
  b: "\b",
  f: "\f",
  n: "\n",
  r: "\r",
  t: "\t",
  v: "\v",
};

/** The text of a Python string literal without its escapes. */
function unescape(text: string) {
  return text.replace(
    /\\(x[\dA-Fa-f]{2}|u[\dA-Fa-f]{4}|U[\dA-Fa-f]{8}|[0-7]{1,3}|\r\n|[\s\S])/g,
    (escape, code: string) => {
      if (/^[0-7]/.test(code)) return String.fromCodePoint(parseInt(code, 8));
      if (code.length > 2 && "xuU".includes(code[0])) {
        const point = parseInt(code.slice(1), 16);
        return point <= 0x10ffff ? String.fromCodePoint(point) : escape;
      }
      if (code === "\r\n") return "";
      // Python keeps the backslash of an escape it does not know.
      return Object.hasOwn(ESCAPES, code) ? ESCAPES[code] : escape;
    },
  );
}

/** Where a string literal whose quote is at `quote` holds its text, and ends. */
function readString(text: string, quote: number) {
  const mark = text[quote];
  const delimiter = text.startsWith(mark.repeat(3), quote)
    ? mark.repeat(3)
    : mark;
  const contentStart = quote + delimiter.length;
  let cursor = contentStart;
  let closed = false;
  while (cursor < text.length) {
    // A backslash escapes the next character, or continues the line.
    if (text[cursor] === "\\")
      cursor += text.startsWith("\r\n", cursor + 1) ? 3 : 2;
    else if (text.startsWith(delimiter, cursor)) {
      closed = true;
      break;
    } else if (delimiter.length === 1 && /[\r\n]/.test(text[cursor])) break;
    else cursor++;
  }
  const contentEnd = Math.min(cursor, text.length);
  return {
    contentStart,
    contentEnd,
    end: closed ? contentEnd + delimiter.length : contentEnd,
    closed,
  };
}

/** Where the strings and comments of code start and end, which hold no code. */
function textRanges(text: string) {
  const ranges: [number, number][] = [];
  for (let index = 0; index < text.length;) {
    const char = text[index];
    if (char === "#") {
      const end = text.indexOf("\n", index);
      ranges.push([index, end < 0 ? text.length : end]);
      index = end < 0 ? text.length : end;
    } else if (char === '"' || char === "'") {
      const { end } = readString(text, index);
      ranges.push([index, end]);
      index = end;
    } else index++;
  }
  return ranges;
}

/** The tokens after the `(` at `open`, up to the `)` that closes it, if any. */
function scanHeader(text: string, open: number) {
  const tokens: HeaderToken[] = [];
  let depth = 0;
  let index = open + 1;
  while (index < text.length) {
    const char = text[index];
    if (char === "#") {
      const end = text.indexOf("\n", index);
      index = end < 0 ? text.length : end;
      continue;
    }
    // Spaces, line breaks and the backslash that continues a line.
    if (/\s/.test(char) || char === "\\") {
      index++;
      continue;
    }
    NAME.lastIndex = index;
    const word = NAME.exec(text)?.[0];
    const after = index + (word?.length ?? 0);
    if (
      word &&
      !(
        (text[after] === '"' || text[after] === "'") &&
        STRING_PREFIX.test(word)
      )
    ) {
      tokens.push({
        kind: "name",
        text: word,
        start: index,
        end: after,
        depth,
      });
      index = after;
      continue;
    }
    if (text[after] === '"' || text[after] === "'") {
      const prefix = word ?? "";
      const { contentStart, contentEnd, end, closed } = readString(text, after);
      const raw = text.slice(contentStart, contentEnd);
      tokens.push({
        kind: "string",
        text: text.slice(index, end),
        start: index,
        end,
        depth,
        content: { start: contentStart, end: contentEnd },
        ...(closed && !/[bf]/i.test(prefix)
          ? { value: /r/i.test(prefix) ? raw : unescape(raw) }
          : {}),
      });
      index = end;
      continue;
    }
    if (")]}".includes(char)) {
      if (!depth) return { tokens, close: index };
      depth--;
    }
    // "==" and the other operators of two characters never name a keyword.
    const operator =
      /^(?:==|!=|<=|>=|:=|\*\*|->)/.exec(text.slice(index, index + 2))?.[0] ??
      char;
    tokens.push({
      kind: "op",
      text: operator,
      start: index,
      end: index + operator.length,
      depth,
    });
    if ("([{".includes(char)) depth++;
    index += operator.length;
  }
  return { tokens, close: -1 };
}

/**
 * The header of the class that subclasses `dp.Node`, read without running
 * Python: its bases and keywords, with where each one is written. The server
 * reads the same keywords in `python_contract.py`.
 */
export function nodeHeader(text: string, sdk = "dp"): NodeHeader | null {
  let ranges: [number, number][] | undefined;
  for (const match of text.matchAll(
    /^class[ \t]+([\p{XID_Start}_]\p{XID_Continue}*)[ \t]*\(/gmu,
  )) {
    // A class written in a docstring is text.
    ranges ??= textRanges(text);
    if (
      ranges.some(([start, end]) => match.index >= start && match.index < end)
    )
      continue;
    const open = match.index + match[0].length - 1;
    const { tokens, close } = scanHeader(text, open);
    if (close < 0) continue;
    const args: HeaderArgument[] = [];
    let current: HeaderToken[] = [];
    const end = () => {
      if (!current.length) return;
      const keyword =
        current[0].kind === "name" && current[1]?.text === "="
          ? current[0].text
          : undefined;
      args.push({
        start: current[0].start,
        end: current[current.length - 1].end,
        tokens: current,
        keyword,
        value: keyword ? current.slice(2) : [],
      });
      current = [];
    };
    for (const token of tokens) {
      if (token.kind === "op" && token.text === "," && !token.depth) end();
      else current.push(token);
    }
    end();
    const base = args[0]?.tokens.map((token) => token.text).join("");
    if (base === `${sdk}.Node` && !args[0].keyword)
      return { name: match[1], open, close, tokens, args };
  }
  return null;
}

/**
 * The keyword of a header, and the string its value holds when written as
 * literals: one string, or several next to each other, in parentheses or not.
 */
export function headerKeyword(header: NodeHeader, key: string) {
  const argument = header.args.find((arg) => arg.keyword === key);
  if (!argument) return undefined;
  let tokens = argument.value;
  // `("Split " "orders")` holds the same string as "Split orders".
  while (
    tokens.length > 2 &&
    tokens[0].text === "(" &&
    tokens[tokens.length - 1].text === ")" &&
    tokens.slice(1, -1).every((token) => token.depth > tokens[0].depth)
  )
    tokens = tokens.slice(1, -1);
  const strings =
    tokens.length > 0 &&
    tokens.every(
      (token) => token.kind === "string" && token.value !== undefined,
    );
  return {
    argument,
    value: strings ? tokens.map((token) => token.value).join("") : undefined,
    /** The string of a value written as one, where its text can be marked. */
    literal: strings && tokens.length === 1 ? tokens[0] : undefined,
  };
}

// Letters as Python's str.isupper() and str.islower() read them.
const UPPER = /\p{Uppercase}/u;
const LOWER = /\p{Lowercase}/u;
const TITLE = /\p{Lt}/u;
const isLower = (char = "") => LOWER.test(char);
function isUpper(text = "") {
  let cased = false;
  for (const char of text) {
    if (LOWER.test(char) || TITLE.test(char)) return false;
    if (UPPER.test(char)) cased = true;
  }
  return cased;
}
// The characters Python's str.strip() removes, unlike String.trim() for some.
const PYTHON_SPACE = new Set(
  "\t\n\v\f\r\u001c\u001d\u001e\u001f \u0085                 　",
);
function pythonStrip(text: string) {
  let start = 0;
  let end = text.length;
  while (start < end && PYTHON_SPACE.has(text[start])) start++;
  while (end > start && PYTHON_SPACE.has(text[end - 1])) end--;
  return text.slice(start, end);
}

/**
 * The label of a node without one, from its class name: `SplitOrders` reads
 * "Split orders". The server names it the same way, in `python_contract.py`.
 */
export function defaultPythonLabel(className: string) {
  // Python reads names in their NFKC form.
  const name = className.normalize("NFKC");
  const words: string[] = [];
  for (const part of name.split("_")) {
    [...part].forEach((char, index, chars) => {
      // A capital starts a word after a lowercase letter or a digit, and the
      // last capital of an acronym starts the next word: LoadCSV, HTTPRequest.
      if (
        !index ||
        (isUpper(char) &&
          (!isUpper(chars[index - 1]) || isLower(chars[index + 1])))
      )
        words.push("");
      words[words.length - 1] += char;
    });
  }
  if (!words.length) return name;
  const [[head, ...tail], ...rest] = words.map((word) => [...word]);
  // The label reads as a sentence; acronyms keep their capitals.
  return [
    head.toUpperCase() + tail.join(""),
    ...rest.map((chars) =>
      chars.length > 1 && isUpper(chars.join(""))
        ? chars.join("")
        : chars.join("").toLowerCase(),
    ),
  ].join(" ");
}

/** The label a Python node's code declares, else the one its class name gives. */
export function pythonLabel(text: string) {
  const header = nodeHeader(text, outlinePython(text).sdk ?? "dp");
  if (!header) return undefined;
  const label = headerKeyword(header, "label")?.value;
  return (label && pythonStrip(label)) || defaultPythonLabel(header.name);
}

export type NodeKeyword = "label" | "icon" | "color";
export const NODE_KEYWORDS: readonly NodeKeyword[] = ["label", "icon", "color"];

/**
 * Code whose node class declares these keywords: a value is written in place,
 * or added after the keywords that come before it here, and an empty one
 * removes the keyword. Code without a node class stays as it is.
 */
export function withNodeKeywords(
  code: string,
  change: Partial<Record<NodeKeyword, string>>,
) {
  let text = code;
  const sdk = outlinePython(code).sdk ?? "dp";
  const newline = /\r\n/.test(code) ? "\r\n" : "\n";
  for (const key of NODE_KEYWORDS) {
    if (!Object.hasOwn(change, key)) continue;
    const header = nodeHeader(text, sdk);
    if (!header) return code;
    const literal = change[key] ? JSON.stringify(change[key]) : null;
    const found = headerKeyword(header, key)?.argument;
    if (found) {
      if (literal) {
        const value = found.value[0]?.start ?? found.tokens[1].end;
        text = text.slice(0, value) + literal + text.slice(found.end);
        continue;
      }
      const lineStart = text.lastIndexOf("\n", found.start - 1) + 1;
      const lineEnd = text.indexOf("\n", found.end);
      const own =
        lineStart > header.open && !text.slice(lineStart, found.start).trim();
      const after = text.slice(found.end, lineEnd < 0 ? text.length : lineEnd);
      // A keyword on a line of its own goes with its line, comment included.
      if (own && lineEnd >= 0 && /^\s*,?\s*(?:#[^\n]*)?$/.test(after))
        text = text.slice(0, lineStart) + text.slice(lineEnd + 1);
      // A keyword that starts a line goes with the comma after it, if any,
      // which keeps a comment on the line before.
      else if (own)
        text =
          text.slice(0, found.start) +
          text.slice(found.end + (/^\s*,[ \t]*/.exec(after)?.[0].length ?? 0));
      // Else with the comma before it: the base always comes first.
      else
        text =
          text.slice(0, header.args[header.args.indexOf(found) - 1].end) +
          text.slice(found.end);
      continue;
    }
    if (!literal) continue;
    const earlier = NODE_KEYWORDS.slice(0, NODE_KEYWORDS.indexOf(key));
    let anchor = header.args[0];
    for (const arg of header.args)
      if (arg.keyword && (earlier as string[]).includes(arg.keyword))
        anchor = arg;
    const lineStart = text.lastIndexOf("\n", anchor.start - 1) + 1;
    const indent = text.slice(lineStart, anchor.start);
    // One argument per line stays one per line.
    const own = lineStart > header.open && !indent.trim();
    text =
      text.slice(0, anchor.end) +
      (own ? `,${newline}${indent}` : ", ") +
      `${key}=${literal}` +
      text.slice(anchor.end);
  }
  return text;
}

/** What the cursor in a node's class header is about to complete. */
export type HeaderCursor =
  | { kind: "keyword"; prefix: string; given: string[] }
  | { kind: "value"; key: string; prefix: string };

export function headerCursor(
  text: string,
  offset: number,
): HeaderCursor | null {
  const header = nodeHeader(text, outlinePython(text).sdk ?? "dp");
  if (!header || offset <= header.open || offset > header.close) return null;
  for (const arg of header.args)
    for (const token of arg.tokens) {
      const content = token.content;
      if (!content || offset < content.start || offset > content.end) continue;
      return arg.keyword && arg.value.length === 1 && arg.value[0] === token
        ? {
            kind: "value",
            key: arg.keyword,
            prefix: text.slice(content.start, offset),
          }
        : null;
    }
  let index = header.tokens.findIndex((token) => token.end > offset);
  if (index < 0) index = header.tokens.length;
  let previous = header.tokens[index - 1];
  // A name typed right before the cursor is the keyword being completed.
  const typing =
    previous?.kind === "name" && previous.end === offset ? previous : undefined;
  if (typing) previous = header.tokens[index - 2];
  if (previous?.text !== "," || previous.depth) return null;
  const line = text.slice(previous.end, typing?.start ?? offset);
  // A comment on the cursor's line completes nothing.
  if (line.slice(line.lastIndexOf("\n") + 1).includes("#")) return null;
  return {
    kind: "keyword",
    prefix: typing?.text ?? "",
    given: header.args.flatMap((arg) =>
      arg.keyword && arg.tokens[0] !== typing ? [arg.keyword] : [],
    ),
  };
}
