import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useEffectEvent,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useLocation, useNavigate } from "react-router";
import {
  api,
  ApiError,
  confirmationRequired,
  refusedInputs,
  retainedConflict,
  send,
  withQuery,
} from "./api";
import { outputSource } from "./graph";
import type { RemoteStatus } from "./gitTypes";
import { useT } from "./i18n";
import { translatedError } from "./problems";
import { worktreeUrl } from "./navigation";
import {
  hasOutput,
  publishedDatasetUrl,
  usePublishedDatasetsVersion,
  type PublishedOutput,
} from "./publishedDatasets";
import type {
  PartitionContext,
  PartitionEntry,
  PartitionLaunchOptions,
  PartitionPage,
} from "./partitions";
import { useShell } from "./shell";
import { runOutcome } from "./runSummary";
import { toast } from "./toasts";
import type {
  Bundle,
  Diagnostic,
  Environment,
  Project,
  Run,
  Snapshot,
  Statuses,
} from "./types";
import { useApiResource } from "./useApiResource";
import { useRunFailure } from "./useRunFailure";
import { useWorktreeSnapshot } from "./useWorktreeSnapshot";
import { fill } from "./variables";
import { rememberChange, revertChange, type History } from "./worktreeHistory";

/** The working branch opened by the URL, with the actions that change it. */
export interface Worktree {
  partition: PartitionContext | null;
  partitionEntry: PartitionEntry | null;
  selectPartition: (entry: PartitionEntry | null) => void;
  /** Loaded for pipeline pages and partition settings; empty elsewhere. */
  id: string;
  assistantNode: string;
  assistantFile: string;
  setAssistantNode: (node: string) => void;
  setAssistantFile: (file: string) => void;
  environment: string;
  snapshot: Snapshot | null;
  statuses: Statuses;
  /** Whether statuses were read since the branch opened; before that, it has none. */
  statusesLoaded: boolean;
  /** Why the latest read of the snapshot failed. */
  loadError: string;
  canEdit: boolean;
  saving: boolean;
  /** A run is being started. */
  starting: boolean;
  /** Diagnostics revealed by the latest rejected run, scoped to this branch. */
  runDiagnostics: Diagnostic[];
  /** A run launched here that failed as a whole, with no node result to show its error. */
  runFailure: Run | null;
  dismissRunFailure(): void;
  /** The configured origin and sync status shared by the toolbar and Code tab. */
  gitRemote: { data: RemoteStatus | null; error: string; reload: () => void };
  /** The outputs of the project that people read in the catalog. */
  published: PublishedOutput[];
  /** Reload the snapshot after a change; a failed read is left to polling. */
  refresh: () => Promise<void>;
  /** Wait for saves already started by the canvas or an editor. */
  flush: () => Promise<void>;
  /** Save the open drafts, then wait for every save started so far. */
  settle: () => Promise<void>;
  /** Save a change applied to a copy of the bundle of `base`; it can be undone. */
  save: (base: Snapshot, change: (bundle: Bundle) => void) => Promise<Snapshot>;
  /**
   * Save a change of the canvas applied to the latest saved bundle; it can be undone.
   * Changes wait for each other: each one applies to the result of the previous one.
   */
  edit: (change: (bundle: Bundle) => void) => Promise<Snapshot>;
  /** Finish drafts, then commit against the current revision with undo support. */
  commit: <T extends Snapshot>(
    request: (base: Snapshot) => Promise<T>,
    options?: { conflict?: string },
  ) => Promise<T>;
  /**
   * Revert the latest change saved in this session, or the given one, by a
   * commit that keeps later independent edits. Resolves false if there is none.
   */
  undo: (change?: string) => Promise<boolean>;
  /** Revert the latest undo of this session; resolves false if there is none. */
  redo: () => Promise<boolean>;
  saveFiles: (
    files: Record<string, string>,
    base: Snapshot,
  ) => Promise<Snapshot>;
  /** Run the pipeline or a node, asking first when the environment requires it. */
  run: (node?: string, options?: PartitionLaunchOptions) => Promise<void>;
  /** Run after the user confirmed it for this environment. */
  runConfirmed: (
    environment: string,
    node?: string,
    options?: PartitionLaunchOptions,
  ) => Promise<void>;
  stop: () => Promise<void>;
  /** Reload what a Git operation may have changed. */
  gitChanged: () => Promise<void>;
}

const WorktreeContext = createContext<Worktree | null>(null);
const NO_OUTPUTS: PublishedOutput[] = [];

/** What this session saved last on a branch, and the revisions shown before it. */
interface Saved {
  snapshot: Snapshot;
  replaced: Set<string>;
}

/** Whether two diagnostics report the same unconnected input. */
export const sameInput = (a: Diagnostic, b: Diagnostic) =>
  a.code === b.code && a.node === b.node && a.port === b.port;

export function WorktreeProvider({
  worktree: id,
  children,
}: {
  worktree: string;
  children: ReactNode;
}) {
  const t = useT();
  const navigate = useNavigate();
  const [validation, setValidation] = useState<{
    worktree: string;
    diagnostics: Diagnostic[];
  }>({ worktree: id, diagnostics: [] });
  const {
    workspace,
    environment,
    refreshWorkspace,
    openModal,
    closeModal,
    drafts,
  } = useShell();
  const [assistantSelection, setAssistantSelection] = useState({
    worktree: id,
    node: "",
    file: "",
  });
  const setAssistantNode = useCallback(
    (node: string) =>
      setAssistantSelection((value) => ({
        worktree: id,
        node,
        file: value.worktree === id ? value.file : "",
      })),
    [id],
  );
  const setAssistantFile = useCallback(
    (file: string) =>
      setAssistantSelection((value) => ({
        worktree: id,
        file,
        node: value.worktree === id ? value.node : "",
      })),
    [id],
  );
  const [saves, setSaves] = useState(0);
  const pendingWrites = useRef(new Set<Promise<Snapshot>>());
  const pendingCommits = useRef(new Set<Promise<Snapshot>>());
  const commits = useRef<Promise<unknown>>(Promise.resolve());
  // Canvas changes in order; each waits for the answer to the previous one.
  const edits = useRef<Promise<unknown>>(Promise.resolve());
  // The latest save of this session on each branch, while the polled snapshot
  // may still show a revision it replaced.
  const ahead = useRef(new Map<string, Saved>());
  // The commits of the session's saves by working branch, which undo reverts.
  const histories = useRef(new Map<string, History>());
  // Undos and redos run one after another, each on the history the last one left.
  const reverts = useRef<Promise<unknown>>(Promise.resolve());
  const [starting, setStarting] = useState(false);
  const launching = useRef(false);
  const {
    snapshot,
    statuses,
    statusesLoaded,
    loadError,
    refresh: reload,
    setActive,
  } = useWorktreeSnapshot(id, environment, {
    enabled: true,
    onUnavailable: () => {
      closeModal();
      return refreshWorkspace();
    },
  });
  const publishedVersion = usePublishedDatasetsVersion();
  const { data: published } = useApiResource<PublishedOutput[]>(
    snapshot
      ? `/projects/${encodeURIComponent(snapshot.worktree.project)}/published-datasets`
      : null,
    { refresh: publishedVersion, keepDataOnError: true },
  );
  const {
    data: remote,
    error: remoteError,
    reload: reloadRemote,
  } = useApiResource<RemoteStatus>(
    snapshot && !snapshot.worktree.read_only
      ? `/worktrees/${id}/git/remote`
      : null,
    { refresh: snapshot?.commit },
  );
  const {
    runFailure,
    trackRun,
    finished: finishedRun,
  } = useRunFailure(id, environment, statuses.active);
  // Once connected, an input is only reported again by the next refused run.
  const unresolved = snapshot
    ? validation.diagnostics.filter((item) =>
        snapshot.diagnostics.some((current) => sameInput(current, item)),
      )
    : validation.diagnostics;
  if (unresolved.length !== validation.diagnostics.length)
    setValidation({ ...validation, diagnostics: unresolved });
  const manifest = snapshot?.partitions?.[environment]?.manifest?.id;
  const dimension = snapshot?.partitions?.[environment]?.dimension;
  const partitionScope = JSON.stringify([
    id,
    environment,
    dimension?.name,
    dimension?.type,
    dimension?.values,
  ]);
  const [selectedPartition, setSelectedPartition] = useState<{
    scope: string;
    manifest?: string;
    entry: PartitionEntry | null;
  }>({ scope: "", entry: null });
  const selected =
    selectedPartition.scope === partitionScope ? selectedPartition.entry : null;
  const remapped = useApiResource<PartitionPage>(
    selected?.key_hash && manifest && selectedPartition.manifest !== manifest
      ? withQuery(`/worktrees/${id}/partitions`, {
          environment,
          manifest,
          key_hash: selected.key_hash,
          limit: 1,
        })
      : null,
  );
  if (
    selected &&
    selectedPartition.manifest !== manifest &&
    remapped.data &&
    manifest &&
    remapped.data.manifest?.id === manifest
  ) {
    setSelectedPartition({
      scope: partitionScope,
      manifest,
      entry: remapped.data.entries[0] || null,
    });
  }
  const partitionEntry =
    selectedPartition.manifest === manifest || remapped.pending
      ? selected
      : remapped.data?.entries[0] || null;
  const partition = useMemo<PartitionContext | null>(
    () =>
      manifest
        ? {
            manifest:
              remapped.pending && selected
                ? selectedPartition.manifest!
                : manifest,
            ...(partitionEntry
              ? { partition_id: partitionEntry.partition_id }
              : { partition_mode: "all" as const }),
          }
        : null,
    [
      manifest,
      remapped.pending,
      selected,
      selectedPartition.manifest,
      partitionEntry,
    ],
  );
  const canEdit =
    !snapshot?.worktree.read_only &&
    (snapshot?.role === "admin" || snapshot?.role === "editor");
  const refresh = useCallback(
    (worktree?: string) => reload(worktree).catch(() => undefined),
    [reload],
  );
  // Stable, because the Git dialog reloads its repository when it changes.
  const gitChanged = useCallback(async () => {
    reloadRemote();
    await refreshWorkspace();
    await refresh();
  }, [refreshWorkspace, refresh, reloadRemote]);

  // The snapshot shown last, which queued canvas changes read when their turn comes.
  const rendered = useRef(snapshot);
  useLayoutEffect(() => {
    rendered.current = snapshot;
    const saved = snapshot && ahead.current.get(snapshot.worktree.id);
    // The poll shows that save now, or a later change made elsewhere.
    if (saved && !saved.replaced.has(snapshot.revision))
      ahead.current.delete(snapshot.worktree.id);
  }, [snapshot]);
  // A conflict no longer listed was resolved, in this tab or elsewhere.
  const listed = useRef<{ worktree: string; conflicts: string[] } | null>(null);
  const resolved = useEffectEvent((conflict: string) =>
    drafts.resolved(conflict),
  );
  useEffect(() => {
    if (!snapshot) return;
    const previous = listed.current;
    const conflicts = snapshot.conflicts.map((conflict) => conflict.id);
    listed.current = { worktree: snapshot.worktree.id, conflicts };
    if (previous?.worktree !== snapshot.worktree.id) return;
    for (const conflict of previous.conflicts)
      if (!conflicts.includes(conflict)) resolved(conflict);
  }, [snapshot]);

  const value = useMemo<Worktree>(() => {
    /** Record a save's result as the latest state of its branch. */
    function advance(worktree: string, result: Snapshot, shown?: string) {
      const previous = ahead.current.get(worktree);
      const replaced = new Set(previous?.replaced);
      if (previous) replaced.add(previous.snapshot.revision);
      if (shown) replaced.add(shown);
      // Content digests repeat when a change is undone.
      replaced.delete(result.revision);
      ahead.current.set(worktree, { snapshot: result, replaced });
    }

    /**
     * The latest saved state of a branch: the poll's, unless a save of this
     * session is newer. A branch no longer shown is read again.
     */
    async function latest(worktree: string) {
      const shown = rendered.current;
      if (shown?.worktree.id !== worktree)
        return api<Snapshot>(`/worktrees/${worktree}`);
      const saved = ahead.current.get(worktree);
      return saved?.replaced.has(shown.revision) ? saved.snapshot : shown;
    }

    /**
     * Send a change: `answer` settles with the reply of the server, `saved` once
     * the snapshot was read again.
     */
    function begin<T extends Snapshot>(
      worktree: string,
      request: () => Promise<T>,
    ) {
      // Whatever the page shows now precedes the result.
      const shown =
        rendered.current?.worktree.id === worktree
          ? rendered.current.revision
          : undefined;
      setSaves((count) => count + 1);
      const answer = Promise.resolve()
        .then(request)
        .then((result) => {
          advance(worktree, result, shown);
          return result;
        });
      const saved = answer.finally(async () => {
        // Show the saved revision, or the one that rejected the change.
        await refresh(worktree);
        pendingWrites.current.delete(saved);
        setSaves((count) => count - 1);
      });
      pendingWrites.current.add(saved);
      return { answer, saved };
    }

    async function write<T extends Snapshot>(
      worktree: string,
      request: () => Promise<T>,
    ) {
      if (!canEdit) throw new Error(t("readerNotice"));
      return begin(worktree, request).saved;
    }

    const putNow = async (
      base: Snapshot,
      change: { bundle: Bundle } | { files: Record<string, string> },
    ) =>
      remember(
        base.worktree.id,
        await api<Snapshot>(
          `/worktrees/${base.worktree.id}`,
          send({ revision: base.revision, ...change }, "PUT"),
        ),
      );

    const put = (
      base: Snapshot,
      change: { bundle: Bundle } | { files: Record<string, string> },
    ) => write(base.worktree.id, () => putNow(base, change));

    async function edit(change: (bundle: Bundle) => void) {
      if (!canEdit) throw new Error(t("readerNotice"));
      const previous = edits.current;
      const { answer, saved } = begin(id, async () => {
        await previous;
        // The snapshot of the caller's render may not show the previous change
        // yet, and the user may have opened another branch since.
        const base = await latest(id);
        const bundle = structuredClone(base.bundle!);
        change(bundle);
        return putNow(base, { bundle });
      });
      // The next change waits for this answer, not for the refresh after it.
      edits.current = answer.catch(() => undefined);
      return saved;
    }

    const history = (worktree: string) => {
      let entry = histories.current.get(worktree);
      if (!entry)
        histories.current.set(worktree, (entry = { undo: [], redo: [] }));
      return entry;
    };

    function remember<T extends Snapshot>(worktree: string, result: T): T {
      if (result.change) {
        const entry = history(worktree);
        rememberChange(entry, result.change);
      }
      return result;
    }

    function commit<T extends Snapshot>(
      request: (base: Snapshot) => Promise<T>,
      { conflict }: { conflict?: string } = {},
    ) {
      // Track preparation too: navigation and runs must wait even before the POST.
      setSaves((count) => count + 1);
      const pending = commits.current
        .catch(() => undefined)
        .then(async () => {
          await flushWrites();
          // A resolution already contains the retained proposal. Retrying its
          // rejected editor draft would create another conflict before resolving it.
          if (!conflict) await persistDrafts();
          await flushWrites();
          return write(id, async () => {
            const base = await api<Snapshot>(`/worktrees/${id}`);
            // The drafts that the conflict held are released once the poll
            // shows the resolution, so they can tell which version it kept.
            return remember(id, await request(base));
          });
        })
        .finally(() => {
          pendingCommits.current.delete(pending);
          setSaves((count) => count - 1);
        });
      commits.current = pending;
      pendingCommits.current.add(pending);
      return pending;
    }

    async function revertNow(direction: keyof History, change?: string) {
      if (!canEdit) return false;
      // Pending edits are saved first, so they are the latest change.
      await settle();
      return revertChange(
        history(id),
        direction,
        (commit) =>
          write(id, () =>
            api<Snapshot>(`/worktrees/${id}/revert`, send({ commit })),
          ),
        change,
      );
    }

    function revert(direction: keyof History, change?: string) {
      const next = reverts.current
        .catch(() => undefined)
        .then(() => revertNow(direction, change));
      reverts.current = next;
      return next;
    }

    async function flushWrites() {
      while (pendingWrites.current.size)
        await Promise.all([...pendingWrites.current]);
    }

    async function flush() {
      while (pendingWrites.current.size || pendingCommits.current.size)
        await Promise.all([
          ...pendingWrites.current,
          ...pendingCommits.current,
        ]);
    }

    /** Save the open drafts; one that a retained conflict holds waits for its resolution. */
    async function persistDrafts() {
      try {
        await drafts.persist();
      } catch (error) {
        throw retainedConflict(error)
          ? new ApiError(
              t("resolveConflictFirst"),
              409,
              (error as ApiError).detail,
            )
          : error;
      }
    }

    async function settle() {
      // Observe failures from saves already in flight before persisting drafts.
      await flush();
      await persistDrafts();
      await flush();
    }

    async function launch(
      environment: string,
      node?: string,
      confirmed = false,
      options?: PartitionLaunchOptions,
    ) {
      if (launching.current) return;
      launching.current = true;
      setStarting(true);
      trackRun(null);
      try {
        await settle();
        const run = await api<Run>(
          `/worktrees/${id}/runs`,
          send({
            environment,
            node,
            entry_point: "ui",
            confirmed,
            // Valid results are kept; the requested node always runs.
            reuse: true,
            ...options,
          }),
        ).catch((error: unknown) => {
          // Refusals such as an active run or disabled Python are told in the interface language.
          throw translatedError(t, error);
        });
        setActive(id, run);
        trackRun(run);
        setValidation({ worktree: id, diagnostics: [] });
      } catch (error) {
        const missing = refusedInputs(error);
        if (missing.length) {
          // The banner now shows these inputs; select the first node to connect.
          setValidation({ worktree: id, diagnostics: missing });
          void navigate(
            worktreeUrl(id, "flow", environment, { node: missing[0].node! }),
          );
        }
        throw error;
      } finally {
        launching.current = false;
        setStarting(false);
      }
    }

    const confirmRun = (
      settings: Environment,
      node?: string,
      options?: PartitionLaunchOptions,
    ) =>
      openModal({
        kind: "runConfirmation",
        options,
        worktree: id,
        environment: settings,
        node,
      });

    return {
      partition,
      partitionEntry,
      selectPartition: (entry) =>
        setSelectedPartition({ scope: partitionScope, manifest, entry }),
      id,
      assistantNode:
        assistantSelection.worktree === id ? assistantSelection.node : "",
      assistantFile:
        assistantSelection.worktree === id ? assistantSelection.file : "",
      setAssistantNode,
      setAssistantFile,
      environment,
      snapshot,
      statuses,
      statusesLoaded,
      loadError,
      runDiagnostics: validation.worktree === id ? validation.diagnostics : [],
      runFailure,
      dismissRunFailure: () => trackRun(null),
      published: published ?? NO_OUTPUTS,
      canEdit,
      saving: saves > 0,
      starting,
      gitRemote: { data: remote, error: remoteError, reload: reloadRemote },
      refresh: () => refresh(),
      flush,
      settle,
      commit,
      save: async (base, change) => {
        const bundle = structuredClone(base.bundle!);
        change(bundle);
        return put(base, { bundle });
      },
      edit,
      saveFiles: (files, base) => put(base, { files }),
      undo: (change) => revert("undo", change),
      redo: () => revert("redo"),
      run: async (node, options) => {
        if (node && !options && partitionEntry)
          options = {
            partitions: {
              mode: "selected",
              keys: [
                {
                  type: partitionEntry.key.type,
                  value: partitionEntry.key.value,
                },
              ],
            },
          };
        if (!canEdit || starting) return;
        const settings = workspace?.catalog.environment_details.find(
          (item) => item.id === environment,
        );
        if (settings?.confirm_before_run)
          return confirmRun(settings, node, options);
        try {
          await launch(environment, node, false, options);
        } catch (e) {
          const required = confirmationRequired(e)?.[0];
          if (required) confirmRun(required, node, options);
          else if (!refusedInputs(e).length) toast.error(e);
        }
      },
      runConfirmed: (environment, node, options) =>
        launch(environment, node, true, options),
      stop: async () => {
        if (!statuses.active) return;
        try {
          const run = await api<Run>(
            `/runs/${statuses.active.id}/cancel`,
            send({}),
          );
          setActive(id, run);
        } catch (e) {
          toast.error(e);
        }
      },
      gitChanged,
    };
  }, [
    canEdit,
    t,
    refresh,
    drafts,
    id,
    environment,
    navigate,
    setActive,
    workspace,
    starting,
    openModal,
    partitionEntry,
    partitionScope,
    manifest,
    assistantSelection,
    setAssistantNode,
    setAssistantFile,
    snapshot,
    statuses,
    statusesLoaded,
    loadError,
    validation,
    runFailure,
    trackRun,
    published,
    saves,
    remote,
    remoteError,
    reloadRemote,
    gitChanged,
    partition,
  ]);
  useLostOutputWarning(snapshot, published ?? NO_OUTPUTS, workspace?.projects);
  // A run launched here says once how it ended, wherever the user went meanwhile.
  const reported = useRef("");
  const runEverything = value?.run;
  const { pathname } = useLocation();
  const onFlow = pathname === worktreeUrl(id, "flow");
  useEffect(() => {
    if (!finishedRun || reported.current === finishedRun.id) return;
    reported.current = finishedRun.id;
    const outcome = runOutcome(finishedRun, t);
    // The flow shows the error of a run that failed as a whole in its own notice.
    if (!outcome || (onFlow && runFailure?.id === finishedRun.id)) return;
    const { tone, message, description, failedNode, kept } = outcome;
    const action =
      kept && runEverything
        ? {
            label: t("runEverything"),
            run: () => void runEverything(undefined, { reuse: false }),
          }
        : failedNode
          ? {
              label: t("showNode"),
              run: () =>
                void navigate(
                  worktreeUrl(
                    finishedRun.worktree,
                    "flow",
                    finishedRun.environment,
                    { node: failedNode },
                  ),
                ),
            }
          : undefined;
    // Each outcome replaces the previous one: runs started in a row do not pile up.
    toast[tone](message, { description, action, key: "run" });
  }, [finishedRun, runFailure, runEverything, onFlow, navigate, t]);
  return (
    <WorktreeContext.Provider value={value}>
      {children}
    </WorktreeContext.Provider>
  );
}

/**
 * Warn when a published output disappears from the branch on screen: its node
 * was deleted, or its code renames or removes the output.
 */
function useLostOutputWarning(
  snapshot: Snapshot | null,
  published: PublishedOutput[],
  projects: Project[] | undefined,
) {
  const t = useT();
  const navigate = useNavigate();
  const seen = useRef<{ worktree: string; outputs: Set<string> }>({
    worktree: "",
    outputs: new Set(),
  });
  useEffect(() => {
    if (!snapshot) return;
    const { id, project } = snapshot.worktree;
    if (seen.current.worktree !== id)
      seen.current = { worktree: id, outputs: new Set() };
    const { outputs } = seen.current;
    const main = projects?.find((item) => item.id === project)?.main === id;
    for (const { id: dataset, name, node, port } of published) {
      const present = hasOutput(snapshot, node, port);
      if (present) outputs.add(dataset);
      // Unreadable code says nothing yet: the next version of the files will.
      else if (present === false && outputs.delete(dataset))
        toast.warning(fill(t("publishedOutputLost"), { name }), {
          description: t(
            main ? "publishedOutputLostMain" : "publishedOutputLostBranch",
          ),
          key: `published:${dataset}`,
          action: {
            label: t("openInCatalog"),
            run: () => void navigate(publishedDatasetUrl(dataset)),
          },
        });
    }
  }, [snapshot, published, projects, t, navigate]);
}

export function useWorktree() {
  const worktree = useContext(WorktreeContext);
  if (!worktree) throw new Error("useWorktree is only available inside App");
  return worktree;
}

/** The working branch of a pipeline tab, which renders once it is loaded. */
export function useLoadedWorktree() {
  const worktree = useWorktree();
  const { snapshot } = worktree;
  if (!snapshot) throw new Error("The working branch is not loaded");
  return { ...worktree, snapshot };
}

export const useOptionalWorktree = () => useContext(WorktreeContext);

export function usePartitionQuery(node: string, port = "result") {
  const worktree = useOptionalWorktree();
  const source = worktree?.snapshot?.bundle
    ? outputSource(worktree.snapshot.bundle, node, port)
    : { node, port };
  return worktree?.snapshot?.partitions?.[worktree.environment]?.nodes[
    source.node
  ]?.partitioned
    ? { ...worktree.partition }
    : {};
}
