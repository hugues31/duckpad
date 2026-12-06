import { Link } from "react-router";
import { Bot } from "lucide-react";
import { useT } from "./i18n";
import { runApprovalUrl } from "./navigation";
import type { Workspace } from "./types";
import { useMenuButton } from "./useMenuButton";

/**
 * The runs that agents ask for and that this account can approve. Shown in the
 * top bar only while a request is waiting, wherever the reviewer is.
 */
export default function RunApprovalsButton({
  workspace,
}: {
  workspace: Workspace;
}) {
  const t = useT();
  const { open, close, root, trigger, menu } = useMenuButton();
  const requests = workspace.run_approvals;
  if (!requests.length) return null;
  const label = t(
    requests.length === 1 ? "runApprovalsWaitingOne" : "runApprovalsWaiting",
  ).replace("{count}", String(requests.length));
  return (
    <div className="run-approvals" ref={root}>
      <button
        {...trigger}
        className="run-approvals-button"
        title={label}
        aria-label={label}
        aria-controls="run-approvals-menu"
      >
        <Bot size={16} aria-hidden="true" />
        <span>{requests.length}</span>
      </button>
      {open && (
        <div
          {...menu}
          id="run-approvals-menu"
          className="run-approvals-menu"
          aria-label={label}
        >
          <span className="run-approvals-label">{label}</span>
          {requests.map((request) => {
            const project = workspace.projects.find(
              (p) =>
                p.id ===
                workspace.worktrees.find((w) => w.id === request.worktree)
                  ?.project,
            );
            const environment = workspace.catalog.environment_details.find(
              (item) => item.id === request.environment,
            );
            return (
              <Link
                key={request.id}
                to={runApprovalUrl(request.id)}
                role="menuitem"
                tabIndex={-1}
                onClick={close}
              >
                <strong>
                  {project?.name} · {request.branch}
                </strong>
                <small>
                  {request.requester.username} ({request.requester.token_name})
                  {" · "}
                  <span
                    className="env-dot"
                    style={{ background: environment?.color }}
                  />{" "}
                  {environment?.label || request.environment}
                </small>
              </Link>
            );
          })}
        </div>
      )}
    </div>
  );
}
