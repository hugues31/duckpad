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
import ComparisonChanges from "./ComparisonChanges";
import GitSyncButton from "./GitSyncButton";
import GitSyncTab from "./GitSyncTab";
import MergeDataImpact from "./MergeDataImpact";
import type { EntityChange, MergeReview, RemoteStatus } from "./gitTypes";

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

it("never submits the dialog form that lists the changes of a Job version", () => {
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
  const submit = vi.fn((event: Event) => event.preventDefault());
  const select = vi.fn();
  render(
    <form onSubmit={(event) => submit(event.nativeEvent)}>
      <ComparisonChanges
        title="What changes"
        summary="2 added"
        entities={
          [entity("node/a"), entity("node/b")] as unknown as EntityChange[]
        }
        selected={null}
        conflicts={new Set()}
        moves={false}
        onMoves={vi.fn()}
        onSelect={select}
      />
      <button>Confirm</button>
    </form>,
  );
  for (const button of screen.getAllByRole("button"))
    if (button.textContent !== "Confirm") fireEvent.click(button);
  expect(select).toHaveBeenCalledWith("node/b");
  expect(submit).not.toHaveBeenCalled();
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
        onPublish={() => {}}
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

it("says where the branch stands with origin and lists the versions a push sends", async () => {
  const fetch = vi.fn<(url: string) => Promise<Response>>(async () =>
    json({
      items: [
        {
          commit: "c1",
          author: "marie",
          date: new Date().toISOString(),
          parents: [],
          message: "Explain the regional revenue",
        },
      ],
      head: "local",
      next: null,
      complete: true,
    }),
  );
  vi.stubGlobal("fetch", fetch);
  render(
    <MemoryRouter>
      <GitSyncTab
        base="/git"
        role="editor"
        repository={{
          branches: [],
          remote: {
            url: "git@example.invalid:team/project.git",
            config_revision: "r",
            local_branch: "main",
            remote_branch: "main",
            local_head: "local",
            remote_head: "remote",
            state: "ahead",
            ahead: 1,
            behind: 0,
            checked: new Date().toISOString(),
            pending: null,
          },
          loading: false,
          failure: null,
          reload: async () => {},
        }}
        onChanged={async () => {}}
        onReview={() => {}}
        onPublish={() => {}}
        onClose={() => {}}
      />
    </MemoryRouter>,
  );
  expect(
    screen.getByRole("heading", {
      name: "main has 1 version that is not on origin yet",
    }),
  ).toBeTruthy();
  expect(screen.getByRole("button", { name: "Push…" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Pull…" })).toBeNull();
  const listed = await screen.findByRole("list", { name: "Not on origin yet" });
  expect(listed.textContent).toContain("Explain the regional revenue");
  expect(String(fetch.mock.calls[0][0])).toContain("exclude=remote");
  expect(screen.getByText("Nothing new on origin for main.")).toBeTruthy();
});

it("asks to fetch instead of claiming sync when unverified, and lists versions to recreate a deleted origin branch", async () => {
  const fetch = vi.fn<(url: string) => Promise<Response>>(async () =>
    json({
      items: [
        {
          commit: "c1",
          author: "marie",
          date: new Date().toISOString(),
          parents: [],
          message: "Keep local work",
        },
      ],
      head: "local",
      next: null,
      complete: true,
    }),
  );
  vi.stubGlobal("fetch", fetch);
  const baseRemote: RemoteStatus = {
    url: "git@example.invalid:team/project.git",
    config_revision: "r",
    local_branch: "main",
    remote_branch: "main",
    local_head: "local",
    remote_head: null,
    state: "unverified",
    ahead: null,
    behind: null,
    checked: null,
    pending: null,
  };
  const renderTab = (remote: RemoteStatus) => (
    <MemoryRouter>
      <GitSyncTab
        base="/git"
        role="editor"
        repository={{
          branches: [],
          remote,
          loading: false,
          failure: null,
          reload: async () => {},
        }}
        onChanged={async () => {}}
        onReview={() => {}}
        onPublish={() => {}}
        onClose={() => {}}
      />
    </MemoryRouter>
  );
  const view = render(renderTab(baseRemote));
  expect(screen.queryByText("Everything is on origin.")).toBeNull();
  expect(
    screen.getAllByText("Fetch to see what is new on origin."),
  ).toHaveLength(2);
  expect(fetch).not.toHaveBeenCalled();

  view.rerender(
    renderTab({
      ...baseRemote,
      state: "remote_deleted",
      checked: new Date().toISOString(),
    }),
  );
  const listed = await screen.findByRole("list", { name: "Not on origin yet" });
  expect(listed.textContent).toContain("Keep local work");

  view.rerender(
    renderTab({
      ...baseRemote,
      state: "unrelated",
      remote_head: "other",
      checked: new Date().toISOString(),
    }),
  );
  expect(screen.queryByText("Everything is on origin.")).toBeNull();
  expect(screen.queryByText("Nothing new on origin for main.")).toBeNull();
});
