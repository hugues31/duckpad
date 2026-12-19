import { expect, it } from "vitest";
import { definitionFiles, formatSettings } from "./RunConfiguration";
import type { RunDefinitions } from "./types";

it("formats non-secret settings on one line, keeping text values unquoted", () => {
  expect(
    formatSettings({ host: "db", port: 5432, ssl: true, schemas: ["a", "b"] }),
  ).toBe('host: db · port: 5432 · ssl: true · schemas: ["a","b"]');
  expect(formatSettings({})).toBe("");
});

it("lists executed definitions as project files, the flow first", () => {
  const files = definitionFiles({
    flow: { nodes: [], edges: [] } as unknown as RunDefinitions["flow"],
    templates: { clean: "select 1", "split.py": "print(1)" },
    node_sql: { "nodes/orders.sql": "select 2" },
    components: {
      cleanup: { nodes: [], edges: [] },
    } as unknown as RunDefinitions["components"],
  });
  expect(files.map(([path]) => path)).toEqual([
    "flow.json",
    "components/cleanup.json",
    "nodes/orders.sql",
    "templates/clean.sql",
    "templates/split.py",
  ]);
  expect(files[0][1]).toBe('{\n  "nodes": [],\n  "edges": []\n}');
  expect(Object.fromEntries(files)["templates/clean.sql"]).toBe("select 1");
});
