import { expect, it } from "vitest";
import { readableDocumentation } from "./readableDocumentation";
import type { Bundle } from "./types";

it("reads only the descriptions of the documented shape", () => {
  const documentation = {
    project: { text: "rich" },
    nodes: { revenue: { text: "rich" }, orders: "Paid orders" },
    datasets: "not an object",
    columns: { "orders:result": { id: "Key", amount: 3 }, "x:y": "text" },
  };
  const bundle = { documentation } as unknown as Bundle;
  expect(readableDocumentation(bundle)).toEqual({
    nodes: { orders: "Paid orders" },
    datasets: {},
    columns: { "orders:result": { id: "Key" } },
  });
  // Renders read it often: the same file gives the same object.
  expect(readableDocumentation(bundle)).toBe(readableDocumentation(bundle));
  expect(readableDocumentation(null)).toEqual({});
});
