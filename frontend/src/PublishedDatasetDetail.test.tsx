// @vitest-environment happy-dom
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, expect, it, vi } from "vitest";
import PublishedDatasetDetail from "./PublishedDatasetDetail";
import type { PublishedDataset } from "./publishedDatasets";

vi.mock("./api", async (original) => ({
  ...(await original<typeof import("./api")>()),
  api: (path: string) =>
    Promise.resolve(
      path === "/assistant/options"
        ? { enabled: true, allow_data: true, default_model: "model" }
        : {
            data: "copy_1",
            count: 1,
            offset: 0,
            columns: [{ name: "order_id", type: "INTEGER" }],
            rows: [{ id: 0, values: [42] }],
          },
    ),
}));
afterEach(cleanup);

const open: PublishedDataset = {
  id: "order_margin",
  name: "Order margin",
  access: "everyone",
  revision: "r1",
  role: null,
  description: "Paid orders.",
  columns: [
    { name: "order_id", type: "INTEGER", description: "Order identifier." },
  ],
  measures: [],
  relationships: [],
  grain: [],
  date: "",
  synonyms: [],
  notes: "",
  questions: [],
  environment: null,
  environment_name: "prod",
  data: {
    id: "copy_1",
    count: 1,
    size: 1024,
    updated: new Date().toISOString(),
    run: "run_1",
    commit: "0123456789abcdef",
    branch: "main",
    tag: null,
    job: { slug: "nightly", name: "Nightly" },
    launch_values: { region: "EU" },
    tests: [
      { name: "order_id_unique", status: "ok" },
      { name: "margin_positive", status: "failed" },
    ],
  },
  failure: { at: new Date().toISOString() },
  project: null,
};
const show = (dataset: PublishedDataset) =>
  render(
    <MemoryRouter>
      <PublishedDatasetDetail dataset={dataset} />
    </MemoryRouter>,
  );

it("shows a reader outside the project the data and its origin, without a way into the flow", async () => {
  show(open);
  expect(await screen.findByText("42")).toBeTruthy();
  for (const text of ["Nightly", "run_1", "01234567", "order_id_unique"])
    expect(screen.getByText(text)).toBeTruthy();
  expect(screen.getByText(/1 of 2 tests pass/)).toBeTruthy();
  expect(screen.getByText(/last update failed/)).toBeTruthy();
  expect(screen.getByText("region").parentElement!.textContent).toBe(
    "region = EU",
  );
  expect(screen.queryAllByRole("link")).toEqual([]);
  expect(screen.queryByRole("button", { name: "Publication" })).toBeNull();
});

it("gives an editor the flow, the settings and what needs a decision", async () => {
  show({
    ...open,
    role: "editor",
    failure: null,
    project: { id: "p", name: "Customer margin", worktree: "main" },
    node: "orders",
    port: "result",
    output_missing: false,
    new_columns: ["email"],
    hidden_columns: [],
    expected_columns: [],
  });
  await screen.findByText("42");
  expect(
    screen.getByRole("link", { name: "Open in Flow" }).getAttribute("href"),
  ).toBe("/worktrees/main/flow?node=orders");
  screen.getByRole("button", { name: "Publication" });
  expect(screen.getByRole("status").textContent).toMatch(
    /stays excluded.*email/,
  );
});

it("waits for the next run without data to read or to export", () => {
  show({ ...open, data: null, failure: null });
  expect(screen.getByRole("status").textContent).toBe(
    "Waiting for the next prod run",
  );
  expect(screen.queryByRole("button", { name: "Export" })).toBeNull();
});

it("shows the measures of a dataset and the ones its columns lead to", async () => {
  show({
    ...open,
    measures: [
      {
        name: "margin_rate",
        formula: "SUM(margin) / SUM(amount)",
        description: "Share of revenue kept after product cost.",
        format: "percent",
        synonyms: [],
      },
    ],
    relationships: [
      {
        name: "customer",
        dataset: "customers",
        dataset_name: "Customers",
        columns: { order_id: "id" },
      },
    ],
  });
  expect(await screen.findByText("SUM(margin) / SUM(amount)")).toBeTruthy();
  const link = screen.getByRole("link", { name: "Leads to Customers" });
  expect(link.closest("tr")!.textContent).toContain("Order identifier.");
  expect(link.getAttribute("href")).toBe("/catalog?dataset=customers");
});
