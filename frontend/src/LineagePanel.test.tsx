// @vitest-environment happy-dom
import { afterEach, expect, it, vi } from "vitest";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { useState } from "react";
import type { LineageTarget } from "./lineageGraph";
import { MemoryRouter } from "react-router";
import LineagePanel from "./LineagePanel";
import type { CellKind, Explanation } from "./lineageGraph";

const worktree = {
  id: "tree",
  environment: "dev",
  snapshot: { node_names: {}, connections: [], revision: "revision" },
  statuses: {},
  starting: false,
};
vi.mock("./worktree", () => ({ useLoadedWorktree: () => worktree }));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const json = (value: unknown) =>
  new Response(JSON.stringify(value), {
    headers: { "content-type": "application/json" },
  });

/** A cell of a Python result; Python reports parents but no cell mapping. */
const python = (
  row: number,
  parents: Explanation["parents"] = [],
): Explanation => ({
  dataset: "split_result",
  node: "split",
  port: "result",
  row,
  column: "amount",
  value: row + 0.5,
  kind: "python",
  expression: "Opaque Python operation",
  complete: false,
  warnings: [],
  total: 0,
  page_size: 5,
  contributions: [],
  context_total: 0,
  parents,
});

/** Answer lineage requests; a held dataset answers once its promise resolves. */
function serve(
  explanations: Record<string, Explanation>,
  held: Record<string, Promise<void>> = {},
) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, options?: RequestInit) => {
      if (url.includes("/lineage/tables"))
        return json({ node: "total", seeds: ["total"], nodes: {}, edges: [] });
      if (url.includes("/generations/")) return json({ valid: true });
      const query = JSON.parse(String(options?.body));
      await held[query.dataset];
      return json(explanations[`${query.dataset}:${query.row}`]);
    }),
  );
}

function Explorer({ dataset, row }: { dataset: string; row: number }) {
  const [target, onChange] = useState<LineageTarget | null>({
    node: "total",
    direction: "origin",
    cell: { dataset, row, column: "amount" },
  });
  return (
    target && (
      <LineagePanel
        target={target}
        onChange={onChange}
        onClose={() => onChange(null)}
        onMap={ignore}
        onHover={ignore}
        onOpen={ignore}
        onLocate={() => {}}
        onRows={ignore}
      />
    )
  );
}
const ignore = () => {};
const open = (dataset: string, row: number) =>
  render(
    <MemoryRouter>
      <Explorer dataset={dataset} row={row} />
    </MemoryRouter>,
  );

it("names the Python boundary once and lists its parents on one card", async () => {
  const orders = {
    dataset: "orders_result",
    node: "orders",
    port: "result",
    run: "run",
    count: 1,
    columns: [{ name: "amount", type: "DOUBLE" }],
    rows: [{ row: 0, values: [10.5] }],
  };
  serve({
    "total:0": {
      dataset: "total",
      node: "total",
      port: "result",
      row: 0,
      column: "amount",
      value: 2,
      kind: "aggregate",
      calculation: {
        operation: "sum",
        formula: "sum(amount)",
        passthrough: false,
      },
      complete: true,
      warnings: [],
      total: 2,
      page_size: 5,
      contributions: [python(0), python(1)].map((cell) => ({ ...cell })),
      context_total: 0,
    },
    "split_result:0": python(0, [orders]),
    "split_result:1": python(1, [orders]),
    "orders_result:0": {
      dataset: "orders_result",
      node: "orders",
      port: "result",
      row: 0,
      column: "amount",
      value: 10.5,
      kind: "source",
      complete: true,
      warnings: [],
      total: 1,
      page_size: 5,
      contributions: [],
      context_total: 0,
    },
  });
  open("total", 0);
  await screen.findAllByText("Opaque Python operation");
  expect(document.querySelectorAll(".lineage-parents")).toHaveLength(1);
  expect(
    screen.getAllByText(/Select a cell from these captured parent results/),
  ).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", { name: "Trace amount, row 1" }));
  await screen.findByText("10.5", { selector: ".lineage-formula span" });
  expect(document.querySelector(".lineage-parents")).toBeNull();
});

it("does not ask to select parent cells of a Python source", async () => {
  serve({ "split_result:0": python(0) });
  open("split_result", 0);
  await screen.findByText("Opaque Python operation");
  expect(screen.queryByText(/captured parent results/)).toBeNull();
  expect(document.querySelector(".lineage-parents")).toBeNull();
});

it("shows the steps traced so far while the next one is read", async () => {
  const step = (
    node: string,
    contributions: Explanation["contributions"],
  ): Explanation => ({
    dataset: node,
    node,
    port: "result",
    row: 0,
    column: "amount",
    value: 10,
    kind: "projection",
    calculation: {
      operation: "expression",
      formula: "amount * 1",
      passthrough: false,
    },
    complete: true,
    warnings: [],
    total: contributions.length,
    page_size: 5,
    contributions,
    context_total: 0,
  });
  const orders = { ...step("orders", []), source: true };
  const upstream = step("upstream", [orders]);
  let release = () => {};
  serve(
    { "total:0": step("total", [upstream]), "upstream:0": upstream },
    { upstream: new Promise<void>((resolve) => (release = resolve)) },
  );
  open("total", 0);
  await waitFor(() =>
    expect(document.querySelectorAll(".lineage-step")).toHaveLength(1),
  );
  // The next step is announced below the path already shown.
  expect(document.querySelector(".lineage-path + .lineage-loading")).not.toBe(
    null,
  );
  release();
  await waitFor(() =>
    expect(document.querySelectorAll(".lineage-step")).toHaveLength(3),
  );
  await waitFor(() =>
    expect(document.querySelector(".lineage-loading")).toBe(null),
  );
});

it("lists both equal pivot inputs and separates bucket selection from the sum", async () => {
  const input = {
    node: "orders",
    dataset: "orders",
    port: "result",
    source: true,
    column: "amount",
    value: 10,
  };
  serve({
    "total:0": {
      ...input,
      node: "total",
      dataset: "total",
      source: false,
      row: 0,
      kind: "pivot",
      column: "web",
      value: 20,
      complete: true,
      warnings: [],
      total: 2,
      page_size: 5,
      context_total: 4,
      contributions: [
        { ...input, row: 0 },
        { ...input, row: 1 },
      ],
      calculation: {
        operation: "sum",
        formula: "SUM(amount)",
        selection: ["region = 'North'", "lane = 'web'"],
        passthrough: false,
      },
    },
  });
  open("total", 0);
  await screen.findByText("SUM(amount)");
  expect(
    document.querySelector(".root .lineage-equation")?.textContent,
  ).toMatch(/10\s*\+\s*10\s*=\s*20/);
  expect(
    screen.getByRole("button", { name: "Open the 2 rows in Data" }),
  ).toBeTruthy();
  expect(
    document.querySelector(".root .lineage-selection")?.textContent,
  ).toContain("region = 'North' · lane = 'web'");
});

it.each<[CellKind, string]>([
  ["unpivot", "web"],
  ["union", "amount"],
  ["filter", "amount"],
])("names the source column for a %s passthrough", async (kind, column) => {
  const input = {
    node: "orders",
    dataset: "orders",
    port: "result",
    row: 1,
    column,
    value: 10,
    source: true,
  };
  const selection =
    kind === "filter" ? ["QUALIFY ROW_NUMBER() OVER (ORDER BY id) = 1"] : [];
  serve({
    "total:0": {
      dataset: "total",
      node: "total",
      row: 0,
      column: "amount",
      value: 10,
      kind,
      complete: true,
      warnings: [],
      total: 1,
      page_size: 5,
      contributions: [input],
      context_total: 0,
      calculation: {
        operation: "column",
        formula: column,
        passthrough: true,
        selection,
      },
    },
  });
  open("total", 0);
  await screen.findByText(`Carried from orders · result · ${column}`);
  expect(document.querySelector(".root .lineage-formula")?.textContent).toMatch(
    /amount\s*=\s*10/,
  );
  expect(document.querySelector(".root .lineage-equation")).toBeNull();
  if (selection.length)
    expect(
      document.querySelector(".root .lineage-selection")?.textContent,
    ).toBe(selection[0]);
});

it.each(["UNION BY NAME", "INTERSECT", "INTERSECT ALL", "EXCEPT"])(
  "follows equal input values independently through %s",
  async (operator) => {
    const left = {
      node: "orders",
      dataset: "orders",
      port: "result",
      row: 3,
      column: "amount",
      value: 10,
      source: true,
    };
    const right = {
      ...left,
      row: 7,
      ...(operator === "EXCEPT" ? {} : { node: "sales", dataset: "sales" }),
    };
    serve({
      "total:0": {
        ...left,
        source: false,
        node: "total",
        dataset: "total",
        row: 0,
        kind: operator.split(" ")[0].toLowerCase() as CellKind,
        complete: true,
        warnings: [],
        total: 2,
        page_size: 5,
        contributions: [left, right],
        context_total: 0,
        calculation: {
          operation: "column",
          formula: "amount",
          passthrough: true,
          selection: [operator],
        },
      },
    });
    open("total", 0);
    await screen.findByText(operator, { selector: ".lineage-selection span" });
    const inputs = await screen.findAllByRole("button", { name: "10" });
    expect(inputs).toHaveLength(2);
    fireEvent.click(inputs[1]);
    await waitFor(() =>
      expect(
        document.querySelector(".root .lineage-source-location")?.textContent,
      ).toBe(`Carried from ${right.node} · result · amount`),
    );
    await waitFor(() =>
      expect(
        screen
          .getAllByRole("button", { name: "10" })[1]
          .getAttribute("aria-pressed"),
      ).toBe("true"),
    );
  },
);

it("shows the missing EXCEPT ALL pairing beside the stored value", async () => {
  const warning =
    "EXCEPT ALL has no captured pairing of duplicate input occurrences.";
  serve({
    "total:0": {
      dataset: "total",
      node: "total",
      row: 0,
      column: "amount",
      value: 10,
      complete: false,
      warnings: [warning],
      total: 0,
      page_size: 5,
      contributions: [],
      context_total: 0,
    },
  });
  open("total", 0);
  await screen.findByText(warning);
  expect(document.querySelector(".root .lineage-formula")?.textContent).toMatch(
    /amount\s*=\s*10/,
  );
  expect(document.querySelector(".root .lineage-contributions")).toBeNull();
});

it("shows integers beyond exact doubles with every digit the server sent", async () => {
  const account = {
    dataset: "accounts",
    node: "accounts",
    port: "result",
    row: 0,
    column: "account",
    value: "9007199254740993",
    source: true,
  };
  serve({
    "total:0": {
      dataset: "total",
      node: "total",
      port: "result",
      row: 0,
      column: "amount",
      value: "9007199254740994",
      kind: "projection",
      calculation: {
        operation: "expression",
        formula: "account + 1",
        evaluated: "9007199254740993 + 1",
        passthrough: false,
      },
      complete: true,
      warnings: [],
      total: 1,
      page_size: 5,
      contributions: [account],
      context_total: 0,
    },
  });
  open("total", 0);
  await screen.findByText("account + 1");
  const text = document.querySelector(".lineage-panel")?.textContent;
  // As numbers, the input would read 9007199254740992 beside an exact calculation.
  expect(text).toContain("9007199254740993 + 1 = 9007199254740994");
  expect(text).toContain("account = 9007199254740993");
});

it("pages the distinct values of a COUNT(DISTINCT ...) by their own count", async () => {
  const cell = (row: number) => ({
    node: "orders",
    dataset: "orders",
    port: "result",
    row,
    column: "region",
    value: `r${row}`,
    source: true,
  });
  const groups = (offset: number, count: number) =>
    Array.from({ length: count }, (_, i) => ({
      key: JSON.stringify(`r${offset + i}`),
      value: `r${offset + i}`,
      rows: 1,
    }));
  const requests: { offset?: number; group?: string }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, options?: RequestInit) => {
      if (url.includes("/lineage/tables"))
        return json({ node: "total", seeds: ["total"], nodes: {}, edges: [] });
      if (url.includes("/generations/")) return json({ valid: true });
      const query = JSON.parse(String(options?.body));
      requests.push(query);
      if (query.dataset === "orders") return json({ ...cell(query.row) });
      const offset = query.offset || 0;
      return json({
        dataset: "total",
        node: "total",
        port: "result",
        row: 0,
        column: "amount",
        value: 7,
        kind: "aggregate",
        calculation: {
          operation: "count_distinct",
          formula: "count(DISTINCT region)",
          passthrough: false,
        },
        complete: true,
        warnings: [],
        offset,
        page_size: 5,
        context_total: 0,
        // A chosen distinct value pages its contributions; otherwise its values come first.
        ...(query.group
          ? {
              group: JSON.parse(query.group),
              total: 1,
              contributions: [cell(0)],
            }
          : {
              total: 0,
              contributions: [],
              groups: groups(offset, offset ? 2 : 5),
              group_total: 7,
            }),
      });
    }),
  );
  open("total", 0);
  await screen.findByRole("button", { name: "Show source rows: r0 (1)" });
  fireEvent.click(screen.getByRole("button", { name: "Next" }));
  await screen.findByRole("button", { name: "Show source rows: r6 (1)" });
  expect(requests.at(-1)?.offset).toBe(5);
  expect(screen.queryByRole("button", { name: "Next" })).toBeNull();
});
