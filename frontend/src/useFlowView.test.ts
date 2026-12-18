// @vitest-environment happy-dom
import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import type { Bundle, FlowNode } from "./types";
import { useFlowView } from "./useFlowView";

afterEach(cleanup);

const node = (id: string, fields: Partial<FlowNode> = {}): FlowNode => ({
  id,
  params: {},
  position: { x: 0, y: 0 },
  ...fields,
});

const bundle: Bundle = {
  flow: {
    id: "flow",
    name: "Flow",
    nodes: [node("orders"), node("report", { component: "regional" })],
    edges: [],
  },
  templates: {},
  components: {
    regional: {
      nodes: [node("rank"), node("totals", { component: "totals" })],
      edges: [],
    },
    totals: { nodes: [node("sum")], edges: [] },
  },
  documentation: {},
};
const path = [
  { instance: "report", definition: "regional", label: "Report" },
  { instance: "totals", definition: "totals", label: "Totals" },
];

function opened(start: Bundle) {
  const hook = renderHook(({ current }) => useFlowView("w1", "dev", current), {
    initialProps: { current: start },
  });
  act(() => hook.result.current.change({ path, selected: "sum" }));
  return hook;
}

it("keeps the opened component while it resolves", () => {
  const { result, rerender } = opened(bundle);
  rerender({ current: structuredClone(bundle) });
  expect(result.current.path).toEqual(path);
  expect(result.current.selected).toBe("sum");
});

it("leaves an opened component whose instance is gone", () => {
  // Undoing Group removes the instance and its definition.
  const { result, rerender } = opened(bundle);
  const undone = structuredClone(bundle);
  undone.flow.nodes = [node("orders")];
  delete undone.components.regional;
  rerender({ current: undone });
  expect(result.current.path).toEqual([]);
  expect(result.current.selected).toBeNull();
});

it("stops at the last level whose definition still resolves", () => {
  // A collaborator renamed the inner definition.
  const { result, rerender } = opened(bundle);
  const renamed = structuredClone(bundle);
  renamed.components.subtotals = renamed.components.totals;
  delete renamed.components.totals;
  renamed.components.regional.nodes[1].component = "subtotals";
  rerender({ current: renamed });
  expect(result.current.path).toEqual(path.slice(0, 1));
  expect(result.current.selected).toBeNull();
});
