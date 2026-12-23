// @vitest-environment happy-dom
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import type { ComponentProps } from "react";
import { useExportDownload } from "./ExportDownload";
import ResultsLog from "./ResultsLog";
import type { NodeResult, RunSummary, Snapshot, Statuses } from "./types";

// Asking the assistant needs the application shell.
vi.mock("./AskAssistant", () => ({ default: () => null }));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

/** The Log as the results panel renders it: the panel holds the download state. */
function Log({
  download,
  ...props
}: Omit<ComponentProps<typeof ResultsLog>, "download"> & {
  download: boolean;
}) {
  const state = useExportDownload(
    props.snapshot.worktree.id,
    props.environment,
    download ? props.fullNode : null,
  );
  return <ResultsLog {...props} download={download ? state : null} />;
}
/** The run behind the node logs below, as the run's node route serves it. */
const run: RunSummary = {
  id: "run",
  project: "project",
  worktree: "tree",
  branch: "main",
  environment: "dev",
  commit: "abc123456",
  tag: null,
  scope: null,
  scope_name: [],
  ancestors: false,
  trigger: "manual",
  external_trigger: null,
  entry_point: "ui",
  status: "success",
  started: "2026-01-01T00:00:00+00:00",
  finished: "2026-01-01T00:00:02+00:00",
  duration: 2,
  error: null,
  error_detail: null,
  warning_count: 0,
  kept_results: 0,
  requester: null,
  approval: null,
  job: null,
};
const json = (value: unknown) =>
  new Response(JSON.stringify(value), {
    headers: { "content-type": "application/json" },
  });

it("shows historical Python logs without durations and offers their artifacts", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) =>
      json(
        url.includes("/exports/")
          ? { status: "available", filename: "report.txt", run: "run" }
          : {
              run: { ...run, status: "success" },
              node: {
                label: "Python",
                status: "success",
                artifact: true,
                results: [
                  {
                    level: "info",
                    message: "Python output",
                    origin: { kind: "message", block: "Python" },
                  },
                ],
                outputs: {
                  result: {
                    count: 2,
                    column_count: 1,
                    created: "2026-01-01T00:00:01+00:00",
                  },
                },
                statements: [],
              },
            },
      ),
    ),
  );
  render(
    <MemoryRouter>
      <Log
        snapshot={{ worktree: { id: "tree" } } as Snapshot}
        environment="dev"
        fullNode="python"
        exportNode={false}
        download
        readOnly={false}
        result={{ result_run: "run" } as NodeResult}
        inputs={[]}
        statuses={{ nodes: {} } as Statuses}
        onTests={() => {}}
      />
    </MemoryRouter>,
  );
  expect(await screen.findByText("Python output")).toBeTruthy();
  expect(await screen.findByRole("button", { name: /Download/ })).toBeTruthy();
});

const logProps = {
  snapshot: { worktree: { id: "tree" } } as Snapshot,
  environment: "dev",
  fullNode: "python",
  readOnly: false,
  inputs: [],
  statuses: { nodes: {} } as unknown as Statuses,
  onTests: () => {},
};

it("offers a download before any run only for Python nodes without outputs", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () =>
      json({ status: "available", filename: "report.txt", run: "run" }),
    ),
  );
  const { rerender } = render(
    <MemoryRouter>
      <Log {...logProps} exportNode={false} download />
    </MemoryRouter>,
  );
  expect(screen.getByText("This node has not run in this environment"));
  expect(screen.queryByRole("button", { name: /Download/ })).toBeNull();
  rerender(
    <MemoryRouter>
      <Log {...logProps} exportNode download />
    </MemoryRouter>,
  );
  expect(await screen.findByRole("button", { name: /Download/ })).toBeTruthy();
});

it("reloads once its run ends, which updates published datasets after the last node", async () => {
  const node = {
    label: "Orders",
    status: "success",
    finished: "2026-01-01T00:00:01+00:00",
    results: [],
    outputs: {},
    statements: [],
  };
  let ended = false;
  vi.stubGlobal(
    "fetch",
    vi.fn(async () =>
      json({
        run: { ...run, status: ended ? "success" : "running" },
        node: ended
          ? {
              ...node,
              published_datasets: [
                { id: "orders", name: "Paid orders", status: "updated" },
              ],
            }
          : node,
      }),
    ),
  );
  const log = (active: object | null) => (
    <MemoryRouter>
      <Log
        {...logProps}
        exportNode={false}
        download={false}
        result={{ result_run: "run" } as NodeResult}
        statuses={{ nodes: {}, active } as unknown as Statuses}
      />
    </MemoryRouter>
  );
  const { rerender } = render(log({ id: "run" }));
  expect(await screen.findByText("Result available")).toBeTruthy();
  expect(screen.queryByText(/Paid orders/)).toBeNull();
  ended = true;
  rerender(log(null));
  expect(await screen.findByText(/Paid orders/)).toBeTruthy();
});

it("shows a Python traceback once, in a code block, and its summary in the timeline", async () => {
  const traceback =
    'Traceback (most recent call last):\n  File "nodes/boom.py", line 7, in run\n    raise ValueError("boom")\nValueError: boom\n';
  vi.stubGlobal(
    "fetch",
    vi.fn(async () =>
      json({
        run: { ...run, status: "failed" },
        node: {
          label: "Python",
          status: "failed",
          error: traceback,
          outputs: {},
          statements: [],
          artifact: false,
        },
      }),
    ),
  );
  const { container } = render(
    <MemoryRouter>
      <Log
        {...logProps}
        exportNode={false}
        download={false}
        result={{ error: traceback, error_run: "run" } as NodeResult}
      />
    </MemoryRouter>,
  );
  await screen.findByText("ValueError: boom");
  expect(container.querySelector(".log-error pre")?.textContent).toBe(
    traceback,
  );
  expect(container.querySelector(".log-timeline")?.textContent).not.toContain(
    "Traceback",
  );
});

it("names Python messages and captured output instead of a message block", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () =>
      json({
        run: { ...run, status: "success" },
        node: {
          label: "Python",
          status: "success",
          outputs: {},
          statements: [],
          artifact: false,
          results: [
            {
              level: "info",
              message: "split done",
              origin: { kind: "message", block: "Python" },
            },
            {
              level: "info",
              message: "stdout line",
              origin: { kind: "message", block: "Python stdout/stderr" },
            },
            {
              level: "warning",
              message: "Check the amounts",
              origin: { kind: "message", block: 2 },
              output: "result",
            },
          ],
        },
      }),
    ),
  );
  const { container } = render(
    <MemoryRouter>
      <Log
        {...logProps}
        exportNode={false}
        download={false}
        result={{ result_run: "run" } as NodeResult}
      />
    </MemoryRouter>,
  );
  await screen.findByText("split done");
  const timeline = container.querySelector(".log-timeline")?.textContent;
  expect(timeline).toContain("Python message");
  expect(timeline).toContain("Python output");
  expect(timeline).toContain("Message block 2 · result");
  expect(timeline).not.toContain("Message block Python");
});

it("does not claim that a muted export wrote its destination", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () =>
      json({
        run: { ...run, status: "success" },
        node: {
          label: "Python",
          status: "success",
          muted: true,
          outputs: {},
          statements: [],
          artifact: false,
        },
      }),
    ),
  );
  const { container } = render(
    <MemoryRouter>
      <Log
        {...logProps}
        exportNode
        download={false}
        result={{ result_run: "run" } as NodeResult}
      />
    </MemoryRouter>,
  );
  expect(await screen.findByText("Muted, code skipped")).toBeTruthy();
  expect(screen.queryByText("Written to the destination")).toBeNull();
  expect(container.querySelector(".log-export")).toBeNull();
});
