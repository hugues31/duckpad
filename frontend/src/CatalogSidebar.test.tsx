// @vitest-environment happy-dom
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import CatalogSidebar from "./CatalogSidebar";
import type { CatalogConnectionSummary } from "./dataCatalogTypes";

afterEach(() => {
  cleanup();
});

it("virtualizes 5,000 tables cleanly, keeps cached list with refresh error, and supports keyboard navigation", () => {
  const resources = Array.from({ length: 5000 }, (_, i) => ({
    kind: "table" as const,
    schema: "main",
    name: `table_${String(i).padStart(4, "0")}`,
    is_view: i === 1,
    total_columns: 7,
    described_columns: i === 0 ? 6 : 0,
  }));
  const connections: CatalogConnectionSummary[] = [
    {
      id: "wh",
      name: "Sales warehouse",
      connector: "native",
      connector_name: "DuckDB file",
      family: "database",
      description_editors: "editors",
      can_edit: true,
      edit_reason: null,
      refreshed_at: "2026-12-23T10:00:00+00:00",
      truncated: false,
      last_error: "Connection timed out",
      last_error_at: "2026-12-23T11:00:00+00:00",
      resources,
    },
  ];
  const onSelect = vi.fn();
  const onRefresh = vi.fn();

  render(
    <CatalogSidebar
      datasets={[]}
      selectedDataset={null}
      onSelectDataset={vi.fn()}
      connections={connections}
      hasEnvironment={true}
      query=""
      busy={false}
      selected={{
        connection: "wh",
        kind: "table",
        schema: "main",
        name: "table_0000",
      }}
      refreshingId={null}
      onSelect={onSelect}
      onRefreshConnection={onRefresh}
      onBrowseConnection={vi.fn()}
    />,
  );

  // Error banner is shown alongside the preserved cached table list.
  expect(screen.getByRole("alert").textContent).toContain(
    "Connection timed out",
  );
  // Virtualization renders only a small window of buttons, never all 5,000 rows at once.
  const resourceButtons = screen
    .getAllByRole("button")
    .filter((btn) => btn.classList.contains("catalog-resource-row"));
  expect(resourceButtons.length).toBeGreaterThan(5);
  expect(resourceButtons.length).toBeLessThan(80);
  expect(screen.getByText("6/7")).toBeTruthy();

  // Keyboard ArrowDown advances selection to table_0001.
  const region = screen.getByRole("region", {
    name: "Catalog tables and files",
  });
  fireEvent.keyDown(region, { key: "ArrowDown" });
  expect(onSelect).toHaveBeenCalledWith({
    connection: "wh",
    kind: "table",
    schema: "main",
    name: "table_0001",
  });
});

it("gives each storage connection's browse button a distinct accessible name", () => {
  const storage = (id: string, name: string): CatalogConnectionSummary => ({
    id,
    name,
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
    resources: [],
  });

  const onBrowse = vi.fn();
  render(
    <CatalogSidebar
      datasets={[]}
      selectedDataset={null}
      onSelectDataset={vi.fn()}
      connections={[storage("s1", "Finance files"), storage("s2", "HR files")]}
      hasEnvironment={true}
      query=""
      busy={false}
      selected={null}
      refreshingId={null}
      onSelect={vi.fn()}
      onRefreshConnection={vi.fn()}
      onBrowseConnection={onBrowse}
    />,
  );

  fireEvent.click(
    screen.getByRole("button", { name: "Browse folders… · HR files" }),
  );
  expect(onBrowse).toHaveBeenCalledWith(expect.objectContaining({ id: "s2" }));
});

it("marks resources with unsaved drafts without changing their row title", () => {
  const connections: CatalogConnectionSummary[] = [
    {
      id: "wh",
      name: "Sales warehouse",
      connector: "native",
      connector_name: "DuckDB file",
      family: "database",
      description_editors: "editors",
      can_edit: true,
      edit_reason: null,
      refreshed_at: null,
      truncated: false,
      last_error: null,
      last_error_at: null,
      resources: [
        {
          kind: "table",
          schema: "main",
          name: "orders",
          is_view: false,
          total_columns: 2,
          described_columns: 1,
        },
        {
          kind: "table",
          schema: "main",
          name: "customers",
          is_view: false,
          total_columns: 2,
          described_columns: 0,
        },
      ],
    },
  ];

  render(
    <CatalogSidebar
      datasets={[]}
      selectedDataset={null}
      onSelectDataset={vi.fn()}
      connections={connections}
      hasEnvironment={true}
      query=""
      busy={false}
      selected={{
        connection: "wh",
        kind: "table",
        schema: "main",
        name: "customers",
      }}
      draftCounts={{ "wh\0table\0main\0orders": 2 }}
      refreshingId={null}
      onSelect={vi.fn()}
      onRefreshConnection={vi.fn()}
      onBrowseConnection={vi.fn()}
    />,
  );

  const ordersRow = screen.getByTitle("orders");
  expect(ordersRow.textContent).toContain("2 drafts");
  expect(screen.getByTitle("2 drafts")).toBeTruthy();
  expect(screen.getByTitle("customers").textContent).not.toContain("draft");
});

it("hides draft indicators for read-only connections", () => {
  const connections: CatalogConnectionSummary[] = [
    {
      id: "wh",
      name: "Sales warehouse",
      connector: "native",
      connector_name: "DuckDB file",
      family: "database",
      description_editors: "admins",
      can_edit: false,
      edit_reason: "admins_only",
      refreshed_at: null,
      truncated: false,
      last_error: null,
      last_error_at: null,
      resources: [
        {
          kind: "table",
          schema: "main",
          name: "orders",
          is_view: false,
          total_columns: 2,
          described_columns: 1,
        },
      ],
    },
  ];

  render(
    <CatalogSidebar
      datasets={[]}
      selectedDataset={null}
      onSelectDataset={vi.fn()}
      connections={connections}
      hasEnvironment={true}
      query=""
      busy={false}
      selected={null}
      draftCounts={{ "wh\0table\0main\0orders": 2 }}
      refreshingId={null}
      onSelect={vi.fn()}
      onRefreshConnection={vi.fn()}
      onBrowseConnection={vi.fn()}
    />,
  );

  expect(screen.getByTitle("orders").textContent).not.toContain("draft");
  expect(screen.queryByTitle("2 drafts")).toBeNull();
});
