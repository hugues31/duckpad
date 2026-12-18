import { useCallback, useLayoutEffect, useRef, useState } from "react";
import { ApiError, apiUnlessUnchanged, withQuery } from "./api";
import type { Run, Snapshot, Statuses } from "./types";
import { usePolling } from "./usePolling";

const POLL_INTERVAL = 1000;
const EMPTY_STATUSES: Statuses = { nodes: {}, active: null };

interface PolledStatuses {
  statuses: Statuses;
  /**
   * The entity tag of the statuses as the server sent them, so that a poll finding
   * them unchanged downloads nothing; null once they were changed here.
   */
  tag: string | null;
}
const EMPTY: PolledStatuses = { statuses: EMPTY_STATUSES, tag: null };

interface PolledSnapshot {
  snapshot: Snapshot;
  /** The entity tag the server sent with this snapshot, so that an unchanged poll downloads nothing. */
  tag: string | null;
}

function snapshotVersion(snapshot: Snapshot) {
  // revision hashes files. The server derives these other fields only from
  // those files, or from the release for built-in templates; avoid serializing
  // their potentially large contents each poll. Compare everything else by
  // default, including fields added to the API later.
  const {
    files,
    bundle,
    parsed_templates,
    parsed_nodes,
    node_names,
    builtin_templates,
    ...rest
  } = snapshot;
  return JSON.stringify(rest);
}

/** Keep the previous object when nothing changed, so dependents do not refetch. */
const unchanged = (old: Snapshot | null, value: Snapshot) =>
  old !== null && snapshotVersion(old) === snapshotVersion(value);

/**
 * The saved state of a working branch and the result statuses of an
 * environment, polled together every second while `enabled`.
 */
export function useWorktreeSnapshot(
  worktree: string,
  environment: string,
  {
    enabled,
    onUnavailable,
  }: {
    enabled: boolean;
    /** Called when the branch is denied or gone, for instance after access was revoked. */
    onUnavailable: () => Promise<unknown>;
  },
) {
  const [state, setState] = useState<PolledSnapshot | null>(null);
  const [polled, setPolled] = useState<PolledStatuses>(EMPTY);
  const statuses = polled.statuses;
  const [loadError, setLoadError] = useState("");
  // Another branch, or polling enabled again, starts from an empty state.
  const [source, setSource] = useState({ worktree, enabled });
  if (source.worktree !== worktree || source.enabled !== enabled) {
    setSource({ worktree, enabled });
    setLoadError("");
    setState(null);
    setPolled(EMPTY);
  }
  const current = useRef(worktree);
  const statusTag = useRef<string | null>(null);
  const snapshotTag = useRef<string | null>(null);
  // Incremented after every change, so reads started before it are discarded.
  const epoch = useRef(0);
  const unavailable = useRef(onUnavailable);
  useLayoutEffect(() => {
    current.current = worktree;
    unavailable.current = onUnavailable;
    statusTag.current = polled.tag;
    // A reset state drops its tag: a poll answered 304 would otherwise never fill it again.
    snapshotTag.current = state?.tag ?? null;
  });

  const load = useCallback(async (id: string, signal?: AbortSignal) => {
    const started = epoch.current;
    try {
      const read = await apiUnlessUnchanged<Snapshot>(
        `/worktrees/${id}`,
        id === current.current ? snapshotTag.current : null,
        { signal },
      );
      if (id !== current.current || started !== epoch.current) return;
      setLoadError("");
      // Null: the server still holds the snapshot of the tag sent.
      if (!read) return;
      setState((old) =>
        old && unchanged(old.snapshot, read.value)
          ? old.tag === read.tag
            ? old
            : { snapshot: old.snapshot, tag: read.tag }
          : { snapshot: read.value, tag: read.tag },
      );
    } catch (e) {
      if (id === current.current && !signal?.aborted)
        setLoadError((e as Error).message);
      throw e;
    }
  }, []);

  usePolling(
    useCallback(
      async (signal: AbortSignal) => {
        const started = epoch.current;
        const sent = statusTag.current;
        try {
          const [status] = await Promise.all([
            // Statuses need an environment; the snapshot is read without one.
            environment
              ? apiUnlessUnchanged<Statuses>(
                  withQuery(`/worktrees/${worktree}/status`, { environment }),
                  sent,
                  { signal },
                )
              : undefined,
            load(worktree, signal).catch(async (e) => {
              // Only a denied snapshot means project access was revoked. A status
              // request can return 404 while a deleted environment is refreshing.
              if (
                !signal.aborted &&
                e instanceof ApiError &&
                [403, 404].includes(e.status)
              ) {
                setState(null);
                setPolled(EMPTY);
                await unavailable.current();
              }
              throw e;
            }),
          ]);
          // Null: unchanged since the tag sent. Polls never overlap, and statuses
          // changed here since then bumped the epoch.
          if (!status || signal.aborted || started !== epoch.current) return;
          setPolled((old) =>
            old.statuses !== EMPTY_STATUSES &&
            JSON.stringify(old.statuses) === JSON.stringify(status.value)
              ? old.tag === status.tag
                ? old
                : { statuses: old.statuses, tag: status.tag }
              : { statuses: status.value, tag: status.tag },
          );
        } catch {
          // Keep polling: temporary failures pass, and revoked access can be restored.
        }
      },
      [worktree, environment, load],
    ),
    { interval: POLL_INTERVAL, enabled: enabled && !!worktree },
  );

  return {
    snapshot: state?.snapshot.worktree.id === worktree ? state.snapshot : null,
    statuses,
    /** Whether the branch's statuses were read, so "no results" is known. */
    statusesLoaded: statuses !== EMPTY_STATUSES,
    /** Why the latest read of the snapshot failed; cleared by the next success. */
    loadError,
    /** Reload the snapshot after a change, ignoring reads started before it. */
    refresh: useCallback(
      async (id = current.current) => {
        epoch.current++;
        await load(id);
      },
      [load],
    ),
    /** Show a run started or cancelled on the given branch as its active run. */
    setActive: useCallback((id: string, run: Run) => {
      if (id === current.current) {
        epoch.current++;
        setPolled((old) => ({
          statuses: { ...old.statuses, active: run },
          tag: null,
        }));
      }
    }, []),
  };
}
