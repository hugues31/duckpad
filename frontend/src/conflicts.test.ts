import { describe, expect, it } from "vitest";
import {
  changedCharacters,
  changedLine,
  combinedFiles,
  conflictDrafts,
  conflictPath,
  conflictTitle,
  definitionLines,
} from "./conflicts";
import en from "./locales/en.json";
import type { Conflict, Json } from "./types";
import type { MergeConflict } from "./gitTypes";
import type { Translate } from "./i18n";

const t: Translate = (key) => en[key];
const value = (value: Json, present = true) => ({ value, present });
const field = (path: string, incoming: Json): MergeConflict => ({
  path,
  choice: null,
  base: value("base"),
  current: value("saved"),
  incoming: value(incoming),
});
const conflict = (
  fields: MergeConflict[],
  merged: Record<string, string>,
): Conflict => ({
  id: "review",
  revision: "revision",
  paths: fields.map((f) => f.path),
  fields,
  merged,
  base: {},
  current: {},
  proposal: {},
});

describe("conflict content", () => {
  it("patches semantic node IDs and escaped keys while preserving independent changes", () => {
    const path = "flow.json/nodes/filter/params/a~1b";
    const review = conflict([field(path, "incoming")], {
      "flow.json": JSON.stringify({
        nodes: [
          { id: "other" },
          {
            id: "filter",
            label: "Saved label",
            params: { "a/b": "incoming", independent: 42 },
          },
        ],
      }),
      "README.md": "Saved docs",
    });
    const drafts = conflictDrafts(review);
    drafts[path].text = "combined";
    const result = combinedFiles(review, drafts);
    expect(JSON.parse(result["flow.json"]).nodes[1]).toEqual({
      id: "filter",
      label: "Saved label",
      params: { "a/b": "combined", independent: 42 },
    });
    expect(result["README.md"]).toBe("Saved docs");
    expect(JSON.parse(review.merged["flow.json"]).nodes[1].params["a/b"]).toBe(
      "incoming",
    );
  });

  it("preserves numeric, null and empty values and rejects malformed JSON", () => {
    const review = conflict([field("variables.json/count/default", 3)], {
      "variables.json": '{"count":{"default":3}}',
    });
    const drafts = conflictDrafts(review);
    drafts[review.paths[0]].text = "false";
    expect(
      JSON.parse(combinedFiles(review, drafts)["variables.json"]).count.default,
    ).toBe(false);
    drafts[review.paths[0]].text = "null";
    expect(
      JSON.parse(combinedFiles(review, drafts)["variables.json"]).count.default,
    ).toBeNull();
    drafts[review.paths[0]].text = "invalid";
    expect(() => combinedFiles(review, drafts)).toThrow();
  });

  it("deletes only a selected file or field and locates shared views by name", () => {
    const review = conflict(
      [
        field("README.md", "note"),
        field("views.json/report:result/My~1view/limit", 30),
      ],
      {
        "README.md": "note",
        "views.json":
          '{"report:result":[{"name":"My/view","limit":30,"sort":[]}]}',
      },
    );
    const drafts = conflictDrafts(review);
    drafts["README.md"].present = false;
    drafts[review.paths[1]].text = "50";
    const result = combinedFiles(review, drafts);
    expect(result).not.toHaveProperty("README.md");
    expect(JSON.parse(result["views.json"])["report:result"][0]).toEqual({
      name: "My/view",
      limit: 50,
      sort: [],
    });
    drafts[review.paths[1]].present = false;
    expect(
      JSON.parse(combinedFiles(review, drafts)["views.json"])[
        "report:result"
      ][0],
    ).not.toHaveProperty("limit");
  });

  it("resolves a conflicting chart as a whole entry located by name", () => {
    const bars = { name: "Bars", spec: { mark: "bar" } };
    const lines = { name: "Lines", spec: { mark: "line" } };
    const path = "charts.json/report::rank:result/Bars";
    const review = conflict(
      [field(path, { ...bars, spec: { mark: "area" } })],
      {
        "charts.json": JSON.stringify({
          "report::rank:result": [bars, lines],
        }),
      },
    );
    const drafts = conflictDrafts(review);
    drafts[path].text = JSON.stringify({ ...bars, spec: { mark: "point" } });
    expect(JSON.parse(combinedFiles(review, drafts)["charts.json"])).toEqual({
      "report::rank:result": [{ ...bars, spec: { mark: "point" } }, lines],
    });
    // Choosing the side that deleted the chart removes only that chart.
    drafts[path].present = false;
    expect(JSON.parse(combinedFiles(review, drafts)["charts.json"])).toEqual({
      "report::rank:result": [lines],
    });
  });

  it("names nodes, component nodes and variables with raw paths only as fallback", () => {
    const files = {
      "flow.json": '{"nodes":[{"id":"report","label":"Revenue report"}]}',
      "components/nested.json":
        '{"name":"Nested","nodes":[{"id":"filter","template":"filter"}]}',
      "templates/filter.sql": "-- @label Filter\nSELECT 1;",
    };
    expect(conflictTitle("nodes/report.sql", t, [files])).toBe(
      "Revenue report · SQL",
    );
    expect(
      conflictTitle("components/nested.json/nodes/filter/params/condition", t, [
        files,
      ]),
    ).toBe("Filter · condition");
    expect(conflictTitle("variables.json/status/default", t, [files])).toBe(
      "Variable status · Default value",
    );
    expect(
      conflictTitle("flow.json/nodes/report/params/minimum", t, [
        { "flow.json": "{" },
        files,
      ]),
    ).toBe("Revenue report · minimum");
    // Node fields and the project documentation use the interface's names.
    expect(conflictTitle("flow.json/nodes/report/label", t, [files])).toBe(
      "Revenue report · Display name",
    );
    expect(
      conflictTitle("flow.json/nodes/report/params/label", t, [files]),
    ).toBe("Revenue report · label");
    expect(conflictTitle("README.md", t, [files])).toBe(
      "Project documentation",
    );
    expect(conflictPath("components/nested/filter.sql")).toEqual({
      file: "components/nested/filter.sql",
      parts: [],
    });
  });

  it("names Python nodes by their label keyword or class", () => {
    const files = {
      "flow.json": JSON.stringify({
        nodes: [
          { id: "split", language: "python" },
          { id: "labeled", language: "python" },
        ],
      }),
      "nodes/split.py":
        "import duckpad as dp\n\n\nclass Split(dp.Node):\n    pass\n",
      "nodes/labeled.py":
        'import duckpad as dp\n\n\nclass Split(dp.Node, label="Revenue split"):\n    pass\n',
      "modules/helpers.py": "class Helper(Base):\n    pass\n",
    };
    expect(conflictTitle("nodes/split.py", t, [files])).toBe("Split · Code");
    expect(conflictTitle("nodes/labeled.py", t, [files])).toBe(
      "Revenue split · Code",
    );
    expect(
      conflictTitle("flow.json/nodes/labeled/params/minimum", t, [files]),
    ).toBe("Revenue split · minimum");
    expect(conflictTitle("modules/helpers.py", t, [files])).toBe("helpers.py");
  });

  it("uses shared names and component paths in conflict headings", () => {
    const names = {
      report: [{ label: "Revenue report", template: "sql" }],
      filter: [{ label: "Filter", template: "filter" }],
      "components/nested/filter": [
        { label: "Reporting" },
        { label: "Filter", template: "filter" },
      ],
    };
    const title = (path: string) => conflictTitle(path, t, [], [], names);
    expect(title("nodes/report.sql")).toBe("Revenue report · SQL");
    expect(title("flow.json/nodes/filter/params/condition")).toBe(
      "Filter · condition",
    );
    expect(title("components/nested.json/nodes/filter/params/condition")).toBe(
      "Reporting / Filter · condition",
    );
    expect(title("components/nested/filter.sql")).toBe(
      "Reporting / Filter · SQL",
    );
    expect(title("flow.json/nodes/unknown/label")).toBe(
      "unknown · Display name",
    );
  });
});

it("highlights separate character changes without marking unchanged text", () => {
  const before = "status = 'paid' AND total > 100";
  const after = "status = 'held' AND total > 200";
  const [removed, added] = changedCharacters(before, after);
  expect([...removed].map((i) => before[i]).join("")).toBe("pai1");
  expect([...added].map((i) => after[i]).join("")).toBe("hel2");
  expect(changedCharacters("", "")).toEqual([new Set(), new Set()]);
  expect(changedCharacters("a".repeat(2000), "b".repeat(2000))[0].size).toBe(
    2000,
  );
});

it("tells versions of a whole file apart by the first line each changed", () => {
  const value = (text: string) => ({ present: true, value: text });
  const base = value("SELECT\n  amount AS net_amount\nFROM orders");
  const mine = value(
    "SELECT\n  amount - fees AS amount_after_fees\nFROM orders",
  );
  expect(changedLine(mine, base)).toBe("amount - fees AS amount_after_fees");
  expect(changedLine(base, mine)).toBe("amount AS net_amount");
  expect(changedLine({ present: false, value: null }, base)).toBe("");
});

describe("conflicts on the meaning of published datasets", () => {
  const path = "semantics.json/orders:result/measures/revenue";
  const names = { orders: [{ label: "Order margin" }] };
  const measure = (formula: string) => ({ name: "revenue", formula });

  it("names the dataset, the section and the measure", () => {
    expect(conflictTitle(path, t, [], [], names)).toBe(
      "Order margin · Measures · revenue",
    );
    expect(
      conflictTitle("semantics.json/orders:result/grain", t, [], [], names),
    ).toBe("Order margin · One row per");
  });

  it("shows only the parts of a measure or a relationship that differ", () => {
    const point = {
      ...field(path, {
        ...measure("SUM(cost)"),
        description: "Revenue.",
        synonyms: ["sales", "turnover"],
      }),
      current: {
        present: true,
        value: { ...measure("SUM(net)"), description: "Revenue." },
      },
      base: { present: false, value: null },
    };
    expect(definitionLines(point, "incoming")).toEqual([
      { label: "semanticsSynonyms", value: "sales, turnover" },
      { label: "semanticsFormula", value: "SUM(cost)" },
    ]);
    expect(definitionLines(point, "current")).toEqual([
      { label: "semanticsSynonyms", value: "" },
      { label: "semanticsFormula", value: "SUM(net)" },
    ]);
    const link = (columns: Json) => ({ present: true, value: { columns } });
    expect(
      definitionLines(
        {
          ...point,
          base: link({ customer: "id" }),
          current: link({ customer: "id", shop: "shop_id" }),
          incoming: link({ customer: "code" }),
        },
        "current",
      ),
    ).toEqual([
      {
        label: "semanticsMatchingColumns",
        value: "customer = id, shop = shop_id",
      },
    ]);
    expect(definitionLines(field("flow.json/name", "A"), "base")).toBeNull();
  });

  it("replaces one measure, or restores it with the list the other side removed", () => {
    const orders = { name: "orders", formula: "COUNT(*)" };
    const combine = (merged: Json) => {
      const review = conflict([field(path, measure("SUM(net)"))], {
        "semantics.json": JSON.stringify(merged),
      });
      return JSON.parse(
        combinedFiles(review, conflictDrafts(review))["semantics.json"],
      );
    };
    expect(
      combine({ "orders:result": { measures: [measure("SUM(a)"), orders] } }),
    ).toEqual({ "orders:result": { measures: [measure("SUM(net)"), orders] } });
    expect(combine({})).toEqual({
      "orders:result": { measures: [measure("SUM(net)")] },
    });
  });
});
