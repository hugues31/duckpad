// @vitest-environment happy-dom
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
} from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, expect, it, vi } from "vitest";
import { ApiError } from "./api";
import CatalogDetail from "./CatalogDetail";
import type { CatalogResourceDetail } from "./dataCatalogTypes";
import { toast } from "./toasts";

const apiMock = vi.fn();

vi.mock("./api", async (original) => ({
  ...(await original<typeof import("./api")>()),
  api: (...args: unknown[]) => apiMock(...args),
  send: (body: unknown, method = "POST") => ({ method, body }),
  withQuery: (path: string) => path,
}));

afterEach(() => {
  cleanup();
  apiMock.mockReset();
});

it("keeps a newly opened column editor open when an earlier column save resolves", async () => {
  let resolveFirstSave!: () => void;
  apiMock.mockImplementationOnce(
    () =>
      new Promise<void>((resolve) => {
        resolveFirstSave = resolve;
      }),
  );

  const detail: CatalogResourceDetail = {
    connection: {
      id: "sample",
      name: "Sample folder",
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
    },
    environment: {
      id: "prod",
      label: "Production",
      color: "red",
      confirm_before_run: false,
      feeds_catalog: true,
    },
    resource: { kind: "file", schema: "", name: "orders.csv", is_view: false },
    description: {
      text: "",
      origin: null,
      shared_description: "",
      database_comment: "",
      updated_by_name: null,
      updated_at: null,
    },
    last_edited: null,
    column_count: 2,
    described_count: 0,
    columns: [
      {
        ordinal: 1,
        name: "amount",
        type: "BIGINT",
        description: "",
        origin: null,
        shared_description: "",
        database_comment: "",
        updated_by_name: null,
        updated_at: null,
      },
      {
        ordinal: 2,
        name: "status",
        type: "VARCHAR",
        description: "",
        origin: null,
        shared_description: "",
        database_comment: "",
        updated_by_name: null,
        updated_at: null,
      },
    ],
    read_by: { readers: [], hidden_project_count: 0 },
    overrides: { items: [], hidden_project_count: 0 },
  };

  render(
    <MemoryRouter>
      <CatalogDetail
        detail={detail}
        onChanged={vi.fn()}
        onOpenHistory={vi.fn()}
        onOpenOverrides={vi.fn()}
      />
    </MemoryRouter>,
  );

  fireEvent.click(
    screen.getByRole("button", { name: "Edit description · amount" }),
  );
  fireEvent.change(
    screen.getByRole("textbox", { name: "Edit description of amount" }),
    { target: { value: "Order total" } },
  );
  fireEvent.click(screen.getByRole("button", { name: "Save changes" }));

  // Start editing the next column before the first save finishes.
  fireEvent.click(
    screen.getByRole("button", { name: "Edit description · status" }),
  );
  expect(
    screen.getByRole("textbox", { name: "Edit description of status" }),
  ).toBeTruthy();

  await act(async () => {
    resolveFirstSave();
  });

  // The status column editor must remain mounted and focused for editing.
  expect(
    screen.getByRole("textbox", { name: "Edit description of status" }),
  ).toBeTruthy();
});

it("displays the origin badge for shared resource descriptions", () => {
  const detail: CatalogResourceDetail = {
    connection: {
      id: "wh",
      name: "Sales warehouse",
      connector: "native",
      connector_name: "DuckDB file",
      family: "database",
      description_editors: "editors",
      can_edit: false,
      edit_reason: "project_role",
      refreshed_at: null,
      truncated: false,
      last_error: null,
      last_error_at: null,
    },
    environment: {
      id: "prod",
      label: "Production",
      color: "#e05252",
      confirm_before_run: true,
      feeds_catalog: true,
    },
    resource: { kind: "table", schema: "main", name: "orders", is_view: false },
    description: {
      text: "Order ledger.",
      origin: "shared",
      shared_description: "Order ledger.",
      database_comment: "",
      updated_by_name: "admin",
      updated_at: "2026-12-23T10:00:00+00:00",
    },
    last_edited: {
      author_name: "admin",
      updated_at: "2026-12-23T10:00:00+00:00",
    },
    column_count: 0,
    described_count: 0,
    columns: [],
    read_by: { readers: [], hidden_project_count: 0 },
    overrides: { items: [], hidden_project_count: 0 },
  };

  render(
    <MemoryRouter>
      <CatalogDetail
        detail={detail}
        onChanged={vi.fn()}
        onOpenHistory={vi.fn()}
        onOpenOverrides={vi.fn()}
      />
    </MemoryRouter>,
  );

  expect(screen.getByText("Order ledger.")).toBeTruthy();
  expect(screen.getByText("Shared")).toBeTruthy();
});

it("keeps a column draft when switching to another column and preserves cleared descriptions", () => {
  const detail: CatalogResourceDetail = {
    connection: {
      id: "wh",
      name: "Sales warehouse",
      connector: "duckdb",
      connector_name: "DuckDB file",
      family: "database",
      description_editors: "editors",
      can_edit: true,
      edit_reason: null,
      refreshed_at: null,
      truncated: false,
      last_error: null,
      last_error_at: null,
    },
    environment: {
      id: "prod",
      label: "Production",
      color: "red",
      confirm_before_run: false,
      feeds_catalog: true,
    },
    resource: { kind: "table", schema: "main", name: "orders", is_view: false },
    description: {
      text: "",
      origin: null,
      shared_description: "",
      database_comment: "",
      updated_by_name: null,
      updated_at: null,
    },
    last_edited: null,
    column_count: 2,
    described_count: 1,
    columns: [
      {
        ordinal: 1,
        name: "amount",
        type: "BIGINT",
        description: "Gross amount",
        origin: "shared",
        shared_description: "Gross amount",
        database_comment: "",
        updated_by_name: "admin",
        updated_at: "2026-12-23T10:00:00+00:00",
      },
      {
        ordinal: 2,
        name: "status",
        type: "VARCHAR",
        description: "",
        origin: null,
        shared_description: "",
        database_comment: "",
        updated_by_name: null,
        updated_at: null,
      },
    ],
    read_by: { readers: [], hidden_project_count: 0 },
    overrides: { items: [], hidden_project_count: 0 },
  };

  render(
    <MemoryRouter>
      <CatalogDetail
        detail={detail}
        onChanged={vi.fn()}
        onOpenHistory={vi.fn()}
        onOpenOverrides={vi.fn()}
      />
    </MemoryRouter>,
  );

  // Clear an existing description on amount, then switch to status.
  fireEvent.click(
    screen.getByRole("button", { name: "Edit description · amount" }),
  );
  fireEvent.change(
    screen.getByRole("textbox", { name: "Edit description of amount" }),
    { target: { value: "" } },
  );
  fireEvent.click(
    screen.getByRole("button", { name: "Edit description · status" }),
  );
  expect(screen.getByText("Description cleared")).toBeTruthy();
  expect(screen.getByText("Unsaved")).toBeTruthy();

  // Type a draft on status, then return to amount.
  fireEvent.change(
    screen.getByRole("textbox", { name: "Edit description of status" }),
    { target: { value: "Payment state" } },
  );
  fireEvent.click(
    screen.getByRole("button", { name: "Edit description · amount" }),
  );
  expect(
    screen.getByRole<HTMLTextAreaElement>("textbox", {
      name: "Edit description of amount",
    }).value,
  ).toBe("");
  expect(screen.getByText("Payment state")).toBeTruthy();

  // Cancel discards amount's draft while keeping status's draft intact.
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.getByText("Gross amount")).toBeTruthy();
  expect(screen.getByText("Payment state")).toBeTruthy();

  // Whitespace-only text previews as cleared when switching away.
  fireEvent.click(
    screen.getByRole("button", { name: "Edit description · amount" }),
  );
  fireEvent.change(
    screen.getByRole("textbox", { name: "Edit description of amount" }),
    { target: { value: "   " } },
  );
  fireEvent.click(
    screen.getByRole("button", { name: "Edit description · status" }),
  );
  expect(screen.getByText("Description cleared")).toBeTruthy();
});

it("replaces a 409 server conflict with newer server data on refresh and toasts hidden conflicts", async () => {
  const baseDetail: CatalogResourceDetail = {
    connection: {
      id: "wh",
      name: "Sales warehouse",
      connector: "duckdb",
      connector_name: "DuckDB file",
      family: "database",
      description_editors: "editors",
      can_edit: true,
      edit_reason: null,
      refreshed_at: null,
      truncated: false,
      last_error: null,
      last_error_at: null,
    },
    environment: {
      id: "prod",
      label: "Production",
      color: "red",
      confirm_before_run: false,
      feeds_catalog: true,
    },
    resource: { kind: "table", schema: "main", name: "orders", is_view: false },
    description: {
      text: "",
      origin: null,
      shared_description: "",
      database_comment: "",
      updated_by_name: null,
      updated_at: null,
    },
    last_edited: null,
    column_count: 2,
    described_count: 0,
    columns: [
      {
        ordinal: 1,
        name: "currency",
        type: "VARCHAR",
        description: "",
        origin: null,
        shared_description: "",
        database_comment: "",
        updated_by_name: null,
        updated_at: null,
      },
      {
        ordinal: 2,
        name: "status",
        type: "VARCHAR",
        description: "",
        origin: null,
        shared_description: "",
        database_comment: "",
        updated_by_name: null,
        updated_at: null,
      },
    ],
    read_by: { readers: [], hidden_project_count: 0 },
    overrides: { items: [], hidden_project_count: 0 },
  };

  let rejectHiddenSave!: (error: unknown) => void;
  apiMock
    .mockRejectedValueOnce(
      new ApiError("Changed", 409, {
        code: "description_changed",
        current: "Alice v1",
        author: "alice",
        updated_at: "2026-12-26T10:00:00+00:00",
      }),
    )
    .mockResolvedValueOnce({ changed: true })
    .mockImplementationOnce(
      () =>
        new Promise((_resolve, reject) => {
          rejectHiddenSave = reject;
        }),
    );

  const toastSpy = vi.spyOn(toast, "error").mockImplementation(() => 0);
  try {
    const view = render(
      <MemoryRouter>
        <CatalogDetail
          detail={baseDetail}
          onChanged={vi.fn()}
          onOpenHistory={vi.fn()}
          onOpenOverrides={vi.fn()}
        />
      </MemoryRouter>,
    );

    fireEvent.click(
      screen.getByRole("button", { name: "Edit description · currency" }),
    );
    fireEvent.change(
      screen.getByRole("textbox", { name: "Edit description of currency" }),
      { target: { value: "My draft" } },
    );
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    });
    expect(screen.getByRole("alert").textContent).toContain("Alice v1");

    // Server advances to Bob v2 and the detail refreshes: Bob v2 must replace Alice v1.
    const bobDetail: CatalogResourceDetail = {
      ...baseDetail,
      columns: [
        {
          ...baseDetail.columns[0],
          description: "Bob v2",
          origin: "shared",
          shared_description: "Bob v2",
          updated_by_name: "bob",
          updated_at: "2026-12-26T11:00:00+00:00",
        },
        baseDetail.columns[1],
      ],
    };
    view.rerender(
      <MemoryRouter>
        <CatalogDetail
          detail={bobDetail}
          onChanged={vi.fn()}
          onOpenHistory={vi.fn()}
          onOpenOverrides={vi.fn()}
        />
      </MemoryRouter>,
    );
    expect(screen.getByRole("alert").textContent).toContain("Bob v2");
    expect(screen.getByRole("alert").textContent).not.toContain("Alice v1");

    // Explicit overwrite must send Bob v2 as expected, not stale Alice v1.
    await act(async () => {
      fireEvent.click(
        screen.getByRole("button", { name: "Save my draft anyway" }),
      );
    });
    expect(apiMock).toHaveBeenNthCalledWith(
      2,
      "/data-catalog/descriptions",
      expect.objectContaining({
        body: expect.objectContaining({
          entries: [
            expect.objectContaining({
              column: "currency",
              description: "My draft",
              expected: "Bob v2",
            }),
          ],
        }),
      }),
    );

    // Switching to another column while a save hits 409 notifies with a toast.
    fireEvent.click(
      screen.getByRole("button", { name: "Edit description · status" }),
    );
    fireEvent.change(
      screen.getByRole("textbox", { name: "Edit description of status" }),
      { target: { value: "Pending status" } },
    );
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    fireEvent.click(
      screen.getByRole("button", { name: "Edit description · currency" }),
    );
    await act(async () => {
      rejectHiddenSave(
        new ApiError("Changed", 409, {
          code: "description_changed",
          current: "Remote status",
          author: "alice",
          updated_at: "2026-12-26T12:00:00+00:00",
        }),
      );
    });
    expect(toastSpy).toHaveBeenCalledTimes(1);
    expect(screen.getByText("Changed elsewhere")).toBeTruthy();
  } finally {
    toastSpy.mockRestore();
  }
});
