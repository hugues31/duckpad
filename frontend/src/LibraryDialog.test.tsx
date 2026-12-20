// @vitest-environment happy-dom
import { afterEach, expect, it, vi } from "vitest";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { LibraryBrowser } from "./LibraryDialog";
import type { LibraryItem } from "./library";

afterEach(cleanup);

const SAMPLE_ITEMS: LibraryItem[] = [
  {
    project: "current",
    project_name: "Current workspace",
    kind: "templates",
    id: "local_only",
    name: "Local only",
    definition: { label: "Local only", language: "sql" },
    worktree: "wt_current",
    commit: "000",
  },
  {
    project: "northstar",
    project_name: "Northstar Retail",
    kind: "components",
    id: "regional_report",
    name: "Regional report",
    definition: {
      name: "Regional report",
      description: "Aggregates orders into a regional revenue summary.",
      nodes: ["a", "b", "c"].map((id) => ({
        id,
        position: { x: 0, y: 0 },
        params: {},
      })),
      edges: [],
      inputs: { orders: { node: "a", port: "orders" } },
      outputs: { report: { node: "c", port: "result" } },
      parameters: { minimum: { type: "number", default: 10 } },
    },
    worktree: "wt_northstar",
    commit: "aaa",
  },
  {
    project: "northstar",
    project_name: "Northstar Retail",
    kind: "templates",
    id: "score.py",
    name: "Customer scorer",
    definition: {
      label: "Customer scorer",
      description: "Computes risk scores in Python.",
      language: "python",
      color: "purple",
      inputs: ["customers"],
      outputs: ["scored"],
      parameters: [{ name: "weight", type: "number" }],
    },
    worktree: "wt_northstar",
    commit: "aaa",
  },
  {
    project: "billing",
    project_name: "Billing Ops",
    kind: "templates",
    id: "clean_invoices",
    name: "Clean invoices",
    definition: {
      label: "Clean invoices",
      description: "Normalizes invoice currency codes.",
      language: "sql",
      icon: "filter",
      color: "teal",
      inputs: ["raw_invoices"],
      outputs: ["invoices"],
      parameters: [],
    },
    worktree: "wt_billing",
    commit: "bbb",
  },
];

function openLibrary(
  props: Partial<Parameters<typeof LibraryBrowser>[0]> = {},
) {
  const onReload = vi.fn();
  const onImport = vi.fn<(_: LibraryItem) => Promise<void>>(async () => {});
  const onClose = vi.fn();
  render(
    <LibraryBrowser
      currentProject="current"
      pythonEnabled={false}
      items={SAMPLE_ITEMS}
      loading={false}
      loadError=""
      onReload={onReload}
      onImport={onImport}
      onClose={onClose}
      {...props}
    />,
  );
  return { onReload, onImport, onClose };
}

it("lists only source projects first, then browses, previews and imports from the selected project", async () => {
  const { onImport } = openLibrary();
  const projectList = screen.getByRole("listbox", { name: "Projects" });
  const projectOptions = within(projectList).getAllByRole("option");
  expect(projectOptions.map((option) => option.textContent)).toEqual([
    "Billing Ops1 template",
    "Northstar Retail1 component · 1 template",
  ]);
  // Nodes from projects are not dumped on Step 1, and Import is hidden until a project is picked.
  expect(screen.queryByText("Regional report")).toBeNull();
  expect(
    screen.queryByRole("button", { name: "Import independent copy" }),
  ).toBeNull();

  fireEvent.click(
    within(projectList).getByRole("option", { name: /Northstar Retail/ }),
  );

  // Step 2 displays only Northstar Retail definitions and previews the selected one.
  const nodeList = screen.getByRole("listbox", { name: "Northstar Retail" });
  expect(
    within(nodeList)
      .getAllByRole("option")
      .map((option) => option.textContent),
  ).toEqual([
    "Regional reportComponent · 3 nodes",
    "Customer scorerTemplate · Python",
  ]);
  expect(screen.queryByText("Clean invoices")).toBeNull();

  const details = screen.getByRole("region", { name: "Node type details" });
  expect(details.textContent).toContain(
    "Aggregates orders into a regional revenue summary.",
  );
  expect(details.textContent).toContain("orders");
  expect(details.textContent).toContain("report");
  expect(details.textContent).toContain("minimum");
  expect(details.textContent).toContain("Default value: 10");

  // A Python definition warns when Python is disabled here.
  fireEvent.click(
    within(nodeList).getByRole("option", { name: /Customer scorer/ }),
  );
  expect(details.textContent).toContain("Python is disabled in this project.");

  // Import once: the entry is marked and the button says another copy follows.
  const importButton = screen.getByRole("button", {
    name: "Import independent copy",
  });
  fireEvent.click(importButton);
  await waitFor(() => {
    expect(onImport).toHaveBeenCalledTimes(1);
    expect(onImport).toHaveBeenCalledWith(
      expect.objectContaining({ id: "score.py", project: "northstar" }),
    );
  });
  expect(
    screen.getByRole("button", { name: "Import another copy" }),
  ).toBeTruthy();
  expect(
    within(nodeList).getByRole("option", { name: /Customer scorer/ }),
  ).toBeTruthy();
  expect(within(nodeList).getByLabelText("Imported")).toBeTruthy();
});

it("supports searching projects and jumping straight to matching nodes inside a project", () => {
  openLibrary();
  const projectSearch = screen.getByRole("combobox", {
    name: "Search projects or nodes…",
  });
  expect(document.activeElement).toBe(projectSearch);

  // Searching a node name surfaces its source project with a match preview.
  fireEvent.change(projectSearch, { target: { value: "invoices" } });
  const billingOption = screen.getByRole("option", { name: /Billing Ops/ });
  expect(billingOption.textContent).toContain("Matching nodes: Clean invoices");
  expect(screen.queryByRole("option", { name: /Northstar Retail/ })).toBeNull();

  // Opening via Enter carries the node query into Step 2.
  fireEvent.keyDown(projectSearch, { key: "Enter" });
  const nodeSearch = screen.getByRole("combobox", {
    name: "Search templates and components…",
  }) as HTMLInputElement;
  expect(nodeSearch.value).toBe("invoices");
  expect(document.activeElement).toBe(nodeSearch);

  // Clearing the search and pressing Backspace returns to Step 1 anchored on Billing Ops.
  fireEvent.click(screen.getByRole("button", { name: "Clear search" }));
  expect(nodeSearch.value).toBe("");
  fireEvent.keyDown(nodeSearch, { key: "Backspace" });
  expect(
    screen
      .getByRole("option", { name: /Billing Ops/ })
      .getAttribute("aria-selected"),
  ).toBe("true");
});

it("navigates nodes with arrows and clears an empty search", () => {
  openLibrary({ pythonEnabled: true });
  fireEvent.click(screen.getByRole("option", { name: /Northstar Retail/ }));
  const nodeSearch = screen.getByRole("combobox", {
    name: "Search templates and components…",
  });
  fireEvent.keyDown(nodeSearch, { key: "ArrowDown" });
  const details = screen.getByRole("region", { name: "Node type details" });
  expect(details.textContent).toContain("Computes risk scores in Python.");
  expect(details.textContent).not.toContain(
    "Python is disabled in this project.",
  );

  fireEvent.change(nodeSearch, { target: { value: "nonexistent" } });
  expect(screen.getByText("No matching results")).toBeTruthy();
  expect(
    (
      screen.getByRole("button", {
        name: "Import independent copy",
      }) as HTMLButtonElement
    ).disabled,
  ).toBe(true);
  fireEvent.click(
    within(screen.getByRole("listbox")).getByRole("button", {
      name: "Clear search",
    }),
  );
  expect(screen.getAllByRole("option")).toHaveLength(2);
});

it("guards against double clicks while an import is in flight", async () => {
  let release!: () => void;
  const onImport = vi.fn(
    () => new Promise<void>((resolve) => (release = resolve)),
  );
  openLibrary({ onImport });
  fireEvent.click(screen.getByRole("option", { name: /Billing Ops/ }));
  const button = screen.getByRole("button", {
    name: "Import independent copy",
  });
  fireEvent.click(button);
  fireEvent.click(button);
  expect(onImport).toHaveBeenCalledTimes(1);
  release();
  await waitFor(() =>
    expect(
      screen.getByRole("button", { name: "Import another copy" }),
    ).toBeTruthy(),
  );
});

it("reports load failures with retry, import failures, and empty library states", async () => {
  const { onReload } = openLibrary({
    items: [],
    loadError: "Service unavailable",
  });
  expect(screen.getByRole("alert").textContent).toBe("Service unavailable");
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(onReload).toHaveBeenCalledTimes(1);

  cleanup();
  openLibrary({ items: [] });
  expect(screen.getByText("No definitions to import")).toBeTruthy();

  cleanup();
  openLibrary({
    onImport: vi.fn(async () => {
      throw new Error("Missing dependency: pandas");
    }),
  });
  fireEvent.click(screen.getByRole("option", { name: /Billing Ops/ }));
  fireEvent.click(
    screen.getByRole("button", { name: "Import independent copy" }),
  );
  expect((await screen.findByRole("alert")).textContent).toBe(
    "Missing dependency: pandas",
  );
});
