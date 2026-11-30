import { describe, expect, it } from "vitest";
import labels from "./pythonLabels.json";
import {
  defaultPythonLabel,
  headerCursor,
  nodeHeader,
  outlinePython,
  pythonCursor,
  pythonLabel,
  stringPurpose,
  withNodeKeywords,
} from "./pythonNode";

const NODE = `import duckpad as dp
import duckdb
from typing import ClassVar

class Split(dp.Node):
    """Split orders."""
    LIMIT: ClassVar[int] = 3
    minimum: int = dp.param(default=100, ge=0)
    column: dp.Column = dp.param(default="amount", input="orders")
    api: dp.Connection = ""

    class Outputs(dp.Outputs):
        accepted: dp.Relation
        rejected: dp.Relation

    def run(
        self, orders: dp.Relation, customers: dp.Relation
    ) -> Outputs:
        value: int = 3
        return self.Outputs(accepted=orders, rejected=customers)
`;

describe("outlinePython", () => {
  it("reads the SDK alias, parameters, inputs and outputs", () => {
    expect(outlinePython(NODE)).toEqual({
      sdk: "dp",
      duckdb: ["duckdb"],
      parameters: [
        { name: "minimum", annotation: "int", line: 8 },
        { name: "column", annotation: "dp.Column", line: 9 },
        { name: "api", annotation: "dp.Connection", line: 10 },
      ],
      inputs: ["orders", "customers"],
      outputs: ["accepted", "rejected"],
    });
  });

  it("ignores docstrings and commas inside annotations", () => {
    const outline = outlinePython(`import duckpad as dp
class A(dp.Node):
    """Split orders.

    Inputs: orders
    """
    limit: int = 3

    def run(self, orders: dp.Relation, extra: dict[str, int]) -> None:
        pass
`);
    expect(outline.parameters.map((p) => p.name)).toEqual(["limit"]);
    expect(outline.inputs).toEqual(["orders", "extra"]);
  });

  it("reads single and absent outputs", () => {
    const node = (returns: string) =>
      outlinePython(
        `import duckpad as dp\nclass A(dp.Node):\n    def run(self) -> ${returns}:\n        pass\n`,
      ).outputs;
    expect(node("dp.Relation")).toEqual(["result"]);
    expect(node("None")).toEqual([]);
  });

  it("finds nothing without the SDK import", () => {
    expect(outlinePython("class A:\n    x: int = 1\n").parameters).toEqual([]);
  });
});

describe("pythonCursor", () => {
  it("completes members after a dotted name", () => {
    expect(pythonCursor("    x = dp.Co")).toEqual({
      kind: "member",
      owner: "dp",
      prefix: "Co",
    });
    expect(pythonCursor("        rows = self.db.")).toEqual({
      kind: "member",
      owner: "self.db",
      prefix: "",
    });
  });

  it("completes keywords inside a call", () => {
    expect(pythonCursor("    limit: int = dp.param(default=3, g")).toEqual({
      kind: "keyword",
      call: "dp.param",
      prefix: "g",
      given: ["default"],
    });
  });

  it("tells what a string is for", () => {
    const cursor = pythonCursor('    column: dp.Column = dp.param(input="or');
    expect(cursor).toEqual({
      kind: "string",
      context: "    column: dp.Column = dp.param(input=",
      prefix: "or",
    });
    expect(
      stringPurpose(cursor.kind === "string" ? cursor.context : "", "dp"),
    ).toBe("input");
    expect(stringPurpose("self.message(", "dp")).toBe("level");
    expect(stringPurpose("orders.filter(col(", "dp")).toBe("column");
    expect(stringPurpose("orders.filter(", "dp")).toBe("expression");
    expect(stringPurpose("self.db.sql(", "dp")).toBe("expression");
    expect(stringPurpose("dp.param(", "dp")).toBe("name");
    expect(pythonCursor("    # self.")).toEqual({ kind: "comment" });
  });
});

describe("the class header of a Python node", () => {
  const header = `class Split(dp.Node, label="Split orders", icon="split"):`;
  const code = (line = header) =>
    `import duckpad as dp\n\n${line}\n    def run(self) -> None:\n        pass\n`;
  const wrapped = code(
    `class Split(\n    dp.Node,\n    label="Split orders",  # in the palette\n    icon="split",\n):`,
  );

  it("names the node after its class when it declares no label", () => {
    for (const { class: name, label } of labels)
      expect(defaultPythonLabel(name)).toBe(label);
    expect(pythonLabel(code())).toBe("Split orders");
    expect(pythonLabel(wrapped)).toBe("Split orders");
    expect(pythonLabel(code("class SplitOrders(dp.Node):"))).toBe(
      "Split orders",
    );
    expect(
      pythonLabel(
        code(`class Split(dp.Node, label='Les \\'ordres\\' \\u00e9'):`),
      ),
    ).toBe("Les 'ordres' é");
    // Comments are only comments, and other classes are not the node.
    expect(
      pythonLabel(
        "# @label Old\nclass Helper:\n    pass\n" +
          code("class Split(dp.Node):"),
      ),
    ).toBe("Split");
    expect(pythonLabel("class Helper(Base):\n    pass\n")).toBeUndefined();
  });

  it("reads a label as Python does", () => {
    const labelled = (value: string) =>
      pythonLabel(code(`class Split(dp.Node, label=${value}):`));
    expect(labelled(String.raw`"Ship \U0001F6A2 \x41\X41"`)).toBe(
      "Ship \u{1F6A2} A\\X41",
    );
    expect(labelled(`("Split "  # first\n    "orders")`)).toBe("Split orders");
    expect(labelled(`"\x85 Split\x1f"`)).toBe("Split");
    // A backslash continues a string on the next line, whatever the line ending.
    expect(
      pythonLabel(
        code(`class Split(dp.Node, label="Split \\\n orders"):`).replaceAll(
          "\n",
          "\r\n",
        ),
      ),
    ).toBe("Split  orders");
    // Class names in any script, read in their NFKC form.
    expect(pythonLabel(code("class गणना(dp.Node):"))).toBe("गणना");
    expect(pythonLabel(code("class ﬁlter(dp.Node):"))).toBe("Filter");
    // A class written in a docstring is not the node.
    expect(
      pythonLabel(
        `"""Example:\n\nclass Old(dp.Node, label="Old"):\n    pass\n"""\n` +
          code(),
      ),
    ).toBe("Split orders");
  });

  it("reads its keywords wherever they are written", () => {
    for (const text of [code(), wrapped]) {
      const found = nodeHeader(text)!;
      expect(found.name).toBe("Split");
      expect(found.args.map((arg) => arg.keyword ?? "base")).toEqual([
        "base",
        "label",
        "icon",
      ]);
      expect(text[found.close]).toBe(")");
      expect(text.slice(found.close, found.close + 2)).toBe("):");
    }
    // A parenthesis in a string or a comment does not close the header.
    const tricky = code(
      `class Split(dp.Node, label=("a)" # )\n "b"), icon="x"):`,
    );
    expect(nodeHeader(tricky)!.args.map((arg) => arg.keyword)).toEqual([
      undefined,
      "label",
      "icon",
    ]);
  });

  it("writes keywords in place, or after those that come before them", () => {
    const plain = code("class Split(dp.Node):");
    expect(withNodeKeywords(plain, { icon: "split", color: "teal" })).toBe(
      code(`class Split(dp.Node, icon="split", color="teal"):`),
    );
    expect(withNodeKeywords(code(), { color: "teal", label: "Splitter" })).toBe(
      code(
        `class Split(dp.Node, label="Splitter", icon="split", color="teal"):`,
      ),
    );
    expect(withNodeKeywords(code(), { icon: "join" })).toBe(
      code(`class Split(dp.Node, label="Split orders", icon="join"):`),
    );
    // A label is written as a Python string, whatever it holds.
    expect(withNodeKeywords(plain, { label: 'Say "hi" \\ bye' })).toBe(
      code(`class Split(dp.Node, label="Say \\"hi\\" \\\\ bye"):`),
    );
    expect(withNodeKeywords(code(), { label: undefined, icon: "" })).toBe(
      plain,
    );
    expect(withNodeKeywords(code(), {})).toBe(code());
  });

  it("keeps one keyword per line in a header written that way", () => {
    expect(withNodeKeywords(wrapped, { color: "teal", label: undefined })).toBe(
      code(
        `class Split(\n    dp.Node,\n    icon="split",\n    color="teal",\n):`,
      ),
    );
    const windows = wrapped.replaceAll("\n", "\r\n");
    expect(withNodeKeywords(windows, { color: "teal" })).toBe(
      windows.replace('icon="split",', 'icon="split",\r\n    color="teal",'),
    );
    const bare = code(`class Split(\n    dp.Node\n):`);
    expect(withNodeKeywords(bare, { icon: "split" })).toBe(
      code(`class Split(\n    dp.Node,\n    icon="split"\n):`),
    );
  });

  it("keeps the comments of a header when removing a keyword", () => {
    const commented = code(
      `class Split(dp.Node,  # the base\n            label="Split orders"):`,
    );
    expect(withNodeKeywords(commented, { label: undefined })).toBe(
      code(`class Split(dp.Node,  # the base\n            ):`),
    );
    const shared = code(
      `class Split(\n    dp.Node,\n    label="A", icon="split",  # look\n):`,
    );
    expect(withNodeKeywords(shared, { label: undefined })).toBe(
      code(`class Split(\n    dp.Node,\n    icon="split",  # look\n):`),
    );
    expect(
      withNodeKeywords(code(`class Split(dp.Node, label=("A" "B")):`), {
        label: "C",
      }),
    ).toBe(code(`class Split(dp.Node, label="C"):`));
  });

  it("leaves code without a node class as it is", () => {
    for (const text of ["", "class Split(:", "class Split(Base):\n    pass\n"])
      expect(withNodeKeywords(text, { icon: "split" })).toBe(text);
  });

  it("completes keywords after the base, and names inside their strings", () => {
    const at = (text: string) =>
      headerCursor(text.replace("|", ""), text.indexOf("|"));
    expect(at(code(`class Split(dp.Node, |):`))).toEqual({
      kind: "keyword",
      prefix: "",
      given: [],
    });
    expect(at(code(`class Split(dp.Node, label="A", ic|):`))).toEqual({
      kind: "keyword",
      prefix: "ic",
      given: ["label"],
    });
    expect(at(code(`class Split(\n    dp.Node,\n    co|\n):`))).toEqual({
      kind: "keyword",
      prefix: "co",
      given: [],
    });
    expect(at(code(`class Split(dp.Node, icon="le|"):`))).toEqual({
      kind: "value",
      key: "icon",
      prefix: "le",
    });
    expect(at(code(`class Split(dp.Node, color="|"):`))).toEqual({
      kind: "value",
      key: "color",
      prefix: "",
    });
    for (const text of [
      code(`class Split(|dp.Node):`),
      code(`class Split(dp.|Node):`),
      code(`class Split(dp.Node, label=|):`),
      code(`class Split(dp.Node, icon=f"|"):`.replace('f"|"', '("|")')),
      code(`class Split(dp.Node,  # |\n):`),
      code(`class Split(dp.Node):|`),
    ])
      expect(at(text)).toBeNull();
  });

  it("starts the class body after the header", () => {
    const outline = outlinePython(
      wrapped.replace(
        "    def run(self) -> None:",
        "    minimum: int = 0\n\n    def run(self, orders: dp.Relation) -> None:",
      ),
    );
    expect(outline.parameters.map((p) => p.name)).toEqual(["minimum"]);
    expect(outline.inputs).toEqual(["orders"]);
  });
});
