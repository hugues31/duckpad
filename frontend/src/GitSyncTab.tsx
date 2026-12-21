import {
  ArrowDownToLine,
  ArrowUpFromLine,
  CircleAlert,
  CircleCheck,
  CloudOff,
  CodeXml,
  GitCommitHorizontal,
  RefreshCw,
  Settings2,
} from "lucide-react";
import { useState } from "react";
import { api, send, withQuery } from "./api";
import { canPushRemote } from "./branchStatus";
import { commitSummary } from "./commitMessages";
import { TabStatus, useTabAction, type Repository } from "./gitTabs";
import type { HistoryPage, MergeReview, RemoteStatus } from "./gitTypes";
import {
  countLabel,
  useLanguage,
  useT,
  useTranslateValue,
  type Translate,
} from "./i18n";
import { relativeTime } from "./relativeTime";
import { useApiResource } from "./useApiResource";
import { useGitNetwork } from "./useGitNetwork";

/** Versions listed on each side; older ones are counted only. */
const LISTED = 8;

/** The origin state that the form belongs to. */
const remoteRevision = (remote: RemoteStatus | null) =>
  JSON.stringify(
    remote && [
      remote.config_revision,
      remote.local_head,
      remote.remote_head,
      remote.checked,
    ],
  );

/** A repository address as people read it, without its scheme or `.git`. */
export const repositoryName = (url: string) =>
  url.replace(/^[a-z+]+:\/\//i, "").replace(/\.git$/, "");

/** Pull is the way forward: origin has versions not integrated here yet. */
const pullable = (remote: RemoteStatus) =>
  ["behind", "diverged"].includes(remote.state);

/** Where the open branch stands with origin, in one sentence. */
export function syncSentence(remote: RemoteStatus, t: Translate) {
  const branch = (text: string) =>
    text
      .replace("{branch}", remote.local_branch)
      .replace(
        "{remote}",
        `origin/${remote.remote_branch || remote.local_branch}`,
      );
  switch (remote.state) {
    case "ahead":
      return branch(
        countLabel(t, remote.ahead || 0, "syncAheadOne", "syncAheadMany"),
      );
    case "behind":
      return branch(
        countLabel(t, remote.behind || 0, "syncBehindOne", "syncBehindMany"),
      );
    case "diverged":
      return branch(t("syncDivergedSentence"));
    case "new_remote_branch":
      return branch(t("syncNewSentence"));
    case "remote_deleted":
      return branch(t("syncDeletedSentence"));
    case "up_to_date":
      return branch(t("syncUpToDateSentence"));
    case "unrelated":
      return branch(t("syncUnrelatedSentence"));
    default:
      return branch(t("syncUnverifiedSentence"));
  }
}

function StateIcon({ remote }: { remote: RemoteStatus }) {
  const Icon =
    remote.state === "up_to_date"
      ? CircleCheck
      : canPushRemote(remote)
        ? ArrowUpFromLine
        : pullable(remote)
          ? ArrowDownToLine
          : remote.state === "unrelated"
            ? CircleAlert
            : RefreshCw;
  return (
    <span className={`sync-status-icon ${remote.state}`} aria-hidden="true">
      <Icon size={20} />
    </span>
  );
}

/** The versions of `ref` that `exclude` lacks, newest first. */
function SyncCommits({
  base,
  reference,
  exclude,
  total,
  label,
}: {
  base: string;
  reference: string;
  exclude: string | null;
  total: number | null;
  label: string;
}) {
  const t = useT();
  const language = useLanguage();
  const page = useApiResource<HistoryPage>(
    withQuery(`${base}/history`, {
      ref: reference,
      limit: LISTED,
      ...(exclude ? { exclude } : {}),
    }),
  );
  if (page.error) return <TabStatus error={page.error} onRetry={page.reload} />;
  if (!page.data)
    return (
      <p role="status" className="muted">
        {t("loading")}
      </p>
    );
  const more = (total ?? 0) - page.data.items.length;
  return (
    <ul className="sync-commits" aria-label={label}>
      {page.data.items.map((commit) => (
        <li key={commit.commit}>
          <GitCommitHorizontal size={15} aria-hidden="true" />
          <span title={commit.message}>{commitSummary(commit.message, t)}</span>
          <small>
            {commit.author} · {relativeTime(commit.date, language)}
          </small>
        </li>
      ))}
      {page.data.next !== null && (
        <li className="sync-commits-more">
          {more > 0
            ? countLabel(t, more, "olderVersionOne", "olderVersionMany")
            : t("olderVersions")}
        </li>
      )}
    </ul>
  );
}

export default function GitSyncTab({
  base,
  role,
  repository,
  onChanged,
  onReview,
  onPublish,
  onClose,
}: {
  base: string;
  role: string;
  repository: Repository;
  /** Refresh the workspace after a change, showing the returned origin state first. */
  onChanged: (remote: RemoteStatus) => Promise<void>;
  onReview: (review: MergeReview) => void;
  /** Review on the flow what a push sends, from the fetched origin version to the branch's. */
  onPublish: (remote: RemoteStatus) => void;
  onClose: () => void;
}) {
  const t = useT();
  const language = useLanguage();
  const translateValue = useTranslateValue();
  const { pending, error, run, retry } = useTabAction();
  const { network, keyLink, dialog } = useGitNetwork(base, run);
  const { remote } = repository;
  const canEdit = role === "admin" || role === "editor";
  const admin = role === "admin";
  const [url, setUrl] = useState(remote?.url || "");
  const [mapping, setMapping] = useState(
    remote?.remote_branch || remote?.local_branch || "",
  );
  // A new origin state resets the form.
  const revision = remoteRevision(remote);
  // Set when a pull found nothing incoming, until the origin state changes.
  const [upToDate, setUpToDate] = useState(false);
  const [formRemote, setFormRemote] = useState(revision);
  if (revision !== formRemote) {
    setFormRemote(revision);
    setUpToDate(false);
    setUrl(remote?.url || "");
    setMapping(remote?.remote_branch || remote?.local_branch || "");
  }

  if (!remote)
    return (
      <div className="git-sync-panel">
        <TabStatus
          error={repository.failure?.message}
          onRetry={repository.failure?.retry}
        />
        {!repository.failure && <p role="status">{t("loading")}</p>}
      </div>
    );

  const syncReason = !canEdit
    ? t("gitReaderHint")
    : remote.pending ||
      (!remote.url
        ? t("configureOriginHint")
        : !remote.remote_branch
          ? t("mappingRequired")
          : "");
  const actionDisabled = pending || !!syncReason;
  const fetchOrigin = async () => {
    const fresh = await api<RemoteStatus>(
      `${base}/fetch`,
      send({ config_revision: remote.config_revision }),
    );
    await onChanged(fresh);
    return fresh;
  };
  const pull = () =>
    network(async () => {
      const fresh = await fetchOrigin();
      if (fresh.state === "unrelated")
        throw new Error(translateValue("recovery_unrelated"));
      if (!fresh.remote_head || !fresh.behind) {
        setFormRemote(remoteRevision(fresh));
        setUpToDate(true);
        return;
      }
      onReview(
        await api<MergeReview>(
          `${base}/pull`,
          send({
            config_revision: fresh.config_revision,
            local_head: fresh.local_head,
            remote_head: fresh.remote_head,
          }),
        ),
      );
    });
  const push = () =>
    network(async () => {
      const fresh = await fetchOrigin();
      if (
        ["behind", "diverged", "unrelated", "unverified"].includes(fresh.state)
      )
        throw new Error(translateValue("recovery_" + fresh.state));
      onPublish(fresh);
    });
  const fetchOnly = () =>
    network(async () => {
      await fetchOrigin();
    });
  const tracked = !!remote.url && !!remote.remote_branch;
  const configure = (body: Record<string, unknown>) =>
    run(async () =>
      onChanged(
        await api<RemoteStatus>(
          `${base}/remote`,
          send({ ...body, config_revision: remote.config_revision }, "PUT"),
        ),
      ),
    );

  return (
    <div className="git-sync-panel">
      <TabStatus
        error={repository.failure?.message}
        onRetry={repository.failure?.retry}
      />
      <TabStatus
        error={error}
        pending={pending}
        onRetry={retry}
        action={keyLink(onClose)}
      />
      {remote.url ? (
        <section className="sync-status" aria-label={t("gitSynchronization")}>
          <StateIcon remote={remote} />
          <div>
            <h3>{syncSentence(remote, t)}</h3>
            <p>
              {t("originRepository")}{" "}
              <strong>{repositoryName(remote.url)}</strong>
              {remote.remote_branch && (
                <>
                  {" "}
                  · {t("trackedBranch")}{" "}
                  <strong>origin/{remote.remote_branch}</strong>
                </>
              )}{" "}
              ·{" "}
              {remote.checked ? (
                <time
                  dateTime={remote.checked}
                  title={new Date(remote.checked).toLocaleString(language)}
                >
                  {t("fetchedWhen").replace(
                    "{when}",
                    relativeTime(remote.checked, language),
                  )}
                </time>
              ) : (
                t("neverFetched")
              )}
            </p>
            {remote.state === "diverged" && (
              <p className="muted">{t("syncDivergedHint")}</p>
            )}
          </div>
          <div className="sync-status-actions">
            {canPushRemote(remote) && (
              <button
                type="button"
                className="button primary"
                disabled={actionDisabled}
                onClick={() => void push()}
              >
                <ArrowUpFromLine size={14} aria-hidden="true" />
                {t("gitPushEllipsis")}
              </button>
            )}
            {pullable(remote) && (
              <button
                type="button"
                className="button primary"
                disabled={actionDisabled}
                onClick={() => void pull()}
              >
                <ArrowDownToLine size={14} aria-hidden="true" />
                {t("gitPullEllipsis")}
              </button>
            )}
            <button
              type="button"
              className={`button ${canPushRemote(remote) || pullable(remote) ? "secondary" : "primary"}`}
              disabled={actionDisabled}
              onClick={() => void fetchOnly()}
            >
              <RefreshCw size={14} aria-hidden="true" />
              {t("gitFetch")}
            </button>
          </div>
        </section>
      ) : (
        <section className="sync-status" aria-label={t("gitSynchronization")}>
          <span className="sync-status-icon" aria-hidden="true">
            <CloudOff size={20} />
          </span>
          <div>
            <h3>{t("noOriginSentence")}</h3>
            <p>{t(admin ? "noOriginHint" : "remoteAdminHint")}</p>
          </div>
        </section>
      )}
      {syncReason && remote.url && <p className="notice">{syncReason}</p>}
      {upToDate && (
        <p role="status" className="muted">
          {t("gitNothingToPull")}
        </p>
      )}
      {tracked && remote.state !== "unrelated" && (
        <>
          <section className="sync-section">
            <header>
              <h3>{t("notOnOriginYet")}</h3>
              <p>
                {t("notOnOriginYetHint").replace(
                  "{branch}",
                  remote.local_branch,
                )}
              </p>
            </header>
            {!remote.checked ? (
              <p className="sync-quiet">{t("fetchToCheck")}</p>
            ) : canPushRemote(remote) || !!remote.ahead ? (
              <SyncCommits
                key={`${remote.local_head}:${remote.remote_head}`}
                base={base}
                reference={remote.local_head}
                exclude={remote.remote_head}
                total={remote.ahead}
                label={t("notOnOriginYet")}
              />
            ) : (
              <p className="sync-quiet">
                <CircleCheck size={14} aria-hidden="true" />
                {t("nothingToPush")}
              </p>
            )}
          </section>
          <section className="sync-section">
            <header>
              <h3>{t("newOnOrigin")}</h3>
              <p>{t("newOnOriginHint")}</p>
            </header>
            {remote.remote_head && remote.behind ? (
              <SyncCommits
                key={`${remote.remote_head}:${remote.local_head}`}
                base={base}
                reference={remote.remote_head}
                exclude={remote.local_head}
                total={remote.behind}
                label={t("newOnOrigin")}
              />
            ) : remote.checked ? (
              <p className="sync-quiet">
                <CircleCheck size={14} aria-hidden="true" />
                {t("nothingToPull").replace("{branch}", remote.local_branch)}
              </p>
            ) : (
              <p className="sync-quiet">{t("fetchToCheck")}</p>
            )}
          </section>
        </>
      )}
      <details className="sync-fold" open={!remote.url}>
        <summary>
          <Settings2 size={15} aria-hidden="true" />
          <strong>{t("originSettings")}</strong>
          <span>{t("originSettingsHint")}</span>
        </summary>
        <p className="muted">{t("gitAuthenticationHint")}</p>
        <form
          className="sync-form"
          onSubmit={(e) => {
            e.preventDefault();
            void configure({ url, remote_branch: mapping });
          }}
        >
          <label className="field">
            <span>{t("repositoryUrl")}</span>
            <input
              required
              placeholder="git@git.example.com:team/project.git"
              disabled={!admin}
              value={url}
              onChange={(e) => setUrl(e.target.value)}
            />
          </label>
          <label className="field">
            <span>{t("remoteBranch")}</span>
            <input
              required
              disabled={!admin}
              value={mapping}
              onChange={(e) => setMapping(e.target.value)}
            />
          </label>
          <div className="git-controls">
            <button className="button primary" disabled={pending || !admin}>
              {t("saveConfiguration")}
            </button>
            {remote.url && (
              <button
                type="button"
                className="button secondary"
                disabled={pending || !admin}
                onClick={() => void configure({ url: null })}
              >
                {t("disconnectRemote")}
              </button>
            )}
          </div>
        </form>
        {!admin && remote.url && (
          <p className="notice">{t("remoteAdminHint")}</p>
        )}
      </details>
      {remote.url && (
        <details className="sync-fold">
          <summary>
            <CodeXml size={15} aria-hidden="true" />
            <strong>{t("technicalDetails")}</strong>
            <span>{t("technicalDetailsHint")}</span>
          </summary>
          <p>
            {t(`sync_${remote.state}`)}
            <br />
            {t("localHead")}: <code>{remote.local_head}</code>
            <br />
            {t("remoteHead")}: <code>{remote.remote_head || "—"}</code>
          </p>
          <p className="muted">{t("fetchPullHint")}</p>
          <button
            type="button"
            className="button secondary"
            disabled={pending || repository.loading}
            onClick={() => void repository.reload()}
          >
            {t("reloadState")}
          </button>
        </details>
      )}
      {dialog}
    </div>
  );
}
