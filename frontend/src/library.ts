import { matchesWords } from "./Combobox";
import { containsPython, nodeInterface, type NodeChoice } from "./graph";
import { templateLabel, type Translate } from "./i18n";
import type { ComponentDefinition, ParsedTemplate } from "./types";

/** A template or component of a project's main branch, available for import. */
export type LibraryItem = {
  project: string;
  project_name: string;
  id: string;
  name: string;
  /** The main branch of the project. */
  worktree: string;
  commit: string;
} & (
  | { kind: "templates"; definition: ParsedTemplate }
  | { kind: "components"; definition: ComponentDefinition }
);

/** A library item with the interface the palette would show for it. */
export type LibraryEntry = LibraryItem & {
  choice: NodeChoice;
  /** Whether running it needs Python, directly or in a nested component. */
  python: boolean;
};

export interface LibraryProject {
  id: string;
  name: string;
  items: LibraryEntry[];
  templateCount: number;
  componentCount: number;
}

export interface ProjectMatch {
  project: LibraryProject;
  /** Whether the project's own name matched the query. */
  nameMatches: boolean;
  /** Definitions inside this project matching the query when non-empty. */
  matchingItems: LibraryEntry[];
}

const compareNames = (a: string, b: string) =>
  a.localeCompare(b, undefined, { sensitivity: "base" });

/** Unique stable key for a library definition across projects. */
export const libraryItemKey = (
  item: Pick<LibraryItem, "project" | "kind" | "id">,
) => `${item.project}:${item.kind}:${item.id}`;

/** Display name of a library definition, localizing default built-in labels. */
export const libraryItemName = (item: LibraryItem, t: Translate) =>
  item.kind === "templates"
    ? templateLabel(item.id, item.name, t)
    : item.name || item.id;

function entry(
  item: LibraryItem,
  components: Record<string, ComponentDefinition>,
): LibraryEntry {
  if (item.kind === "components")
    return {
      ...item,
      choice: {
        kind: "component",
        id: item.id,
        definition: item.definition,
        signature: nodeInterface({ component: item.id }, {}, components),
      },
      python: containsPython(components, item.id),
    };
  return {
    ...item,
    choice: {
      kind: "template",
      id: item.id,
      definition: item.definition,
      signature: nodeInterface(
        { template: item.id },
        { [item.id]: item.definition },
      ),
    },
    python: item.definition.language === "python",
  };
}

/** Group importable library items by source project, excluding the current project. */
export function groupLibraryProjects(
  items: LibraryItem[],
  currentProject: string,
  t: Translate,
): LibraryProject[] {
  const byProject = new Map<string, LibraryItem[]>();
  for (const item of items) {
    if (item.project === currentProject) continue;
    byProject.set(item.project, [...(byProject.get(item.project) ?? []), item]);
  }
  return [...byProject.values()]
    .map((projectItems) => {
      // Nested components resolve within their own project.
      const components = Object.fromEntries(
        projectItems.flatMap((item) =>
          item.kind === "components" ? [[item.id, item.definition]] : [],
        ),
      );
      const entries = projectItems
        .map((item) => entry(item, components))
        // Components first, then templates, alphabetically within each group.
        .sort(
          (a, b) =>
            (a.kind === b.kind ? 0 : a.kind === "components" ? -1 : 1) ||
            compareNames(libraryItemName(a, t), libraryItemName(b, t)) ||
            a.id.localeCompare(b.id),
        );
      const componentCount = entries.filter(
        (item) => item.kind === "components",
      ).length;
      return {
        id: projectItems[0].project,
        name: projectItems[0].project_name,
        items: entries,
        componentCount,
        templateCount: entries.length - componentCount,
      };
    })
    .sort((a, b) => compareNames(a.name, b.name) || a.id.localeCompare(b.id));
}

/** Whether a library definition matches every word in a search query. */
export function matchesLibraryItem(
  item: LibraryEntry,
  query: string,
  t: Translate,
): boolean {
  const trimmed = query.trim();
  if (!trimmed) return true;
  const { signature } = item.choice;
  const searchable = [
    libraryItemName(item, t),
    item.name,
    item.id,
    item.definition.description ?? "",
    item.kind === "components" ? t("component") : t("template"),
    item.python ? "python" : "sql",
    ...signature.inputs,
    ...signature.outputs,
    ...signature.parameters.map((parameter) => parameter.name),
  ].join(" ");
  return matchesWords(searchable, trimmed);
}

/** Filter projects by project name or by contained matching definitions. */
export function filterLibraryProjects(
  projects: LibraryProject[],
  query: string,
  t: Translate,
): ProjectMatch[] {
  const trimmed = query.trim();
  if (!trimmed) {
    return projects.map((project) => ({
      project,
      nameMatches: true,
      matchingItems: [],
    }));
  }
  const byName: ProjectMatch[] = [];
  const byNodes: ProjectMatch[] = [];
  for (const project of projects) {
    const nameMatches = matchesWords(project.name, trimmed);
    const matchingItems = project.items.filter((item) =>
      matchesLibraryItem(item, trimmed, t),
    );
    if (nameMatches) byName.push({ project, nameMatches, matchingItems });
    else if (matchingItems.length)
      byNodes.push({ project, nameMatches: false, matchingItems });
  }
  return [...byName, ...byNodes];
}
