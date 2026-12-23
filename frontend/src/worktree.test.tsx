// @vitest-environment happy-dom
import { act, cleanup, render, waitFor } from "@testing-library/react";
import { useLayoutEffect } from "react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { WorktreeProvider, useWorktree, type Worktree } from "./worktree";
import type { Snapshot } from "./types";
import { ApiError } from "./api";
import { I18n, type Language } from "./i18n";
import en from "./locales/en.json";
import fr from "./locales/fr.json";

const mocks = vi.hoisted(() => ({
  persist: vi.fn(),
  resolved: vi.fn(),
  refresh: vi.fn(),
  toastError: vi.fn(),
  toastWarning: vi.fn(),
  published: [] as { id: string; name: string; node: string; port: string }[],
  snapshot: {
    worktree: { id: "branch" },
    role: "editor",
    diagnostics: [],
    conflicts: [] as { id: string }[],
    revision: "old",
    bundle: {} as Record<string, unknown>,
  },
}));
vi.mock("./shell", () => ({
  useShell: () => ({
    drafts: { persist: mocks.persist, resolved: mocks.resolved },
    environment: "dev",
    closeModal: vi.fn(),
  }),
}));
vi.mock("./toasts", () => ({
  toast: { error: mocks.toastError, warning: mocks.toastWarning },
}));
vi.mock("./useWorktreeSnapshot", () => ({
  useWorktreeSnapshot: () => ({
    snapshot: mocks.snapshot,
    refresh: mocks.refresh,
    statuses: {},
  }),
}));

let worktree: Worktree;
function Probe() {
  const value = useWorktree();
  useLayoutEffect(() => {
    worktree = value;
  });
  return null;
}
const tree = (language: Language) => (
  <I18n.Provider value={{ language, setLanguage: () => {} }}>
    <MemoryRouter>
      <WorktreeProvider worktree="branch">
        <Probe />
      </WorktreeProvider>
    </MemoryRouter>
  </I18n.Provider>
);
function mount(language: Language = "en") {
  const { rerender } = render(tree(language));
  /** Render again, as a poll that read `snapshot` would. */
  return (snapshot: typeof mocks.snapshot) => {
    mocks.snapshot = snapshot;
    rerender(tree(language));
  };
}
const json = (value: unknown) => new Response(JSON.stringify(value));
/** Answer the API, whose published datasets the provider reads on its own. */
const stubFetch = (
  answer: (path: string, init?: RequestInit) => Promise<Response>,
) =>
  vi.stubGlobal(
    "fetch",
    vi.fn(async (path: string, init?: RequestInit) =>
      path.endsWith("/published-datasets")
        ? json(mocks.published)
        : answer(path, init),
    ),
  );
function deferred() {
  let resolve!: () => void;
  const promise = new Promise<void>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}
const initial = mocks.snapshot;
beforeEach(() => {
  mocks.snapshot = initial;
  mocks.resolved.mockReset();
  mocks.persist.mockReset().mockResolvedValue(undefined);
  mocks.refresh.mockReset().mockResolvedValue(undefined);
  mocks.toastError.mockReset();
  mocks.toastWarning.mockReset();
  mocks.published = [];
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it.each([["fr", fr]] as const)(
  "explains Python refusals for direct and confirmed runs in %s",
  async (language, labels) => {
    const detail = { code: "python_disabled" };
    stubFetch(
      async () =>
        new Response(
          JSON.stringify({
            error:
              "Python execution is disabled; ask an instance administrator to enable it",
            detail,
          }),
          {
            status: 403,
            headers: { "content-type": "application/json" },
          },
        ),
    );
    mount(language);
    await act(async () => {
      await worktree.run();
    });
    expect(mocks.toastError).toHaveBeenCalledWith(
      expect.objectContaining({ message: labels.error_python_disabled }),
    );
    await act(async () => {
      await expect(worktree.runConfirmed("dev")).rejects.toMatchObject({
        message: labels.error_python_disabled,
        status: 403,
        detail,
      });
    });
    expect(worktree.starting).toBe(false);
  },
);

it("preserves unrelated API errors when launching a run", async () => {
  stubFetch(async () => json({ url: null, state: "disconnected" }));
  const error = new ApiError("Temporary save failure", 503);
  mocks.persist.mockRejectedValue(error);
  mount();
  await act(async () => {
    await expect(worktree.runConfirmed("dev")).rejects.toBe(error);
  });
});

it("asks to resolve the conflict that holds a draft before running, undoing or committing", async () => {
  const paths: string[] = [];
  stubFetch(async (path: string) => {
    paths.push(path);
    return json({ url: null, state: "disconnected" });
  });
  mocks.persist.mockRejectedValue(
    new ApiError("Concurrent edits conflict", 409, {
      code: "edit_conflict",
      id: "retained",
    }),
  );
  mount();
  const pointed = { message: en.resolveConflictFirst, status: 409 };
  await act(async () => {
    await expect(worktree.runConfirmed("dev")).rejects.toMatchObject(pointed);
    await expect(worktree.undo()).rejects.toMatchObject(pointed);
    await expect(
      worktree.commit(async (base) => ({ ...base, change: "group" })),
    ).rejects.toMatchObject(pointed);
  });
  expect(paths).not.toContainEqual(
    expect.stringMatching(/\/(runs|revert)$|\/branch$/),
  );
});

it("releases the drafts held by a conflict that another session resolved", async () => {
  stubFetch(async () => json({ url: null, state: "disconnected" }));
  const poll = mount();
  act(() =>
    poll({ ...initial, revision: "rejected", conflicts: [{ id: "retained" }] }),
  );
  expect(mocks.resolved).not.toHaveBeenCalled();
  act(() => poll({ ...initial, revision: "resolved", conflicts: [] }));
  expect(mocks.resolved).toHaveBeenCalledExactlyOnceWith("retained");
});

it("applies each canvas change to the result of the previous one", async () => {
  const answers = [deferred(), deferred()];
  const puts: { revision: string; bundle: { order: string[] } }[] = [];
  stubFetch(async (_path: string, init?: RequestInit) => {
    if (init?.method !== "PUT") return json(mocks.snapshot);
    const body = JSON.parse(init.body as string);
    const count = puts.push(body);
    await answers[count - 1].promise;
    return json({
      ...mocks.snapshot,
      revision: `saved ${count}`,
      bundle: body.bundle,
      change: `change ${count}`,
    });
  });
  mocks.snapshot = { ...initial, bundle: { order: [] } };
  mount();
  let first!: Promise<Snapshot>;
  let second!: Promise<Snapshot>;
  act(() => {
    // The render still shows the old revision when the second change is made.
    first = worktree.edit((bundle) => {
      (bundle as unknown as { order: string[] }).order.push("move");
    });
    second = worktree.edit((bundle) => {
      (bundle as unknown as { order: string[] }).order.push("delete");
    });
  });
  await waitFor(() => expect(puts).toHaveLength(1));
  expect(worktree.saving).toBe(true);
  await act(async () => {
    answers[0].resolve();
    await first;
  });
  await waitFor(() => expect(puts).toHaveLength(2));
  expect(puts.map((put) => [put.revision, put.bundle.order])).toEqual([
    ["old", ["move"]],
    ["saved 1", ["move", "delete"]],
  ]);
  await act(async () => {
    answers[1].resolve();
    await second;
    await worktree.flush();
  });
  expect(worktree.saving).toBe(false);
});

it("applies a queued canvas change to its own branch after the user opened another one", async () => {
  const answer = deferred();
  const puts: { path: string; revision: string; order: string[] }[] = [];
  const branch = {
    ...initial,
    revision: "saved 1",
    bundle: { order: ["move"] },
  };
  stubFetch(async (path: string, init?: RequestInit) => {
    if (init?.method !== "PUT")
      return json(path.endsWith("/worktrees/branch") ? branch : mocks.snapshot);
    const body = JSON.parse(init.body as string);
    const count = puts.push({ path, ...body, order: body.bundle.order });
    if (count === 1) await answer.promise;
    return json({
      ...branch,
      revision: `saved ${count}`,
      bundle: body.bundle,
    });
  });
  mocks.snapshot = { ...initial, bundle: { order: [] } };
  const poll = mount();
  let second!: Promise<Snapshot>;
  act(() => {
    void worktree.edit((bundle) => {
      (bundle as unknown as { order: string[] }).order.push("move");
    });
    second = worktree.edit((bundle) => {
      (bundle as unknown as { order: string[] }).order.push("delete");
    });
  });
  await waitFor(() => expect(puts).toHaveLength(1));
  act(() =>
    poll({
      ...initial,
      worktree: { id: "other" },
      revision: "other",
      bundle: { order: ["other node"] },
    }),
  );
  await act(async () => {
    answer.resolve();
    await second;
  });
  expect(puts.map((put) => [put.path, put.revision, put.order])).toEqual([
    ["/api/worktrees/branch", "old", ["move"]],
    ["/api/worktrees/branch", "saved 1", ["move", "delete"]],
  ]);
});

it("waits for drafts, reads the current grouping revision, tracks flush and undoes the command", async () => {
  const drafts = deferred();
  const response = deferred();
  mocks.persist.mockReturnValueOnce(drafts.promise);
  const fetch = vi.fn(async (path: string) =>
    json(
      path.endsWith("/revert")
        ? { ...mocks.snapshot, change: "undo-group" }
        : { ...mocks.snapshot, revision: "saved-draft" },
    ),
  );
  stubFetch(fetch);
  mount();
  const request = vi.fn(async (base: Snapshot) => {
    expect(base.revision).toBe("saved-draft");
    await response.promise;
    return { ...base, change: "group" };
  });
  let pending!: Promise<Snapshot>;
  act(() => {
    pending = worktree.commit(request);
  });
  expect(worktree.saving).toBe(true);
  expect(request).not.toHaveBeenCalled();
  let flushed = false;
  const flush = worktree.flush().then(() => {
    flushed = true;
  });
  await act(async () => {
    drafts.resolve();
  });
  await waitFor(() => expect(request).toHaveBeenCalledOnce());
  expect(flushed).toBe(false);
  await act(async () => {
    response.resolve();
    await pending;
    await flush;
  });
  expect(worktree.saving).toBe(false);
  await act(async () => {
    expect(await worktree.undo()).toBe(true);
  });
  expect(fetch).toHaveBeenLastCalledWith(
    "/api/worktrees/branch/revert",
    expect.objectContaining({ body: JSON.stringify({ commit: "group" }) }),
  );
});

it("resolves a retained proposal without resubmitting the rejected editor draft", async () => {
  mocks.persist.mockRejectedValue(new Error("Concurrent edits conflict"));
  const fetch = vi.fn(async () => json(mocks.snapshot));
  stubFetch(fetch);
  mount();
  await act(async () => {
    await worktree.commit(async (base) => ({ ...base, change: "resolution" }), {
      conflict: "retained",
    });
  });
  expect(mocks.persist).not.toHaveBeenCalled();
  mocks.persist.mockResolvedValue(undefined);
  await act(async () => {
    expect(await worktree.undo()).toBe(true);
  });
  expect(fetch).toHaveBeenLastCalledWith(
    "/api/worktrees/branch/revert",
    expect.objectContaining({ body: JSON.stringify({ commit: "resolution" }) }),
  );
});

it("clears redo for every new command, and releases saving after a rejected command", async () => {
  stubFetch(async (path: string) =>
    json({
      ...mocks.snapshot,
      ...(path.endsWith("/revert") ? { change: "undo" } : {}),
    }),
  );
  mount();
  await act(async () => {
    await worktree.commit(async (base) => ({ ...base, change: "import" }));
  });
  await act(async () => {
    await worktree.undo();
  });
  await act(async () => {
    await worktree.commit(async (base) => ({ ...base, change: "rename" }));
  });
  await act(async () => {
    expect(await worktree.redo()).toBe(false);
  });
  await act(async () => {
    await expect(
      worktree.commit(async () => {
        throw new Error("Rejected");
      }),
    ).rejects.toThrow("Rejected");
  });
  expect(worktree.saving).toBe(false);
  await worktree.flush();
});

it("warns once when an edit takes the output of a published dataset away", async () => {
  const files = (code: object, revision: string) => ({
    ...initial,
    worktree: { id: "branch", project: "sales" },
    revision,
    bundle: { flow: { nodes: [{ id: "orders" }], edges: [] }, components: {} },
    parsed_templates: {},
    parsed_nodes: { "nodes/orders.sql": code },
  });
  mocks.published = [
    {
      id: "order_margin",
      name: "Order margin",
      node: "orders",
      port: "result",
    },
  ];
  stubFetch(async () => json({ url: null, state: "disconnected" }));
  mocks.snapshot = files({ outputs: ["result"] }, "1");
  const poll = mount();
  await waitFor(() => expect(worktree.published).toHaveLength(1));
  // Code that does not parse in the middle of an edit says nothing.
  act(() => poll(files({ error: "Unclosed block" }, "2")));
  expect(mocks.toastWarning).not.toHaveBeenCalled();
  act(() => poll(files({ outputs: ["margin"] }, "3")));
  act(() => poll(files({ outputs: ["margin"] }, "4")));
  expect(mocks.toastWarning).toHaveBeenCalledExactlyOnceWith(
    en.publishedOutputLost.replace("{name}", "Order margin"),
    expect.objectContaining({ description: en.publishedOutputLostBranch }),
  );
});
