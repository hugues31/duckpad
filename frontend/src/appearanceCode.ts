/**
 * Read and write the icon and the color of a node's code: `@icon` and
 * `@color` directives in SQL, keywords of the node class in Python.
 */
import { appearanceName } from "./nodeIcons";
import {
  APPEARANCE_KEYS,
  knownAppearance,
  type Appearance,
} from "./nodeAppearance";
import {
  headerKeyword,
  nodeHeader,
  outlinePython,
  withNodeKeywords,
} from "./pythonNode";
import { readDirective, type TemplateProblem } from "./sqlTemplate";

// A new directive goes after the last of those that precede it here.
const HEADER = ["label", "description", "icon", "color"];

/**
 * A node's code with a change to its appearance: a name is written on its
 * directive or keyword, added after the label when the code has none, and an
 * undefined name removes it. What the change does not mention stays as it is
 * written, even a name Duckpad cannot show.
 */
export function withAppearance(
  code: string,
  language: string | undefined,
  change: Appearance,
) {
  if (language === "python")
    return withNodeKeywords(
      code,
      Object.fromEntries(
        APPEARANCE_KEYS.filter((key) => Object.hasOwn(change, key)).map(
          (key) => [key, appearanceName(change[key])],
        ),
      ),
    );
  // Lines keep their own endings, which the server reads the same way.
  const parts = code.split(/(\r\n|\r|\n)/);
  const lines: { text: string; end: string }[] = [];
  for (let index = 0; index < parts.length; index += 2)
    lines.push({ text: parts[index], end: parts[index + 1] ?? "" });
  const newline = lines.find((line) => line.end)?.end ?? "\n";
  const keyOf = (line: { text: string }) => readDirective(line.text)?.key;
  const remove = (index: number) => {
    // The code ends as it did, with or without a last line break.
    if (index === lines.length - 1 && index > 0)
      lines[index - 1].end = lines[index].end;
    lines.splice(index, 1);
  };
  for (const key of APPEARANCE_KEYS) {
    if (!Object.hasOwn(change, key)) continue;
    const name = appearanceName(change[key]);
    const text = `-- @${key} ${name}`;
    const declared = lines.flatMap((line, index) =>
      keyOf(line) === key ? [index] : [],
    );
    if (declared.length) {
      // One directive remains, so the editor and the server agree on the name in effect.
      for (const index of declared.slice(1).reverse()) remove(index);
      if (name) lines[declared[0]].text = text;
      else remove(declared[0]);
    } else if (name) {
      const earlier = HEADER.slice(0, HEADER.indexOf(key));
      let after = -1;
      lines.forEach((line, index) => {
        if (earlier.includes(keyOf(line) ?? "")) after = index;
      });
      const previous = lines[after];
      if (previous && !previous.end) {
        previous.end = newline;
        lines.splice(after + 1, 0, { text, end: "" });
      } else lines.splice(after + 1, 0, { text, end: newline });
    }
  }
  return lines.map((line) => line.text + line.end).join("");
}

/** The 1-based line and column of an offset, as the editor counts them. */
function located(text: string, offset: number) {
  const lines = text.slice(0, offset).split(/\r\n|\r|\n/);
  return { line: lines.length, column: lines[lines.length - 1].length + 1 };
}

/**
 * The icon and color names of a Python node class that Duckpad does not know:
 * the server refuses them, as a type checker does. SQL templates report
 * theirs with their other problems, in `lintTemplate`.
 */
export function lintPythonAppearance(text: string): TemplateProblem[] {
  const header = nodeHeader(text, outlinePython(text).sdk ?? "dp");
  if (!header) return [];
  return APPEARANCE_KEYS.flatMap((key) => {
    const literal = headerKeyword(header, key)?.literal;
    if (literal?.value === undefined || !literal.content) return [];
    // Names are exact, as in their Literal type: "Teal" is not a color.
    const name = literal.value;
    if (knownAppearance(key, name) && name === appearanceName(name)) return [];
    const { line, column } = located(text, literal.content.start);
    // A name on one line: only the line it starts on is underlined otherwise.
    const end = located(text, literal.content.end);
    return [
      {
        code: key === "icon" ? "unknownIcon" : "unknownColor",
        subject: name,
        severity: "error",
        line,
        column,
        endColumn: end.line === line ? end.column : column + 1,
      } satisfies TemplateProblem,
    ];
  });
}
