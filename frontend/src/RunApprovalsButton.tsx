import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { Bot } from "lucide-react";
import { moveMenuFocus } from "./ActionMenu";
import { useT } from "./i18n";
import { runApprovalUrl } from "./navigation";
import type { Workspace } from "./types";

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
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const requests = workspace.run_approvals;
  useEffect(() => {
    if (!open) return;
    menu.current?.querySelector<HTMLElement>('[role="menuitem"]')?.focus();
    const outside = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", outside);
    return () => document.removeEventListener("pointerdown", outside);
  }, [open]);
  if (!requests.length) return null;
  const close = () => {
    setOpen(false);
    trigger.current?.focus();
  };
  const label = t(
    requests.length === 1 ? "runApprovalsWaitingOne" : "runApprovalsWaiting",
  ).replace("{count}", String(requests.length));
  return (
    <div className="run-approvals" ref={root}>
      <button
        ref={trigger}
        className="run-approvals-button"
        title={label}
        aria-label={label}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls="run-approvals-menu"
        onClick={() => setOpen(!open)}
        onKeyDown={(event) => {
          if (event.key === "ArrowDown") {
            event.preventDefault();
            setOpen(true);
          }
        }}
      >
        <Bot size={16} aria-hidden="true" />
        <span>{requests.length}</span>
      </button>
      {open && (
        <div
          ref={menu}
          id="run-approvals-menu"
          className="run-approvals-menu"
          role="menu"
          aria-label={label}
          onKeyDown={(event) => {
            if (event.key === "Escape") {
              event.preventDefault();
              close();
            }
            if (event.key === "Tab") close();
            moveMenuFocus(event, [
              ...menu.current!.querySelectorAll<HTMLElement>(
                '[role="menuitem"]',
              ),
            ]);
          }}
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
                onClick={() => setOpen(false)}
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
