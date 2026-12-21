import { ArrowRight, ArrowUpFromLine, Check, X } from "lucide-react";
import { useState } from "react";
import { useNavigate } from "react-router";
import { api, send } from "./api";
import { canPushRemote } from "./branchStatus";
import { publishUrl } from "./comparisonRoute";
import type { RemoteStatus } from "./gitTypes";
import { countLabel, useT, useTranslateValue } from "./i18n";
import { toast } from "./toasts";
import { useAsyncAction } from "./useAsyncAction";
import { useApiResource } from "./useApiResource";
import { useGitNetwork } from "./useGitNetwork";

/**
 * The comparison bar that pushes what the flow shows: the versions of the
 * branch from the fetched origin version (`from`, "empty" for a first push) to
 * `to`. Saves made since, or a new fetch, make it review the push again.
 */
export function usePublish({
  worktree,
  branch,
  from,
  to,
  environment,
  enabled,
  onExit,
  onPushed,
}: {
  worktree: string;
  branch: string;
  from: string | null;
  to: string;
  environment?: string;
  enabled: boolean;
  onExit: () => void;
  onPushed: () => Promise<void>;
}) {
  const t = useT();
  const translateValue = useTranslateValue();
  const navigate = useNavigate();
  const base = `/worktrees/${worktree}/git`;
  const action = useAsyncAction();
  const { network, keyLink, dialog } = useGitNetwork(base, action.run);
  const remote = useApiResource<RemoteStatus>(
    enabled ? `${base}/remote` : null,
  );
  const [recreate, setRecreate] = useState(false);
  const [done, setDone] = useState(false);
  const status = remote.data;
  const remoteHead = from && from !== "empty" ? from : null;
  const target = `origin/${status?.remote_branch || branch}`;
  // Saves or a fetch since the review moved a side: the flow no longer shows what would be sent.
  const stale =
    !!status &&
    !done &&
    (status.local_head !== to || status.remote_head !== remoteHead);
  const push = () =>
    status &&
    network(async () => {
      const fresh = await api<RemoteStatus>(
        `${base}/push`,
        send({
          config_revision: status.config_revision,
          local_head: to,
          remote_head: remoteHead,
          recreate,
        }),
      );
      remote.setData(fresh);
      setDone(true);
      toast.success(
        t("pushDone").replace("{branch}", branch).replace("{target}", target),
        { key: "history" },
      );
      await onPushed();
    });
  const reviewAgain = () =>
    status &&
    void navigate(
      publishUrl(
        worktree,
        { from: status.remote_head, to: status.local_head },
        environment,
      ),
      { replace: true },
    );
  const pushable = !!status && canPushRemote(status);
  const hint = stale
    ? t("pushStale")
    : status && !pushable
      ? status.state === "up_to_date"
        ? t("nothingToPush")
        : translateValue("recovery_" + status.state)
      : status?.state === "new_remote_branch"
        ? t("pushFirst").replace("{target}", target)
        : status?.ahead
          ? countLabel(t, status.ahead, "versionCountOne", "versionCountMany")
          : "";
  const bar = (
    <>
      <span className="comparison-bar-title">
        <ArrowUpFromLine size={16} aria-hidden="true" />
        {t("pushTitle")}
      </span>
      <span className="comparison-branches">
        <span className="branch-chip">{branch}</span>
        <ArrowRight size={14} aria-label={t("into")} />
        <span className="branch-chip">{target}</span>
      </span>
      <span className="comparison-bar-spacer" />
      {done ? (
        <>
          <span className="comparison-done" role="status">
            <Check size={15} aria-hidden="true" />
            {t("pushDone")
              .replace("{branch}", branch)
              .replace("{target}", target)}
          </span>
          <button type="button" className="button primary" onClick={onExit}>
            <X size={14} aria-hidden="true" />
            {t("closeComparison")}
          </button>
        </>
      ) : (
        <>
          <span className="comparison-bar-hint muted">{hint}</span>
          {status?.state === "remote_deleted" && !stale && (
            <label className="comparison-bar-check">
              <input
                type="checkbox"
                checked={recreate}
                onChange={(event) => setRecreate(event.target.checked)}
              />
              {t("recreateRemoteBranch")}
            </label>
          )}
          <button type="button" className="button secondary" onClick={onExit}>
            {t("cancel")}
          </button>
          {stale ? (
            <button
              type="button"
              className="button primary"
              onClick={reviewAgain}
            >
              {t("reviewPushAgain")}
            </button>
          ) : (
            <button
              type="button"
              className="button primary"
              disabled={
                !pushable ||
                action.pending ||
                (status.state === "remote_deleted" && !recreate)
              }
              onClick={() => void push()}
            >
              <ArrowUpFromLine size={14} aria-hidden="true" />
              {t("gitPush")}
            </button>
          )}
        </>
      )}
    </>
  );
  return {
    bar,
    target,
    error: action.error || remote.error,
    retry: remote.error ? remote.reload : undefined,
    errorAction: keyLink(),
    dialog,
  };
}
