import { describe, expect, it } from "vitest";
import { parseCsv } from "./csv";
import en from "./locales/en.json";
import type { Environment } from "./types";
import {
  csvSheet,
  normalizedType,
  planImport,
  readTables,
  readVariablesFile,
  variablesCsv,
  variablesWorkbook,
  type Declarations,
} from "./variableFiles";
import { readXlsx, writeXlsx } from "./xlsx";

const t = (key: keyof typeof en) => en[key];
const environments: Environment[] = [
  { id: "dev", label: "Development", color: "#2fa66b" },
  { id: "prod", label: "Production", color: "#e0564f" },
] as Environment[];
const ids = ["dev", "prod"];

const DECLARATIONS: Declarations = {
  threshold: {
    type: "number",
    description: "Minimum amount, in euros",
    default: 300,
    environments: { prod: 900.5 },
  },
  status: { type: "choice(paid|refunded)", default: "paid" },
  regions: { type: "list<text>", default: ["EU", "US"], environments: {} },
  codes: { type: "list<number>", environments: { dev: [] } },
  start: { type: "date", default: "2026-10-01" },
  enabled: { type: "boolean", default: false, environments: { prod: true } },
  suffix: { type: "text", default: "", environments: { staging: "-stg" } },
  schema: { type: "identifier", default: "Sales Data" },
  month: {
    type: "text",
    description: "Month of the latest orders",
    from: { node: "period", column: "month" },
  },
};

/** A CSV file as the cells of a table. */
const table = (text: string) => csvSheet(text).sheet;

const plan = (current: Declarations, csv: string) =>
  planImport(current, readTables([table(csv)], current, ids, t), t);

describe("variable files", () => {
  it("exports every declaration field as CSV", () => {
    const csv = variablesCsv(DECLARATIONS, ids);
    expect(csv.startsWith("\ufeff")).toBe(true);
    expect(parseCsv(csv).rows).toEqual([
      [
        "name",
        "type",
        "description",
        "default",
        "dev",
        "prod",
        "staging",
        "source_node",
        "source_port",
        "source_column",
      ],
      [
        "threshold",
        "number",
        "Minimum amount, in euros",
        "300",
        "",
        "900.5",
        "",
        "",
        "",
        "",
      ],
      ["status", "choice(paid|refunded)", "", "paid", "", "", "", "", "", ""],
      ["regions", "list<text>", "", "EU\nUS", "", "", "", "", "", ""],
      ["codes", "list<number>", "", "", "[]", "", "", "", "", ""],
      ["start", "date", "", "2026-10-01", "", "", "", "", "", ""],
      ["enabled", "boolean", "", "false", "", "true", "", "", "", ""],
      // A spreadsheet would run a cell starting with "-" as a formula.
      ["suffix", "text", "", '""', "", "", "'-stg", "", "", ""],
      ["schema", "identifier", "", "Sales Data", "", "", "", "", "", ""],
      [
        "month",
        "text",
        "Month of the latest orders",
        "",
        "",
        "",
        "",
        "period",
        "",
        "month",
      ],
    ]);
  });

  it("imports its own CSV and XLSX exports without changes", async () => {
    const csv = plan(DECLARATIONS, variablesCsv(DECLARATIONS, ids));
    expect(csv.errors).toEqual([]);
    expect(csv.changes.every((item) => item.status === "unchanged")).toBe(true);
    const data = await variablesWorkbook({
      variables: DECLARATIONS,
      environments,
      project: "Northstar",
      branch: "main",
      date: new Date("2026-11-30T12:00:00Z"),
      t,
    });
    const file = await readVariablesFile(
      { name: "Variables.XLSX", arrayBuffer: async () => data.buffer },
      DECLARATIONS,
      ids,
      t,
    );
    expect(file.sheets).toEqual(["Variables"]);
    expect(file.ignoredSheets).toEqual(["Guide"]);
    const workbook = planImport(DECLARATIONS, file, t);
    expect(workbook.errors).toEqual([]);
    expect(workbook.changes).toHaveLength(9);
    expect(
      workbook.changes.filter((item) => item.status !== "unchanged"),
    ).toEqual([]);
  });

  it("escapes text that spreadsheets would run as a formula in its CSV export", () => {
    const variables: Declarations = {
      link: { type: "text", default: '=HYPERLINK("https://example.com")' },
      quoted: { type: "text", default: "'@user" },
      offset: { type: "number", default: -5 },
    };
    const csv = variablesCsv(variables, ids);
    expect(csv).toContain(`"'=HYPERLINK(""https://example.com"")"`);
    expect(csv).toContain(",''@user,");
    expect(csv).toContain(",-5,");
    const imported = plan(variables, csv);
    expect(imported.errors).toEqual([]);
    expect(imported.changes.every((item) => item.status === "unchanged")).toBe(
      true,
    );
  });

  it("formats the workbook with environment colors and drop-down lists", async () => {
    const data = await variablesWorkbook({
      variables: DECLARATIONS,
      environments,
      project: "Northstar",
      branch: "main",
      date: new Date("2026-11-30T12:00:00Z"),
      t,
    });
    const [sheet, guide] = await readXlsx(data);
    expect(sheet.rows[0].map((cell) => cell?.value)).toContain("staging");
    expect(sheet.rows[1][3]).toEqual({ type: "number", value: 300 });
    expect(sheet.rows[5][3]).toEqual({ type: "date", value: "2026-10-01" });
    expect(sheet.rows[6][5]).toEqual({ type: "boolean", value: true });
    expect(guide.rows[1][0]?.value).toBe(
      "Northstar · branch main · exported on 2026-11-30",
    );
    const { readZip } = await import("./zip");
    const xml = new TextDecoder().decode(
      (await readZip(data)).get("xl/worksheets/sheet1.xml"),
    );
    // The choice options of status, in its default and environment cells.
    expect(xml).toContain('sqref="D3 E3 F3 G3"><formula1>"paid,refunded"');
    expect(xml).toContain('state="frozen"');
  });

  it("changes only the columns a file has", () => {
    const result = plan(
      DECLARATIONS,
      "name,prod\nthreshold,\nenabled,false\nfresh,1\n",
    );
    expect(result.errors.map((issue) => issue.message)).toEqual([
      "fresh: give the type of this new variable.",
    ]);
    const merged = plan(DECLARATIONS, "name,prod\nthreshold,\nenabled,false\n");
    expect(merged.errors).toEqual([]);
    expect(merged.updates).toEqual({
      // An empty environment cell uses the default again.
      threshold: {
        type: "number",
        description: "Minimum amount, in euros",
        default: 300,
      },
      enabled: {
        type: "boolean",
        default: false,
        environments: { prod: false },
      },
    });
    expect(merged.changes.map((item) => [item.name, item.fields])).toEqual([
      ["threshold", ["prod"]],
      ["enabled", ["prod"]],
    ]);
    expect(merged.missing).toEqual([
      "status",
      "regions",
      "codes",
      "start",
      "suffix",
      "schema",
      "month",
    ]);
  });

  it("adds variables and reads values in the forms spreadsheets write", () => {
    const result = planImport(
      {},
      readTables(
        [
          table(
            [
              "Name;Type;Description;Default;env:prod;Notes",
              "rate;Number;Tax rate;0,2;0,25;ignored",
              "tags;list<text>;;a, b;;",
              "flag;boolean;;TRUE;false;",
              "mode;choice(fast, safe);;safe;;",
              'rates;list<number>;;0,5;"1,5\n2";',
            ].join("\n"),
          ),
        ],
        {},
        ids,
        t,
        true,
      ),
      t,
    );
    expect(result.errors).toEqual([]);
    expect(result.updates).toEqual({
      rate: {
        type: "number",
        description: "Tax rate",
        default: 0.2,
        environments: { prod: 0.25 },
      },
      tags: { type: "list<text>", default: ["a", "b"] },
      flag: { type: "boolean", default: true, environments: { prod: false } },
      mode: { type: "choice(fast|safe)", default: "safe" },
      // With decimal commas, `0,5` is one number, not two items.
      rates: {
        type: "list<number>",
        default: [0.5],
        environments: { prod: [1.5, 2] },
      },
    });
    expect(result.changes.map((item) => item.status)).toEqual([
      "added",
      "added",
      "added",
      "added",
      "added",
    ]);
  });

  it("reads boolean cells of text variables as spreadsheets show them", () => {
    const result = planImport(
      {},
      readTables(
        [
          {
            rows: [
              [
                { type: "text", value: "name" },
                { type: "text", value: "type" },
                { type: "text", value: "default" },
              ],
              [
                { type: "text", value: "answer" },
                { type: "text", value: "text" },
                { type: "boolean", value: true },
              ],
            ],
          },
        ],
        {},
        ids,
        t,
      ),
      t,
    );
    expect(result.updates).toEqual({
      answer: { type: "text", default: "TRUE" },
    });
  });

  it("spreads variables over several sheets and ignores the others", () => {
    const file = readTables(
      [
        { name: "Notes", rows: [[{ type: "text", value: "Read me" }]] },
        {
          name: "Finance",
          rows: [
            [],
            [
              { type: "text", value: "name" },
              { type: "text", value: "type" },
              { type: "text", value: "default" },
            ],
            [
              { type: "text", value: "rate" },
              { type: "text", value: "number" },
              { type: "number", value: 0.2 },
            ],
          ],
        },
        {
          name: "Dates",
          rows: [
            [
              { type: "text", value: "name" },
              { type: "text", value: "type" },
              { type: "text", value: "default" },
            ],
            [
              { type: "text", value: "start" },
              { type: "text", value: "date" },
              { type: "date", value: "2026-01-01" },
            ],
            [
              { type: "text", value: "rate" },
              { type: "text", value: "number" },
              { type: "number", value: 1 },
            ],
          ],
        },
      ],
      {},
      ids,
      t,
    );
    expect(file.sheets).toEqual(["Finance", "Dates"]);
    expect(file.ignoredSheets).toEqual(["Notes"]);
    expect(file.variables.map((row) => row.name)).toEqual(["rate", "start"]);
    expect(file.errors).toEqual([
      {
        sheet: "Dates",
        row: 3,
        message: "rate is defined twice. First definition: Finance, row 3.",
      },
    ]);
  });

  it("reports values that do not match their type", () => {
    const result = plan(
      DECLARATIONS,
      [
        "name,type,default,dev,source_node,source_column",
        "threshold,,abc,,,",
        "status,,unknown,,,",
        "start,,01/10/2026,,,",
        "month,,,x,period,month",
        "Bad Name,text,,,,",
        "odd,text(),,,,",
        'codes,,,"1\n2",,',
        "enabled,number,,,,",
      ].join("\n"),
    );
    expect(result.errors.map((issue) => [issue.row, issue.message])).toEqual([
      [2, "default: “abc” is not a valid number value."],
      [3, "default: “unknown” is not a valid choice(paid|refunded) value."],
      [4, "default: “01/10/2026” is not a valid date value."],
      [
        6,
        "Bad Name: Use lowercase letters, digits and underscores, starting with a letter.",
      ],
      [
        7,
        "odd: unknown type “text()”. Use text, number, boolean, date, identifier, choice(a|b), list<text> or list<number>.",
      ],
      [
        5,
        "month is computed from a node: leave its default and environment values empty.",
      ],
      [
        9,
        "enabled: the prod value kept from the project does not match the type number. Add the prod column to the file.",
      ],
    ]);
  });

  it("refuses integers that JavaScript numbers would round", () => {
    // variables.json holds 9007199254740993, which the browser reads rounded.
    const current: Declarations = {
      account: { type: "number", default: 9007199254740992 },
      ids: { type: "list<number>" },
    };
    const result = plan(
      current,
      [
        "name,type,default,dev,prod",
        "account,,9007199254740992,12345678901234567890,9007199254740991",
        'ids,,"[1, 9007199254740993]",,',
      ].join("\n"),
    );
    expect(result.errors.map((issue) => [issue.row, issue.message])).toEqual([
      [
        2,
        "dev: “12345678901234567890” is an integer beyond ±9007199254740991, which the import cannot keep exactly. Write the exact value in variables.json from the Code tab.",
      ],
      [
        3,
        "default: “[1, 9007199254740993]” is an integer beyond ±9007199254740991, which the import cannot keep exactly. Write the exact value in variables.json from the Code tab.",
      ],
    ]);
    // The unchanged default and the largest safe integer go through.
    expect(result.changes[0].after.default).toBe(9007199254740992);
    expect(result.changes[0].after.environments?.prod).toBe(9007199254740991);
  });

  it("refuses formulas without values and error cells", () => {
    const file = readTables(
      [
        {
          name: "Variables",
          rows: [
            [
              { type: "text", value: "name" },
              { type: "text", value: "type" },
              { type: "text", value: "default" },
              { type: "text", value: "prod" },
            ],
            [
              { type: "text", value: "total" },
              { type: "text", value: "number" },
              { type: "formula", value: "SUM(A1:A3)" },
              { type: "error", value: "#DIV/0!" },
            ],
          ],
        },
      ],
      {},
      ids,
      t,
    );
    expect(file.errors.map((issue) => issue.message)).toEqual([
      "default: the formula has no calculated value. Open and save the file in a spreadsheet application first.",
      "prod: the cell holds the error #DIV/0!.",
    ]);
  });

  it("needs a name column", async () => {
    expect(plan({}, "variable,value\na,1\n").errors).toEqual([
      { message: en.importNoNameColumn },
    ]);
    expect(plan({}, "name,type\n").errors).toEqual([]);
    const data = await writeXlsx([
      { name: "Data", rows: [[{ value: "id" }, { value: "amount" }]] },
    ]);
    const file = await readVariablesFile(
      { name: "data.xlsx", arrayBuffer: async () => data.buffer },
      {},
      ids,
      t,
    );
    expect(file.ignoredSheets).toEqual(["Data"]);
    expect(file.errors).toEqual([{ message: en.importNoNameColumn }]);
  });

  it("normalizes types", () => {
    expect(
      [
        " Number ",
        "LIST < text >",
        "choice(a | b)",
        "choice(a, b)",
        "choice(a|a)",
        "choice()",
        "list<date>",
      ].map(normalizedType),
    ).toEqual([
      "number",
      "list<text>",
      "choice(a|b)",
      "choice(a|b)",
      null,
      null,
      null,
    ]);
  });
});
