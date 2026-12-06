import { Link, useParams } from "react-router";
import {
  AlertCircle,
  ArrowRight,
  Check,
  GitBranch,
  GitCompareArrows,
  X,
} from "lucide-react";
import { api, send } from "../api";
import { useT, type TranslationKey } from "../i18n";
import { worktreeUrl } from "../navigation";
import RunEffects from "../RunEffects";
import RunRequester from "../RunRequester";
import { useShell, useWorkspace } from "../shell";
import type { RunApproval } from "../types";
import { useApiResource } from "../useApiResource";
import { useAsyncAction } from "../useAsyncAction";
import { PageLoading } from "./PageStates";

const STATUS_LABELS: Record<RunApproval["status"], TranslationKey> = {
  pending: "runApprovalPending",
  approved: "runApprovalApproved",
  declined: "runApprovalDeclined",
  launched: "runApprovalLaunched",
  used: "runApprovalUsed",
  expired: "runApprovalExpired",
};
/** What happened to an answered request, with `{reviewer}` and `{time}`. */
const OUTCOMES: Record<
  Exclude<RunApproval["status"], "pending">,
  TranslationKey
> = {
  approved: "runApprovalApprovedHint",
  declined: "runApprovalDeclinedHint",
  launched: "runApprovalLaunchedHint",
  used: "runApprovalUsedHint",
  expired: "runApprovalExpiredHint",
};
const BADGES: Record<RunApproval["status"], string> = {
  pending: "running",
  approved: "success",
  declined: "neutral",
  launched: "success",
  used: "neutral",
  expired: "stale",
};
const REFRESH = 3000;

/**
 * An agent's run request, opened from the link the agent gives or from the top
 * bar: an editor of the branch checks what would run, then approves or declines.
 */
export default function RunApprovalPage() {
  const t = useT();
  const { approvalId = "" } = useParams();
  const workspace = useWorkspace();
  const { openModal, refreshWorkspace } = useShell();
  const path = `/run-approvals/${encodeURIComponent(approvalId)}`;
  // The agent launches an approved request on its own: follow it until it is over.
  const resource = useApiResource<RunApproval>(path, {
    interval: REFRESH,
    nextInterval: (value) =>
      value.status === "pending" || value.status === "approved"
        ? REFRESH
        : false,
    keepDataOnError: false,
  });
  const action = useAsyncAction();
  const request = resource.data;
  if (!request)
    return resource.error ? (
      <main className="empty-state" tabIndex={-1}>
        <AlertCircle size={32} />
        <h1>{t("runApprovalMissing")}</h1>
        <p>{t("runApprovalMissingHint")}</p>
        <Link className="button primary" to="/projects">
          {t("backToProjects")}
        </Link>
      </main>
    ) : (
      <PageLoading />
    );
  const { plan, status } = request;
  const worktree = workspace.worktrees.find((w) => w.id === request.worktree);
  const project = workspace.projects.find((p) => p.id === worktree?.project);
  // A working branch is reviewed against the project's main branch, and a
  // request on the main branch itself against the previous commit.
  const main = workspace.worktrees.find(
    (w) => w.id === project?.main && w.id !== request.worktree,
  );
  const environment = workspace.catalog.environment_details.find(
    (item) => item.id === plan.environment,
  );
  const time = (value: number) => new Date(value * 1000).toLocaleString();
  const decide = (approve: boolean) =>
    void action.run(async () => {
      await api(`${path}/decision`, send({ approve }));
      resource.reload();
      await refreshWorkspace();
    });
  return (
    <main className="full-panel run-approval" tabIndex={-1}>
      <div className="page-heading">
        <div>
          <span className="eyebrow">{t("runApproval")}</span>
          <h1>{t("runApprovalHeading")}</h1>
          {status === "pending" && <p>{t("runApprovalIntro")}</p>}
        </div>
        <span className={`badge ${BADGES[status]}`}>
          {t(STATUS_LABELS[status])}
        </span>
      </div>
      <div className="run-approval-layout">
        <section className="settings-card" aria-label={t("runApprovalRequest")}>
          <dl className="run-approval-facts">
            <div>
              <dt>{t("runRequester")}</dt>
              <dd>
                <strong>
                  <RunRequester requester={request.requester} />
                </strong>
                <small>
                  {t("runApprovalCredential")}: {request.requester.token_name}
                </small>
              </dd>
            </div>
            <div>
              <dt>{t("project")}</dt>
              <dd>
                <strong>{project?.name}</strong>
              </dd>
            </div>
            <div>
              <dt>{t("branch")}</dt>
              <dd>
                <strong>
                  <GitBranch size={13} aria-hidden="true" /> {request.branch}
                </strong>
                <small>
                  {t("commit")} <code>{request.commit.slice(0, 8)}</code>
                </small>
              </dd>
            </div>
            <div>
              <dt>{t("environment")}</dt>
              <dd>
                <strong>
                  <span
                    className="env-dot"
                    style={{ background: environment?.color }}
                  />{" "}
                  {environment?.label || plan.environment}
                </strong>
                {plan.confirm_before_run && (
                  <small>{t("runApprovalConfirmedEnvironment")}</small>
                )}
              </dd>
            </div>
            <div>
              <dt>{t("assistantRunScope")}</dt>
              <dd>
                <strong>{plan.node || t("assistantEntireFlow")}</strong>
                <small>
                  {t("assistantRunNodes").replace(
                    "{count}",
                    String(plan.node_count),
                  )}
                </small>
              </dd>
            </div>
          </dl>
          <div className="run-approval-effects">
            <RunEffects plan={plan} />
          </div>
        </section>
        <aside className="settings-card run-approval-decision">
          {status === "pending" ? (
            <>
              <h2>{t("runApprovalDecide")}</h2>
              <p>{t("runApprovalDecideHint")}</p>
              <div className="run-approval-links">
                <button
                  type="button"
                  className="button secondary"
                  onClick={() =>
                    openModal({
                      kind: "git",
                      worktree: request.worktree,
                      mode: "compare",
                      commit: request.commit,
                      reference: main?.branch,
                    })
                  }
                >
                  <GitCompareArrows size={15} aria-hidden="true" />{" "}
                  {t("runApprovalChanges")}
                </button>
                <Link
                  className="button secondary"
                  to={worktreeUrl(request.worktree, "flow", plan.environment)}
                >
                  {t("runApprovalOpenBranch")}
                </Link>
              </div>
              {request.moved && (
                <p className="notice error" role="alert">
                  {t("runApprovalMoved")}
                </p>
              )}
              {action.error && (
                <p className="notice error" role="alert">
                  {action.error}
                </p>
              )}
              <div className="run-approval-actions">
                <button
                  type="button"
                  className="button primary"
                  disabled={action.pending || request.moved}
                  onClick={() => decide(true)}
                >
                  <Check size={16} aria-hidden="true" />{" "}
                  {t("runApprovalApprove")}
                </button>
                <button
                  type="button"
                  className="button secondary"
                  disabled={action.pending}
                  onClick={() => decide(false)}
                >
                  <X size={16} aria-hidden="true" /> {t("assistantDeclineRun")}
                </button>
              </div>
              <p className="muted">
                {t("runApprovalDecideBefore").replace(
                  "{time}",
                  time(request.expires),
                )}
              </p>
            </>
          ) : (
            <>
              <h2>{t(STATUS_LABELS[status])}</h2>
              <p role="status">
                {t(OUTCOMES[status])
                  .replace("{reviewer}", request.reviewer?.username || "")
                  .replace("{time}", time(request.expires))}
              </p>
              {request.decided && (
                <p className="muted">{time(request.decided)}</p>
              )}
              {request.run && (
                <Link
                  className="button secondary"
                  to={worktreeUrl(
                    request.worktree,
                    "history",
                    plan.environment,
                    { run: request.run },
                  )}
                >
                  {t("goToRun")} <ArrowRight size={15} aria-hidden="true" />
                </Link>
              )}
            </>
          )}
        </aside>
      </div>
    </main>
  );
}
