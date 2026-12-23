import { describe, expect, it } from "vitest";
import {
  datasetIdentifier,
  hasOutput,
  readiness,
  type ProposedColumn,
} from "./publishedDatasets";
import { dayAndTime } from "./relativeTime";
import type { Snapshot } from "./types";

describe("datasetIdentifier", () => {
  it.each([
    ["Order margin", "order_margin"],
    ["  Marge à l’été (2026) ", "marge_a_l_ete_2026"],
    ["2026 orders", "orders"],
    ["注文", ""],
    ["__", ""],
  ])("derives %s", (name, identifier) =>
    expect(datasetIdentifier(name)).toBe(identifier),
  );

  it("never ends with a separator once cut", () => {
    const identifier = datasetIdentifier(`${"a".repeat(79)} b`);
    expect(identifier).toBe("a".repeat(79));
  });
});

const column = (
  name: string,
  description = "",
  described_by: string | null = null,
): ProposedColumn => ({ name, type: "VARCHAR", description, described_by });

describe("readiness", () => {
  const columns = [
    column("order_id", "Unique order identifier.", "Sales warehouse"),
    column("margin", "Amount minus cost."),
    column("email"),
  ];
  const key = { columns: ["order_id"], test: "order_id_unique", passed: true };

  it("counts only what readers get", () => {
    expect(readiness(columns, ["order_id", "margin"], key)).toEqual({
      described: 2,
      total: 2,
      sources: [{ name: "Sales warehouse", count: 1 }],
      key: { columns: ["order_id"], test: "order_id_unique" },
    });
  });

  it("promises no key that is excluded or whose test fails", () => {
    expect(readiness(columns, ["margin", "email"], key).key).toBeNull();
    expect(
      readiness(columns, ["order_id"], { ...key, passed: false }).key,
    ).toBeNull();
  });
});

describe("hasOutput", () => {
  const snapshot = (definition: object, nodes = [{ id: "orders" }]) =>
    ({
      bundle: { flow: { nodes, edges: [] }, components: {}, templates: {} },
      parsed_templates: {},
      parsed_nodes: { "nodes/orders.sql": definition },
    }) as unknown as Snapshot;

  it("tells an output from a renamed one and a removed node", () => {
    expect(
      hasOutput(snapshot({ outputs: ["result"] }), "orders", "result"),
    ).toBe(true);
    expect(
      hasOutput(snapshot({ outputs: ["margin"] }), "orders", "result"),
    ).toBe(false);
    expect(
      hasOutput(snapshot({ outputs: ["result"] }, []), "orders", "result"),
    ).toBe(false);
  });

  it("says nothing while the code does not parse", () => {
    expect(
      hasOutput(snapshot({ error: "Unclosed block" }), "orders", "result"),
    ).toBeNull();
    expect(
      hasOutput({ bundle: null } as unknown as Snapshot, "orders", "result"),
    ).toBeNull();
  });
});

describe("dayAndTime", () => {
  const now = new Date(2026, 11, 23, 9, 30);
  it("names today and yesterday, and dates the other days", () => {
    const at = (day: number) => new Date(2026, 11, day, 6, 0).toISOString();
    expect(dayAndTime(at(23), "en", now)).toEqual({
      day: "today",
      time: expect.stringMatching(/^6:00\sAM$/),
    });
    expect(dayAndTime(at(22), "fr", now).day).toBe("hier");
    expect(dayAndTime(at(12), "en", now).day).toBe("Dec 12, 2026");
  });
});
