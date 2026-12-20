import { describe, expect, it } from "vitest";
import en from "./locales/en.json";
import type { TranslationKey } from "./i18n";
import {
  filterLibraryProjects,
  filterProjectItems,
  groupLibraryProjects,
  libraryItemLanguage,
  type LibraryItem,
} from "./library";

const t = (key: TranslationKey) => en[key];

const ITEMS: LibraryItem[] = [
  {
    project: "self",
    project_name: "Current project",
    kind: "templates",
    id: "mine",
    name: "Mine",
    worktree: "wt_self",
    commit: "aaa",
  },
  {
    project: "zeta",
    project_name: "Zeta Analytics",
    kind: "templates",
    id: "clean_orders",
    name: "Clean orders",
    description: "Remove cancelled rows before scoring.",
    language: "sql",
    node_kind: "transform",
    inputs: ["raw_orders"],
    outputs: ["clean"],
    parameters: [{ name: "status", type: "text" }],
    worktree: "wt_zeta",
    commit: "bbb",
  },
  {
    project: "alpha",
    project_name: "Alpha Warehouse",
    kind: "templates",
    id: "score.py",
    name: "Risk score",
    description: "Compute Python customer risk score.",
    language: "python",
    node_kind: "transform",
    inputs: ["customers"],
    outputs: ["scored"],
    parameters: [{ name: "threshold", type: "number" }],
    worktree: "wt_alpha",
    commit: "ccc",
  },
  {
    project: "alpha",
    project_name: "Alpha Warehouse",
    kind: "components",
    id: "regional_report",
    name: "Regional report",
    description: "Summarize revenue per region.",
    language: "sql",
    node_kind: "component",
    inputs: ["orders"],
    outputs: ["report"],
    parameters: [{ name: "region", type: "text" }],
    node_count: 4,
    worktree: "wt_alpha",
    commit: "ccc",
  },
];

describe("library grouping and filtering", () => {
  it("excludes the current project, sorts projects alphabetically, and puts components before templates", () => {
    const projects = groupLibraryProjects(ITEMS, "self", t);
    expect(projects.map((project) => project.name)).toEqual([
      "Alpha Warehouse",
      "Zeta Analytics",
    ]);
    expect(projects[0].componentCount).toBe(1);
    expect(projects[0].templateCount).toBe(1);
    expect(projects[0].items.map((item) => item.id)).toEqual([
      "regional_report",
      "score.py",
    ]);
  });

  it("matches projects by project name first, then by contained definitions", () => {
    const projects = groupLibraryProjects(ITEMS, "self", t);
    const byName = filterLibraryProjects(projects, "zeta", t);
    expect(byName).toHaveLength(1);
    expect(byName[0].project.id).toBe("zeta");
    expect(byName[0].nameMatches).toBe(true);
    expect(byName[0].matchingItems).toEqual([]);

    const byNode = filterLibraryProjects(projects, "revenue", t);
    expect(byNode).toHaveLength(1);
    expect(byNode[0].project.id).toBe("alpha");
    expect(byNode[0].nameMatches).toBe(false);
    expect(byNode[0].matchingItems.map((item) => item.id)).toEqual([
      "regional_report",
    ]);

    const mixed = filterLibraryProjects(projects, "orders", t);
    expect(mixed.map((match) => match.project.id)).toEqual(["alpha", "zeta"]);
    expect(mixed.every((match) => !match.nameMatches)).toBe(true);
  });

  it("filters definitions inside a project by kind and multi-word query across metadata", () => {
    const [alpha] = groupLibraryProjects(ITEMS, "self", t);
    expect(
      filterProjectItems(alpha.items, "", "components", t).map((i) => i.id),
    ).toEqual(["regional_report"]);
    expect(
      filterProjectItems(alpha.items, "python threshold", "all", t).map(
        (i) => i.id,
      ),
    ).toEqual(["score.py"]);
    expect(filterProjectItems(alpha.items, "report", "templates", t)).toEqual(
      [],
    );
  });

  it("infers python language from .py ids when metadata omits language", () => {
    expect(
      libraryItemLanguage({
        project: "p",
        project_name: "P",
        kind: "templates",
        id: "script.py",
        name: "Script",
        worktree: "wt",
        commit: "abc",
      }),
    ).toBe("python");
  });
});
