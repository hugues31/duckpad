import type {
  ChangeStatus,
  ComparisonReport,
  EntityChange,
  MergeConflict,
} from "./gitTypes";
import { conflictPath, SEMANTICS_FIELDS } from "./conflicts";
import { nodeInterface, type NodeInterface, type PathPart } from "./graph";
import {
  countLabel,
  nodeLabel,
  templateLabel,
  type Translate,
  type TranslationKey,
} from "./i18n";
import { nodeCodePath } from "./nodeCode";
import type {
  Bundle,
  FlowEdge,
  FlowNode,
  Graph,
  Json,
  ParsedTemplate,
} from "./types";
import { fill } from "./variables";

/** A compared version as the canvas draws it: its definitions and the parsed code of its nodes. */
export interface VersionView {
  bundle: Bundle;
  parsed_templates: Record<string, ParsedTemplate>;
  parsed_nodes: Record<string, ParsedTemplate>;
}

export type Side = "before" | "after";

/** A comparison with the definitions of both versions, as comparisons and reviews return it. */
export type ComparedReport = ComparisonReport & {
  sides?: Record<Side, VersionView>;
};

/**
 * How a change shows on the canvas. A modification that only moved an element
 * is `moved`, shown apart from the changes that matter to people reading it.
 */
export type DisplayStatus =
  Exclude<ChangeStatus, "modified"> | "modified" | "moved";

export const displayStatus = (
  entity: EntityChange | undefined,
): DisplayStatus =>
  !entity
    ? "unchanged"
    : entity.status === "modified" &&
        entity.categories.length > 0 &&
        entity.categories.every((category) => category === "layout")
      ? "moved"
      : entity.status;

/** The scope of a graph: "" for the flow, `component/<definition>` inside a component. */
export const scopeOf = (path: PathPart[]) =>
  path.length ? `component/${path[path.length - 1].definition}` : "";

/**
 * The breadcrumb opening a component scope from the flow, through the first
 * instance found in either version, or null when no instance reaches it.
 */
export function pathToScope(
  views: Record<Side, VersionView>,
  scope: string,
): PathPart[] | null {
  if (!scope) return [];
  const target = scope.slice("component/".length);
  const queue: { definition: string | null; path: PathPart[] }[] = [
    { definition: null, path: [] },
  ];
  const seen = new Set<string>();
  while (queue.length) {
    const { definition, path } = queue.shift()!;
    for (const side of ["after", "before"] as const) {
      const graph = scopeGraph(
        views[side],
        definition ? `component/${definition}` : "",
      );
      for (const node of graph.nodes) {
        if (!node.component || seen.has(node.component)) continue;
        const next = [
          ...path,
          {
            instance: node.id,
            definition: node.component,
            label: node.label || node.id,
          },
        ];
        if (node.component === target) return next;
        seen.add(node.component);
        queue.push({ definition: node.component, path: next });
      }
    }
  }
  return null;
}

export const nodeEntity = (scope: string, id: string) =>
  `${scope ? scope + "/" : ""}node/${id}`;
const edgeEntity = (scope: string, id: string) =>
  `${scope ? scope + "/" : ""}edge/${id}`;

const EMPTY_GRAPH: Graph = { nodes: [], edges: [] };

/** A version's graph at a scope; an absent component has an empty graph. */
export function scopeGraph(view: VersionView | undefined, scope: string) {
  const bundle = view?.bundle;
  const graph = !bundle
    ? undefined
    : scope
      ? bundle.components?.[scope.slice("component/".length)]
      : bundle.flow;
  return {
    nodes: graph?.nodes || EMPTY_GRAPH.nodes,
    edges: graph?.edges || EMPTY_GRAPH.edges,
  };
}

/** The parsed code of a node: its own file, else its template. */
function localDefinition(view: VersionView, node: FlowNode, scope: string) {
  const parent = scope ? scope.slice("component/".length) : undefined;
  return (
    view.parsed_nodes?.[nodeCodePath(node.id, parent, node.language)] ||
    (node.template ? view.parsed_templates?.[node.template] : undefined) ||
    {}
  );
}

/** A node's ports, kind and parameters in the version that holds it. */
export function versionInterface(
  view: VersionView,
  node: FlowNode,
  scope: string,
): NodeInterface {
  return nodeInterface(
    node,
    view.parsed_templates || {},
    view.bundle.components || {},
    { [node.id]: localDefinition(view, node, scope) },
  );
}

export interface SceneNode {
  /** The node's entity, which the change list and the details panel name. */
  entity: string;
  node: FlowNode;
  /** The version the node is drawn from. */
  side: Side;
  signature: NodeInterface;
  label: string;
  status: DisplayStatus;
  /** Absent from the version shown: drawn at its position in the other one. */
  ghost: boolean;
  /** Changes inside a component instance, nested components included. */
  inside: number;
  /** A processing change upstream may change its results. */
  impacted: boolean;
  /** A merge conflict on the node, or inside the component. */
  conflict: boolean;
}

export interface SceneEdge {
  entity: string;
  edge: FlowEdge;
  status: DisplayStatus;
  ghost: boolean;
}

export interface SceneOptions {
  /** The version drawn; elements only in the other one are ghosts. */
  side: Side;
  /** Show moves as changes rather than as unchanged elements. */
  moves: boolean;
  /** Entities with a merge conflict. */
  conflicts?: Set<string>;
  /** The expanded instance path of the opened component, ending with "::". */
  prefix?: string;
}

/** Entities that changed, by ID, as the canvas and the list show them. */
export function entityIndex(report: ComparisonReport) {
  return new Map(report.entities.map((entity) => [entity.id, entity]));
}

/** Count the shown changes inside a component definition, through nested instances. */
function changesInside(
  definition: string,
  report: ComparisonReport,
  views: Record<Side, VersionView>,
  options: SceneOptions,
  seen = new Set<string>(),
): { count: number; conflict: boolean } {
  if (seen.has(definition)) return { count: 0, conflict: false };
  seen.add(definition);
  const scope = `component/${definition}`;
  let count = 0;
  let conflict = false;
  for (const entity of report.entities) {
    if (entity.scope !== scope) continue;
    const status = displayStatus(entity);
    if (status !== "unchanged" && (options.moves || status !== "moved"))
      count += 1;
    if (options.conflicts?.has(entity.id)) conflict = true;
  }
  const nested = new Set(
    (["before", "after"] as const).flatMap((side) =>
      scopeGraph(views[side], scope).nodes.flatMap((node) =>
        node.component ? [node.component] : [],
      ),
    ),
  );
  for (const inner of nested) {
    const found = changesInside(inner, report, views, options, seen);
    count += found.count;
    conflict ||= found.conflict;
  }
  return { count, conflict };
}

/**
 * The graph drawn at a scope: the nodes and links of the version shown, and as
 * ghosts those only in the other version, each with its change.
 */
export function buildScene(
  report: ComparisonReport,
  views: Record<Side, VersionView>,
  scope: string,
  options: SceneOptions,
  t: Translate,
) {
  const entities = entityIndex(report);
  const shown = options.side;
  const other: Side = shown === "after" ? "before" : "after";
  const graphs = {
    [shown]: scopeGraph(views[shown], scope),
    [other]: scopeGraph(views[other], scope),
  } as Record<Side, ReturnType<typeof scopeGraph>>;
  const prefix = options.prefix || "";
  // A step whose own definition is unchanged may still read changed inputs or variables.
  // Each impacted path also marks the instances that contain it.
  const impacted = new Set(
    [
      ...(report.impact?.direct || []),
      ...(report.impact?.downstream || []),
    ].flatMap((path) =>
      path
        .split("::")
        .map((_, index, parts) => parts.slice(0, index + 1).join("::")),
    ),
  );
  const isImpacted = (id: string) => impacted.has(prefix + id);
  const statusOf = (entity: EntityChange | undefined) => {
    const status = displayStatus(entity);
    return status === "moved" && !options.moves ? "unchanged" : status;
  };
  const nodes: SceneNode[] = [];
  const present = new Set<string>();
  for (const side of [shown, other]) {
    for (const node of graphs[side].nodes) {
      if (present.has(node.id)) continue;
      present.add(node.id);
      const view = views[side];
      let entity = nodeEntity(scope, node.id);
      const signature = versionInterface(view, node, scope);
      const inside = node.component
        ? changesInside(node.component, report, views, options)
        : { count: 0, conflict: false };
      let status = statusOf(entities.get(entity));
      // A step whose shared code changed changes with it: it stands for that change.
      const template =
        node.template && entities.get(`template/${node.template}`);
      if (
        status === "unchanged" &&
        template &&
        template.categories.includes("processing")
      ) {
        entity = template.id;
        status = statusOf(template);
      }
      nodes.push({
        entity,
        node,
        side,
        signature,
        label: nodeLabel(node, signature, t),
        status,
        ghost: side !== shown,
        inside: inside.count,
        impacted:
          (status === "unchanged" || status === "moved") && isImpacted(node.id),
        conflict: !!options.conflicts?.has(entity) || inside.conflict,
      });
    }
  }
  // A link is drawn only between ports its ends still have.
  const ports = new Map(
    nodes.map((item) => [
      item.node.id,
      {
        inputs: new Set(item.signature.inputs),
        outputs: new Set(item.signature.outputs),
      },
    ]),
  );
  const edges: SceneEdge[] = [];
  const drawn = new Set<string>();
  for (const side of [shown, other]) {
    for (const edge of graphs[side].edges) {
      if (drawn.has(edge.id)) continue;
      drawn.add(edge.id);
      const source = ports.get(edge.source);
      const target = ports.get(edge.target);
      if (
        !source?.outputs.has(edge.source_handle) ||
        !target?.inputs.has(edge.target_handle)
      )
        continue;
      const entity = edgeEntity(scope, edge.id);
      edges.push({
        entity,
        edge,
        status: statusOf(entities.get(entity)),
        ghost: side !== shown,
      });
    }
  }
  return { nodes, edges };
}

/** The entity of the element a merge conflict is about. */
export function conflictEntity(path: string) {
  const { file, parts } = conflictPath(path);
  const code = file.match(
    /^(?:nodes\/|components\/([^/]+)\/)([^/]+)\.(?:sql|py)$/,
  );
  if (code) return nodeEntity(code[1] ? `component/${code[1]}` : "", code[2]);
  const component = file.match(/^components\/([^/]+)\.json$/)?.[1];
  if (file === "flow.json" || component) {
    const scope = component ? `component/${component}` : "";
    if (parts[0] === "nodes" && parts[1]) return nodeEntity(scope, parts[1]);
    if (parts[0] === "edges" && parts[1]) return edgeEntity(scope, parts[1]);
    return scope || "flow";
  }
  const template = file.match(/^templates\/(.+?)(?:\.sql)?$/)?.[1];
  if (template) return `template/${template}`;
  if (file === "variables.json" && parts[0]) return `variable/${parts[0]}`;
  return `file/${file}`;
}

export const conflictEntities = (conflicts: MergeConflict[]) =>
  new Set(conflicts.map((conflict) => conflictEntity(conflict.path)));

/** A value as people read it: text as written, a variable by its name. */
export function valueText(value: Json | undefined): string {
  if (value === undefined || value === null || value === "") return "—";
  // An empty list or mapping says as little as an absent one.
  if (typeof value === "object" && !Object.keys(value).length) return "—";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean")
    return String(value);
  if (Array.isArray(value))
    return value.every((item) => item === null || typeof item !== "object")
      ? value.map((item) => valueText(item)).join(", ")
      : compact(value);
  if (typeof value.$var === "string") return `{{ ${value.$var} }}`;
  return compact(value);
}

function compact(value: Json) {
  const text = JSON.stringify(value);
  return text.length > 120 ? text.slice(0, 119) + "…" : text;
}

const fieldOf = (value: unknown, field: string): Json | undefined =>
  typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, Json>)[field]
    : undefined;

/** The value at a `a/b/c` path of a compared definition. */
export const pathValue = (value: unknown, path: string): Json | undefined =>
  path === "value" && (value === null || typeof value !== "object")
    ? (value as Json)
    : (path.split("/").reduce<unknown>(fieldOf, value) as Json | undefined);

/** One line of what changed, with the values before and after when they read well. */
export interface ChangeLine {
  /** What changed, such as "Status" or "Renamed". */
  label: string;
  before?: string;
  after?: string;
  /** A long text's change in a few words, instead of both texts. */
  summary?: string;
  /** The line opens the code difference. */
  code?: "sql" | "python" | "text";
  /** The field paths the line covers. */
  fields: string[];
}

/** The parameter declared under a name by a node's template or component, if any. */
function parameterLabel(
  views: Record<Side, VersionView> | undefined,
  entity: EntityChange,
  name: string,
) {
  if (!views || entity.kind !== "node") return undefined;
  for (const side of ["after", "before"] as const) {
    const node = (
      side === "after" ? entity.after : entity.before
    ) as FlowNode | null;
    if (!node) continue;
    const parameter = versionInterface(
      views[side],
      node,
      entity.scope,
    ).parameters?.find((item) => item.name === name);
    if (parameter?.label) return parameter.label;
  }
  return undefined;
}

const humanize = (name: string) =>
  name.replace(/[_-]+/g, " ").replace(/^./, (first) => first.toUpperCase());

/** The fields of measures, relationships and other definitions, as the Semantics tab names them. */
const DEFINITION_FIELDS: Record<string, TranslationKey> = {
  ...SEMANTICS_FIELDS,
  formula: "semanticsFormula",
  description: "semanticsMeaning",
  format: "semanticsFormat",
  dataset: "semanticsPublishedDataset",
  columns: "semanticsMatchingColumns",
  dismissed: "semanticsDismissed",
};

/** Field paths grouped by what people recognize: a parameter, the code, the label… */
function groupFields(fields: string[]) {
  const groups = new Map<string, string[]>();
  for (const field of fields) {
    const [head, second] = field.split("/");
    const key =
      head === "params" || head === "values" ? `${head}/${second}` : head;
    groups.set(key, [...(groups.get(key) || []), field]);
  }
  return groups;
}

/** What changed in an element, in words, from its changed fields. */
/** Texts longer than this, or on several lines, change in a summary rather than in full. */
const LONG_TEXT = 80;
export const isLongText = (text: string) =>
  text.includes("\n") || text.length > LONG_TEXT;

/** A long text's change in a few words: the paragraphs it rewrote, added or removed. */
export function textChangeSummary(before: string, after: string, t: Translate) {
  const paragraphs = (text: string) =>
    text
      .split(/\n\s*\n/)
      .map((part) => part.trim())
      .filter((part) => part && part !== "—");
  const old = paragraphs(before);
  const next = paragraphs(after);
  const added = next.filter((part) => !old.includes(part)).length;
  const removed = old.filter((part) => !next.includes(part)).length;
  const rewritten = Math.min(added, removed);
  return (
    (
      [
        [rewritten, "paragraphChangedOne", "paragraphChangedMany"],
        [added - rewritten, "paragraphAddedOne", "paragraphAddedMany"],
        [removed - rewritten, "paragraphRemovedOne", "paragraphRemovedMany"],
      ] as const
    )
      .filter(([count]) => count > 0)
      .map(([count, one, many]) => countLabel(t, count, one, many))
      .join(", ") || t("textReformatted")
  );
}

export function describeChange(
  entity: EntityChange,
  t: Translate,
  views?: Record<Side, VersionView>,
): ChangeLine[] {
  if (entity.status === "added" || entity.status === "removed") return [];
  const read = (side: Side, path: string) =>
    pathValue(side === "after" ? entity.after : entity.before, path);
  const values = (path: string) => {
    const before = valueText(read("before", path));
    const after = valueText(read("after", path));
    return isLongText(before) || isLongText(after)
      ? { summary: textChangeSummary(before, after, t) }
      : { before, after };
  };
  if (entity.kind === "template" || entity.kind === "file") {
    const code = entity.file.endsWith(".py")
      ? "python"
      : entity.file.endsWith(".sql")
        ? "sql"
        : "text";
    return [
      {
        label: t(
          entity.categories.includes("processing")
            ? code === "python"
              ? "changePythonCode"
              : code === "sql"
                ? "changeSqlCode"
                : "changeFileContent"
            : "changeDescriptions",
        ),
        code,
        fields: entity.fields,
      },
    ];
  }
  if (entity.kind === "edge") {
    return [{ label: t("changeRewired"), fields: entity.fields }];
  }
  const lines: ChangeLine[] = [];
  for (const [key, fields] of groupFields(entity.fields)) {
    const [head, name] = key.split("/");
    if (head === "position" || head === "selected") {
      lines.push({ label: t("changeMoved"), fields });
    } else if (head === "label" || head === "name") {
      lines.push({ label: t("changeRenamed"), ...values(head), fields });
    } else if (head === "sql") {
      const python =
        (entity.after as FlowNode | null)?.language === "python" ||
        entity.file.endsWith(".py");
      lines.push({
        label: t(python ? "changePythonCode" : "changeSqlCode"),
        code: python ? "python" : "sql",
        fields,
      });
    } else if (head === "params" && name) {
      lines.push({
        label: parameterLabel(views, entity, name) || humanize(name),
        ...values(key),
        fields,
      });
    } else if (head === "values" && name) {
      lines.push({
        label: t("changeValueIn").replace("{environment}", name),
        ...values(key),
        fields,
      });
    } else if (head === "muted") {
      lines.push({
        label: t(read("after", "muted") ? "changeMuted" : "changeUnmuted"),
        fields,
      });
    } else if (head === "template") {
      lines.push({ label: t("changeTemplate"), ...values(key), fields });
    } else if (
      ["measure", "relationship", "semantics"].includes(entity.kind) &&
      Object.hasOwn(DEFINITION_FIELDS, head)
    ) {
      lines.push({
        label: t(DEFINITION_FIELDS[head]),
        ...(fields.length === 1 && fields[0] === head ? values(head) : {}),
        fields,
      });
    } else if (head === "description" || head === "documentation") {
      lines.push({ label: t("changeDescription"), fields });
    } else if (head === "value" && entity.kind === "documentation") {
      lines.push({ label: t("changeText"), ...values(head), fields });
    } else if (fields.length === 1 && !fields[0].includes("/")) {
      lines.push({ label: humanize(head), ...values(head), fields });
    } else {
      lines.push({
        label: humanize(fields[0].replaceAll("/", " · ")),
        ...(fields.length === 1 ? values(fields[0]) : {}),
        fields,
      });
    }
  }
  // A field written differently with the same meaning, such as `{}` then absent.
  return lines.filter(
    (line) => line.before === undefined || line.before !== line.after,
  );
}

/**
 * The name of an element where its place is shown apart: a node in a
 * component by its own label, without the component's name.
 */
export function elementName(
  entity: EntityChange,
  place: string,
  t?: Translate,
) {
  if (entity.id === "documentation/project" && t)
    return t("projectDocumentation");
  if (entity.kind === "measure" && t)
    return fill(t("measureNamed"), {
      name: entity.id.split("/").slice(2).join("/"),
    });
  if (entity.kind === "relationship" && t)
    return fill(t("relationshipNamed"), {
      name: entity.id.split("/").slice(2).join("/"),
    });
  if (entity.kind === "semantics" && t) return t("results_semantics");
  if (entity.kind === "node") {
    const node = (entity.after ?? entity.before) as FlowNode | null;
    if (node?.label) return node.label;
  }
  return place && entity.name.startsWith(place + " / ")
    ? entity.name.slice(place.length + 3)
    : entity.name;
}

/** The name of a template as the palette shows it. */
export const templateName = (entity: EntityChange, t: Translate) =>
  entity.kind === "template"
    ? templateLabel(entity.id.slice("template/".length), entity.name, t)
    : entity.name;

/** Which list group an element belongs to: what it changes for people reading it. */
export function changeGroup(entity: EntityChange) {
  const status = displayStatus(entity);
  if (status === "moved") return "layout";
  if (entity.categories.includes("processing") || status !== "modified")
    return entity.kind === "documentation" ? "documentation" : "processing";
  return "documentation";
}

/** A link added or removed with one of its nodes, which says nothing more than the node. */
function impliedLink(entity: EntityChange, appeared: Set<string>) {
  if (entity.kind !== "edge" || entity.status === "modified") return false;
  const edge = entity.after ?? entity.before;
  return (
    !!edge &&
    (appeared.has(nodeEntity(entity.scope, edge.source)) ||
      appeared.has(nodeEntity(entity.scope, edge.target)))
  );
}

/** The changes listed, the most significant first: processing, then names and documentation. */
export function listedChanges(report: ComparisonReport, moves: boolean) {
  const order = { processing: 0, documentation: 1, layout: 2 };
  const appeared = new Set(
    report.entities
      .filter(
        (entity) =>
          entity.kind === "node" &&
          (entity.status === "added" || entity.status === "removed"),
      )
      .map((entity) => entity.id),
  );
  return (
    report.entities
      .filter((entity) => entity.status !== "unchanged")
      .filter((entity) => moves || displayStatus(entity) !== "moved")
      // The flow's own entry holds the canvas viewport and the project name: not a step.
      .filter(
        (entity) =>
          !(
            entity.kind === "flow" &&
            entity.categories.every((c) => c === "layout")
          ),
      )
      .filter((entity) => !impliedLink(entity, appeared))
      .sort(
        (a, b) =>
          order[changeGroup(a)] - order[changeGroup(b)] ||
          Number(a.kind === "edge") - Number(b.kind === "edge"),
      )
  );
}

/** How many changes of each kind the summary counts. */
export function changeCounts(report: ComparisonReport, moves: boolean) {
  const counts: Partial<Record<DisplayStatus, number>> = {};
  for (const entity of listedChanges(report, moves)) {
    const status = displayStatus(entity);
    counts[status] = (counts[status] || 0) + 1;
  }
  return counts;
}
