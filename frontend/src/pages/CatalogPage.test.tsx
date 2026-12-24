// @vitest-environment happy-dom
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
} from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type {
  CatalogConnectionMeta,
  CatalogOverview,
  CatalogResourceDetail,
} from "../dataCatalogTypes";
import type { PublishedDatasetSummary } from "../publishedDatasets";
import CatalogPage from "./CatalogPage";

const apiMock = vi.fn<(path: string) => Promise<unknown>>();

vi.mock("../api", async (original) => ({
  ...(await original<typeof import("../api")>()),
  api: (path: string) => apiMock(path),
}));

const connection: CatalogConnectionMeta = {
  id: "wh",
  name: "Sales warehouse",
  connector: "duckdb",
  connector_name: "DuckDB file",
  family: "database",
  description_editors: "editors",
  can_edit: true,
  edit_reason: null,
  refreshed_at: "2026-12-23T10:00:00+00:00",
  truncated: false,
  last_error: null,
  last_error_at: null,
};
const environment = {
  id: "prod",
  label: "Production",
  color: "red",
  confirm_before_run: false,
  feeds_catalog: true,
};
const undescribed = {
  description: "",
  origin: null,
  shared_description: "",
  database_comment: "",
  updated_by_name: null,
  updated_at: null,
};

let tables: string[];
let columns: string[];
let datasets: PublishedDatasetSummary[];
/** The answers a test holds back. */
let held: { path: string; answer: () => void }[];
let holding: boolean;

function overview(query: string): CatalogOverview {
  return {
    environment,
    is_admin: true,
    query,
    connections: [
      {
        ...connection,
        resources: tables
          .filter((name) => name.includes(query))
          .map((name) => ({
            kind: "table",
            schema: "main",
            name,
            is_view: false,
            total_columns: 1,
            described_columns: 0,
          })),
      },
    ],
  };
}

function resource(name: string): CatalogResourceDetail {
  return {
    connection,
    environment,
    resource: { kind: "table", schema: "main", name, is_view: false },
    description: { ...undescribed, text: "" },
    last_edited: null,
    column_count: columns.length,
    described_count: 0,
    columns: columns.map((column, index) => ({
      ...undescribed,
      ordinal: index + 1,
      name: column,
      type: "BIGINT",
    })),
    read_by: { readers: [], hidden_project_count: 0 },
    overrides: { items: [], hidden_project_count: 0 },
  };
}

function answer(path: string): unknown {
  const url = new URL(path, "http://duckpad");
  const query = url.searchParams.get("q") ?? "";
  if (url.pathname === "/data-catalog") return overview(query);
  if (url.pathname === "/data-catalog/resource")
    return resource(url.searchParams.get("name")!);
  if (url.pathname === "/published-datasets")
    return datasets.filter(({ name }) => name.includes(query));
  // The page of a dataset has its own tests: here it stays on its way.
  if (url.pathname.startsWith("/published-datasets/"))
    return new Promise(() => {});
  throw new Error(`Unexpected request: ${path}`);
}

/** Send the answers held back for the paths that start with a prefix. */
const release = (prefix = "") =>
  act(async () => {
    for (const request of held.filter(({ path }) => path.startsWith(prefix)))
      request.answer();
    held = held.filter(({ path }) => !path.startsWith(prefix));
    await vi.advanceTimersByTimeAsync(0);
  });

const settle = (ms = 0) => act(() => vi.advanceTimersByTimeAsync(ms));

async function open(path: string) {
  render(
    <MemoryRouter initialEntries={[path]}>
      <CatalogPage />
    </MemoryRouter>,
  );
  await settle();
}

/** Search, and hold back what the server answers. */
async function search(query: string) {
  holding = true;
  fireEvent.change(
    screen.getByPlaceholderText(
      "Search tables, columns, measures and descriptions…",
    ),
    { target: { value: query } },
  );
  await settle(150);
}

const listed = () =>
  [...document.querySelectorAll(".catalog-tree .catalog-resource-name")].map(
    (row) => row.textContent,
  );
const busy = () =>
  document.querySelector(".catalog-sidebar")?.getAttribute("aria-busy");
const opened = () =>
  document.querySelector("#catalog-resource-title")?.textContent;

beforeEach(() => {
  vi.useFakeTimers();
  tables = ["channel_fees", "customers", "orders"];
  columns = ["amount"];
  datasets = [];
  held = [];
  holding = false;
  apiMock.mockImplementation(
    (path) =>
      new Promise((resolve) => {
        const send = () => resolve(answer(path));
        if (holding) held.push({ path, answer: send });
        else send();
      }),
  );
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

const ORDERS = "/catalog?connection=wh&kind=table&schema=main&name=orders";

it.each([
  {
    description: "the opened table",
    path: ORDERS,
    table: "orders",
    edit: "Edit description · orders",
    label: "Edit description",
  },
  {
    description: "one of its columns",
    path: ORDERS,
    table: "orders",
    edit: "Edit description · amount",
    label: "Edit description of amount",
  },
  {
    description: "a table that opened by itself",
    path: "/catalog",
    table: "channel_fees",
    edit: "Edit description · channel_fees",
    label: "Edit description",
  },
])(
  "keeps the description being written of $description during a search",
  async ({ path, table, edit, label }) => {
    await open(path);
    fireEvent.click(screen.getByRole("button", { name: edit }));
    const editor = screen.getByLabelText<HTMLTextAreaElement>(label);
    fireEvent.change(editor, { target: { value: "Unsaved text" } });

    await search("customers");
    // The previous list stays until the next one arrives.
    expect(listed()).toEqual(["channel_fees", "customers", "orders"]);
    expect(screen.queryByText("Loading…")).toBeNull();
    expect(busy()).toBe("true");
    expect(editor.isConnected).toBe(true);

    await release();
    expect(listed()).toEqual(["customers"]);
    expect(busy()).toBe("false");
    expect(opened()).toBe(table);
    expect(editor.isConnected).toBe(true);
    expect(editor.value).toBe("Unsaved text");
  },
);

it("keeps the description being written of a column that the column filter leaves out", async () => {
  columns = Array.from({ length: 30 }, (_, index) => `column_${index}`);
  await open(ORDERS);
  fireEvent.click(
    screen.getByRole("button", { name: "Edit description · column_3" }),
  );
  const editor = screen.getByLabelText<HTMLTextAreaElement>(
    "Edit description of column_3",
  );
  fireEvent.change(editor, { target: { value: "Unsaved text" } });
  const filter = screen.getByPlaceholderText("Filter column names");
  fireEvent.change(filter, { target: { value: "column_12" } });

  const names = [...document.querySelectorAll(".catalog-col-name")].map(
    (cell) => cell.textContent,
  );
  expect(names).toEqual(["column_3", "column_12"]);
  expect(editor.isConnected).toBe(true);
  expect(editor.value).toBe("Unsaved text");
});

it("opens the first result of a search once both lists have answered it", async () => {
  datasets = [
    {
      id: "order_margin",
      name: "Order margin",
      project: null,
      waiting: false,
      failed: false,
    },
  ];
  await open("/catalog");
  await search("customers");
  await release("/published-datasets?");
  // Until then, a table of the previous list would open.
  expect(
    apiMock.mock.calls.filter(([path]) =>
      path.startsWith("/data-catalog/resource"),
    ),
  ).toEqual([]);

  await release();
  await release();
  expect(opened()).toBe("customers");
});

it("starts from the top of the results of a search", async () => {
  tables = Array.from(
    { length: 400 },
    (_, index) => `table_${String(index).padStart(3, "0")}`,
  );
  await open("/catalog?connection=wh&kind=table&schema=main&name=table_000");
  const region = screen.getByRole("region", {
    name: "Catalog tables and files",
  });
  region.scrollTop = 9000;
  fireEvent.scroll(region);
  expect(listed()).not.toContain("table_000");

  await search("table");
  await release();
  expect(listed()[0]).toBe("table_000");
});

it("keeps the lists when a search fails", async () => {
  await open(ORDERS);
  apiMock.mockRejectedValue(new Error("The search failed"));
  await search("customers");
  expect(screen.getByRole("alert").textContent).toBe("The search failed");
  expect(listed()).toEqual(["channel_fees", "customers", "orders"]);
  expect(opened()).toBe("orders");
});
