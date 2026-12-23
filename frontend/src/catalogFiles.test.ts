import { describe, expect, it } from "vitest";
import {
  catalogCsv,
  catalogWorkbook,
  planCatalogImport,
  readCatalogFile,
} from "./catalogFiles";
import type { CatalogExportResponse } from "./dataCatalogTypes";
import en from "./locales/en.json";

const t = (key: keyof typeof en) => en[key];

const sampleDatabaseExport: CatalogExportResponse = {
  connection: {
    id: "warehouse",
    name: "Sales warehouse",
    family: "database",
  },
  environment: {
    id: "prod",
    label: "prod",
    color: "#e05252",
    confirm_before_run: true,
    feeds_catalog: true,
  },
  scope: "connection",
  rows: [
    {
      kind: "table",
      schema: "main",
      resource: "orders",
      column: "order_id",
      type: "VARCHAR",
      description: "Unique order identifier.",
      origin: "database",
      shared_description: "",
      database_comment: "Unique order identifier.",
    },
    {
      kind: "table",
      schema: "main",
      resource: "orders",
      column: "customer_id",
      type: "VARCHAR",
      description: "Customer identifier.",
      origin: "shared",
      shared_description: "Customer identifier.",
      database_comment: "",
    },
    {
      kind: "table",
      schema: "main",
      resource: "orders",
      column: "currency",
      type: "VARCHAR",
      description: "",
      origin: "",
      shared_description: "",
      database_comment: "",
    },
    {
      kind: "table",
      schema: "main",
      resource: "customers",
      column: "name",
      type: "VARCHAR",
      description: "Customer display name.",
      origin: "shared",
      shared_description: "Customer display name.",
      database_comment: "",
    },
  ],
};

function makeFile(content: string | Uint8Array, name: string) {
  const bytes =
    typeof content === "string" ? new TextEncoder().encode(content) : content;
  return {
    name,
    arrayBuffer: async () =>
      bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength),
  } as Blob & { name: string };
}

describe("catalogFiles CSV and XLSX round-trip", () => {
  it("exports CSV and re-imports only exact edits while leaving DB comments and absent rows untouched", async () => {
    const csv = catalogCsv(sampleDatabaseExport);
    expect(csv).toContain("schema,table,column,type,description,origin");
    // Edit only currency (add) and omit customers.name completely.
    const lines = csv.replace(/^\ufeff/, "").split("\r\n");
    const edited = lines
      .filter((line) => !line.startsWith("main,customers,name,"))
      .map((line) =>
        line.startsWith("main,orders,currency,")
          ? "main,orders,currency,VARCHAR,ISO 4217 currency code.,"
          : line,
      )
      .join("\r\n");

    const parsed = await readCatalogFile(
      makeFile(edited, "warehouse.csv"),
      "database",
      t,
    );
    expect(parsed.errors).toEqual([]);

    const plan = planCatalogImport(sampleDatabaseExport, parsed, t);
    expect(plan.errors).toEqual([]);
    const actionable = plan.changes.filter((c) => c.status !== "unchanged");
    // Only currency changed; order_id (DB comment) and customer_id (unchanged) stay untouched; omitted customers.name is NOT cleared.
    expect(actionable).toEqual([
      {
        kind: "table",
        schema: "main",
        resource: "orders",
        column: "currency",
        status: "added",
        before: "",
        after: "ISO 4217 currency code.",
      },
    ]);
    expect(plan.payload).toEqual({
      connection: "warehouse",
      resources: [
        {
          kind: "table",
          schema: "main",
          name: "orders",
          entries: [
            {
              target: "column",
              column: "currency",
              description: "ISO 4217 currency code.",
            },
          ],
        },
      ],
    });
  });

  it("exports XLSX with Guide sheet and round-trips cleanly with zero spurious changes", async () => {
    const bytes = await catalogWorkbook({
      data: sampleDatabaseExport,
      date: new Date("2026-12-23T10:00:00Z"),
      t,
    });
    const parsed = await readCatalogFile(
      makeFile(bytes, "warehouse.xlsx"),
      "database",
      t,
    );
    expect(parsed.errors).toEqual([]);
    expect(parsed.ignoredSheets).toEqual(["Guide"]);
    const plan = planCatalogImport(sampleDatabaseExport, parsed, t);
    expect(plan.errors).toEqual([]);
    expect(plan.changes.filter((c) => c.status !== "unchanged")).toEqual([]);
    expect(plan.payload.resources).toEqual([]);
  });

  it("reports duplicate rows, wrong table scope, and warns on clearing DB comments or unknown columns", async () => {
    const badCsv = [
      "schema,table,column,description",
      "main,orders,order_id,",
      "main,orders,ghost_col,Mystery",
      "main,orders,currency,EUR",
      "main,orders,currency,USD",
    ].join("\n");
    const parsed = await readCatalogFile(
      makeFile(badCsv, "bad.csv"),
      "database",
      t,
      { kind: "table", schema: "main", name: "orders" },
    );
    expect(parsed.errors.length).toBe(1);
    expect(parsed.errors[0].message).toContain("Duplicate row");

    const plan = planCatalogImport(sampleDatabaseExport, parsed, t);
    expect(
      plan.warnings.some((w) => w.message.includes("database comment")),
    ).toBe(true);
    expect(plan.warnings.some((w) => w.message.includes("ghost_col"))).toBe(
      true,
    );

    const wrongTable = await readCatalogFile(
      makeFile(
        "schema,table,column,description\nmain,customers,name,New",
        "wrong.csv",
      ),
      "database",
      t,
      { kind: "table", schema: "main", name: "orders" },
    );
    expect(wrongTable.errors.length).toBe(1);
    expect(wrongTable.errors[0].message).toContain("main.customers");
  });
});
