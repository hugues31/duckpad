import { useCallback, useEffect, useRef, useState } from "react";
import { api, send, withQuery } from "./api";
import GitBranchesTab from "./GitBranchesTab";
import GitCompareTab, { savedSelection, type Selection } from "./GitCompareTab";
import GitReviewTab from "./GitReviewTab";
import GitSyncTab from "./GitSyncTab";
import type { Repository } from "./gitTabs";
import { TabStatus } from "./gitTabs";
import type {
  Branch,
  HistoryPage,
  MergeReview,
  RemoteStatus,
} from "./gitTypes";
import { useT, type TranslationKey } from "./i18n";
import { Modal } from "./modals";
import { useResource } from "./useApiResource";

type Mode = "compare" | "branches" | "sync" | "review";

const TABS: Record<Mode, TranslationKey> = {
  compare: "compareVersions",
  branches: "branches",
  sync: "gitSynchronization",
  review: "mergeReview",
};

/** Load the branches and origin state, reporting failures to the tabs that show them. */
function useRepository(base: string, onChanged: () => Promise<void>) {
  const [state, setState] = useState<{
    branches: Branch[];
    remote: RemoteStatus | null;
  }>({ branches: [], remote: null });
  const [loading, setLoading] = useState(true);
  const [failure, setFailure] = useState<Repository["failure"]>(null);
  const controller = useRef<AbortController | null>(null);
  const load = useCallback(
    async function load(changed = false): Promise<void> {
      controller.current?.abort();
      const request = new AbortController();
      controller.current = request;
      setLoading(true);
      setFailure(null);
      try {
        if (changed) await onChanged();
        request.signal.throwIfAborted();
        const [branches, remote] = await Promise.all([
          api<Branch[]>(`${base}/branches`, { signal: request.signal }),
          api<RemoteStatus>(`${base}/remote`, { signal: request.signal }),
        ]);
        if (!request.signal.aborted) setState({ branches, remote });
      } catch (e) {
        if (!request.signal.aborted)
          setFailure({
            message: (e as Error).message,
            retry: () => void load(changed),
          });
      } finally {
        if (!request.signal.aborted) setLoading(false);
      }
    },
    [base, onChanged],
  );
  useEffect(() => {
    void load();
    return () => {
      controller.current?.abort();
    };
  }, [load]);
  return {
    repository: { ...state, loading, failure, reload: () => load() },
    setRemote: (remote: RemoteStatus) =>
      setState((old) => ({ ...old, remote })),
    /** Refresh the workspace and the repository after a Git change. */
    refresh: () => load(true),
  };
}

export default function GitWorkspace({
  worktree,
  role,
  mode = "compare",
  commit,
  reference,
  entity,
  onClose,
  onChanged,
  onOpen,
  onNewBranch,
}: {
  worktree: string;
  role: string;
  mode?: Mode;
  commit?: string;
  /** What `commit` is compared with: its parent by default. */
  reference?: string;
  entity?: string;
  onClose: () => void;
  onChanged: () => Promise<void>;
  onOpen: (id: string) => void;
  /** Close this dialog and open the branch creation dialog. */
  onNewBranch: () => void;
}) {
  const t = useT();
  const open = useRef(false);
  const base = `/worktrees/${worktree}/git`;
  const storageKey = `duckpad.git.${worktree}`;
  const canEdit = role === "admin" || role === "editor";
  const [tab, setTab] = useState<Mode>(mode);
  // Tabs stay mounted once shown, keeping their own state and errors.
  const [visited, setVisited] = useState<Mode[]>([mode]);
  const [selection, setSelection] = useState<Selection>(() =>
    commit
      ? { a: reference || `${commit}^`, b: commit }
      : savedSelection(storageKey),
  );
  const [ready, setReady] = useState(!commit || !!reference);
  const [review, setReview] = useState<MergeReview | null>(null);
  const automatic = useResource<MergeReview>(
    mode === "review" ? `${base}/review-origin` : null,
    (signal) =>
      api<MergeReview>(`${base}/review-origin`, { ...send({}), signal }),
  );
  const [accepted, setAccepted] = useState<MergeReview | null>(null);
  if (automatic.data && automatic.data !== accepted) {
    setAccepted(automatic.data);
    setReview(automatic.data);
  }
  const [version, setVersion] = useState(0);
  const { repository, setRemote, refresh } = useRepository(base, onChanged);

  useEffect(() => {
    open.current = true;
    return () => {
      open.current = false;
    };
  }, []);

  useEffect(() => {
    if (!commit || reference) return;
    const controller = new AbortController();
    const fallback = `${commit}^`;
    api<HistoryPage>(withQuery(`${base}/history`, { ref: commit, limit: 1 }), {
      signal: controller.signal,
    })
      .then((page) => {
        // A root commit has an empty-tree parent, and merge parents are supplied by Git.
        const parent = page.items[0]?.parents[0] || "empty";
        // Resolved once: a reference chosen meanwhile is kept.
        setSelection((current) =>
          current.a === fallback ? { a: parent, b: current.b } : current,
        );
      })
      .catch(() => {
        // The comparison reports an unusable parent itself.
      })
      .finally(() => {
        if (!controller.signal.aborted) setReady(true);
      });
    return () => controller.abort();
  }, [base, commit, reference]);

  const show = (value: Mode) => {
    setTab(value);
    setVisited((old) => (old.includes(value) ? old : [...old, value]));
  };
  const changed = async (remote?: RemoteStatus) => {
    if (remote) setRemote(remote);
    await refresh();
    setVersion((value) => value + 1);
  };
  const compare = (a: string, b: string) => {
    setSelection({ a, b });
    show("compare");
  };
  const openReview = (value: MergeReview) => {
    setReview(value);
    show("review");
  };
  /** Actions finishing after the dialog closed must not navigate or close another dialog. */
  const openWorktree = (id: string) => {
    if (!open.current) return false;
    onOpen(id);
    onClose();
    return true;
  };
  const panel = (value: Mode, content: React.ReactNode) =>
    visited.includes(value) && <div hidden={tab !== value}>{content}</div>;

  return (
    <Modal title={t("gitWorkspace")} onClose={onClose} wide>
      <div className="git-workspace">
        <nav className="git-tabs" aria-label={t("gitWorkspace")}>
          {(Object.keys(TABS) as Mode[]).map((value) => (
            <button
              key={value}
              className={tab === value ? "active" : ""}
              aria-pressed={tab === value}
              disabled={value === "review" && !review}
              onClick={() => show(value)}
            >
              {t(TABS[value])}
            </button>
          ))}
        </nav>
        <div className="git-content">
          {tab === "review" && !review && (
            <TabStatus
              error={automatic.error}
              pending={automatic.pending}
              onRetry={automatic.reload}
            />
          )}
          {panel(
            "compare",
            <GitCompareTab
              base={base}
              storageKey={storageKey}
              selection={selection}
              ready={ready}
              branches={repository.branches}
              entity={entity}
              version={version}
              onSelect={setSelection}
            />,
          )}
          {panel(
            "branches",
            <GitBranchesTab
              worktree={worktree}
              base={base}
              canEdit={canEdit}
              active={tab === "branches"}
              preferMain={mode === "branches" || mode === "review"}
              repository={repository}
              onCompare={compare}
              onReview={openReview}
              onChanged={changed}
              onOpenWorktree={openWorktree}
              onNewBranch={onNewBranch}
            />,
          )}
          {panel(
            "sync",
            <GitSyncTab
              base={base}
              role={role}
              storageKey={storageKey}
              repository={repository}
              onChanged={changed}
              onReview={openReview}
              onClose={onClose}
            />,
          )}
          {review &&
            panel(
              "review",
              <GitReviewTab
                key={review.id}
                review={review}
                canEdit={canEdit}
                storageKey={storageKey}
                onCancel={() => {
                  setReview(null);
                  show("branches");
                }}
                onChanged={changed}
                onOpenWorktree={openWorktree}
              />,
            )}
        </div>
      </div>
    </Modal>
  );
}
