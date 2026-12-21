import { useNavigate } from "react-router";
import { api } from "../api";
import { compareUrl } from "../comparisonRoute";
import type { Branch } from "../gitTypes";
import HistoryPanel from "../HistoryPanel";
import { useShell } from "../shell";
import { useLoadedWorktree } from "../worktree";

export default function HistoryPage() {
  const { openModal } = useShell();
  const navigate = useNavigate();
  const { id, canEdit, environment, snapshot } = useLoadedWorktree();
  const branch = snapshot.worktree.branch;
  /** A branch shows what it changed since it left the branch it merges into. */
  const compare = async () => {
    let from: string | null = branch === "main" ? null : "main";
    try {
      const branches = await api<Branch[]>(`/worktrees/${id}/git/branches`);
      const row = branches.find((item) => item.worktree === id);
      if (row) from = row.base?.commit ?? null;
    } catch {
      // Without the branch list, a branch is compared with main.
    }
    void navigate(compareUrl(id, { from, to: "HEAD" }, environment));
  };
  return (
    <HistoryPanel
      readOnly={!canEdit}
      worktree={id}
      onDiff={(commit, entity) =>
        void navigate(
          compareUrl(id, { to: commit, change: entity }, environment),
        )
      }
      onRevision={(revision) =>
        openModal({ kind: "newBranch", worktree: id, revision })
      }
      // Main is compared with its previous version.
      onCompare={() => void compare()}
      onBranches={() =>
        openModal({ kind: "git", worktree: id, mode: "branches" })
      }
    />
  );
}
