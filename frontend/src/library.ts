import { matchesWords } from "./Combobox";
import { templateLabel, type Translate } from "./i18n";

export interface LibraryParameter {
  name: string;
  type: string;
}

/** A template or component of a project's main branch, available for import. */
export interface LibraryItem {
  project: string;
  project_name: string;
  kind: "templates" | "components";
  id: string;
  name: string;
  /** The main branch of the project. */
  worktree: string;
  commit: string;
  description?: string;
  language?: "sql" | "python";
  node_kind?: "source" | "transform" | "export" | "component";
  icon?: string;
  color?: string;
  inputs?: string[];
  outputs?: string[];
  parameters?: LibraryParameter[];
  node_count?: number;
}

export type LibraryKindFilter = "all" | "templates" | "components";

export interface LibraryProject {
  id: string;
  name: string;
  worktree: string;
  items: LibraryItem[];
  templateCount: number;
  componentCount: number;
}

export interface ProjectMatch {
  project: LibraryProject;
  /** Whether the project's own name matched the query. */
  nameMatches: boolean;
  /** Definitions inside this project matching the query when non-empty. */
  matchingItems: LibraryItem[];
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

/** Runtime language of a library definition. */
export const libraryItemLanguage = (item: LibraryItem): "sql" | "python" =>
  item.language ??
  (item.kind === "templates" && item.id.endsWith(".py") ? "python" : "sql");

/** Palette icon category class matching NodePalette styling. */
export const libraryIconCategory = (item: LibraryItem) => {
  if (item.kind === "components") return "components";
  if (item.node_kind === "source") return "sources";
  if (item.node_kind === "export") return "exports";
  return "transforms";
};

/** Group importable library items by source project, excluding the current project. */
export function groupLibraryProjects(
  items: LibraryItem[],
  currentProject: string,
  t: Translate,
): LibraryProject[] {
  const byProject = new Map<string, LibraryProject>();
  for (const item of items) {
    if (item.project === currentProject) continue;
    let group = byProject.get(item.project);
    if (!group) {
      group = {
        id: item.project,
        name: item.project_name,
        worktree: item.worktree,
        items: [],
        templateCount: 0,
        componentCount: 0,
      };
      byProject.set(item.project, group);
    }
    group.items.push(item);
    if (item.kind === "components") group.componentCount += 1;
    else group.templateCount += 1;
  }
  const projects = [...byProject.values()];
  for (const project of projects) {
    // Components first, then templates, alphabetically within each group.
    project.items.sort((a, b) => {
      if (a.kind !== b.kind) return a.kind === "components" ? -1 : 1;
      return (
        compareNames(libraryItemName(a, t), libraryItemName(b, t)) ||
        a.id.localeCompare(b.id)
      );
    });
  }
  projects.sort(
    (a, b) => compareNames(a.name, b.name) || a.id.localeCompare(b.id),
  );
  return projects;
}

/** Whether a library definition matches every word in a search query. */
export function matchesLibraryItem(
  item: LibraryItem,
  query: string,
  t: Translate,
): boolean {
  const trimmed = query.trim();
  if (!trimmed) return true;
  const searchable = [
    libraryItemName(item, t),
    item.name,
    item.id,
    item.description ?? "",
    libraryItemLanguage(item),
    item.kind === "components" ? t("component") : t("template"),
    ...(item.inputs ?? []),
    ...(item.outputs ?? []),
    ...(item.parameters ?? []).map((parameter) => parameter.name),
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

/** Filter one project's definitions by kind and search query. */
export function filterProjectItems(
  items: LibraryItem[],
  query: string,
  kind: LibraryKindFilter,
  t: Translate,
): LibraryItem[] {
  return items.filter(
    (item) =>
      (kind === "all" || item.kind === kind) &&
      matchesLibraryItem(item, query, t),
  );
}
