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
import { ApiError } from "../api";
import type {
  CatalogConnectionMeta,
  CatalogOverview,
  CatalogResourceDetail,
} from "../dataCatalogTypes";
import type { PublishedDatasetSummary } from "../publishedDatasets";
import {
  DraftContext,
  useDraftRegistry,
  type DraftRegistry,
} from "../useRevisionDraft";
import CatalogPage from "./CatalogPage";

const apiMock =
  vi.fn<(path: string, options?: RequestInit) => Promise<unknown>>();

vi.mock("../api", async (original) => ({
  ...(await original<typeof import("../api")>()),
  api: (path: string, options?: RequestInit) => apiMock(path, options),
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

const storageConnection: CatalogConnectionMeta = {
  id: "files",
  name: "Sample files",
  connector: "folder",
  connector_name: "Server folder",
  family: "storage",
  description_editors: "editors",
  can_edit: true,
  edit_reason: null,
  refreshed_at: null,
  truncated: false,
  last_error: null,
  last_error_at: null,
};

let tables: string[];
let files: string[];
let columns: string[];
let datasets: PublishedDatasetSummary[];
let savedDescriptions: Record<string, { text: string; author: string | null }>;
/** The answers a test holds back. */
let held: { path: string; answer: () => void }[];
let holding: boolean;

function savedKey(
  conn: string,
  kind: string,
  schema: string,
  name: string,
  target: string,
  column: string,
) {
  return `${conn}:${kind}:${schema}:${name}:${target}:${column}`;
}

function overview(query: string): CatalogOverview {
  const conns: CatalogOverview["connections"] = [
    {
      ...connection,
      resources: tables
        .filter((name) => name.includes(query))
        .map((name) => ({
          kind: "table" as const,
          schema: "main",
          name,
          is_view: false,
          total_columns: columns.length,
          described_columns: 0,
        })),
    },
  ];
  if (files.length > 0) {
    conns.push({
      ...storageConnection,
      resources: files
        .filter((name) => name.includes(query))
        .map((name) => ({
          kind: "file" as const,
          schema: "",
          name,
          is_view: false,
          total_columns: columns.length,
          described_columns: 0,
        })),
    });
  }
  return {
    environment,
    is_admin: true,
    query,
    connections: conns,
  };
}

function resource(
  name: string,
  connId = "wh",
  kind: "table" | "file" = "table",
  schema = kind === "table" ? "main" : "",
): CatalogResourceDetail {
  const conn = connId === "files" ? storageConnection : connection;
  const resSaved =
    savedDescriptions[savedKey(connId, kind, schema, name, "resource", "")];
  return {
    connection: conn,
    environment,
    resource: { kind, schema, name, is_view: false },
    description: {
      ...undescribed,
      text: resSaved?.text ?? "",
      origin: resSaved?.text ? "shared" : null,
      shared_description: resSaved?.text ?? "",
      updated_by_name: resSaved?.author ?? null,
    },
    last_edited: null,
    column_count: columns.length,
    described_count: 0,
    columns: columns.map((column, index) => {
      const colSaved =
        savedDescriptions[
          savedKey(connId, kind, schema, name, "column", column)
        ];
      return {
        ...undescribed,
        ordinal: index + 1,
        name: column,
        type: "BIGINT",
        description: colSaved?.text ?? "",
        origin: colSaved?.text ? "shared" : null,
        shared_description: colSaved?.text ?? "",
        updated_by_name: colSaved?.author ?? null,
      };
    }),
    read_by: { readers: [], hidden_project_count: 0 },
    overrides: { items: [], hidden_project_count: 0 },
  };
}

function answer(path: string, options?: RequestInit): unknown {
  const url = new URL(path, "http://duckpad");
  const query = url.searchParams.get("q") ?? "";
  if (url.pathname === "/data-catalog") return overview(query);
  if (url.pathname === "/data-catalog/resource") {
    const connId = url.searchParams.get("connection") || "wh";
    const kind = (url.searchParams.get("kind") || "table") as "table" | "file";
    const schema = url.searchParams.get("schema") || "";
    return resource(url.searchParams.get("name")!, connId, kind, schema);
  }
  if (
    url.pathname === "/data-catalog/descriptions" &&
    options?.method === "PUT"
  ) {
    const body = JSON.parse(String(options.body)) as {
      connection: string;
      kind: "table" | "file";
      schema: string;
      name: string;
      entries: {
        target: "resource" | "column";
        column: string;
        description: string;
        expected?: string | null;
      }[];
    };
    for (const entry of body.entries) {
      const key = savedKey(
        body.connection,
        body.kind,
        body.schema,
        body.name,
        entry.target,
        entry.column,
      );
      const current = savedDescriptions[key]?.text ?? "";
      const cleaned = entry.description.trim();
      if (
        entry.expected !== undefined &&
        entry.expected !== null &&
        current !== entry.expected.trim() &&
        cleaned !== current
      ) {
        throw new ApiError(
          "This description was changed by someone else. Review the current text before saving.",
          409,
          {
            code: "description_changed",
            current,
            author: savedDescriptions[key]?.author ?? "",
            updated_at: "2026-12-26T12:00:00+00:00",
          },
        );
      }
      if (cleaned) {
        savedDescriptions[key] = { text: cleaned, author: "admin" };
      } else {
        delete savedDescriptions[key];
      }
    }
    return { changed: true, shared_revision: 1 };
  }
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
  files = [];
  columns = ["amount"];
  datasets = [];
  savedDescriptions = {};
  held = [];
  holding = false;
  apiMock.mockImplementation(
    (path, options) =>
      new Promise((resolve, reject) => {
        const send = () => {
          try {
            resolve(answer(path, options));
          } catch (error) {
            reject(error);
          }
        };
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

it("keeps column drafts when switching between columns and clears them on save or cancel", async () => {
  columns = ["amount", "currency"];
  await open(ORDERS);

  fireEvent.click(
    screen.getByRole("button", { name: "Edit description · amount" }),
  );
  fireEvent.change(screen.getByLabelText("Edit description of amount"), {
    target: { value: "Gross order total" },
  });

  // Switch to another column without saving the first one.
  fireEvent.click(
    screen.getByRole("button", { name: "Edit description · currency" }),
  );
  expect(screen.getByText("Gross order total")).toBeTruthy();
  expect(screen.getByText("Unsaved")).toBeTruthy();

  fireEvent.change(screen.getByLabelText("Edit description of currency"), {
    target: { value: "ISO 4217 code" },
  });

  // Return to the first column: its draft comes back and the second one stays marked unsaved.
  fireEvent.click(
    screen.getByRole("button", { name: "Edit description · amount" }),
  );
  expect(
    screen.getByLabelText<HTMLTextAreaElement>("Edit description of amount")
      .value,
  ).toBe("Gross order total");
  expect(screen.getByText("ISO 4217 code")).toBeTruthy();
  expect(screen.getAllByText("2 drafts")).toHaveLength(2);

  // Save the first column: its draft clears while the second column keeps its draft.
  fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
  await settle();
  expect(screen.queryByLabelText("Edit description of amount")).toBeNull();
  expect(screen.getByText("Gross order total")).toBeTruthy();
  expect(screen.getAllByText("1 draft")).toHaveLength(2);

  // Reopen the second column and cancel: its draft is discarded.
  fireEvent.click(
    screen.getByRole("button", { name: "Edit description · currency" }),
  );
  expect(
    screen.getByLabelText<HTMLTextAreaElement>("Edit description of currency")
      .value,
  ).toBe("ISO 4217 code");
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.queryByText("ISO 4217 code")).toBeNull();
  expect(screen.queryByText("1 draft")).toBeNull();
});

it("keeps table and file drafts across resource switches and marks them in the sidebar", async () => {
  files = ["reports/orders.csv"];
  columns = ["amount", "currency"];
  await open(ORDERS);

  // Write drafts on table description and a column.
  fireEvent.click(
    screen.getByRole("button", { name: "Edit description · orders" }),
  );
  fireEvent.change(screen.getByLabelText("Edit description"), {
    target: { value: "All customer orders" },
  });
  fireEvent.click(
    screen.getByRole("button", { name: "Edit description · currency" }),
  );
  fireEvent.change(screen.getByLabelText("Edit description of currency"), {
    target: { value: "Order currency" },
  });

  // Switch to another table: sidebar marks orders with unsaved drafts.
  fireEvent.click(screen.getByTitle("customers"));
  await settle();
  expect(opened()).toBe("customers");
  expect(screen.getByTitle("orders").textContent).toContain("2 drafts");

  // Switch to a storage file and write a draft on both the file and a column.
  fireEvent.click(screen.getByTitle("reports/orders.csv"));
  await settle();
  expect(opened()).toBe("reports/orders.csv");
  fireEvent.click(
    screen.getByRole("button", {
      name: "Edit description · reports/orders.csv",
    }),
  );
  fireEvent.change(screen.getByLabelText("Edit description"), {
    target: { value: "Daily CSV export" },
  });
  fireEvent.click(
    screen.getByRole("button", { name: "Edit description · amount" }),
  );
  fireEvent.change(screen.getByLabelText("Edit description of amount"), {
    target: { value: "CSV amount" },
  });

  // Return to orders: both table and column drafts come back.
  fireEvent.click(screen.getByTitle("orders"));
  await settle();
  expect(opened()).toBe("orders");
  expect(
    screen.getByLabelText<HTMLTextAreaElement>("Edit description").value,
  ).toBe("All customer orders");
  expect(
    screen.getByLabelText<HTMLTextAreaElement>("Edit description of currency")
      .value,
  ).toBe("Order currency");

  // Return to the file: both file and column drafts come back too.
  fireEvent.click(screen.getByTitle("reports/orders.csv"));
  await settle();
  expect(
    screen.getByLabelText<HTMLTextAreaElement>("Edit description").value,
  ).toBe("Daily CSV export");
  expect(
    screen.getByLabelText<HTMLTextAreaElement>("Edit description of amount")
      .value,
  ).toBe("CSV amount");
});

it("warns instead of overwriting when someone else updated the description while away", async () => {
  columns = ["currency"];
  await open(ORDERS);

  fireEvent.click(
    screen.getByRole("button", { name: "Edit description · currency" }),
  );
  fireEvent.change(screen.getByLabelText("Edit description of currency"), {
    target: { value: "My draft currency" },
  });

  // Switch to another table while another user updates orders.currency on the server.
  fireEvent.click(screen.getByTitle("customers"));
  await settle();
  savedDescriptions[
    savedKey("wh", "table", "main", "orders", "column", "currency")
  ] = {
    text: "Updated by Alice",
    author: "alice",
  };

  // Return to orders: the draft stays intact alongside a conflict warning.
  fireEvent.click(screen.getByTitle("orders"));
  await settle();
  expect(
    screen.getByLabelText<HTMLTextAreaElement>("Edit description of currency")
      .value,
  ).toBe("My draft currency");
  expect(screen.getByRole("alert").textContent).toContain(
    "alice updated this description while you were writing.",
  );
  expect(screen.getByRole("alert").textContent).toContain("Updated by Alice");

  // Choosing "Keep current" discards the draft without overwriting Alice's text.
  fireEvent.click(screen.getByRole("button", { name: "Keep current" }));
  expect(screen.queryByLabelText("Edit description of currency")).toBeNull();
  expect(screen.getByText("Updated by Alice")).toBeTruthy();
  expect(
    savedDescriptions[
      savedKey("wh", "table", "main", "orders", "column", "currency")
    ].text,
  ).toBe("Updated by Alice");
});

it("catches a concurrent edit on save and lets the user overwrite explicitly", async () => {
  columns = ["currency"];
  await open(ORDERS);

  fireEvent.click(
    screen.getByRole("button", { name: "Edit description · currency" }),
  );
  fireEvent.change(screen.getByLabelText("Edit description of currency"), {
    target: { value: "My local draft" },
  });

  // Another user saves on the server before this tab reloads.
  savedDescriptions[
    savedKey("wh", "table", "main", "orders", "column", "currency")
  ] = {
    text: "Saved by Bob",
    author: "bob",
  };

  // Clicking Save does not overwrite Bob's description; it reports the conflict instead.
  fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
  await settle();
  expect(
    screen.getByLabelText<HTMLTextAreaElement>("Edit description of currency")
      .value,
  ).toBe("My local draft");
  expect(screen.getByRole("alert").textContent).toContain(
    "bob updated this description while you were writing.",
  );
  expect(screen.getByRole("alert").textContent).toContain("Saved by Bob");
  expect(
    savedDescriptions[
      savedKey("wh", "table", "main", "orders", "column", "currency")
    ].text,
  ).toBe("Saved by Bob");

  // Explicitly confirming overwrites with the draft.
  fireEvent.click(screen.getByRole("button", { name: "Save my draft anyway" }));
  await settle();
  expect(screen.queryByLabelText("Edit description of currency")).toBeNull();
  expect(screen.getByText("My local draft")).toBeTruthy();
  expect(
    savedDescriptions[
      savedKey("wh", "table", "main", "orders", "column", "currency")
    ].text,
  ).toBe("My local draft");
});

it("registers unsaved catalog drafts with DraftContext and clears them on discard", async () => {
  columns = ["currency"];
  let registry!: DraftRegistry;
  function Harness() {
    const drafts = useDraftRegistry();
    registry = drafts;
    return (
      <DraftContext.Provider value={drafts.register}>
        <MemoryRouter initialEntries={[ORDERS]}>
          <CatalogPage />
        </MemoryRouter>
      </DraftContext.Provider>
    );
  }

  render(<Harness />);
  await settle();
  expect(registry.dirty("page")).toBe(false);

  fireEvent.click(
    screen.getByRole("button", { name: "Edit description · currency" }),
  );
  fireEvent.change(screen.getByLabelText("Edit description of currency"), {
    target: { value: "Unsaved currency" },
  });
  expect(registry.dirty("page")).toBe(true);
  expect(registry.requiresConfirmation("page")).toBe(true);

  act(() => {
    registry.discard("page");
  });
  expect(registry.dirty("page")).toBe(false);
  expect(screen.queryByText("1 draft")).toBeNull();
});
