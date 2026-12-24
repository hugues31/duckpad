import { expect, it } from "vitest";
import {
  editSemantics,
  formatMeasure,
  nameProblem,
  outputSemantics,
  provesUnique,
  relationshipName,
  storedMeasure,
  withDefinition,
} from "./semantics";
import type { Bundle } from "./types";

const project = (semantics: Bundle["semantics"] = null) =>
  ({
    flow: {
      id: "sales",
      name: "Sales",
      nodes: [
        { id: "orders", position: { x: 0, y: 0 } },
        { id: "premium", component: "ranked", position: { x: 0, y: 0 } },
      ],
      edges: [],
    },
    templates: {},
    components: {
      ranked: {
        nodes: [
          { id: "top", component: "sorted", position: { x: 0, y: 0 } },
          { id: "other", position: { x: 0, y: 0 } },
        ],
        edges: [],
        outputs: { report: { node: "top", port: "rows" } },
      },
      sorted: {
        nodes: [{ id: "sort", position: { x: 0, y: 0 } }],
        edges: [],
        outputs: { rows: { node: "sort", port: "result" } },
      },
    },
    documentation: {},
    semantics,
  }) as unknown as Bundle;
const revenue = { name: "revenue", formula: "SUM(amount)" };

it("reads the definitions of a component output from the node that computes it", () => {
  const output = { node: "premium", port: "report" };
  expect(outputSemantics(project(), output).key).toBe("premium:report");
  const inner = { "premium::top::sort:result": { measures: [revenue] } };
  expect(outputSemantics(project(inner), output)).toMatchObject({
    key: "premium::top::sort:result",
    semantics: { measures: [revenue], relationships: [], notes: "" },
  });
  // The definitions written on the output itself win.
  const own = { ...inner, "premium:report": { notes: "Premium only." } };
  expect(outputSemantics(project(own), output)).toMatchObject({
    key: "premium:report",
    semantics: { measures: [], notes: "Premium only." },
  });
});

it("keeps unknown fields and removes what becomes empty", () => {
  const bundle = project({
    "orders:result": { measures: [revenue], owner: "finance" },
  });
  editSemantics(bundle, "orders:result", (entry) => {
    entry.measures = [];
    entry.synonyms.push("sales");
  });
  expect(bundle.semantics).toEqual({
    "orders:result": { owner: "finance", synonyms: ["sales"] },
  });
  const only = project({ "orders:result": { measures: [revenue] } });
  editSemantics(only, "orders:result", (entry) => {
    entry.measures = [];
  });
  expect(only.semantics).toBeNull();
  expect(() => editSemantics(project("{"), "orders:result", () => {})).toThrow(
    "semantics.json",
  );
});

it("stores a measure without its defaults and in its place", () => {
  const stored = storedMeasure(
    {
      name: " margin ",
      formula: " SUM(margin) ",
      description: " ",
      format: "number",
      synonyms: [],
    },
    { ...revenue, owner: "finance" } as typeof revenue,
  );
  expect(stored).toEqual({
    name: "margin",
    formula: "SUM(margin)",
    owner: "finance",
  });
  const orders = { name: "orders", formula: "COUNT(*)" };
  expect(withDefinition([revenue, orders], stored, "revenue")).toEqual([
    stored,
    orders,
  ]);
  expect(withDefinition([orders], stored)).toEqual([orders, stored]);
});

it("accepts names that SQL can use as they are, whatever their case", () => {
  expect(nameProblem("margin_rate", [revenue])).toBeNull();
  for (const name of ["2nd", "margin rate", "marge_élevée", "a".repeat(101)])
    expect(nameProblem(name, [])).toBe("semanticsNameInvalid");
  expect(nameProblem("Revenue", [revenue])).toBe("semanticsNameTaken");
  expect(relationshipName("customers", [])).toBe("customers");
  expect(
    relationshipName("customers", [
      { name: "Customers" },
      { name: "customers_2" },
    ]),
  ).toBe("customers_3");
});

it("formats values as their measure says", () => {
  expect(formatMeasure(0.4183, "percent", "en")).toBe("41.83%");
  expect(formatMeasure("166954.20", "EUR", "en")).toBe("€166,954.20");
  expect(formatMeasure(1234.56789, "number", "en")).toBe("1,234.5679");
  expect(formatMeasure(null, "EUR", "en")).toBe("—");
  expect(formatMeasure("2026-07-01", "number", "en")).toBe("2026-07-01");
  expect(formatMeasure(true, "number", "en")).toBe("true");
});

it("trusts a key only while its test passes", () => {
  const tested = { columns: ["order_id"], test: "unique", passed: true };
  expect(provesUnique(tested, ["order_id", "line"])).toBe(true);
  expect(provesUnique(tested, ["line"])).toBe(false);
  expect(provesUnique({ ...tested, passed: false }, ["order_id"])).toBe(false);
  expect(provesUnique(null, ["order_id"])).toBe(false);
});
