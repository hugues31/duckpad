// @vitest-environment happy-dom
import { afterEach, expect, it, vi } from "vitest";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { createRef } from "react";
import { ColumnMenu } from "./ColumnLineage";

const worktree = {
  id: "tree",
  environment: "dev",
  snapshot: { node_names: {}, revision: "revision" },
  statuses: {},
};
vi.mock("./worktree", () => ({ useLoadedWorktree: () => worktree }));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const column = (name: string) => {
  const origin = { id: name, node: "daily", port: "result", column: name };
  return {
    id: name,
    name,
    type: "DOUBLE",
    kind: "computed",
    status: "complete",
    origin: { ...origin, kind: "computed", status: "complete" },
  };
};

/** The column menu of an output holding `site`, then `count` sensors. */
function open(count: number, chosen = "site") {
  const names = Array.from(
    { length: count },
    (_, index) => `sensor_${String(index + 1).padStart(3, "0")}`,
  );
  const output = {
    port: "result",
    status: "complete",
    run_nodes: [],
    tables: [],
    columns: ["site", ...names].map(column),
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(JSON.stringify({ outputs: [output] }), {
          headers: { "content-type": "application/json" },
        }),
    ),
  );
  const anchor = createRef<HTMLButtonElement>();
  const onChoose = vi.fn();
  const onClose = vi.fn();
  render(
    <>
      <button ref={anchor}>Column</button>
      <ColumnMenu
        target={{
          node: "daily",
          port: "result",
          column: chosen,
          direction: "origin",
        }}
        anchor={anchor}
        onChoose={onChoose}
        onClose={onClose}
      />
    </>,
  );
  return { anchor, onChoose, onClose };
}

const listed = () =>
  screen.queryAllByRole("menuitemradio").map((item) => item.textContent);
/** The focused column; the menu itself, focused while it loads, lists them all. */
const focused = () =>
  document.activeElement?.getAttribute("role") === "menuitemradio"
    ? document.activeElement.textContent
    : null;

it("focuses the chosen column of a short output, without a filter", async () => {
  open(5, "sensor_002");
  await waitFor(() => expect(focused()).toContain("sensor_002"));
  expect(screen.queryByLabelText("Filter column names")).toBeNull();
  fireEvent.keyDown(document.activeElement!, { key: "ArrowDown" });
  expect(focused()).toContain("sensor_003");
});

it("narrows a wide output by name and keeps its keyboard navigation", async () => {
  const { anchor, onChoose, onClose } = open(320, "sensor_150");
  const field = await screen.findByLabelText("Filter column names");
  // The chosen column keeps the focus; typing a name moves it to the filter.
  await waitFor(() => expect(focused()).toContain("sensor_150"));
  expect(listed()).toHaveLength(321);
  fireEvent.keyDown(document.activeElement!, { key: "s" });
  expect(document.activeElement).toBe(field);
  // Every word counts, wherever it appears in a name.
  fireEvent.change(field, { target: { value: "31 sensor" } });
  expect(listed()).toHaveLength(13);
  fireEvent.change(field, { target: { value: "sensor_31" } });
  expect(listed()).toEqual(
    Array.from({ length: 10 }, (_, i) => `sensor_31${i}Computed here`),
  );
  expect(screen.getByText("10 / 321")).toBeTruthy();
  // Arrows go from the name to the columns, and among them.
  fireEvent.keyDown(field, { key: "ArrowDown" });
  expect(focused()).toContain("sensor_310");
  fireEvent.keyDown(document.activeElement!, { key: "ArrowDown" });
  expect(focused()).toContain("sensor_311");
  fireEvent.keyDown(document.activeElement!, { key: "End" });
  expect(focused()).toContain("sensor_319");
  // Typing in the list returns to the name.
  fireEvent.keyDown(document.activeElement!, { key: "2" });
  expect(document.activeElement).toBe(field);
  fireEvent.keyDown(field, { key: "ArrowUp" });
  expect(focused()).toContain("sensor_319");
  fireEvent.change(field, { target: { value: "volume" } });
  expect(listed()).toEqual([]);
  expect(screen.getByText("No columns match this filter")).toBeTruthy();
  // Enter chooses the first column whose name matches.
  fireEvent.change(field, { target: { value: "sensor_2" } });
  fireEvent.keyDown(field, { key: "Enter" });
  expect(onChoose).toHaveBeenCalledWith("result", "sensor_200");
  fireEvent.keyDown(field, { key: "Escape" });
  expect(onClose).toHaveBeenCalled();
  expect(document.activeElement).toBe(anchor.current);
});
