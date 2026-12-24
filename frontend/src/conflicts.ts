import type {
  ConflictValue,
  EntityChange,
  MergeChoice,
  MergeConflict,
} from "./gitTypes";
import { templateLabel, type Translate, type TranslationKey } from "./i18n";
import type { Conflict, Json } from "./types";
import { displayNodeName, type NodeNames } from "./nodeNames";
import { conflictLabel } from "./variables";
import { templateCodePath } from "./nodeCode";
import { pythonLabel } from "./pythonNode";
import { CHARTS_FILE } from "./charts";
import { SEMANTICS_FILE } from "./semantics";

/** Node fields named as the inspector names them; parameters keep their own names. */
const NODE_FIELDS: Record<string, TranslationKey> = {
  label: "nodeLabel",
  description: "description",
};

/** Per-output files whose list entries are identified by `name` instead of `id`. */
const NAMED_FILES = new Set(["views.json", CHARTS_FILE, SEMANTICS_FILE]);

/** The parts of semantics.json, as the Semantics tab names them. */
export const SEMANTICS_FIELDS: Record<string, TranslationKey> = {
  measures: "semanticsMeasures",
  relationships: "semanticsRelationships",
  grain: "semanticsGrain",
  date: "semanticsDate",
  synonyms: "semanticsSynonyms",
  notes: "semanticsNotes",
  questions: "verifiedQuestions",
};

/** The fields of measures, relationships and other definitions, as the Semantics tab names them. */
export const DEFINITION_FIELDS: Record<string, TranslationKey> = {
  ...SEMANTICS_FIELDS,
  formula: "semanticsFormula",
  description: "semanticsMeaning",
  format: "semanticsFormat",
  dataset: "semanticsPublishedDataset",
  columns: "semanticsMatchingColumns",
  dismissed: "semanticsDismissed",
  query: "questionQuery",
  formulas: "questionFormulas",
  author: "questionAuthor",
  verified: "questionDate",
  closed: "questionClosed",
};

/** File name followed by the semantic JSON pointer used by the merge engine. */
export function conflictPath(path: string) {
  const [, file = path, pointer = ""] =
    path.match(/^(.*?\.(?:json|sql|py|md|toml))(\/.*)?$/) || [];
  return {
    file,
    parts: pointer
      ? pointer
          .slice(1)
          .split("/")
          .map((part) => part.replaceAll("~1", "/").replaceAll("~0", "~"))
      : [],
  };
}

const object = (value: Json | undefined): Record<string, Json> =>
  value && typeof value === "object" && !Array.isArray(value) ? value : {};

function definition(files: Record<string, string>, file: string) {
  try {
    return object(JSON.parse(files[file]));
  } catch {
    return {};
  }
}

/** The label a node's code declares: `-- @label` in SQL; `label=`, else the class name, in Python. */
function codeLabel(code: string | undefined, python: boolean) {
  if (python) return code === undefined ? undefined : pythonLabel(code);
  return code?.match(/^\s*--\s*@label\s+(.+)$/m)?.[1]?.trim();
}

/** Prefer a user label, then the code/component label, then the stable identifier. */
export function conflictTitle(
  path: string,
  t: Translate,
  versions: Record<string, string>[] = [],
  entities: EntityChange[] = [],
  names: NodeNames = {},
) {
  const variable = conflictLabel(path, t);
  if (variable) return variable;
  const { file, parts } = conflictPath(path);
  if (file === SEMANTICS_FILE && parts.length > 1) {
    const [output, section, ...rest] = parts;
    const id = output.slice(0, output.lastIndexOf(":"));
    const label = SEMANTICS_FIELDS[section];
    return [
      displayNodeName(names[id], id, t),
      label ? t(label) : section,
      ...rest,
    ].join(" · ");
  }
  const code = file.match(
    /^(?:nodes\/|components\/([^/]+)\/)([^/]+)\.(?:sql|py)$/,
  );
  const component = file.match(/^components\/([^/]+)\.json$/)?.[1] || code?.[1];
  const graphFile = code
    ? component
      ? `components/${component}.json`
      : "flow.json"
    : file;
  const node = code?.[2] || (parts[0] === "nodes" ? parts[1] : undefined);
  // Python node and template code; helper modules declare no node label.
  const pythonFile = /^(?:nodes|components|templates)\/.+\.py$/.test(file);
  const fields = parts.slice(node ? 2 : 0);
  const field = file.endsWith(".sql")
    ? t("sql")
    : pythonFile
      ? t("code")
      : node && fields.length === 1 && NODE_FIELDS[fields[0]]
        ? t(NODE_FIELDS[fields[0]])
        : fields.filter((part) => part !== "params").join(" · ");
  const entity = entities.find((item) =>
    node
      ? item.kind === "node" &&
        item.id === `${component ? `component/${component}/` : ""}node/${node}`
      : item.file === file &&
        (item.kind === "component" || item.kind === "template"),
  );
  // Names resolved by the server cover every version, including nodes removed from one.
  const named =
    node && names[component ? `components/${component}/${node}` : node];
  let name = named ? displayNodeName(named, node, t) : entity?.name;
  for (const files of versions) {
    if (name) break;
    const graph = definition(files, graphFile);
    const nodes = Array.isArray(graph.nodes) ? graph.nodes : [];
    const found = object(nodes.find((item) => object(item).id === node));
    const python = pythonFile || found.language === "python";
    const extension = python ? "py" : "sql";
    const template = String(found.template);
    const label = codeLabel(
      files[
        file.endsWith(".sql") || pythonFile
          ? file
          : `nodes/${node}.${extension}`
      ] ||
        files[
          `${component ? `components/${component}` : "nodes"}/${node}.${extension}`
        ] ||
        files[templateCodePath(template)],
      python,
    );
    const componentName =
      typeof found.component === "string"
        ? definition(files, `components/${found.component}.json`).name
        : undefined;
    if (node) {
      name =
        typeof found.label === "string" && found.label
          ? found.label
          : typeof componentName === "string"
            ? componentName
            : label && !python
              ? templateLabel(
                  String(
                    found.preset || found.template || found.origin || "sql",
                  ),
                  label,
                  t,
                )
              : label;
    } else {
      name = label || (typeof graph.name === "string" ? graph.name : undefined);
    }
  }
  name ||=
    node ||
    component ||
    (file === "flow.json"
      ? t("flow")
      : file === "README.md"
        ? t("projectDocumentation")
        : file.split("/").at(-1)!);
  return `${name}${field ? ` · ${field}` : ""}`;
}

export const valueText = (value: ConflictValue) =>
  !value.present
    ? ""
    : typeof value.value === "string"
      ? value.value
      : JSON.stringify(value.value, null, 2);

/** Names in a row; filters and periods as the file writes them. */
const partText = (value: Json) => {
  const written = JSON.stringify(value);
  return typeof value === "object" && written.includes("{")
    ? written
    : String(value);
};

/** A field of a definition in words: names in a row, matching columns as "a = b". */
export const definitionText = (value: Json | undefined): string =>
  Array.isArray(value)
    ? value.join(", ")
    : value && typeof value === "object"
      ? Object.entries(value)
          .map(([column, other]) => `${column} = ${partText(other)}`)
          .join(", ")
      : String(value ?? "");

/** The parts of a measure or a relationship that differ between the versions of a conflict. */
export function definitionLines(conflict: MergeConflict, choice: MergeChoice) {
  const { file, parts } = conflictPath(conflict.path);
  if (file !== SEMANTICS_FILE || parts.length !== 3) return null;
  const versions = (["base", "current", "incoming"] as const)
    .filter((side) => conflict[side].present)
    .map((side) => object(conflict[side].value));
  const own = object(conflict[choice].value);
  const lines = Object.entries(DEFINITION_FIELDS)
    .filter(
      ([field]) =>
        new Set(versions.map((version) => definitionText(version[field])))
          .size > 1,
    )
    .map(([field, label]) => ({ label, value: definitionText(own[field]) }));
  return lines.length ? lines : null;
}

/**
 * The first line of a file version that another version lacks: a few words
 * that tell versions of a whole file apart, such as the SQL line each changed.
 */
export function changedLine(value: ConflictValue, other: ConflictValue) {
  if (!value.present) return "";
  const before = new Set(
    valueText(other)
      .split("\n")
      .map((line) => line.trim()),
  );
  return (
    valueText(value)
      .split("\n")
      .map((line) => line.trim())
      .find((line) => line && !before.has(line)) ?? ""
  );
}

export interface ConflictDraft {
  text: string;
  present: boolean;
}
export const conflictDrafts = (
  conflict: Conflict,
): Record<string, ConflictDraft> =>
  Object.fromEntries(
    conflict.fields.map((field) => [
      field.path,
      {
        text: valueText(field.incoming),
        present: field.incoming.present,
      },
    ]),
  );

/** Apply only edited conflict values to the server's three-way merge. */
export function combinedFiles(
  conflict: Conflict,
  drafts: Record<string, ConflictDraft>,
) {
  const files = { ...conflict.merged };
  for (const field of conflict.fields) {
    const { file, parts } = conflictPath(field.path);
    const draft = drafts[field.path];
    if (!parts.length) {
      if (draft.present) files[file] = draft.text;
      else delete files[file];
      continue;
    }
    const source = field.incoming.present ? field.incoming : field.current;
    const value: Json =
      typeof source.value === "string"
        ? draft.text
        : draft.present
          ? JSON.parse(draft.text)
          : null;
    const root: Json = JSON.parse(files[file]);
    const identity = NAMED_FILES.has(file) ? "name" : "id";
    let parent = root;
    for (const part of parts.slice(0, -1)) {
      let next = Array.isArray(parent)
        ? parent.find((item) => object(item)[identity] === part)
        : object(parent)[part];
      // One side removed the last definition of an output, and its list with it.
      if (next === undefined && file === SEMANTICS_FILE) {
        next = part === "measures" || part === "relationships" ? [] : {};
        object(parent)[part] = next;
      }
      if (!next || typeof next !== "object")
        throw new Error(`Cannot edit ${field.path}`);
      parent = next;
    }
    const key = parts.at(-1)!;
    if (Array.isArray(parent)) {
      const index = parent.findIndex((item) => object(item)[identity] === key);
      if (draft.present) {
        if (index < 0) parent.push(value);
        else parent[index] = value;
      } else if (index >= 0) parent.splice(index, 1);
    } else if (parent && typeof parent === "object") {
      if (draft.present) parent[key] = value;
      else delete parent[key];
    }
    files[file] = JSON.stringify(root, null, 2) + "\n";
  }
  return files;
}

/** Changed character positions, with bounded work for very large field values. */
export function changedCharacters(
  before: string,
  after: string,
): [Set<number>, Set<number>] {
  const removed = new Set<number>(),
    added = new Set<number>();
  let start = 0;
  while (start < before.length && before[start] === after[start]) start++;
  let endA = before.length,
    endB = after.length;
  while (endA > start && endB > start && before[endA - 1] === after[endB - 1]) {
    endA--;
    endB--;
  }
  const a = before.slice(start, endA),
    b = after.slice(start, endB);
  if (a.length * b.length > 1_000_000) {
    for (let i = start; i < endA; i++) removed.add(i);
    for (let i = start; i < endB; i++) added.add(i);
    return [removed, added];
  }
  const width = b.length + 1;
  const lengths = new Uint32Array((a.length + 1) * width);
  for (let i = a.length - 1; i >= 0; i--)
    for (let j = b.length - 1; j >= 0; j--)
      lengths[i * width + j] =
        a[i] === b[j]
          ? 1 + lengths[(i + 1) * width + j + 1]
          : Math.max(lengths[(i + 1) * width + j], lengths[i * width + j + 1]);
  let i = 0,
    j = 0;
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && a[i] === b[j]) {
      i++;
      j++;
    } else if (
      i < a.length &&
      (j === b.length ||
        lengths[(i + 1) * width + j] >= lengths[i * width + j + 1])
    )
      removed.add(start + i++);
    else added.add(start + j++);
  }
  return [removed, added];
}

export function conflictCounts(conflicts: Pick<MergeConflict, "path">[]) {
  return conflicts.reduce(
    (counts, item) => {
      counts[conflictPath(item.path).parts.length ? "fields" : "files"]++;
      return counts;
    },
    { files: 0, fields: 0 },
  );
}
