import { expect, it } from "vitest";
import en from "./locales/en.json";
import { keptSummary, runOutcome } from "./runSummary";
import type { TranslationKey } from "./i18n";
import type { Run } from "./types";

const t = (key: TranslationKey) => en[key];
const run = (nodes: Record<string, object>, values: object = {}) =>
  ({ status: "success", scope: null, nodes, ...values }) as Run;
const kept = { status: "success", kept: { run: "first", created: "" } };
const computed = { status: "success" };

it("says what a run of the flow kept and computed", () => {
  expect(keptSummary(run({ a: kept, b: kept, c: computed }), t)).toBe(
    "1 node run · 2 results kept",
  );
  expect(keptSummary(run({ a: kept, b: computed, c: computed }), t)).toBe(
    "2 nodes run · 1 result kept",
  );
  expect(keptSummary(run({ a: kept, b: kept }), t)).toBe(
    "Nothing to run: every result is valid",
  );
});

it("stays silent when nothing was kept, for a node and after a failure", () => {
  expect(keptSummary(run({ a: computed }), t)).toBe("");
  expect(keptSummary(run({ a: kept, b: computed }, { scope: "b" }), t)).toBe(
    "",
  );
  expect(
    keptSummary(run({ a: kept, b: computed }, { status: "failed" }), t),
  ).toBe("");
});

it("says how a run ended, with the node that failed first", () => {
  expect(
    runOutcome(run({ a: computed, b: kept }, { duration: 12.4 }), t),
  ).toEqual({
    tone: "success",
    message: "Run finished",
    description: "1 node run · 1 result kept · 12 s",
    failedNode: undefined,
    kept: true,
  });
  expect(
    runOutcome(run({ a: computed, b: computed }, { duration: 3 }), t),
  ).toMatchObject({ description: "2 nodes run · 3.0 s", kept: false });
  expect(runOutcome(run({ a: kept, b: kept }), t)).toMatchObject({
    tone: "info",
    message: "Nothing to run: every result is valid",
    kept: true,
  });
  const failed = { status: "failed" };
  expect(
    runOutcome(
      run(
        { a: computed, b: failed, c: failed },
        {
          status: "failed",
          scope: "c",
          scope_name: [{ label: "Totals" }],
          duration: 1.25,
        },
      ),
      t,
    ),
  ).toEqual({
    tone: "error",
    message: "Run failed",
    description: "Totals · 2 nodes failed · 1.3 s",
    failedNode: "b",
    kept: false,
  });
  expect(
    runOutcome(
      run({ a: computed }, { status: "failed", error: "Worker stopped" }),
      t,
    ),
  ).toMatchObject({ tone: "error", description: "Worker stopped" });
  expect(runOutcome(run({}, { status: "canceled" }), t)).toMatchObject({
    tone: "info",
    message: "Run stopped",
  });
  expect(runOutcome(run({}, { status: "running" }), t)).toBeNull();
});
