// @vitest-environment happy-dom
import { afterEach, expect, it, vi } from "vitest";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { MemoryRouter } from "react-router";
import ResultsColumns from "./ResultsColumns";
import type {
  ColumnStatistics,
  Dataset,
  ResultStatistics,
  Snapshot,
} from "./types";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const columns = [
  { name: "region", type: "VARCHAR" },
  { name: "revenue", type: "HUGEINT" },
  { name: "average_order", type: "DOUBLE" },
];
const dataset: Dataset = {
  id: "regional_result",
  node: "regional",
  port: "result",
  columns,
  count: 3,
  run: "run",
  status: "valid",
  created: "2026-11-09T19:00:00Z",
};
const column = (bounds?: [string, string]): ColumnStatistics => ({
  type: "",
  nulls: 0,
  distinct: 3,
  count: 3,
  unique: true,
  ...(bounds && { min: bounds[0], max: bounds[1], histogram: [1, 1, 1] }),
});

it("rounds long decimals in the range and shows the exact bounds on hover", async () => {
  const statistics: ResultStatistics = {
    dataset: dataset.id,
    status: "valid",
    count: 3,
    columns,
    statistics: {
      computed: "2026-11-09T19:00:00Z",
      duration: 0.1,
      count: 3,
      columns: {
        region: column(),
        revenue: column(["8823", "11742"]),
        average_order: column(["245.5", "280.11764705882354"]),
      },
    },
    schema: null,
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(JSON.stringify(statistics), {
          headers: { "content-type": "application/json" },
        }),
    ),
  );
  render(
    <MemoryRouter>
      <ResultsColumns
        statuses={{ nodes: {}, active: null }}
        snapshot={{ worktree: { id: "tree" }, bundle: null } as Snapshot}
        environment="dev"
        target={{ node: "regional", port: "result" }}
        dataset={dataset}
        canEdit={false}
        onSaveDocumentation={async () => undefined}
        onColumn={() => {}}
      />
    </MemoryRouter>,
  );
  const average = await screen.findByText("245.5 … 280.12");
  expect(average.getAttribute("title")).toBe("245.5 … 280.11764705882354");
  // Bounds shown in full need no hover text.
  expect(screen.getByText("8823 … 11742").hasAttribute("title")).toBe(false);
});

it("names the node an inherited definition comes from and links to it", async () => {
  const origin = { node: "node_1a2b", port: "result", column: "amount" };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) =>
      Response.json(
        url.includes("/documentation/resolved")
          ? {
              revision: "r1",
              shared_revision: 0,
              outputs: {},
              inherited: { "net:result": { gross: origin } },
            }
          : { outputs: [] },
      ),
    ),
  );
  render(
    <MemoryRouter>
      <ResultsColumns
        statuses={{ nodes: {}, active: null }}
        snapshot={
          {
            worktree: { id: "tree" },
            revision: "r1",
            node_names: { node_1a2b: [{ label: "Orders" }] },
            bundle: {
              documentation: {
                columns: { "node_1a2b:result": { amount: "Gross amount." } },
              },
            },
          } as unknown as Snapshot
        }
        environment="dev"
        target={{ node: "net", port: "result" }}
        canEdit
        onSaveDocumentation={async () => undefined}
        onColumn={() => {}}
      />
    </MemoryRouter>,
  );
  expect(await screen.findByText("Gross amount.")).toBeTruthy();
  // Readers see the name on the canvas, never the node's identifier.
  const link = screen.getByRole("link", { name: "Orders" });
  expect(link.getAttribute("href")).toBe(
    "/worktrees/tree/flow?environment=dev&node=node_1a2b",
  );
  expect(link.closest("small")?.textContent).toBe(
    "Inherited from amount in Orders",
  );
});

const sharedOrdersResolved = (overrides?: {
  can_edit_shared?: boolean;
  edit_reason?: "admins_only" | "project_role" | "read_only" | null;
}) => ({
  revision: "r1",
  shared_revision: 1,
  outputs: {
    "orders:result": {
      resource: {
        connection: "warehouse",
        connection_name: "Warehouse",
        kind: "table" as const,
        schema: "sales",
        name: "orders",
        can_edit_shared: overrides?.can_edit_shared ?? true,
        edit_reason: overrides?.edit_reason ?? null,
        project_count: 3,
        other_projects: [{ id: "p2", name: "Finance" }],
        hidden_other_projects: 1,
      },
      all_passthrough: true,
      passthrough_columns: {},
      dataset: {
        description: "One row per confirmed order.",
        origin: "shared" as const,
        project_description: "",
        shared_description: "One row per confirmed order.",
        database_comment: "Orders table",
      },
      columns: {
        order_id: {
          source_column: "order_id",
          description: "Primary order identifier.",
          origin: "database" as const,
          project_description: "",
          shared_description: "",
          database_comment: "Primary order identifier.",
        },
        status: {
          source_column: "status",
          description: "Fulfillment state.",
          origin: "shared" as const,
          project_description: "",
          shared_description: "Fulfillment state.",
          database_comment: "",
        },
        amount: {
          source_column: "amount",
          description: "Project gross amount.",
          origin: "project" as const,
          project_description: "Project gross amount.",
          shared_description: "Shared net amount.",
          database_comment: "DB amount.",
        },
      },
    },
  },
  inherited: {},
});

it("shows the shared-table banner, three-tier origin lines, and save scope choices", async () => {
  const requests: { url: string; method: string; body?: unknown }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      requests.push({
        url,
        method: init?.method || "GET",
        body: init?.body ? JSON.parse(String(init.body)) : undefined,
      });
      if (url.includes("/documentation/resolved")) {
        return Response.json(sharedOrdersResolved());
      }
      return Response.json({ outputs: [] });
    }),
  );
  const projectChanges: Record<string, unknown>[] = [];
  const onSaveDocumentation = vi.fn(async (change) => {
    const docs = {
      datasets: {},
      columns: {
        "orders:result": {
          amount: "Project gross amount.",
          extra: "Only local.",
        },
      },
    };
    change(docs);
    projectChanges.push(docs);
    return undefined;
  });

  render(
    <MemoryRouter>
      <ResultsColumns
        statuses={{ nodes: {}, active: null }}
        snapshot={
          {
            worktree: { id: "tree" },
            revision: "r1",
            bundle: {
              flow: { name: "Sales" },
              documentation: {
                columns: {
                  "orders:result": {
                    amount: "Project gross amount.",
                    extra: "Only local.",
                  },
                },
              },
            },
          } as unknown as Snapshot
        }
        environment="dev"
        target={{ node: "orders", port: "result" }}
        dataset={{
          ...dataset,
          node: "orders",
          columns: [
            { name: "order_id", type: "INTEGER" },
            { name: "status", type: "VARCHAR" },
            { name: "amount", type: "DOUBLE" },
            { name: "extra", type: "VARCHAR" },
          ],
        }}
        canEdit
        onSaveDocumentation={onSaveDocumentation}
        onColumn={() => {}}
      />
    </MemoryRouter>,
  );

  // Banner shows connection, schema.table, project count, and bulk share action (no catalog button in step 1).
  expect(await screen.findByText("Descriptions follow the table")).toBeTruthy();
  expect(screen.getByText("sales.orders")).toBeTruthy();
  expect(screen.getByText("read by 3 projects")).toBeTruthy();
  expect(screen.getByRole("link", { name: "Open in catalog" })).toBeTruthy();

  // Three-tier origin lines appear under dataset and columns.
  expect(screen.getByText("One row per confirmed order.")).toBeTruthy();
  expect(screen.getByText("Primary order identifier.")).toBeTruthy();
  expect(screen.getByText("Comment in the database")).toBeTruthy();
  expect(screen.getByText("Fulfillment state.")).toBeTruthy();
  expect(screen.getByText("Project gross amount.")).toBeTruthy();
  expect(
    screen.getByRole("button", { name: "Use the shared one" }),
  ).toBeTruthy();

  // Editing a column defaults to shared scope, naming visible projects and counting hidden ones.
  fireEvent.click(
    screen.getByRole("button", { name: "Edit: Column documentation: status" }),
  );
  expect(screen.getByText("Every project that reads this table")).toBeTruthy();
  expect(
    screen.getByText(
      "Kept with the Warehouse connection. Finance and 1 other project show it too.",
    ),
  ).toBeTruthy();
  const sharedRadio = screen.getByRole<HTMLInputElement>("radio", {
    name: /Every project that reads this table/,
  });
  expect(sharedRadio.checked).toBe(true);

  const input = screen.getByRole<HTMLTextAreaElement>("textbox", {
    name: "Column documentation: status",
  });
  fireEvent.change(input, { target: { value: "Updated fulfillment state." } });
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
  });
  const sharedPut = requests.find(
    (req) => req.method === "PUT" && req.url.includes("/shared-descriptions"),
  );
  expect(sharedPut).toBeTruthy();
  expect(sharedPut?.body).toMatchObject({
    connection: "warehouse",
    kind: "table",
    schema: "sales",
    name: "orders",
    entries: [
      {
        target: "column",
        column: "status",
        description: "Updated fulfillment state.",
      },
    ],
  });

  // Bulk share modal shows ready items and conflict cards without overwriting conflicts by default.
  fireEvent.click(
    screen.getByRole("button", { name: "Share project descriptions (2)" }),
  );
  expect(screen.getByText("Share project descriptions")).toBeTruthy();
  expect(screen.getByText("Shared net amount.")).toBeTruthy();
  expect(
    screen.getByRole<HTMLInputElement>("radio", {
      name: /Keep both/,
    }).checked,
  ).toBe(true);
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Apply selection" }));
  });
  // Only `extra` (non-conflicting) is sent to shared-descriptions; `amount` is kept separate.
  const bulkPut = requests
    .filter(
      (req) => req.method === "PUT" && req.url.includes("/shared-descriptions"),
    )
    .at(-1);
  expect(bulkPut?.body).toMatchObject({
    entries: [
      { target: "column", column: "extra", description: "Only local." },
    ],
  });
  expect(projectChanges.at(-1)).toMatchObject({
    columns: {
      "orders:result": { amount: "Project gross amount." },
    },
  });
});

it("offers only project scope with a reason when shared editing is restricted to admins", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) =>
      Response.json(
        url.includes("/documentation/resolved")
          ? sharedOrdersResolved({
              can_edit_shared: false,
              edit_reason: "admins_only",
            })
          : { outputs: [] },
      ),
    ),
  );
  const onSaveDocumentation = vi.fn(async () => undefined);
  render(
    <MemoryRouter>
      <ResultsColumns
        statuses={{ nodes: {}, active: null }}
        snapshot={
          {
            worktree: { id: "tree" },
            revision: "r1",
            connections: [{ id: "warehouse", name: "Warehouse" }],
            bundle: { flow: { name: "Sales" }, documentation: {} },
          } as unknown as Snapshot
        }
        environment="dev"
        target={{ node: "orders", port: "result" }}
        dataset={{
          ...dataset,
          node: "orders",
          columns: [{ name: "status", type: "VARCHAR" }],
        }}
        canEdit
        onSaveDocumentation={onSaveDocumentation}
        onColumn={() => {}}
      />
    </MemoryRouter>,
  );

  expect(await screen.findByText("Fulfillment state.")).toBeTruthy();
  fireEvent.click(
    screen.getByRole("button", {
      name: "Edit: Column documentation: status",
    }),
  );
  expect(screen.queryByText("Every project that reads this table")).toBeNull();
  expect(
    screen.getByText(
      /Only instance administrators can edit shared descriptions on Warehouse/,
    ),
  ).toBeTruthy();
  const input = screen.getByRole<HTMLTextAreaElement>("textbox", {
    name: "Column documentation: status",
  });
  fireEvent.change(input, { target: { value: "Local override" } });
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
  });
  expect(onSaveDocumentation).toHaveBeenCalledOnce();
});

it("renders and filters a 350-column table smoothly with resolved descriptions", async () => {
  const wideColumns = Array.from({ length: 350 }, (_, index) => ({
    name: `col_${index}`,
    type: "VARCHAR",
  }));
  const resolvedColumns = Object.fromEntries(
    wideColumns.map((col, index) => [
      col.name,
      {
        source_column: col.name,
        description: `Shared column ${index}`,
        origin: index % 2 === 0 ? "shared" : "database",
        project_description: "",
        shared_description: index % 2 === 0 ? `Shared column ${index}` : "",
        database_comment: index % 2 === 1 ? `Shared column ${index}` : "",
      },
    ]),
  );
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) =>
      Response.json(
        url.includes("/documentation/resolved")
          ? {
              revision: "r1",
              shared_revision: 1,
              outputs: {
                "wide:result": {
                  resource: {
                    connection: "warehouse",
                    connection_name: "Warehouse",
                    kind: "table",
                    schema: "sales",
                    name: "wide",
                    can_edit_shared: true,
                    edit_reason: null,
                    project_count: 1,
                    other_projects: [],
                    hidden_other_projects: 0,
                  },
                  all_passthrough: true,
                  passthrough_columns: {},
                  dataset: {
                    description: "Wide table",
                    origin: "shared",
                    project_description: "",
                    shared_description: "Wide table",
                    database_comment: "",
                  },
                  columns: resolvedColumns,
                },
              },
              inherited: {},
            }
          : { outputs: [] },
      ),
    ),
  );
  const { container } = render(
    <MemoryRouter>
      <ResultsColumns
        statuses={{ nodes: {}, active: null }}
        snapshot={
          {
            worktree: { id: "tree" },
            revision: "r1",
            connections: [{ id: "warehouse", name: "Warehouse" }],
            bundle: { flow: { name: "Wide" }, documentation: {} },
          } as unknown as Snapshot
        }
        environment="dev"
        target={{ node: "wide", port: "result" }}
        dataset={{ ...dataset, node: "wide", columns: wideColumns }}
        canEdit
        onSaveDocumentation={async () => undefined}
        onColumn={() => {}}
      />
    </MemoryRouter>,
  );
  await waitFor(() =>
    expect(
      container.querySelector(".columns-table tbody tr")?.textContent,
    ).toContain("Shared column 0"),
  );
  const rows = container.querySelectorAll(".columns-table tbody tr");
  expect(rows).toHaveLength(350);
  expect(rows[349]?.textContent).toContain("Shared column 349");
  const filterInput = container.querySelector<HTMLInputElement>(
    'input[placeholder="Filter column names"]',
  )!;
  fireEvent.change(filterInput, { target: { value: "col_349" } });
  const filteredRows = container.querySelectorAll(".columns-table tbody tr");
  expect(filteredRows).toHaveLength(1);
  expect(filteredRows[0]?.textContent).toContain("Shared column 349");
  expect(screen.queryByText("Shared column 0")).toBeNull();
}, 15000);

it("defaults to project scope when editing a project override that replaces a shared description", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) =>
      Response.json(
        url.includes("/documentation/resolved")
          ? sharedOrdersResolved()
          : { outputs: [] },
      ),
    ),
  );
  render(
    <MemoryRouter>
      <ResultsColumns
        statuses={{ nodes: {}, active: null }}
        snapshot={
          {
            worktree: { id: "tree" },
            revision: "r1",
            connections: [{ id: "warehouse", name: "Warehouse" }],
            bundle: {
              flow: { name: "Sales" },
              documentation: {
                columns: {
                  "orders:result": { amount: "Project gross amount." },
                },
              },
            },
          } as unknown as Snapshot
        }
        environment="dev"
        target={{ node: "orders", port: "result" }}
        dataset={{
          ...dataset,
          node: "orders",
          columns: [
            { name: "status", type: "VARCHAR" },
            { name: "amount", type: "DOUBLE" },
          ],
        }}
        canEdit
        onSaveDocumentation={async () => undefined}
        onColumn={() => {}}
      />
    </MemoryRouter>,
  );

  expect(await screen.findByText("Project gross amount.")).toBeTruthy();
  fireEvent.click(
    screen.getByRole("button", { name: "Edit: Column documentation: amount" }),
  );
  expect(
    screen.getByRole<HTMLInputElement>("radio", {
      name: /This project only/,
    }).checked,
  ).toBe(true);
});

it("resets an open column draft when switching to another node with the same column name", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => Response.json({ outputs: [] })),
  );
  const snapshot = {
    worktree: { id: "tree" },
    revision: "r1",
    bundle: { flow: { name: "Sales" }, documentation: {} },
  } as unknown as Snapshot;
  const props = {
    statuses: { nodes: {}, active: null },
    snapshot,
    environment: "dev",
    canEdit: true,
    onSaveDocumentation: async () => undefined,
    onColumn: () => {},
  };
  const { rerender } = render(
    <MemoryRouter>
      <ResultsColumns
        {...props}
        target={{ node: "orders", port: "result" }}
        dataset={{
          ...dataset,
          node: "orders",
          columns: [{ name: "order_id", type: "VARCHAR" }],
        }}
      />
    </MemoryRouter>,
  );

  fireEvent.click(
    screen.getByRole("button", {
      name: "Edit: Column documentation: order_id",
    }),
  );
  const textarea = screen.getByRole<HTMLTextAreaElement>("textbox", {
    name: "Column documentation: order_id",
  });
  fireEvent.change(textarea, { target: { value: "Orders draft" } });

  rerender(
    <MemoryRouter>
      <ResultsColumns
        {...props}
        target={{ node: "order_lines", port: "result" }}
        dataset={{
          ...dataset,
          node: "order_lines",
          columns: [{ name: "order_id", type: "VARCHAR" }],
        }}
      />
    </MemoryRouter>,
  );

  expect(
    screen.queryByRole("textbox", { name: "Column documentation: order_id" }),
  ).toBeNull();
});

it("links the shared table banner directly to the resource in the Catalog", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) =>
      Response.json(
        url.includes("/documentation/resolved")
          ? sharedOrdersResolved()
          : { outputs: [] },
      ),
    ),
  );
  render(
    <MemoryRouter>
      <ResultsColumns
        statuses={{ nodes: {}, active: null }}
        snapshot={
          {
            worktree: { id: "tree" },
            revision: "r1",
            connections: [{ id: "warehouse", name: "Sales warehouse" }],
            bundle: { flow: { name: "Orders" }, documentation: {} },
          } as unknown as Snapshot
        }
        environment="prod"
        target={{ node: "orders", port: "result" }}
        dataset={{
          ...dataset,
          node: "orders",
          columns: [{ name: "order_id", type: "VARCHAR" }],
        }}
        canEdit={false}
        onSaveDocumentation={async () => undefined}
        onColumn={() => {}}
      />
    </MemoryRouter>,
  );
  const link = await screen.findByRole("link", { name: "Open in catalog" });
  expect(link.getAttribute("href")).toBe(
    "/catalog?connection=warehouse&kind=table&schema=sales&name=orders",
  );
});
