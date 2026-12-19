// @vitest-environment happy-dom
import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Run, Snapshot, Statuses } from "./types";
import { useWorktreeSnapshot } from "./useWorktreeSnapshot";

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });

const snapshot = (worktree: string, revision: string): Snapshot => ({
  role: "editor",
  connections: [],
  worktree: { id: worktree, project: "project", branch: worktree },
  revision,
  commit: "0123abc",
  bundle: null,
  files: {},
  diagnostics: [],
  conflicts: [],
  parsed_templates: {},
  builtin_templates: {},
  variables: null,
});

const run = (id: string, worktree: string): Run => ({
  id,
  project: "project",
  worktree,
  branch: worktree,
  environment: "dev",
  commit: "0123abc",
  tag: null,
  scope: null,
  scope_name: [],
  ancestors: false,
  trigger: "manual",
  external_trigger: null,
  entry_point: "ui",
  status: "running",
  started: "2026-01-01T00:00:00Z",
  finished: null,
  duration: null,
  error: null,
  error_detail: null,
  warning_count: 0,
  kept_results: 0,
  requester: null,
  approval: null,
  job: null,
  phase: null,
  variables: {},
  partitions: null,
  partition_selection: null,
  preparation: [],
  nodes: {},
  connections: {},
});

const statuses: Statuses = {
  nodes: {
    load_orders: { outputs: {}, error: null, execution_status: "success" },
  },
  active: null,
};

/** Answer API requests by their path below /api. */
function serve(route: (path: string) => Response | Promise<Response>) {
  const fetch = vi.fn(async (url: string) => route(url.replace(/^\/api/, "")));
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

/** Advance the fake clock, letting settled requests update the hook. */
const advance = (ms = 0) =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });

interface Props {
  worktree: string;
  environment: string;
  enabled?: boolean;
  onUnavailable?: () => Promise<unknown>;
}

function watch(initialProps: Props) {
  return renderHook(
    ({
      worktree,
      environment,
      enabled = true,
      onUnavailable = async () => undefined,
    }: Props) =>
      useWorktreeSnapshot(worktree, environment, { enabled, onUnavailable }),
    { initialProps },
  );
}

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("useWorktreeSnapshot", () => {
  it("does not let a status read started before launch erase the new run", async () => {
    let answer!: (value: Response) => void;
    serve((path) =>
      path === "/worktrees/main"
        ? json(snapshot("main", "r1"))
        : new Promise<Response>((resolve) => {
            answer = resolve;
          }),
    );
    const { result } = watch({ worktree: "main", environment: "dev" });
    await advance();
    act(() => result.current.setActive("main", run("new-run", "main")));
    await act(async () => answer(json(statuses)));
    expect(result.current.statuses.active?.id).toBe("new-run");
  });

  it("loads the snapshot and the statuses of the environment", async () => {
    const fetch = serve((path) =>
      path === "/worktrees/main"
        ? json(snapshot("main", "r1"))
        : json(statuses),
    );
    const { result } = watch({ worktree: "main", environment: "dev" });
    expect(result.current.snapshot).toBeNull();
    expect(result.current.statusesLoaded).toBe(false);
    await advance();
    expect(result.current).toMatchObject({
      snapshot: snapshot("main", "r1"),
      statuses,
      statusesLoaded: true,
      loadError: "",
    });
    expect(fetch.mock.calls.map(([url]) => url).sort()).toEqual([
      "/api/worktrees/main",
      "/api/worktrees/main/status?environment=dev",
    ]);
  });

  it("knows when a branch has no results yet", async () => {
    serve((path) =>
      path === "/worktrees/main"
        ? json(snapshot("main", "r1"))
        : json({ nodes: {}, active: null }),
    );
    const { result } = watch({ worktree: "main", environment: "dev" });
    await advance();
    expect(result.current.statuses).toEqual({ nodes: {}, active: null });
    expect(result.current.statusesLoaded).toBe(true);
  });

  it("reads only the snapshot without an environment", async () => {
    const fetch = serve(() => json(snapshot("main", "r1")));
    const { result } = watch({ worktree: "main", environment: "" });
    await advance();
    expect(result.current.snapshot?.revision).toBe("r1");
    expect(result.current.statuses).toEqual({ nodes: {}, active: null });
    expect(result.current.statusesLoaded).toBe(false);
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it("loads nothing while disabled", async () => {
    const fetch = serve(() => json(snapshot("main", "r1")));
    const { result } = watch({
      worktree: "main",
      environment: "dev",
      enabled: false,
    });
    await advance(5000);
    expect(fetch).not.toHaveBeenCalled();
    expect(result.current.snapshot).toBeNull();
  });

  it("polls every second, keeping the snapshot object until it changes", async () => {
    let revision = "r1";
    serve(() => json(snapshot("main", revision)));
    const { result } = watch({ worktree: "main", environment: "" });
    await advance();
    const first = result.current.snapshot;

    await advance(1000);
    expect(result.current.snapshot).toBe(first);

    revision = "r2";
    await advance(1000);
    expect(result.current.snapshot?.revision).toBe("r2");
  });

  it.each([
    ["python_enabled", false, true],
    [
      "worktree",
      { id: "main", project: "project", branch: "main" },
      { id: "main", project: "project", branch: "renamed", read_only: true },
    ],
    ["future_field", undefined, { enabled: true }],
    ["future_field", { enabled: true }, undefined],
  ])(
    "updates %s from %j to %j with unchanged project files",
    async (field, before, after) => {
      let value = before;
      serve(() => json({ ...snapshot("main", "r1"), [field]: value }));
      const { result } = watch({ worktree: "main", environment: "" });
      await advance();
      const first = result.current.snapshot;
      if (before === undefined) expect(first).not.toHaveProperty(field);
      else expect(first).toHaveProperty(field, before);

      value = after;
      await advance(1000);
      const updated = result.current.snapshot;
      expect(updated).not.toBe(first);
      expect(updated).toMatchObject({ revision: "r1" });
      if (after === undefined) expect(updated).not.toHaveProperty(field);
      else expect(updated).toHaveProperty(field, after);

      await advance(1000);
      expect(result.current.snapshot).toBe(updated);
    },
  );

  it("reports a failed read until the next one succeeds", async () => {
    let failing = true;
    serve(() =>
      failing
        ? json({ error: "Database is locked" }, 503)
        : json(snapshot("main", "r1")),
    );
    const { result } = watch({ worktree: "main", environment: "" });
    await advance();
    expect(result.current.loadError).toBe("Database is locked");

    failing = false;
    await advance(1000);
    expect(result.current).toMatchObject({
      loadError: "",
      snapshot: { revision: "r1" },
    });
  });

  it("reports revoked access and recovers once it is restored", async () => {
    let denied = false;
    serve((path) =>
      path !== "/worktrees/main"
        ? json(statuses)
        : denied
          ? json({ error: "Forbidden" }, 403)
          : json(snapshot("main", "r1")),
    );
    const first = vi.fn(async () => undefined);
    const latest = vi.fn(async () => undefined);
    const { result, rerender } = watch({
      worktree: "main",
      environment: "dev",
      onUnavailable: first,
    });
    await advance();
    expect(result.current.snapshot).not.toBeNull();

    // Owners pass a new callback on every render.
    rerender({ worktree: "main", environment: "dev", onUnavailable: latest });
    denied = true;
    await advance(1000);
    expect(first).not.toHaveBeenCalled();
    expect(latest).toHaveBeenCalledTimes(1);
    expect(result.current).toMatchObject({
      snapshot: null,
      statuses: { nodes: {}, active: null },
      loadError: "Forbidden",
    });

    denied = false;
    await advance(1000);
    expect(result.current.snapshot?.revision).toBe("r1");
  });

  it("does not treat a missing status as revoked access", async () => {
    serve((path) =>
      path === "/worktrees/main"
        ? json(snapshot("main", "r1"))
        : json({ error: "Unknown environment" }, 404),
    );
    const onUnavailable = vi.fn(async () => undefined);
    const { result } = watch({
      worktree: "main",
      environment: "deleted",
      onUnavailable,
    });
    await advance(3000);
    expect(onUnavailable).not.toHaveBeenCalled();
    expect(result.current.snapshot?.revision).toBe("r1");
  });

  it("hides the snapshot of the previous branch", async () => {
    serve((path) => {
      const [, , worktree] = path.split("/");
      return json(snapshot(worktree, `${worktree}-r1`));
    });
    const { result, rerender } = watch({ worktree: "main", environment: "" });
    await advance();
    expect(result.current.snapshot?.worktree.id).toBe("main");

    rerender({ worktree: "feature", environment: "" });
    expect(result.current.snapshot).toBeNull();
    await advance();
    expect(result.current.snapshot?.worktree.id).toBe("feature");
  });

  it("refreshes the current branch, ignoring reads started before", async () => {
    let answer: (response: Response) => void = () => undefined;
    let revision = "r1";
    serve(() =>
      revision === "slow"
        ? new Promise<Response>((resolve) => (answer = resolve))
        : json(snapshot("main", revision)),
    );
    const { result } = watch({ worktree: "main", environment: "" });
    await advance();

    // The next poll starts, then a change is saved and refreshed.
    revision = "slow";
    await advance(1000);
    revision = "r2";
    await act(() => result.current.refresh());
    expect(result.current.snapshot?.revision).toBe("r2");

    await act(async () => answer(json(snapshot("main", "r1"))));
    await advance();
    expect(result.current.snapshot?.revision).toBe("r2");
  });

  it("sends the statuses' tag back and keeps them while the server answers 304", async () => {
    let current: { body: Statuses; tag: string } = {
      body: statuses,
      tag: 'W/"a"',
    };
    const sent: (string | undefined)[] = [];
    const fetch = vi.fn(async (url: string, init?: RequestInit) => {
      if (!url.includes("/status?")) return json(snapshot("main", "r1"));
      const held = (init?.headers as Record<string, string>)["If-None-Match"];
      sent.push(held);
      if (held === current.tag) return new Response(null, { status: 304 });
      const response = json(current.body);
      response.headers.set("ETag", current.tag);
      return response;
    });
    vi.stubGlobal("fetch", fetch);
    const { result } = watch({ worktree: "main", environment: "dev" });
    await advance();
    const first = result.current.statuses;
    expect(first).toEqual(statuses);

    await advance(1000);
    await advance(1000);
    expect(result.current.statuses).toBe(first);
    expect(sent).toEqual([undefined, 'W/"a"', 'W/"a"']);

    const changed: Statuses = { ...statuses, active: run("run_1", "main") };
    current = { body: changed, tag: 'W/"b"' };
    await advance(1000);
    expect(result.current.statuses).toEqual(changed);
    await advance(1000);
    expect(sent.slice(3)).toEqual(['W/"a"', 'W/"b"']);
  });

  it("reads whole statuses again once they changed here or were reset", async () => {
    const sent: (string | undefined)[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (!url.includes("/status?")) return json(snapshot("main", "r1"));
        const held = (init?.headers as Record<string, string>)["If-None-Match"];
        sent.push(held);
        if (held) return new Response(null, { status: 304 });
        const response = json(statuses);
        response.headers.set("ETag", 'W/"a"');
        return response;
      }),
    );
    const { result, rerender } = watch({
      worktree: "main",
      environment: "dev",
    });
    await advance();
    // A run shown here is not what the tag describes: the next poll replaces it.
    act(() => result.current.setActive("main", run("run_1", "main")));
    await advance(1000);
    expect(result.current.statuses).toEqual(statuses);

    rerender({ worktree: "main", environment: "dev", enabled: false });
    rerender({ worktree: "main", environment: "dev", enabled: true });
    await advance();
    expect(result.current.statusesLoaded).toBe(true);
    expect(sent).toEqual([undefined, undefined, undefined]);
  });

  it("sends the snapshot's tag back and keeps it while the server answers 304", async () => {
    let current = { body: snapshot("main", "r1"), tag: 'W/"s1"' };
    const sent: (string | undefined)[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url.includes("/status?")) return json(statuses);
        const held = (init?.headers as Record<string, string> | undefined)?.[
          "If-None-Match"
        ];
        sent.push(held);
        if (held === current.tag) return new Response(null, { status: 304 });
        const response = json(current.body);
        response.headers.set("ETag", current.tag);
        return response;
      }),
    );
    const { result } = watch({ worktree: "main", environment: "dev" });
    await advance();
    const first = result.current.snapshot;
    expect(first?.revision).toBe("r1");

    await advance(1000);
    await advance(1000);
    expect(result.current.snapshot).toBe(first);
    expect(sent).toEqual([undefined, 'W/"s1"', 'W/"s1"']);

    current = { body: snapshot("main", "r2"), tag: 'W/"s2"' };
    await act(() => result.current.refresh());
    expect(result.current.snapshot?.revision).toBe("r2");
    await advance(1000);
    expect(sent.slice(3)).toEqual(['W/"s1"', 'W/"s2"']);
  });

  it("reads the whole snapshot again after a reset", async () => {
    const sent: (string | undefined)[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url.includes("/status?")) return json(statuses);
        const held = (init?.headers as Record<string, string> | undefined)?.[
          "If-None-Match"
        ];
        sent.push(held);
        if (held) return new Response(null, { status: 304 });
        const response = json(snapshot("main", "r1"));
        response.headers.set("ETag", 'W/"s1"');
        return response;
      }),
    );
    const { result, rerender } = watch({
      worktree: "main",
      environment: "dev",
    });
    await advance();
    rerender({ worktree: "main", environment: "dev", enabled: false });
    rerender({ worktree: "main", environment: "dev", enabled: true });
    await advance();
    expect(result.current.snapshot?.revision).toBe("r1");
    expect(sent).toEqual([undefined, undefined]);
  });

  it("shows a run as active on its own branch only", async () => {
    serve((path) =>
      path === "/worktrees/main"
        ? json(snapshot("main", "r1"))
        : json(statuses),
    );
    const { result } = watch({ worktree: "main", environment: "dev" });
    await advance();

    act(() => result.current.setActive("feature", run("run_other", "feature")));
    expect(result.current.statuses.active).toBeNull();
    act(() => result.current.setActive("main", run("run_1", "main")));
    expect(result.current.statuses).toEqual({
      ...statuses,
      active: run("run_1", "main"),
    });
  });
});
