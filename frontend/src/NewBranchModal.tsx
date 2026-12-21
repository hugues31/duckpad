import { useRef, useState } from "react";
import { GitBranch, GitBranchPlus, Loader2 } from "lucide-react";
import { api, withQuery } from "./api";
import { commitSummary } from "./commitMessages";
import type { Branch, Commit, GitTag, HistoryPage } from "./gitTypes";
import { useLanguage, useT } from "./i18n";
import { Modal } from "./modals";
import { relativeTime } from "./relativeTime";
import Select from "./Select";
import TagBadges from "./TagBadges";
import { useApiResource, useResource } from "./useApiResource";
import { useAsyncAction } from "./useAsyncAction";

type Start = "latest" | "history" | "other";

/** A branch or tag to start from: its name and the revision the server resolves. */
interface Reference {
  name: string;
  revision: string;
  kind: "branch" | "tag";
}

export default function NewBranchModal({
  worktree,
  branch,
  revision = "",
  from = "",
  submit,
  onClose,
}: {
  worktree: string;
  branch: string;
  /** A saved version of the open branch to start from. */
  revision?: string;
  /** Another branch to start from, at its latest version. */
  from?: string;
  submit: (name: string, revision?: string) => Promise<void>;
  onClose: () => void;
}) {
  const t = useT();
  const language = useLanguage();
  const [name, setName] = useState("");
  const [start, setStart] = useState<Start>(
    from && from !== branch ? "other" : revision ? "history" : "latest",
  );
  const [reference, setReference] = useState(from ? `refs/heads/${from}` : "");
  const [chosen, setSelected] = useState<Commit | null>(null);
  const [query, setQuery] = useState("");
  const { pending, error, run } = useAsyncAction();
  const more = useAsyncAction();
  const submitting = useRef(false);
  const git = `/worktrees/${worktree}/git`;
  const base = `${git}/history`;
  const initial = useResource(
    JSON.stringify([base, revision]),
    async (signal) => {
      const history = await api<HistoryPage>(base, { signal });
      let found = history.items.find((item) => item.commit === revision);
      if (revision && !found) {
        const older = await api<HistoryPage>(
          withQuery(base, { ref: revision, limit: 1 }),
          { signal },
        );
        found = older.items[0];
      }
      return { history, start: found || null };
    },
  );
  const branches = useApiResource<Branch[]>(`${git}/branches`);
  const tags = useApiResource<GitTag[]>(`${git}/tags`);
  const references: Reference[] = [
    ...(branches.data || [])
      .filter((item) => !item.remote && item.name !== branch)
      .map((item) => ({
        name: item.name,
        revision: `refs/heads/${item.name}`,
        kind: "branch" as const,
      })),
    ...(tags.data || []).map((tag) => ({
      name: tag.name,
      revision: `refs/tags/${tag.name}`,
      kind: "tag" as const,
    })),
  ];
  const history = initial.data?.history || null;
  const latest = history?.items[0];
  const selected = chosen || initial.data?.start || null;
  const loading = initial.pending || more.pending;
  const historyError = more.error || (initial.pending ? "" : initial.error);
  const picked =
    references.find((item) => item.revision === reference) ||
    (start === "other" ? references[0] : undefined);

  const loadMore = () =>
    more.run(async () => {
      if (!history || history.next === null) return;
      const result = await api<HistoryPage>(
        withQuery(base, { ref: history.head, offset: history.next }),
      );
      initial.setData(
        (current) =>
          current && {
            ...current,
            history: { ...result, items: [...history.items, ...result.items] },
          },
      );
    });

  const search = query.trim().toLocaleLowerCase(language);
  // A version chosen from the history page stays listed when it is older than the loaded ones.
  const preselected = initial.data?.start;
  const loaded =
    preselected &&
    history &&
    !history.items.some((item) => item.commit === preselected.commit)
      ? [preselected, ...history.items]
      : history?.items;
  const revisions =
    loaded?.filter((item) =>
      [
        commitSummary(item.message, t),
        item.message,
        item.author,
        ...(item.tags || []),
      ].some((value) => value.toLocaleLowerCase(language).includes(search)),
    ) || [];
  const valid =
    name.trim() &&
    (start === "latest" || (start === "history" ? selected : picked));
  const when = (item: Commit) => (
    <small>
      {item.author} ·{" "}
      <time
        dateTime={item.date}
        title={new Date(item.date).toLocaleString(language)}
      >
        {relativeTime(item.date, language)}
      </time>
    </small>
  );
  // Where the new branch's changes go when it is merged: the branch it starts from.
  const mergesInto =
    start === "other" && picked?.kind === "branch" ? picked.name : branch;

  const choice = (value: Start, title: string, detail: React.ReactNode) => (
    <label className="branch-start">
      <input
        type="radio"
        name="branch-start"
        value={value}
        checked={start === value}
        disabled={pending}
        onChange={() => setStart(value)}
      />
      <span>
        <strong>{title}</strong>
        <small>{detail}</small>
      </span>
    </label>
  );

  return (
    <Modal
      title={t("newBranchShort")}
      onClose={() => {
        if (!submitting.current) onClose();
      }}
    >
      <form
        aria-busy={pending}
        onSubmit={async (event) => {
          event.preventDefault();
          if (submitting.current || !valid) return;
          submitting.current = true;
          const created = await run(() =>
            submit(
              name.trim(),
              start === "latest"
                ? undefined
                : start === "history"
                  ? selected!.commit
                  : picked!.revision,
            ),
          );
          submitting.current = false;
          if (created) onClose();
        }}
      >
        <div className="modal-content new-branch-content">
          <label className="field">
            <span>{t("branchName")}</span>
            <input
              name="branch-name"
              data-autofocus
              required
              placeholder="experiment/my-change"
              aria-describedby="branch-name-hint"
              value={name}
              disabled={pending}
              onChange={(event) => setName(event.target.value)}
            />
          </label>
          <p className="muted" id="branch-name-hint">
            {t("branchNameHint")}
          </p>
          <fieldset className="branch-starts" disabled={pending}>
            <legend>{t("branchStartFrom")}</legend>
            {choice(
              "latest",
              t("branchLatestOf").replace("{branch}", branch),
              latest
                ? `${commitSummary(latest.message, t)} · ${latest.author}, ${relativeTime(latest.date, language)}`
                : t("branchLatestHint"),
            )}
            {choice(
              "history",
              t("branchEarlierOf").replace("{branch}", branch),
              t("branchHistoryHint"),
            )}
            {start === "history" && (
              <div className="branch-history">
                <input
                  type="search"
                  aria-label={t("branchSearchHistory")}
                  value={query}
                  placeholder={t("branchSearchPlaceholder")}
                  onChange={(event) => setQuery(event.target.value)}
                />
                <div
                  className="branch-revision-list"
                  role="radiogroup"
                  aria-label={t("branchVersionsOf").replace("{branch}", branch)}
                >
                  {revisions.map((item) => (
                    <label className="branch-revision" key={item.commit}>
                      <input
                        type="radio"
                        name="branch-revision"
                        checked={selected?.commit === item.commit}
                        onChange={() => setSelected(item)}
                      />
                      <span>
                        <strong title={item.message}>
                          {commitSummary(item.message, t)}
                          <TagBadges
                            tags={item.tags?.map((tag) => ({ name: tag }))}
                          />
                        </strong>
                        {when(item)}
                      </span>
                    </label>
                  ))}
                  {!loading && !historyError && !revisions.length && (
                    <p className="muted" role="status">
                      {t("branchNoRevisions")}
                    </p>
                  )}
                  {loading && (
                    <p className="branch-loading muted" role="status">
                      <Loader2 size={16} className="spin" />
                      {t("loading")}
                    </p>
                  )}
                </div>
                {historyError && (
                  <div className="notice error" role="alert">
                    <p>{t("branchHistoryError")}</p>
                    <p>{historyError}</p>
                    <button
                      type="button"
                      className="button secondary small"
                      disabled={loading}
                      onClick={() =>
                        history ? void loadMore() : initial.reload()
                      }
                    >
                      {t("retry")}
                    </button>
                  </div>
                )}
                {history?.next !== null && history && !historyError && (
                  <button
                    type="button"
                    className="button secondary small"
                    disabled={loading}
                    onClick={() => void loadMore()}
                  >
                    {t("loadMore")}
                  </button>
                )}
              </div>
            )}
            {choice(
              "other",
              t("branchOtherStart"),
              references.length
                ? references
                    .slice(0, 4)
                    .map((item) => item.name)
                    .join(", ") + (references.length > 4 ? "…" : "")
                : t("branchOtherStartHint"),
            )}
            {start === "other" && (
              <>
                <label className="field branch-reference">
                  <span>{t("branchOrTag")}</span>
                  <Select
                    aria-label={t("branchOrTag")}
                    value={picked?.revision || ""}
                    disabled={!references.length}
                    onChange={(event) => setReference(event.target.value)}
                  >
                    {!references.length && (
                      <option value="">{t("branchNoOtherStart")}</option>
                    )}
                    {references.some((item) => item.kind === "branch") && (
                      <optgroup label={t("branches")}>
                        {references
                          .filter((item) => item.kind === "branch")
                          .map((item) => (
                            <option key={item.revision} value={item.revision}>
                              {item.name}
                            </option>
                          ))}
                      </optgroup>
                    )}
                    {references.some((item) => item.kind === "tag") && (
                      <optgroup label={t("tags")}>
                        {references
                          .filter((item) => item.kind === "tag")
                          .map((item) => (
                            <option key={item.revision} value={item.revision}>
                              {item.name}
                            </option>
                          ))}
                      </optgroup>
                    )}
                  </Select>
                </label>
                {(branches.error || tags.error) && (
                  <p className="notice error" role="alert">
                    {branches.error || tags.error}
                  </p>
                )}
              </>
            )}
          </fieldset>
          <p className="branch-callout">
            <GitBranch size={15} aria-hidden="true" />
            <span>
              {t("branchOpensRightAway").replace("{branch}", mergesInto)}
            </span>
          </p>
          {error && (
            <div className="notice error" role="alert">
              {error}
            </div>
          )}
        </div>
        <footer>
          <button
            type="button"
            className="button secondary"
            disabled={pending}
            onClick={onClose}
          >
            {t("cancel")}
          </button>
          <button className="button primary" disabled={pending || !valid}>
            {pending ? (
              <Loader2 size={16} className="spin" />
            ) : (
              <GitBranchPlus size={15} aria-hidden="true" />
            )}
            {t(pending ? "saving" : "createAndOpen")}
          </button>
        </footer>
      </form>
    </Modal>
  );
}
