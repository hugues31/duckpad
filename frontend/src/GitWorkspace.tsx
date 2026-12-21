import { CloudUpload, GitBranch } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import GitBranchesTab from "./GitBranchesTab";
import GitSyncTab from "./GitSyncTab";
import type { Repository } from "./gitTabs";
import type { Branch, MergeReview, RemoteStatus } from "./gitTypes";
import { listedBranches } from "./branchStatus";
import { useT, type TranslationKey } from "./i18n";
import { Modal } from "./modals";

type Mode = "branches" | "sync";

const TABS: Record<Mode, TranslationKey> = {
  branches: "branches",
  sync: "gitSynchronization",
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
  mode = "branches",
  onClose,
  onChanged,
  onOpen,
  onNewBranch,
  onCompare,
  onReview,
  onPublish,
}: {
  worktree: string;
  role: string;
  mode?: Mode;
  onClose: () => void;
  onChanged: () => Promise<void>;
  onOpen: (id: string) => void;
  /** Close this dialog and open the branch creation dialog, from the latest version of `from`. */
  onNewBranch: (from?: string) => void;
  /** Show the comparison of two versions on the flow. */
  onCompare: (from: string, to: string) => void;
  /** Show a proposed merge on the flow, to review and apply it there. */
  onReview: (review: MergeReview) => void;
  /** Show on the flow what a push sends to origin, to push it from there. */
  onPublish: (remote: RemoteStatus) => void;
}) {
  const t = useT();
  const open = useRef(false);
  const base = `/worktrees/${worktree}/git`;
  const canEdit = role === "admin" || role === "editor";
  const [tab, setTab] = useState<Mode>(mode);
  // Tabs stay mounted once shown, keeping their own state and errors.
  const [visited, setVisited] = useState<Mode[]>([mode]);
  const { repository, setRemote, refresh } = useRepository(base, onChanged);

  useEffect(() => {
    open.current = true;
    return () => {
      open.current = false;
    };
  }, []);

  const show = (value: Mode) => {
    setTab(value);
    setVisited((old) => (old.includes(value) ? old : [...old, value]));
  };
  const changed = async (remote?: RemoteStatus) => {
    if (remote) setRemote(remote);
    await refresh();
  };
  /** Actions finishing after the dialog closed must not navigate or close another dialog. */
  const leave = (action: () => void) => {
    if (!open.current) return false;
    action();
    onClose();
    return true;
  };
  const panel = (value: Mode, content: React.ReactNode) =>
    visited.includes(value) && <div hidden={tab !== value}>{content}</div>;
  const { remote } = repository;
  // What each tab holds, beside its name: branches, and versions to push.
  const counters: Record<Mode, string | null> = {
    branches: repository.branches.length
      ? String(listedBranches(repository.branches).local.length)
      : null,
    sync:
      remote?.ahead && ["ahead", "diverged"].includes(remote.state)
        ? t("toPushCount").replace("{count}", String(remote.ahead))
        : null,
  };
  const icons = { branches: GitBranch, sync: CloudUpload };

  return (
    <Modal title={t("branchesAndSync")} onClose={onClose} wide>
      <div className="git-workspace">
        <nav className="tabs git-tabs" aria-label={t("branchesAndSync")}>
          {(Object.keys(TABS) as Mode[]).map((value) => {
            const Icon = icons[value];
            return (
              <button
                type="button"
                key={value}
                className={tab === value ? "active" : ""}
                aria-pressed={tab === value}
                onClick={() => show(value)}
              >
                <Icon size={14} aria-hidden="true" />
                {t(TABS[value])}
                {counters[value] && (
                  <span className="git-tab-counter" aria-hidden="true">
                    {counters[value]}
                  </span>
                )}
              </button>
            );
          })}
        </nav>
        <div className="git-content">
          {panel(
            "branches",
            <GitBranchesTab
              worktree={worktree}
              base={base}
              canEdit={canEdit}
              active={tab === "branches"}
              repository={repository}
              onCompare={(from, to) => leave(() => onCompare(from, to))}
              onReview={(review) => leave(() => onReview(review))}
              onChanged={changed}
              onOpenWorktree={(id) => leave(() => onOpen(id))}
              onNewBranch={onNewBranch}
            />,
          )}
          {panel(
            "sync",
            <GitSyncTab
              base={base}
              role={role}
              repository={repository}
              onChanged={changed}
              onReview={(review) => leave(() => onReview(review))}
              onPublish={(fresh) => leave(() => onPublish(fresh))}
              onClose={onClose}
            />,
          )}
        </div>
      </div>
    </Modal>
  );
}
