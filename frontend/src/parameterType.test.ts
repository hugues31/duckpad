import { describe, expect, it } from "vitest";
import { parseDeclaration, parseType, typeParts } from "./parameterType";
// The server reads the same declarations in tests/test_templates.py.
import declarations from "./parameterDeclarations.json";

describe("parseDeclaration", () => {
  it.each(declarations)("reads $declaration as the server", (example) => {
    const parsed = parseDeclaration(example.declaration);
    if ("error" in example)
      expect("error" in parsed && parsed.error).toBe(example.error);
    else expect(parsed).toEqual(example.parameter);
  });

  it("locates what it refuses", () => {
    expect(parseDeclaration('status: text = paid label="Status"')).toEqual({
      error: "invalidDefault",
      name: "status",
      start: 15,
      end: 34,
    });
    expect(parseDeclaration("limit: number(0..10)")).toMatchObject({
      error: "parameterArgument",
      start: 7,
      end: 20,
    });
  });
});

describe("parseType", () => {
  it.each([
    [" column( orders ) ", "column(orders)"],
    ["choice( pending | paid )", "choice(pending|paid)"],
    ["list < number >", "list<number>"],
    ["number", "number"],
  ])("reads %s in canonical form", (type, canonical) => {
    expect(parseType(type)).toMatchObject({ type: canonical });
  });

  it.each([
    ["choice(", "invalidParameter"],
    ["column(source) trailing", "invalidParameter"],
    ["money", "unknownParameterType"],
    ["keyword(count(*)|sum)", "invalidParameter"],
    ["keyword(count|sum;)", "parameterArgument"],
    ["choice", "parameterArgument"],
  ])("refuses %s", (type, error) => {
    expect(parseType(type)).toEqual({ error });
  });
});

describe("typeParts", () => {
  it("prefers the parts the server sent", () => {
    const parameter = {
      type: "choice(a|b)",
      base: "choice",
      argument: "a|b",
      options: ["a", "b"],
    };
    expect(typeParts(parameter)).toBe(parameter);
    expect(typeParts({ type: "list<text>" })).toEqual({
      type: "list<text>",
      base: "list",
      item: "text",
    });
  });

  it("keeps the kind of an invalid type, such as a choice still without options", () => {
    expect(typeParts("choice")).toEqual({ type: "choice", base: "choice" });
    expect(typeParts("choice(a|a)")).toEqual({
      type: "choice(a|a)",
      base: "choice",
    });
  });
});
