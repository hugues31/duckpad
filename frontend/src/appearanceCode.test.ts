import { describe, expect, it } from "vitest";
import { lintPythonAppearance, withAppearance } from "./appearanceCode";

const SQL = `-- @label Paid orders
-- @description Keep paid orders.
-- @input source
-- @output result
SELECT * FROM {{ source }};`;

const PYTHON = `import duckpad as dp

class Score(dp.Node, label="Score customers"):
    def run(self, customers: dp.Relation) -> dp.Relation:
        return customers`;

describe("withAppearance", () => {
  it("adds the directives under the label and the description of SQL", () => {
    expect(withAppearance(SQL, "sql", { icon: "filter", color: "green" })).toBe(
      `-- @label Paid orders
-- @description Keep paid orders.
-- @icon filter
-- @color green
-- @input source
-- @output result
SELECT * FROM {{ source }};`,
    );
  });

  it("adds them as keywords of the Python node class, after its label", () => {
    expect(
      withAppearance(PYTHON, "python", { icon: "brain", color: "purple" }),
    ).toBe(
      PYTHON.replace(
        'label="Score customers"',
        'label="Score customers", icon="brain", color="purple"',
      ),
    );
    expect(
      withAppearance(PYTHON, "python", { icon: undefined, color: "Teal " }),
    ).toBe(PYTHON.replace('customers"', '$&, color="teal"'));
  });

  it("starts code that has no label", () => {
    expect(withAppearance("SELECT 1;", undefined, { color: "red" })).toBe(
      "-- @color red\nSELECT 1;",
    );
    expect(withAppearance("", "sql", { icon: "table" })).toBe(
      "-- @icon table\n",
    );
  });

  it("replaces a name where it is declared, however it was written", () => {
    const code = "--@icon   Filter\n-- @label A\n  -- @color red  \nSELECT 1;";
    expect(withAppearance(code, "sql", { icon: "pivot", color: "blue" })).toBe(
      "-- @icon pivot\n-- @label A\n-- @color blue\nSELECT 1;",
    );
  });

  it("removes the directive of a name that is no longer chosen", () => {
    const styled = withAppearance(SQL, "sql", {
      icon: "filter",
      color: "green",
    });
    expect(withAppearance(styled, "sql", { color: undefined })).toBe(
      SQL.replace("-- @input", "-- @icon filter\n-- @input"),
    );
    expect(
      withAppearance(styled, "sql", { icon: undefined, color: undefined }),
    ).toBe(SQL);
    expect(withAppearance(SQL, "sql", { icon: undefined })).toBe(SQL);
  });

  it("leaves what a change does not mention, even a name Duckpad cannot show", () => {
    // The picker shows neither name of code it cannot draw or parse.
    const code =
      "-- @icon future-icon\n-- @color mauve\n-- @output r\nSELECT 1;";
    expect(withAppearance(code, "sql", { color: "green" })).toBe(
      code.replace("mauve", "green"),
    );
    expect(withAppearance(code, "sql", { icon: "sort" })).toBe(
      code.replace("future-icon", "sort"),
    );
    expect(withAppearance(code, "sql", {})).toBe(code);
  });

  it("leaves one directive of each kind, so the editor and the server agree on it", () => {
    // SQL reads the last directive.
    const sql = "-- @icon a\n-- @icon b\n-- @output r\nSELECT 1;";
    expect(withAppearance(sql, "sql", { icon: "sort" })).toBe(
      "-- @icon sort\n-- @output r\nSELECT 1;",
    );
  });

  it("reads the lines as the server does, and keeps the ending of each", () => {
    // Python's splitlines also ends a line on a lone carriage return.
    expect(
      withAppearance("-- @icon a\rSELECT 1;\n-- x\r\n", "sql", {
        icon: "sort",
      }),
    ).toBe("-- @icon sort\rSELECT 1;\n-- x\r\n");
    expect(withAppearance("-- @label A", "sql", { icon: "key" })).toBe(
      "-- @label A\n-- @icon key",
    );
    expect(
      withAppearance("SELECT 1;\n-- @color red\n", "sql", { color: undefined }),
    ).toBe("SELECT 1;\n");
  });

  it("keeps Windows line endings and everything else of the code", () => {
    const code =
      "-- @label A\r\n-- @output r\r\nSELECT 1; -- @icon not this\r\n";
    expect(withAppearance(code, "sql", { icon: "key" })).toBe(
      "-- @label A\r\n-- @icon key\r\n-- @output r\r\nSELECT 1; -- @icon not this\r\n",
    );
  });

  it("does not take the comments of the other language for directives", () => {
    expect(withAppearance("# @icon a\nSELECT 1;", "sql", { icon: "b" })).toBe(
      "-- @icon b\n# @icon a\nSELECT 1;",
    );
    // Comments only comment Python code.
    const python =
      "# @icon a\nimport duckpad as dp\n\nclass A(dp.Node):\n    pass\n";
    expect(withAppearance(python, "python", { icon: "b" })).toBe(
      python.replace("(dp.Node)", '(dp.Node, icon="b")'),
    );
    // Without a node class, nothing tells where the keywords go.
    expect(
      withAppearance("-- @icon a\nimport duckpad", "python", { icon: "b" }),
    ).toBe("-- @icon a\nimport duckpad");
  });
});

describe("Python node keywords", () => {
  it("are errors when Duckpad does not know their names, as for the server", () => {
    const code = (header: string) =>
      `import duckpad as dp\n\nclass A(${header}):\n    pass\n`;
    expect(
      lintPythonAppearance(
        code('dp.Node, label="fitler", icon="fitler", color="green"'),
      ),
    ).toEqual([
      {
        code: "unknownIcon",
        subject: "fitler",
        severity: "error",
        line: 3,
        column: 40,
        endColumn: 46,
      },
    ]);
    // Names are exact, as in their Literal type.
    expect(lintPythonAppearance(code('dp.Node, color="Teal"'))).toMatchObject([
      { code: "unknownColor", subject: "Teal", line: 3, column: 25 },
    ]);
    expect(
      lintPythonAppearance(code('\n    dp.Node,\n    color="grey",\n')),
    ).toMatchObject([
      { code: "unknownColor", line: 5, column: 12, endColumn: 16 },
    ]);
    expect(lintPythonAppearance(PYTHON)).toEqual([]);
    // Comments and values that are not literals are left to the server.
    expect(
      lintPythonAppearance("# @icon fitler\n" + code("dp.Node, icon=ICON")),
    ).toEqual([]);
  });
});
