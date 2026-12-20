import { useNavigate } from "react-router";
import { compareUrl } from "../comparisonRoute";
import HistoryPanel from "../HistoryPanel";
import { useShell } from "../shell";
import { useLoadedWorktree } from "../worktree";

export default function HistoryPage() {
  const { openModal } = useShell();
  const navigate = useNavigate();
  const { id, canEdit, environment, snapshot } = useLoadedWorktree();
  const branch = snapshot.worktree.branch;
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
      // A branch is compared with main, main with its previous version.
      onCompare={() =>
        void navigate(
          compareUrl(
            id,
            { from: branch === "main" ? null : "main", to: "HEAD" },
            environment,
          ),
        )
      }
      onBranches={() =>
        openModal({ kind: "git", worktree: id, mode: "branches" })
      }
    />
  );
}
