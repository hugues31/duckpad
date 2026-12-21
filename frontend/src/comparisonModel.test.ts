import { describe, expect, it } from "vitest";
import {
  buildScene,
  changeCounts,
  conflictEntity,
  describeChange,
  displayStatus,
  elementName,
  listedChanges,
  pathToScope,
  valueText,
  type Side,
  type VersionView,
} from "./comparisonModel";
import type { ComparisonReport, EntityChange } from "./gitTypes";
import type { Translate, TranslationKey } from "./i18n";
import en from "./locales/en.json";
import type { Bundle, FlowNode, Graph } from "./types";

const t: Translate = (key: TranslationKey) => en[key];

const filter = {
  label: "Filter",
  inputs: ["source"],
  outputs: ["result"],
  parameters: [{ name: "status", label: "Order status", type: "string" }],
};

function view(flow: Graph, components: Bundle["components"] = {}): VersionView {
  return {
    bundle: { flow, components } as Bundle,
    parsed_templates: { filter } as VersionView["parsed_templates"],
    parsed_nodes: {},
  };
}

const node = (id: string, extra: Partial<FlowNode> = {}): FlowNode => ({
  id,
  template: "filter",
  label: id.toUpperCase(),
  params: {},
  position: { x: 0, y: 0 },
  ...extra,
});
const edge = (source: string, target: string) => ({
  id: `${source}_${target}`,
  source,
  source_handle: "result",
  target,
  target_handle: "source",
});

function change(
  id: string,
  status: EntityChange["status"],
  extra: Partial<EntityChange> = {},
): EntityChange {
  const kind = id.split("/").at(-2) as EntityChange["kind"];
  return {
    id,
    kind,
    name: id,
    file: "flow.json",
    scope: "",
    before: null,
    after: null,
    status,
    fields: [],
    categories: status === "modified" ? ["processing"] : [],
    ...extra,
  } as EntityChange;
}

function report(
  entities: EntityChange[],
  downstream: string[] = [],
): ComparisonReport {
  return {
    entities,
    counts: {},
    categories: { processing: 0, documentation: 0, layout: 0 },
    diagnostics: [],
    impact: { downstream, direct: [] } as unknown as ComparisonReport["impact"],
  };
}

describe("the annotated flow", () => {
  const before = view({
    nodes: [node("a"), node("b"), node("d")],
    edges: [edge("a", "b"), edge("a", "d")],
  });
  const after = view({
    nodes: [node("a", { params: { status: "paid" } }), node("c"), node("d")],
    edges: [edge("a", "c"), edge("a", "d")],
  });
  const views: Record<Side, VersionView> = { before, after };
  const compared = report(
    [
      change("node/a", "modified", { fields: ["params/status"] }),
      change("node/b", "removed"),
      change("node/c", "added"),
      change("edge/a_b", "removed"),
      change("edge/a_c", "added"),
    ],
    ["d"],
  );

  it("draws the version shown and, as ghosts, what only the other one has", () => {
    const scene = buildScene(
      compared,
      views,
      "",
      { side: "after", moves: false },
      t,
    );
    expect(
      scene.nodes.map((item) => [item.node.id, item.status, item.ghost]),
    ).toEqual([
      ["a", "modified", false],
      ["c", "added", false],
      ["d", "unchanged", false],
      ["b", "removed", true],
    ]);
    expect(
      scene.edges.map((item) => [item.edge.id, item.status, item.ghost]),
    ).toEqual([
      ["a_c", "added", false],
      ["a_d", "unchanged", false],
      ["a_b", "removed", true],
    ]);
    // An unchanged step after a processing change may change.
    expect(scene.nodes.find((item) => item.node.id === "d")?.impacted).toBe(
      true,
    );
  });

  it("shows the earlier version with the added elements as ghosts", () => {
    const scene = buildScene(
      compared,
      views,
      "",
      { side: "before", moves: false },
      t,
    );
    expect(
      scene.nodes.filter((item) => item.ghost).map((item) => item.node.id),
    ).toEqual(["c"]);
  });

  it("marks the steps whose shared code changed, standing for that change", () => {
    const scene = buildScene(
      report([change("template/filter", "modified", { kind: "template" })]),
      views,
      "",
      { side: "after", moves: false },
      t,
    );
    const a = scene.nodes.find((item) => item.node.id === "a");
    expect([a?.entity, a?.status]).toEqual(["template/filter", "modified"]);
  });

  it("marks an unchanged step reading a changed variable", () => {
    const changed = report([change("variable/status", "modified")]);
    changed.impact = {
      ...changed.impact,
      direct: ["a"],
      downstream: ["d"],
    } as ComparisonReport["impact"];
    const scene = buildScene(
      changed,
      views,
      "",
      { side: "after", moves: false },
      t,
    );
    expect(
      scene.nodes.filter((item) => item.impacted).map((item) => item.node.id),
    ).toEqual(["a", "d"]);
  });

  it("counts the changes inside a component, nested ones included, and marks conflicts", () => {
    const inner = {
      name: "Inner",
      nodes: [node("x")],
      edges: [],
      inputs: {},
      outputs: {},
    };
    const outer = {
      name: "Outer",
      nodes: [
        {
          id: "nested",
          component: "inner",
          params: {},
          position: { x: 0, y: 0 },
        },
      ],
      edges: [],
      inputs: {},
      outputs: {},
    };
    const both = view(
      {
        nodes: [
          {
            id: "box",
            component: "outer",
            params: {},
            position: { x: 0, y: 0 },
          },
        ],
        edges: [],
      },
      { inner, outer } as unknown as Bundle["components"],
    );
    const scene = buildScene(
      report([
        change("component/inner/node/x", "modified", {
          scope: "component/inner",
        }),
        change("component/outer/node/nested", "modified", {
          scope: "component/outer",
          categories: ["layout"],
        }),
      ]),
      { before: both, after: both },
      "",
      {
        side: "after",
        moves: false,
        conflicts: new Set(["component/inner/node/x"]),
      },
      t,
    );
    // The move inside counts only when moves are shown.
    expect([scene.nodes[0].inside, scene.nodes[0].conflict]).toEqual([1, true]);
    expect(
      pathToScope({ before: both, after: both }, "component/inner"),
    ).toEqual([
      { instance: "box", definition: "outer", label: "box" },
      { instance: "nested", definition: "inner", label: "nested" },
    ]);
  });
});

describe("the list of changes", () => {
  it("leaves out moves, the flow's viewport and the links of added or removed steps", () => {
    const entities = [
      change("node/b", "removed"),
      change("edge/a_b", "removed", {
        kind: "edge",
        before: edge("a", "b"),
      } as Partial<EntityChange>),
      change("edge/a_d", "modified", {
        kind: "edge",
        before: edge("a", "d"),
        after: edge("a", "d"),
      } as Partial<EntityChange>),
      change("node/m", "modified", { categories: ["layout"] }),
      change("flow", "modified", { kind: "flow", categories: ["layout"] }),
      change("node/r", "modified", { categories: ["documentation"] }),
    ];
    expect(
      listedChanges(report(entities), false).map((item) => item.id),
    ).toEqual(["node/b", "edge/a_d", "node/r"]);
    expect(
      listedChanges(report(entities), true).map((item) => item.id),
    ).toContain("node/m");
    expect(changeCounts(report(entities), false)).toEqual({
      removed: 1,
      modified: 2,
    });
    expect(displayStatus(entities[3])).toBe("moved");
  });
});

describe("changes in words", () => {
  const views = {
    before: view({ nodes: [], edges: [] }),
    after: view({ nodes: [], edges: [] }),
  };

  it("names a parameter by its label and shows variables by name", () => {
    const lines = describeChange(
      change("node/a", "modified", {
        before: node("a", { params: { status: "paid" } }),
        after: node("a", { params: { status: { $var: "wanted" } } }),
        fields: ["params/status"],
      } as Partial<EntityChange>),
      t,
      views,
    );
    expect(lines).toEqual([
      {
        label: "Order status",
        before: "paid",
        after: "{{ wanted }}",
        fields: ["params/status"],
      },
    ]);
  });

  it("describes renames, code and values per environment", () => {
    const lines = describeChange(
      change("node/a", "modified", {
        before: { ...node("a", { label: "Old" }), sql: "SELECT 1" } as FlowNode,
        after: { ...node("a", { label: "New" }), sql: "SELECT 2" } as FlowNode,
        fields: ["label", "sql"],
      } as Partial<EntityChange>),
      t,
      views,
    );
    expect(
      lines.map((line) => [line.label, line.before, line.after, line.code]),
    ).toEqual([
      ["Name", "Old", "New", undefined],
      ["SQL query", undefined, undefined, "sql"],
    ]);
    expect(
      describeChange(
        change("variable/limit", "modified", {
          kind: "variable",
          before: { values: { dev: 1 } },
          after: { values: { dev: 2 } },
          fields: ["values/dev"],
        } as Partial<EntityChange>),
        t,
      )[0],
    ).toMatchObject({ label: "Value in dev", before: "1", after: "2" });
  });

  it("leaves out a field written differently with the same meaning", () => {
    expect(
      describeChange(
        change("variable/status", "modified", {
          kind: "variable",
          before: { default: "paid", environments: {} },
          after: { default: "refunded" },
          fields: ["default", "environments"],
        } as Partial<EntityChange>),
        t,
      ).map((line) => [line.before, line.after]),
    ).toEqual([["paid", "refunded"]]);
  });

  it("reads values as people write them", () => {
    expect(valueText(null)).toBe("—");
    expect(valueText({})).toBe("—");
    expect(valueText([])).toBe("—");
    expect(valueText(["a", 2])).toBe("a, 2");
    expect(valueText({ $var: "x" })).toBe("{{ x }}");
    expect(valueText({ a: "x".repeat(200) })).toHaveLength(120);
  });

  it("names a step in a component without repeating the component", () => {
    const nested = change("component/c/node/rank", "modified", {
      name: "Report / Rank",
      scope: "component/c",
      after: node("rank", { label: "Rank by revenue" }),
    } as Partial<EntityChange>);
    expect(elementName(nested, "Report")).toBe("Rank by revenue");
    expect(
      elementName(
        change("component/c/edge/e", "added", {
          kind: "edge",
          name: "Report / A → B",
        }),
        "Report",
      ),
    ).toBe("A → B");
  });
});

it("finds the element of each merge conflict", () => {
  expect(conflictEntity("flow.json/nodes/paid/params/status")).toBe(
    "node/paid",
  );
  expect(conflictEntity("components/report.json/edges/e1")).toBe(
    "component/report/edge/e1",
  );
  expect(conflictEntity("components/report/rank.sql")).toBe(
    "component/report/node/rank",
  );
  expect(conflictEntity("nodes/paid.py")).toBe("node/paid");
  expect(conflictEntity("templates/net_amounts.sql")).toBe(
    "template/net_amounts",
  );
  expect(conflictEntity("variables.json/limit/values/dev")).toBe(
    "variable/limit",
  );
  expect(conflictEntity("README.md")).toBe("file/README.md");
});

describe("long text changes", () => {
  const documentation = (before: string, after: string) =>
    ({
      id: "documentation/project",
      name: "project",
      kind: "documentation",
      file: "README.md",
      scope: "",
      status: "modified",
      categories: ["documentation"],
      fields: ["value"],
      before,
      after,
    }) as unknown as EntityChange;

  it("summarizes the paragraphs a text change added, rewrote or removed", () => {
    const before = "# Revenue\n\nMonthly revenue by region.";
    const after =
      "# Revenue\n\nMonthly revenue by region, net of refunds.\n\nUpdated each night.";
    const [line] = describeChange(documentation(before, after), t);
    expect(line.label).toBe("Text");
    expect(line.summary).toBe("1 paragraph rewritten, 1 paragraph added");
    expect(line.before).toBeUndefined();
    expect(elementName(documentation(before, after), "", t)).toBe(
      "Project documentation",
    );
  });

  it("keeps short values in full", () => {
    const [line] = describeChange(documentation("Draft", "Final"), t);
    expect([line.before, line.after, line.summary]).toEqual([
      "Draft",
      "Final",
      undefined,
    ]);
  });
});
