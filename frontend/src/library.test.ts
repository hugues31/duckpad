import { describe, expect, it } from "vitest";
import en from "./locales/en.json";
import type { TranslationKey } from "./i18n";
import {
  filterLibraryProjects,
  groupLibraryProjects,
  matchesLibraryItem,
  type LibraryItem,
} from "./library";

const t = (key: TranslationKey) => en[key];

const node = (id: string, extra = {}) => ({
  id,
  position: { x: 0, y: 0 },
  params: {},
  ...extra,
});

const ITEMS: LibraryItem[] = [
  {
    project: "self",
    project_name: "Current project",
    kind: "templates",
    id: "mine",
    name: "Mine",
    definition: { label: "Mine", language: "sql" },
    worktree: "wt_self",
    commit: "aaa",
  },
  {
    project: "zeta",
    project_name: "Zeta Analytics",
    kind: "templates",
    id: "clean_orders",
    name: "Clean orders",
    definition: {
      label: "Clean orders",
      description: "Remove cancelled rows before scoring.",
      language: "sql",
      inputs: ["raw_orders"],
      outputs: ["clean"],
      parameters: [{ name: "status", type: "text" }],
    },
    worktree: "wt_zeta",
    commit: "bbb",
  },
  {
    project: "alpha",
    project_name: "Alpha Warehouse",
    kind: "templates",
    id: "score.py",
    name: "Risk score",
    definition: {
      label: "Risk score",
      description: "Compute Python customer risk score.",
      language: "python",
      inputs: ["customers"],
      outputs: ["scored"],
      parameters: [{ name: "threshold", type: "number" }],
    },
    worktree: "wt_alpha",
    commit: "ccc",
  },
  {
    project: "alpha",
    project_name: "Alpha Warehouse",
    kind: "components",
    id: "regional_report",
    name: "Regional report",
    definition: {
      name: "Regional report",
      description: "Summarize revenue per region.",
      nodes: [node("summary"), node("scoring", { component: "scoring" })],
      edges: [],
      inputs: { orders: { node: "summary", port: "orders" } },
      outputs: { report: { node: "summary", port: "result" } },
      parameters: { region: { type: "text" } },
    },
    worktree: "wt_alpha",
    commit: "ccc",
  },
  {
    project: "alpha",
    project_name: "Alpha Warehouse",
    kind: "components",
    id: "scoring",
    name: "Scoring",
    definition: {
      name: "Scoring",
      nodes: [node("score", { language: "python", template: "score.py" })],
      edges: [],
    },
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
    expect(projects[0].componentCount).toBe(2);
    expect(projects[0].templateCount).toBe(1);
    expect(projects[0].items.map((item) => item.id)).toEqual([
      "regional_report",
      "scoring",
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

  it("reads interfaces like the palette and finds Python in nested components", () => {
    const [alpha] = groupLibraryProjects(ITEMS, "self", t);
    const [report, scoring, score] = alpha.items;
    expect(report.choice.signature).toMatchObject({
      kind: "component",
      inputs: ["orders"],
      outputs: ["report"],
      parameters: [{ name: "region", type: "text" }],
    });
    expect(score.choice.signature.kind).toBe("transform");
    expect([report.python, scoring.python, score.python]).toEqual([
      true,
      true,
      true,
    ]);
    const [zeta] = groupLibraryProjects(ITEMS, "self", t).slice(1);
    expect(zeta.items[0].python).toBe(false);
  });

  it("matches definitions on every word across their metadata", () => {
    const [alpha] = groupLibraryProjects(ITEMS, "self", t);
    const matching = (query: string) =>
      alpha.items
        .filter((item) => matchesLibraryItem(item, query, t))
        .map((item) => item.id);
    expect(matching("python threshold")).toEqual(["score.py"]);
    expect(matching("region")).toEqual(["regional_report"]);
    expect(matching("report template")).toEqual([]);
  });
});
