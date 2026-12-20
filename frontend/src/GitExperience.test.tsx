// @vitest-environment happy-dom
import { afterEach, expect, it, vi } from "vitest";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/react";
import { MemoryRouter } from "react-router";
import type { ReactNode } from "react";
import BranchResultsNotice from "./BranchResultsNotice";
import ComparisonView from "./ComparisonView";
import GitSyncButton from "./GitSyncButton";
import GitSyncTab from "./GitSyncTab";
import MergeDataImpact from "./MergeDataImpact";
import type { ComparisonReport, MergeReview, RemoteStatus } from "./gitTypes";

const worktree = vi.hoisted(() => ({
  snapshot: {
    worktree: { branch: "feature", read_only: false },
    bundle: { flow: { nodes: [{ id: "filter" }] } },
  },
  statuses: { nodes: {} as Record<string, unknown>, active: null as unknown },
  statusesLoaded: false,
  canEdit: true,
  starting: false,
  run: vi.fn(),
}));
vi.mock("./worktree", () => ({ useLoadedWorktree: () => worktree }));
vi.mock("@xyflow/react", () => ({
  Background: () => null,
  Controls: () => null,
  // The node count shows which scope the comparison graph draws.
  ReactFlow: ({ nodes }: { nodes: unknown[] }) => (
    <output data-testid="graph">{nodes.length}</output>
  ),
  ReactFlowProvider: ({ children }: { children: ReactNode }) => children,
  Position: { Right: "right", Left: "left" },
  useReactFlow: () => ({ fitView: vi.fn() }),
}));
vi.mock("./Editor", () => ({
  CodeDiff: () => <div data-testid="code-diff" />,
}));
const json = (value: unknown) =>
  new Response(JSON.stringify(value), {
    headers: { "content-type": "application/json" },
  });
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

it("explains the empty branch and uses the existing run action until execution starts", () => {
  // Until statuses are read, the branch may have results: nothing flashes.
  const view = render(<BranchResultsNotice />);
  expect(screen.queryByRole("status")).toBeNull();
  worktree.statusesLoaded = true;
  view.rerender(<BranchResultsNotice />);
  expect(screen.getByRole("status").textContent).toContain(
    "No results on this branch · 1 node",
  );
  fireEvent.click(screen.getByRole("button", { name: "Run" }));
  expect(worktree.run).toHaveBeenCalledOnce();
  worktree.statuses.nodes = { filter: { execution_status: "success" } };
  view.rerender(<BranchResultsNotice />);
  expect(screen.queryByRole("status")).toBeNull();
  worktree.statuses.nodes = {};
});

it("shows only the changed leaf field and keeps unchanged code in a collapsed definition", () => {
  const node = {
    id: "filter",
    params: { condition: "paid", unchanged: 1 },
    sql: "SELECT * FROM source",
    position: { x: 0, y: 0 },
  };
  const report = {
    entities: [
      {
        id: "node/filter",
        name: "Filter",
        kind: "node",
        file: "flow.json",
        scope: "",
        status: "modified",
        categories: ["processing"],
        fields: ["params/condition"],
        before: node,
        after: { ...node, params: { ...node.params, condition: "pending" } },
      },
    ],
    counts: { modified: 1 },
    categories: { processing: 1, documentation: 0, layout: 0 },
    diagnostics: [],
  } as unknown as ComparisonReport;
  render(<ComparisonView report={report} storageKey="test" />);
  const rows = within(screen.getByRole("table")).getAllByRole("row");
  expect(rows).toHaveLength(2);
  expect(rows[1].textContent).toBe("params.conditionpaidpending");
  expect(screen.queryByTestId("code-diff")).toBeNull();
  expect(screen.getByText("Full definition").closest("details")?.open).toBe(
    false,
  );
});

it("never submits the dialog form that shows a comparison", () => {
  const entity = (id: string) => ({
    id,
    name: id,
    kind: "node",
    file: "flow.json",
    scope: "",
    status: "added",
    categories: ["processing"],
    fields: [],
  });
  const report = {
    entities: [entity("node/a"), entity("node/b")],
    counts: { added: 2 },
    categories: { processing: 2, documentation: 0, layout: 0 },
    diagnostics: [],
  } as unknown as ComparisonReport;
  const submit = vi.fn((event: Event) => event.preventDefault());
  render(
    <form onSubmit={(event) => submit(event.nativeEvent)}>
      <ComparisonView report={report} storageKey="test" onHistory={vi.fn()} />
      <button>Confirm</button>
    </form>,
  );
  for (const button of screen.getAllByRole("button"))
    if (button.textContent !== "Confirm") fireEvent.click(button);
  const search = screen.getByRole("searchbox");
  fireEvent.keyDown(search, { key: "Enter" });
  expect(submit).not.toHaveBeenCalled();
});

it("returns to the flow when a refreshed report no longer has the chosen component", () => {
  const entity = (id: string, kind: string, scope = "") => ({
    id,
    name: id,
    kind,
    file: "flow.json",
    scope,
    status: "added",
    categories: ["processing"],
    fields: [],
  });
  const report = (component: string) =>
    ({
      entities: [
        entity(component, "component"),
        entity("node/a", "node"),
        entity("node/b", "node"),
        entity("node/inner", "node", component),
      ],
      counts: { added: 4 },
      categories: { processing: 4, documentation: 0, layout: 0 },
      diagnostics: [],
    }) as unknown as ComparisonReport;
  // Reviews refresh their report in place, without remounting the view.
  const view = render(
    <ComparisonView report={report("component/box")} storageKey="test" />,
  );
  expect(screen.getByTestId("graph").textContent).toBe("2");
  fireEvent.change(
    within(document.querySelector(".git-scope") as HTMLElement).getByRole(
      "combobox",
    ),
    { target: { value: "component/box" } },
  );
  expect(screen.getByTestId("graph").textContent).toBe("1");
  view.rerender(
    <ComparisonView report={report("component/other")} storageKey="test" />,
  );
  expect(screen.getByTestId("graph").textContent).toBe("2");
});

it("hides disconnected synchronization and displays a single incoming/outgoing status when connected", () => {
  const remote = {
    data: { url: null, state: "disconnected" } as RemoteStatus,
    error: "",
    reload: vi.fn(),
  };
  const view = render(<GitSyncButton remote={remote} onClick={() => {}} />);
  expect(screen.queryByRole("button")).toBeNull();
  view.rerender(
    <GitSyncButton
      remote={{
        ...remote,
        data: {
          ...remote.data,
          url: "https://example.invalid/repo.git",
          state: "diverged",
          ahead: 1,
          behind: 2,
        },
      }}
      onClick={() => {}}
    />,
  );
  expect(
    screen.getByRole("button", { name: "Git synchronization" }).textContent,
  ).toContain("↓2 ↑1");
});

it("disconnected configuration has no disabled synchronization controls or raw heads", () => {
  render(
    <MemoryRouter>
      <GitSyncTab
        base="/git"
        role="admin"
        storageKey="test"
        repository={{
          branches: [],
          remote: {
            url: null,
            local_branch: "main",
            local_head: "raw-head",
            state: "disconnected",
          } as RemoteStatus,
          loading: false,
          failure: null,
          reload: async () => {},
        }}
        onChanged={async () => {}}
        onReview={() => {}}
        onClose={() => {}}
      />
    </MemoryRouter>,
  );
  expect(screen.getByRole("textbox", { name: "Repository URL" })).toBeTruthy();
  expect(screen.queryByText("raw-head")).toBeNull();
  expect(screen.queryByRole("button", { name: "Pull" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Fetch" })).toBeNull();
});

it("calculates data impact only on request and sends the selected result generations and key", async () => {
  const fetch = vi.fn(async (_url: string, options?: RequestInit) =>
    json(
      options?.method === "POST"
        ? {
            added: 1,
            removed: 2,
            modified: 3,
            examples: {
              columns: ["id", "status"],
              added: [[7, "paid"]],
              removed: [],
              modified: [
                {
                  before: [3, "open"],
                  after: [3, "refunded"],
                  changed: ["status"],
                },
              ],
            },
          }
        : [
            {
              node: "filter",
              name: "Filter",
              port: "result",
              before: { id: "before", count: 5 },
              after: { id: "after", count: 4 },
              columns: { added: ["status"], removed: [], retyped: [] },
              keys: ["id"],
            },
          ],
    ),
  );
  vi.stubGlobal("fetch", fetch);
  render(
    <MergeDataImpact
      review={
        {
          id: "review",
          worktree: "main",
          source: "feature",
          destination: "main",
        } as MergeReview
      }
      environment="dev"
    />,
  );
  const button = await screen.findByRole("button", {
    name: "Calculate row changes",
  });
  expect(fetch).toHaveBeenCalledOnce();
  fireEvent.change(screen.getByRole("combobox", { name: "Comparison key" }), {
    target: { value: "id" },
  });
  fireEvent.click(button);
  await screen.findByText("+ 1 row added");
  expect(screen.getByText("− 2 rows removed")).toBeTruthy();
  expect(screen.getByText("~ 3 rows changed")).toBeTruthy();
  // A few changed rows show what the counts stand for, old values struck out.
  const examples = screen.getByRole("table");
  expect(within(examples).getByText("open").tagName).toBe("DEL");
  expect(within(examples).getByText("paid")).toBeTruthy();
  expect(JSON.parse(String(fetch.mock.calls[1][1]?.body))).toEqual({
    environment: "dev",
    node: "filter",
    port: "result",
    before: "before",
    after: "after",
    key: "id",
  });
});

it("says when the compared results hold the same rows, without zero counts", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (_url: string, options?: RequestInit) =>
      json(
        options?.method === "POST"
          ? {
              added: 0,
              removed: 0,
              modified: null,
              examples: { columns: [], added: [], removed: [], modified: [] },
            }
          : [
              {
                node: "filter",
                name: "Filter",
                port: "result",
                before: { id: "before", count: 4 },
                after: { id: "after", count: 4 },
                columns: { added: [], removed: [], retyped: [] },
                keys: [],
              },
            ],
      ),
    ),
  );
  render(
    <MergeDataImpact
      review={{ id: "review", worktree: "main" } as MergeReview}
      environment="dev"
    />,
  );
  fireEvent.click(
    await screen.findByRole("button", { name: "Calculate row changes" }),
  );
  expect(await screen.findByText("= Same rows")).toBeTruthy();
  expect(screen.queryByText(/0 rows/)).toBeNull();
  expect(screen.queryByRole("table")).toBeNull();
});
