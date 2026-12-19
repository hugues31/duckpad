// @vitest-environment happy-dom
import { act, cleanup, render, renderHook } from "@testing-library/react";
import {
  createRef,
  useImperativeHandle,
  type ReactNode,
  type Ref,
} from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "./api";
import {
  AUTOSAVE_DELAY,
  DraftContext,
  useDraftRegistry,
  useIdleSave,
  useRevisionDraft,
  type DraftRegistry,
  type DraftScope,
} from "./useRevisionDraft";

type Save = (draft: string, base: number) => Promise<number>;
type Draft = ReturnType<typeof useRevisionDraft<string, number>>;
type Options = Parameters<typeof useRevisionDraft<string, number>>[3];

interface SaveCall {
  draft: string;
  base: number;
  resolve: (revision: number) => void;
  reject: (error: unknown) => void;
}

/** A save endpoint whose answers the test settles one call at a time. */
function server() {
  const calls: SaveCall[] = [];
  const save = vi.fn<Save>(
    (draft, base) =>
      new Promise((resolve, reject) =>
        calls.push({ draft, base, resolve, reject }),
      ),
  );
  return { save, calls };
}

interface Props {
  value: string;
  revision: number;
}

/** An editor of the document whose saved value and revision are the props. */
function editor(save: Save, options?: Options) {
  return renderHook(
    ({ value, revision }: Props) =>
      useRevisionDraft(value, revision, save, options),
    { initialProps: { value: "v1", revision: 1 } },
  );
}

const edit = (draft: { current: Draft }, text: string) =>
  act(() => draft.current.update(() => text));

/** Request a save, wait until it reaches the server, and return its promise. */
async function persist(draft: { current: Draft }) {
  let saving!: Promise<void>;
  await act(async () => {
    saving = draft.current.persist();
  });
  // Wrapped, so that awaiting this helper does not wait for the save itself.
  return { saving };
}

afterEach(cleanup);

/** The answer of a save that the server retained as the given conflict. */
const retained = (id: string) =>
  new ApiError("Concurrent edits conflict", 409, { code: "edit_conflict", id });

describe("useRevisionDraft", () => {
  it("starts with the value as a clean draft", () => {
    const { result } = editor(server().save);
    expect(result.current).toMatchObject({
      draft: "v1",
      saved: "v1",
      dirty: false,
      pending: false,
    });
  });

  it("tracks edits as unsaved changes", () => {
    const { result } = editor(server().save);
    act(() => result.current.update((current) => current + "!"));
    expect(result.current).toMatchObject({
      draft: "v1!",
      saved: "v1",
      dirty: true,
    });
  });

  it("follows incoming values while it holds no unsaved edits", () => {
    const { result, rerender } = editor(server().save);
    rerender({ value: "v2", revision: 2 });
    expect(result.current).toMatchObject({
      draft: "v2",
      saved: "v2",
      dirty: false,
    });
  });

  it("keeps unsaved edits when another value arrives", () => {
    const { result, rerender } = editor(server().save);
    edit(result, "mine");
    rerender({ value: "theirs", revision: 2 });
    expect(result.current).toMatchObject({
      draft: "mine",
      saved: "v1",
      dirty: true,
    });
  });

  it("discards edits back to the latest incoming value", async () => {
    const { save, calls } = server();
    const { result, rerender } = editor(save);
    edit(result, "mine");
    rerender({ value: "theirs", revision: 2 });

    act(() => result.current.discard());
    expect(result.current).toMatchObject({
      draft: "theirs",
      saved: "theirs",
      dirty: false,
    });

    edit(result, "again");
    await persist(result);
    expect(calls.map(({ draft, base }) => [draft, base])).toEqual([
      ["again", 2],
    ]);
  });

  it("compares drafts with the equality option", async () => {
    const { save } = server();
    const { result } = editor(save, {
      equal: (a, b) => a.trim() === b.trim(),
    });
    edit(result, "v1  ");
    expect(result.current.dirty).toBe(false);
    await act(() => result.current.persist());
    expect(save).not.toHaveBeenCalled();
  });

  it("accepts options and callbacks created on every render", () => {
    const { save } = server();
    const { result, rerender } = renderHook(
      ({ value, revision }: Props) =>
        useRevisionDraft(value, revision, (draft, base) => save(draft, base), {
          scope: "page",
          equal: (a, b) => a.trim() === b.trim(),
        }),
      { initialProps: { value: "v1", revision: 1 } },
    );
    rerender({ value: "v1", revision: 1 });
    expect(result.current).toMatchObject({ draft: "v1", dirty: false });
    rerender({ value: "v2", revision: 2 });
    expect(result.current).toMatchObject({ draft: "v2", dirty: false });

    edit(result, "v3");
    rerender({ value: "theirs", revision: 3 });
    expect(result.current).toMatchObject({ draft: "v3", dirty: true });
  });

  describe("persist", () => {
    it("saves the draft against its base revision", async () => {
      const { save, calls } = server();
      const { result } = editor(save);
      edit(result, "first");
      const { saving } = await persist(result);
      expect(calls.map(({ draft, base }) => [draft, base])).toEqual([
        ["first", 1],
      ]);
      expect(result.current.pending).toBe(true);

      await act(async () => {
        calls[0].resolve(2);
        await saving;
      });
      expect(result.current).toMatchObject({
        draft: "first",
        saved: "first",
        dirty: false,
        pending: false,
      });

      // The next save builds on the revision returned by the previous one.
      edit(result, "second");
      await persist(result);
      expect(calls[1]).toMatchObject({ draft: "second", base: 2 });
    });

    it("uses the save callback of the latest render", async () => {
      const first = server();
      const second = server();
      const { result, rerender } = renderHook(
        ({ save }: { save: Save }) =>
          useRevisionDraft<string, number>("v1", 1, save),
        { initialProps: { save: first.save } },
      );
      edit(result, "a");
      rerender({ save: second.save });
      await persist(result);
      expect(first.save).not.toHaveBeenCalled();
      expect(second.save).toHaveBeenCalledWith("a", 1);
    });

    it("does not save a clean draft", async () => {
      const { save } = server();
      const { result } = editor(save);
      await act(() => result.current.persist());
      expect(save).not.toHaveBeenCalled();
    });

    it("keeps the edits typed while a save is in flight", async () => {
      const { save, calls } = server();
      const { result } = editor(save);
      edit(result, "a");
      const { saving } = await persist(result);
      edit(result, "ab");

      await act(async () => {
        calls[0].resolve(2);
        await saving;
      });
      expect(result.current).toMatchObject({
        draft: "ab",
        saved: "a",
        dirty: true,
      });

      await persist(result);
      expect(calls[1]).toMatchObject({ draft: "ab", base: 2 });
    });

    it("sends a single save for duplicate requests", async () => {
      const { save, calls } = server();
      const { result } = editor(save);
      edit(result, "a");
      // Blurring a field and clicking Save both request the same save.
      const { saving: first } = await persist(result);
      const { saving: second } = await persist(result);
      expect(save).toHaveBeenCalledTimes(1);

      await act(async () => {
        calls[0].resolve(2);
        await Promise.all([first, second]);
      });
      expect(save).toHaveBeenCalledTimes(1);
      expect(result.current.dirty).toBe(false);
    });

    it("saves edits typed after a pending save once it completes", async () => {
      const { save, calls } = server();
      const { result } = editor(save);
      edit(result, "a");
      const { saving: first } = await persist(result);
      edit(result, "ab");
      const { saving: second } = await persist(result);
      expect(save).toHaveBeenCalledTimes(1);

      await act(async () => {
        calls[0].resolve(2);
        await first;
      });
      expect(calls[1]).toMatchObject({ draft: "ab", base: 2 });

      await act(async () => {
        calls[1].resolve(3);
        await second;
      });
      expect(result.current).toMatchObject({
        draft: "ab",
        saved: "ab",
        dirty: false,
        pending: false,
      });
    });

    it("keeps the draft when the save fails", async () => {
      const { save, calls } = server();
      const { result } = editor(save);
      edit(result, "a");
      const { saving } = await persist(result);

      await act(async () => {
        calls[0].reject(new Error("Revision conflict"));
        await expect(saving).rejects.toThrow("Revision conflict");
      });
      expect(result.current).toMatchObject({
        draft: "a",
        saved: "v1",
        dirty: true,
        pending: false,
      });

      // An explicit retry sends the draft again.
      await persist(result);
      expect(calls[1]).toMatchObject({ draft: "a", base: 1 });
    });

    it("does not replace the draft with values arriving during a save", async () => {
      const { save, calls } = server();
      const { result, rerender } = editor(save);
      edit(result, "a");
      const { saving } = await persist(result);
      rerender({ value: "theirs", revision: 2 });
      expect(result.current.draft).toBe("a");

      await act(async () => {
        calls[0].resolve(3);
        await saving;
      });
      expect(result.current).toMatchObject({
        draft: "a",
        saved: "a",
        dirty: false,
      });
    });

    it("ignores the result of a save that was discarded meanwhile", async () => {
      const { save, calls } = server();
      const { result } = editor(save);
      edit(result, "a");
      const { saving } = await persist(result);

      act(() => result.current.discard());
      expect(result.current).toMatchObject({ draft: "v1", dirty: false });

      await act(async () => {
        calls[0].resolve(2);
        await saving;
      });
      expect(result.current).toMatchObject({
        draft: "v1",
        saved: "v1",
        dirty: false,
        pending: false,
      });
    });
  });

  describe("closing the editor", () => {
    /** Let a save requested on unmount reach the server. */
    const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

    it("drops unsaved edits by default", async () => {
      const { save } = server();
      const { result, unmount } = editor(save);
      edit(result, "a");
      unmount();
      await settle();
      expect(save).not.toHaveBeenCalled();
    });

    it("saves unsaved edits with autosave", async () => {
      const { save } = server();
      const { result, unmount } = editor(save, { autosave: true });
      edit(result, "a");
      unmount();
      await settle();
      expect(save).toHaveBeenCalledTimes(1);
      expect(save).toHaveBeenCalledWith("a", 1);
    });

    it("autosaves with the save callback of the latest render", async () => {
      const first = server();
      const second = server();
      const { result, rerender, unmount } = renderHook(
        ({ save }: { save: Save }) =>
          useRevisionDraft<string, number>("v1", 1, save, { autosave: true }),
        { initialProps: { save: first.save } },
      );
      edit(result, "a");
      rerender({ save: second.save });
      unmount();
      await settle();
      expect(first.save).not.toHaveBeenCalled();
      expect(second.save).toHaveBeenCalledWith("a", 1);
    });

    it("saves nothing with autosave when the draft is clean", async () => {
      const { save } = server();
      const { unmount } = editor(save, { autosave: true });
      unmount();
      await settle();
      expect(save).not.toHaveBeenCalled();
    });

    it("does not resend a draft whose save was rejected", async () => {
      const { save, calls } = server();
      const { result, unmount } = editor(save, { autosave: true });
      edit(result, "a");
      const { saving } = await persist(result);
      await act(async () => {
        calls[0].reject(new Error("Invalid template"));
        await saving.catch(() => undefined);
      });

      unmount();
      await settle();
      expect(save).toHaveBeenCalledTimes(1);
    });

    it("saves edits typed after a rejected save", async () => {
      const { save, calls } = server();
      const { result, unmount } = editor(save, { autosave: true });
      edit(result, "a");
      const { saving } = await persist(result);
      await act(async () => {
        calls[0].reject(new Error("Invalid template"));
        await saving.catch(() => undefined);
      });
      edit(result, "fixed");

      unmount();
      await settle();
      expect(save).toHaveBeenCalledTimes(2);
      expect(save).toHaveBeenLastCalledWith("fixed", 1);
    });
  });
});

const registry = createRef<DraftRegistry>();

/** Provide a draft registry and expose it through `registry`. */
function Registry({ children }: { children?: ReactNode }) {
  const drafts = useDraftRegistry();
  useImperativeHandle(registry, () => drafts, [drafts]);
  return (
    <DraftContext.Provider value={drafts.register}>
      {children}
    </DraftContext.Provider>
  );
}

function Editor({
  handle,
  scope,
  save,
  autosave = false,
  value = "v1",
}: {
  handle: Ref<Draft>;
  scope: DraftScope;
  save: Save;
  autosave?: boolean;
  /** The saved value, at revision 1 for "v1" and 2 otherwise. */
  value?: string;
}) {
  const draft = useRevisionDraft<string, number>(
    value,
    value === "v1" ? 1 : 2,
    save,
    { scope, autosave },
  );
  useImperativeHandle(handle, () => draft);
  return null;
}

describe("useDraftRegistry", () => {
  it("preserves edits typed during a flush whose submitted proposal was rejected", async () => {
    const handle = createRef<Draft>();
    const { save, calls } = server();
    render(
      <Registry>
        <Editor handle={handle} scope="page" save={save} />
      </Registry>,
    );
    act(() => handle.current!.update(() => "submitted proposal"));
    let flushing!: Promise<void>;
    await act(async () => {
      flushing = registry.current!.persist();
    });
    act(() => handle.current!.update(() => "typed during save"));
    await act(async () => {
      const assertion = expect(flushing).rejects.toThrow(
        "Concurrent edits conflict",
      );
      calls[0].reject(retained("c1"));
      await assertion;
    });
    act(() => registry.current!.resolved("c1"));
    expect(handle.current!.draft).toBe("typed during save");
    expect(handle.current!.dirty).toBe(true);
  });

  it("discards only the drafts the resolved conflict holds, preserving newer and unrelated drafts", async () => {
    const resolved = createRef<Draft>();
    const edited = createRef<Draft>();
    const other = createRef<Draft>();
    const unrelated = createRef<Draft>();
    const save = vi.fn(async () => {
      throw retained("c1");
    });
    render(
      <Registry>
        <Editor handle={resolved} scope="page" save={save} />
        <Editor handle={edited} scope="page" save={save} />
        <Editor
          handle={other}
          scope="page"
          save={async () => {
            throw retained("c2");
          }}
        />
        <Editor
          handle={unrelated}
          scope="page"
          save={async () => {
            throw new Error("Offline");
          }}
        />
      </Registry>,
    );
    for (const editor of [resolved, edited, other, unrelated]) {
      act(() => editor.current!.update(() => "proposal"));
      await act(async () => {
        await expect(editor.current!.persist()).rejects.toThrow();
      });
    }
    act(() => edited.current!.update(() => "newer changes"));
    act(() => registry.current!.resolved("c1"));
    expect(resolved.current!.dirty).toBe(false);
    expect(edited.current!.draft).toBe("newer changes");
    expect(edited.current!.dirty).toBe(true);
    // Another conflict still holds its proposal.
    expect(other.current!.draft).toBe("proposal");
    expect(unrelated.current!.draft).toBe("proposal");
    expect(unrelated.current!.dirty).toBe(true);
  });

  it("never resends a draft that a retained conflict holds until it is resolved", async () => {
    const handle = createRef<Draft>();
    const { save, calls } = server();
    const { rerender, unmount } = render(
      <Registry>
        <Editor handle={handle} scope="page" save={save} autosave />
      </Registry>,
    );
    act(() => handle.current!.update(() => "proposal"));
    const conflict = retained("c1");
    let saving!: Promise<void>;
    await act(async () => {
      saving = handle.current!.persist();
    });
    await act(async () => {
      const assertion = expect(saving).rejects.toBe(conflict);
      calls[0].reject(conflict);
      await assertion;
    });
    // Runs, undo, copy, merge and navigation settle the drafts: none sends it.
    await act(async () => {
      await expect(registry.current!.persist()).rejects.toBe(conflict);
      await expect(registry.current!.autosave()).rejects.toBe(conflict);
      await expect(handle.current!.persist()).rejects.toBe(conflict);
    });
    // Nor do edits typed while the conflict holds it, as long as it does.
    act(() => handle.current!.update(() => "proposal, then edited"));
    await act(async () => {
      await expect(handle.current!.persist()).rejects.toBe(conflict);
      await expect(registry.current!.persist()).rejects.toBe(conflict);
    });
    act(() => registry.current!.resolved("another conflict"));
    await act(async () => {
      await expect(handle.current!.persist()).rejects.toBe(conflict);
    });
    expect(save).toHaveBeenCalledTimes(1);

    // The poll shows the resolution, which kept the proposal: edits typed
    // since build on it instead of conflicting with it again.
    rerender(
      <Registry>
        <Editor
          handle={handle}
          scope="page"
          save={save}
          autosave
          value="proposal"
        />
      </Registry>,
    );
    act(() => registry.current!.resolved("c1"));
    expect(handle.current!.draft).toBe("proposal, then edited");
    expect(handle.current!.saved).toBe("proposal");
    await act(async () => {
      saving = handle.current!.persist();
    });
    expect(calls[1]).toMatchObject({ draft: "proposal, then edited", base: 2 });
    await act(async () => {
      calls[1].resolve(3);
      await saving;
    });
    expect(handle.current!.dirty).toBe(false);
    unmount();
  });

  it("sends edits typed after a conflict on their old base when the resolution kept another version", async () => {
    const handle = createRef<Draft>();
    const { save, calls } = server();
    const { rerender } = render(
      <Registry>
        <Editor handle={handle} scope="page" save={save} autosave />
      </Registry>,
    );
    act(() => handle.current!.update(() => "proposal"));
    let saving!: Promise<void>;
    await act(async () => {
      saving = handle.current!.persist();
    });
    await act(async () => {
      const assertion = expect(saving).rejects.toThrow();
      calls[0].reject(retained("c1"));
      await assertion;
    });
    act(() => handle.current!.update(() => "proposal, then edited"));
    // The resolution kept the file version: rebased on it, the draft would
    // overwrite that choice. The server merges it with that version instead.
    rerender(
      <Registry>
        <Editor handle={handle} scope="page" save={save} autosave value="v2" />
      </Registry>,
    );
    act(() => registry.current!.resolved("c1"));
    expect(handle.current!.draft).toBe("proposal, then edited");
    await act(async () => {
      saving = handle.current!.persist();
    });
    expect(calls[1]).toMatchObject({ draft: "proposal, then edited", base: 1 });
  });

  it("lets a draft edited back to its saved value follow the next revision without a hold", async () => {
    const handle = createRef<Draft>();
    const { save, calls } = server();
    const { rerender } = render(
      <Registry>
        <Editor handle={handle} scope="page" save={save} value="v1" />
      </Registry>,
    );
    act(() => handle.current!.update(() => "proposal"));
    let saving!: Promise<void>;
    await act(async () => {
      saving = handle.current!.persist();
    });
    await act(async () => {
      const assertion = expect(saving).rejects.toThrow();
      calls[0].reject(retained("c1"));
      await assertion;
    });
    act(() => handle.current!.update(() => "v1"));
    // The conflict was resolved elsewhere while this draft was clean.
    rerender(
      <Registry>
        <Editor handle={handle} scope="page" save={save} value="v2" />
      </Registry>,
    );
    act(() => handle.current!.update(() => "after the resolution"));
    await act(async () => {
      saving = handle.current!.persist();
    });
    expect(calls[1]).toMatchObject({ draft: "after the resolution", base: 2 });
  });

  it("keeps, when the editor closes, edits typed after a conflict retained the proposal", async () => {
    const handle = createRef<Draft>();
    const { save, calls } = server();
    const { rerender } = render(
      <Registry>
        <Editor handle={handle} scope="page" save={save} autosave />
      </Registry>,
    );
    act(() => handle.current!.update(() => "proposal"));
    let saving!: Promise<void>;
    await act(async () => {
      saving = handle.current!.persist();
    });
    await act(async () => {
      const assertion = expect(saving).rejects.toThrow();
      calls[0].reject(retained("c1"));
      await assertion;
    });
    act(() => handle.current!.update(() => "typed after the conflict"));
    rerender(<Registry />);
    await act(() => new Promise((resolve) => setTimeout(resolve, 0)));
    // Nothing else could keep them: the server retains them with the conflict.
    expect(save).toHaveBeenLastCalledWith("typed after the conflict", 1);
  });

  it("saves again, once signed in, the drafts that the expired session refused", async () => {
    const expired = createRef<Draft>();
    const failed = createRef<Draft>();
    let session = false;
    const save = vi.fn(async () => {
      if (!session) throw new ApiError("Authentication required", 401);
      return 2;
    });
    const offline = vi.fn(async (): Promise<number> => {
      throw new Error("Offline");
    });
    render(
      <Registry>
        <Editor handle={expired} scope="page" save={save} autosave />
        <Editor handle={failed} scope="worktree" save={offline} />
      </Registry>,
    );
    for (const editor of [expired, failed]) {
      act(() => editor.current!.update(() => "typed before it ended"));
      await act(async () => {
        await expect(editor.current!.persist()).rejects.toThrow();
      });
    }
    session = true;
    await act(() => registry.current!.resume());
    expect(save).toHaveBeenLastCalledWith("typed before it ended", 1);
    expect(expired.current!.dirty).toBe(false);
    expect(offline).toHaveBeenCalledTimes(1);
    expect(failed.current!.dirty).toBe(true);
  });

  it("autosaves only the automatic drafts that navigation will close", async () => {
    const automatic = createRef<Draft>();
    const manual = createRef<Draft>();
    const branch = createRef<Draft>();
    const save = vi.fn(async () => 2);
    render(
      <Registry>
        <Editor handle={automatic} scope="page" save={save} autosave />
        <Editor handle={manual} scope="page" save={save} />
        <Editor handle={branch} scope="worktree" save={save} autosave />
      </Registry>,
    );
    act(() => automatic.current!.update(() => "inspector edit"));
    expect(registry.current!.requiresConfirmation("page")).toBe(false);
    act(() => {
      manual.current!.update(() => "documentation edit");
      branch.current!.update(() => "branch edit");
    });
    expect(registry.current!.requiresConfirmation("page")).toBe(true);

    await act(() => registry.current!.autosave("page"));
    expect(save.mock.calls).toEqual([["inspector edit", 1]]);
    expect(manual.current!.dirty).toBe(true);
    expect(branch.current!.dirty).toBe(true);
    await act(() => registry.current!.autosave());
    expect(save.mock.calls).toEqual([
      ["inspector edit", 1],
      ["branch edit", 1],
    ]);
    expect(manual.current!.dirty).toBe(true);
  });

  it("keeps a rejected autosave available to stay or discard before unmount", async () => {
    const automatic = createRef<Draft>();
    const save = vi.fn(async () => {
      throw new Error("Save failed");
    });
    const { unmount } = render(
      <Registry>
        <Editor handle={automatic} scope="page" save={save} autosave />
      </Registry>,
    );
    act(() => automatic.current!.update(() => "unsaved"));
    await act(async () => {
      await expect(registry.current!.autosave("page")).rejects.toThrow(
        "Save failed",
      );
    });
    expect(automatic.current!.draft).toBe("unsaved");
    expect(registry.current!.dirty("page")).toBe(true);
    act(() => registry.current!.discard("page"));
    unmount();
    expect(save).toHaveBeenCalledTimes(1);
  });

  it("reports a draft whose navigation save failed as rejected until it changes", async () => {
    const automatic = createRef<Draft>();
    const save = vi.fn(async () => {
      throw new Error("Save failed");
    });
    render(
      <Registry>
        <Editor handle={automatic} scope="page" save={save} autosave />
      </Registry>,
    );
    act(() => automatic.current!.update(() => "unsaved"));
    expect(automatic.current!.rejected()).toBe(false);
    await act(async () => {
      await expect(registry.current!.autosave("page")).rejects.toThrow(
        "Save failed",
      );
    });
    // A pause in typing must not resend it behind the navigation guard.
    expect(automatic.current!.rejected()).toBe(true);
    act(() => automatic.current!.update(() => "unsaved, then edited"));
    expect(automatic.current!.rejected()).toBe(false);
  });

  it("saves pending page and worktree drafts before continuing", async () => {
    const page = createRef<Draft>();
    const branch = createRef<Draft>();
    const save = vi.fn(async () => 2);
    render(
      <Registry>
        <Editor handle={page} scope="page" save={save} />
        <Editor handle={branch} scope="worktree" save={save} />
      </Registry>,
    );
    act(() => {
      page.current!.update(() => "page edit");
      branch.current!.update(() => "branch edit");
    });
    await act(() => registry.current!.persist());
    expect(save.mock.calls).toEqual([
      ["page edit", 1],
      ["branch edit", 1],
    ]);
    expect(registry.current!.dirty()).toBe(false);
  });

  it("stops before later drafts when a save conflicts", async () => {
    const page = createRef<Draft>();
    const branch = createRef<Draft>();
    const save = vi.fn(async () => {
      throw new Error("Conflict");
    });
    const later = vi.fn(async () => 2);
    render(
      <Registry>
        <Editor handle={page} scope="page" save={save} />
        <Editor handle={branch} scope="worktree" save={later} />
      </Registry>,
    );
    act(() => {
      page.current!.update(() => "page edit");
      branch.current!.update(() => "branch edit");
    });
    await act(async () => {
      await expect(registry.current!.persist()).rejects.toThrow("Conflict");
    });
    expect(later).not.toHaveBeenCalled();
    expect(registry.current!.dirty()).toBe(true);
  });

  it("reports unsaved drafts by scope", () => {
    const { save } = server();
    const page = createRef<Draft>();
    const branch = createRef<Draft>();
    render(
      <Registry>
        <Editor handle={page} scope="page" save={save} />
        <Editor handle={branch} scope="worktree" save={save} />
      </Registry>,
    );
    act(() => page.current!.update(() => "edited"));
    expect(registry.current!.dirty()).toBe(true);
    expect(registry.current!.dirty("page")).toBe(true);
    expect(registry.current!.dirty("worktree")).toBe(false);

    act(() => branch.current!.update(() => "edited"));
    expect(registry.current!.dirty("worktree")).toBe(true);
  });

  it("discards the drafts of one scope or of every scope", () => {
    const { save } = server();
    const page = createRef<Draft>();
    const branch = createRef<Draft>();
    render(
      <Registry>
        <Editor handle={page} scope="page" save={save} />
        <Editor handle={branch} scope="worktree" save={save} />
      </Registry>,
    );
    act(() => {
      page.current!.update(() => "page edit");
      branch.current!.update(() => "branch edit");
    });

    act(() => registry.current!.discard("page"));
    expect(page.current).toMatchObject({ draft: "v1", dirty: false });
    expect(branch.current).toMatchObject({ draft: "branch edit", dirty: true });
    expect(registry.current!.dirty("page")).toBe(false);
    expect(registry.current!.dirty()).toBe(true);

    act(() => registry.current!.discard());
    expect(branch.current).toMatchObject({ draft: "v1", dirty: false });
    expect(registry.current!.dirty()).toBe(false);
  });

  it("forgets a draft once it is saved", async () => {
    const save = vi.fn<Save>(async () => 2);
    const page = createRef<Draft>();
    render(
      <Registry>
        <Editor handle={page} scope="page" save={save} />
      </Registry>,
    );
    act(() => page.current!.update(() => "edited"));
    expect(registry.current!.dirty()).toBe(true);

    await act(() => page.current!.persist());
    expect(save).toHaveBeenCalledWith("edited", 1);
    expect(registry.current!.dirty()).toBe(false);
  });

  it("forgets a draft when its editor closes", () => {
    const { save } = server();
    const page = createRef<Draft>();
    const { rerender } = render(
      <Registry>
        <Editor handle={page} scope="page" save={save} />
      </Registry>,
    );
    act(() => page.current!.update(() => "edited"));
    expect(registry.current!.dirty()).toBe(true);

    rerender(<Registry />);
    expect(registry.current!.dirty()).toBe(false);
  });
});

describe("useIdleSave", () => {
  it("saves once edits pause, never while disabled", () => {
    vi.useFakeTimers();
    try {
      const save = vi.fn();
      const { rerender } = renderHook(
        ({ value, enabled }) => useIdleSave(value, enabled, save),
        { initialProps: { value: "a", enabled: true } },
      );
      act(() => vi.advanceTimersByTime(AUTOSAVE_DELAY - 1));
      rerender({ value: "ab", enabled: true });
      act(() => vi.advanceTimersByTime(AUTOSAVE_DELAY - 1));
      expect(save).not.toHaveBeenCalled();
      act(() => vi.advanceTimersByTime(1));
      expect(save).toHaveBeenCalledTimes(1);
      rerender({ value: "abc", enabled: false });
      act(() => vi.advanceTimersByTime(AUTOSAVE_DELAY * 2));
      expect(save).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });
});
