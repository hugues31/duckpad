import { describe, expect, it } from "vitest";
import { ApiError } from "./api";
import codes from "./errorCodes.json";
import type { Translate } from "./i18n";
import de from "./locales/de.json";
import en from "./locales/en.json";
import fr from "./locales/fr.json";
import pt from "./locales/pt.json";
import {
  errorMessage,
  failureMessage,
  problemMessage,
  translatedError,
} from "./problems";

const french: Translate = (key) => fr[key];

it("translates a known code with its parameters, lists joined", () => {
  expect(
    problemMessage(french, "transform.result lacks valid results for a, b", {
      code: "partition_incomplete",
      node: "transform",
      port: "result",
      keys: ["a", "b"],
    }),
  ).toBe(fr.error_partition_incomplete.replace("{keys}", "a, b"));
  expect(
    failureMessage(french, {
      error: "Blocked by load",
      error_detail: { code: "upstream_failed", nodes: ["load"] },
    }),
  ).toBe("Bloqué par load");
});

it("inserts parameters verbatim, even with replacement patterns or placeholders", () => {
  const english: Translate = (key) => en[key];
  expect(
    problemMessage(english, "", {
      code: "partition_column_missing",
      column: "price$' {column}",
    }),
  ).toBe(
    en.error_partition_column_missing.replace(
      "{column}",
      () => "price$' {column}",
    ),
  );
});

it("keeps the English message of unknown codes, untranslated codes and errors without one", () => {
  const message = "Something new happened";
  expect(problemMessage(french, message, { code: "something_new" })).toBe(
    message,
  );
  // DuckDB's text can suggest a function with a close name: it stays.
  const unknown =
    'Catalog Error: Scalar Function with name lenght does not exist!\nDid you mean "length"?';
  expect(
    problemMessage(french, unknown, {
      code: "unknown_function",
      function: "lenght",
    }),
  ).toBe(unknown);
  expect(problemMessage(french, message)).toBe(message);
  expect(problemMessage(french, message, ["a list"])).toBe(message);
  // Records written before codes existed have the English text only.
  expect(failureMessage(french, { error: message })).toBe(message);
});

it("translates rejected requests and keeps their status and detail", () => {
  const detail = { code: "run_active", run: "run_1" };
  const refused = new ApiError("Busy", 409, detail);
  expect(errorMessage(french, refused)).toBe(fr.error_run_active);
  expect(translatedError(french, refused)).toMatchObject({
    message: fr.error_run_active,
    status: 409,
    detail,
  });
  const other = new ApiError("Not found", 404);
  expect(translatedError(french, other)).toBe(other);
  expect(errorMessage(french, new Error("Offline"))).toBe("Offline");
});

describe.each([
  ["en", en],
  ["fr", fr],
  ["pt", pt],
  ["de", de],
] as const)("the %s catalog", (_, labels) => {
  it.each(Object.entries(codes.translated))(
    "translates %s with its parameters only",
    (code, parameters) => {
      const text = (labels as Record<string, string>)[`error_${code}`];
      expect(text, `error_${code}`).toBeTruthy();
      for (const [, name] of text.matchAll(/\{(\w+)\}/g))
        expect(parameters).toContain(name);
    },
  );
});

it("lists each code once, translated or not", () => {
  const translated = Object.keys(codes.translated);
  const untranslated = Object.keys(codes.untranslated);
  expect(translated.filter((code) => untranslated.includes(code))).toEqual([]);
  for (const code of untranslated)
    expect(Object.hasOwn(en, `error_${code}`), code).toBe(false);
});
