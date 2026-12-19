import type { Bundle, Documentation } from "./types";

const isObject = (value: unknown): value is Record<string, unknown> =>
  !!value && typeof value === "object" && !Array.isArray(value);

const texts = (value: unknown): Record<string, string> =>
  isObject(value)
    ? (Object.fromEntries(
        Object.entries(value).filter(([, text]) => typeof text === "string"),
      ) as Record<string, string>)
    : {};

const read = new WeakMap<object, Documentation>();

/**
 * The descriptions of documentation.json that have their documented shape, like
 * `project_schema.documentation` on the server. The bundle keeps the file as
 * written, so that saves never lose what this release cannot read; the editor
 * reports the rest among its problems.
 */
export function readableDocumentation(
  bundle: Bundle | null | undefined,
): Documentation {
  const documentation: unknown = bundle?.documentation;
  if (!isObject(documentation)) return {};
  let readable = read.get(documentation);
  if (!readable) {
    const { project, nodes, datasets, columns } = documentation;
    readable = {
      ...(typeof project === "string" ? { project } : {}),
      nodes: texts(nodes),
      datasets: texts(datasets),
      columns: Object.fromEntries(
        Object.entries(isObject(columns) ? columns : {})
          .filter(([, value]) => isObject(value))
          .map(([key, value]) => [key, texts(value)]),
      ),
    };
    read.set(documentation, readable);
  }
  return readable;
}
