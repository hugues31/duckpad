import {
  Cloud,
  Ellipsis,
  FolderOpen,
  GitBranch,
  GitBranchPlus,
  GitCompareArrows,
  GitMerge,
  Plus,
  Search,
  Trash2,
} from "lucide-react";
import { useState } from "react";
import { ActionMenu, type ActionItem } from "./ActionMenu";
import { api, send, withQuery } from "./api";
import {
  branchChips,
  isMerged,
  lastChange,
  listedBranches,
  mainBranch,
  toMerge,
} from "./branchStatus";
import { TabStatus, useTabAction, type Repository } from "./gitTabs";
import type { Branch, MergeReview } from "./gitTypes";
import { useLanguage, useT } from "./i18n";
import { ConfirmModal } from "./modals";
import { errorMessage, translatedProblem } from "./problems";
import type { Worktree } from "./types";
import { useApiResource } from "./useApiResource";
import { toast } from "./toasts";

export default function GitBranchesTab({
  worktree,
  base,
  canEdit,
  active,
  repository,
  onCompare,
  onReview,
  onChanged,
  onOpenWorktree,
  onNewBranch,
}: {
  worktree: string;
  base: string;
  canEdit: boolean;
  /** Whether the tab is shown: deletion checks run again each time it is. */
  active: boolean;
  repository: Repository;
  onCompare: (from: string, to: string) => void;
  onReview: (review: MergeReview) => void;
  onChanged: () => Promise<void>;
  onOpenWorktree: (id: string) => void;
  /** Create a branch, from the latest version of `from` when given. */
  onNewBranch: (from?: string) => void;
}) {
  const t = useT();
  const language = useLanguage();
  const { pending, error, run, retry } = useTabAction();
  const { branches } = repository;
  const [query, setQuery] = useState("");
  const [removing, setRemoving] = useState<Branch | null>(null);
  const [menu, setMenu] = useState<{
    branch: Branch;
    position: { x: number; y: number };
    trigger: HTMLButtonElement;
  } | null>(null);
  const main = mainBranch(branches);
  // Deletion is checked against main: a branch merged there loses nothing.
  const integrated = main?.worktree;
  const cleanup = useApiResource<Branch[]>(
    canEdit && integrated
      ? withQuery(`${base}/branches`, { integrated_worktree: integrated })
      : null,
    { enabled: active, refresh: JSON.stringify(branches) },
  );
  const checked = new Map((cleanup.data || []).map((item) => [item.ref, item]));
  const cleanupReason = (item: Branch) => {
    if (item.name === main?.name) return t("branchCleanupMain");
    if (item.current) return t("branchCleanupCurrent");
    const row = checked.get(item.ref);
    if (!row) return undefined;
    return row.cleanup_error
      ? (translatedProblem(t, row.cleanup_detail) ?? row.cleanup_error)
      : null;
  };
  const deletable = (item: Branch) =>
    canEdit && !pending && !cleanup.pending && cleanupReason(item) === null;

  const search = query.trim().toLocaleLowerCase(language);
  const matches = (item: Branch) =>
    item.name.toLocaleLowerCase(language).includes(search);
  const { local, remote } = listedBranches(branches);

  /** The worktree open on a local branch, opening it first when it is closed. */
  const worktreeOf = async (name: string) => {
    const row = branches.find((item) => !item.remote && item.name === name);
    if (row?.worktree) return row.worktree;
    const tree = await api<Worktree>(`${base}/open`, send({ name }));
    await onChanged();
    return tree.id;
  };
  const merge = (item: Branch, into: string) =>
    run(async () => {
      if (!item.remote) await worktreeOf(item.name);
      const destination = await worktreeOf(into);
      onReview(
        await api<MergeReview>(
          `/worktrees/${destination}/git/reviews`,
          send({ source: item.ref }),
        ),
      );
    });
  const open = (item: Branch) =>
    run(async () => {
      if (item.remote) {
        // A branch fetched from origin is opened as a local branch of the same name.
        const name = item.name.replace(/^origin\//, "");
        const tree = await api<Worktree>(
          `/worktrees/${worktree}/branches`,
          send({ name, revision: item.ref }),
        );
        await onChanged();
        onOpenWorktree(tree.id);
        return;
      }
      onOpenWorktree(await worktreeOf(item.name));
    });
  const changes = (item: Branch) =>
    item.base?.commit && onCompare(item.base.commit, item.head);

  const menuItems = (item: Branch): ActionItem[] => {
    const into = item.base?.branch;
    const others = local.filter(
      (other) =>
        other.name !== item.name && other.name !== into && other.worktree,
    );
    const reason = item.remote ? null : cleanupReason(item);
    return [
      ...(!item.remote
        ? [
            {
              id: "branch",
              icon: GitBranchPlus,
              label: t("newBranchFromHere"),
              disabled: !canEdit,
              run: () => onNewBranch(item.name),
            },
          ]
        : []),
      ...(into && toMerge(item) && item.remote
        ? [
            {
              id: "merge",
              icon: GitMerge,
              label: t("mergeIntoEllipsis").replace("{branch}", into),
              disabled: !canEdit || pending,
              run: () => void merge(item, into),
            },
          ]
        : []),
      ...others.slice(0, 6).map((other) => ({
        id: `merge:${other.name}`,
        icon: GitMerge,
        label: t("mergeIntoEllipsis").replace("{branch}", other.name),
        disabled: !canEdit || pending,
        run: () => void merge(item, other.name),
      })),
      ...(!item.remote
        ? [
            {
              id: "delete",
              icon: Trash2,
              danger: true,
              label: t("deleteEllipsis"),
              hint: reason || undefined,
              disabled: !deletable(item),
              run: () => setRemoving(item),
            },
          ]
        : []),
    ];
  };

  const row = (item: Branch) => {
    const chips = branchChips(item, t);
    const ahead = toMerge(item);
    const merged = !item.remote && isMerged(item);
    const into = item.base?.branch;
    const items = menuItems(item);
    return (
      <li
        key={item.ref}
        className={`branch-row${item.current ? " current" : ""}`}
        aria-current={item.current || undefined}
      >
        <span className="branch-row-icon" aria-hidden="true">
          {item.remote ? <Cloud size={15} /> : <GitBranch size={15} />}
        </span>
        <div className="branch-row-text">
          <div className="branch-row-name">
            <strong>
              {item.remote ? item.name.replace(/^origin\//, "") : item.name}
            </strong>
            {item.name === main?.name && !item.remote && (
              <span className="branch-pill">{t("mainBranchPill")}</span>
            )}
            {item.current && (
              <span className="branch-pill here">{t("openedPill")}</span>
            )}
          </div>
          <small>
            {item.remote && `${t("onOriginOnly")} · `}
            {lastChange(item, t, language)}
          </small>
          {chips.length > 0 && (
            <div className="branch-chips">
              {chips.map((chip) => (
                <span
                  key={chip.kind}
                  className={`branch-chip-status ${chip.tone}`}
                >
                  {chip.text}
                </span>
              ))}
            </div>
          )}
        </div>
        <div className="branch-row-actions">
          {!item.current && (
            <button
              type="button"
              className="button secondary small"
              disabled={pending || (!canEdit && !item.worktree)}
              onClick={() => void open(item)}
            >
              {item.remote && <FolderOpen size={14} aria-hidden="true" />}
              {t(item.remote ? "openHere" : "open")}
            </button>
          )}
          {ahead > 0 && (
            <button
              type="button"
              className="button secondary small"
              onClick={() => changes(item)}
            >
              <GitCompareArrows size={14} aria-hidden="true" />
              {t("seeChanges")}
            </button>
          )}
          {ahead > 0 && into && !item.remote && (
            <button
              type="button"
              className="button primary small"
              disabled={!canEdit || pending}
              onClick={() => void merge(item, into)}
            >
              <GitMerge size={14} aria-hidden="true" />
              {t("mergeIntoEllipsis").replace("{branch}", into)}
            </button>
          )}
          {merged && deletable(item) && (
            <button
              type="button"
              className="button secondary small danger"
              onClick={() => setRemoving(item)}
            >
              <Trash2 size={14} aria-hidden="true" />
              {t("delete")}
            </button>
          )}
          {items.length > 0 && (
            <button
              type="button"
              className="icon-button branch-more"
              aria-haspopup="menu"
              aria-expanded={menu?.branch.ref === item.ref}
              aria-label={t("branchActions").replace("{name}", item.name)}
              title={t("branchActions").replace("{name}", item.name)}
              onClick={(event) => {
                const trigger = event.currentTarget;
                const bounds = trigger.getBoundingClientRect();
                setMenu({
                  branch: item,
                  trigger,
                  position: { x: bounds.right, y: bounds.bottom + 4 },
                });
              }}
            >
              <Ellipsis size={16} aria-hidden="true" />
            </button>
          )}
        </div>
      </li>
    );
  };

  const shownLocal = local.filter(matches);
  const shownRemote = remote.filter(matches);
  return (
    <div className="git-branch-panel">
      <TabStatus
        error={repository.failure?.message}
        onRetry={repository.failure?.retry}
      />
      <TabStatus error={error} pending={pending} onRetry={retry} />
      <TabStatus error={cleanup.error} onRetry={cleanup.reload} />
      {!canEdit && <p className="notice">{t("gitReaderHint")}</p>}
      <div className="branch-toolbar">
        <label className="branch-search">
          <Search size={14} aria-hidden="true" />
          <input
            type="search"
            aria-label={t("searchBranches")}
            placeholder={t("searchBranches")}
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
        </label>
        <button
          type="button"
          className="button primary"
          disabled={!canEdit}
          onClick={() => onNewBranch()}
        >
          <Plus size={14} aria-hidden="true" />
          {t("newBranchShort")}
        </button>
      </div>
      {repository.loading && !branches.length && (
        <p role="status" className="muted">
          {t("loading")}
        </p>
      )}
      {shownLocal.length > 0 && (
        <ul className="branch-list" aria-label={t("branches")}>
          {shownLocal.map(row)}
        </ul>
      )}
      {search && !shownLocal.length && !shownRemote.length && (
        <p role="status" className="muted">
          {t("noBranchMatches")}
        </p>
      )}
      {shownRemote.length > 0 && (
        <section className="branch-section">
          <header>
            <h3>{t("onOriginOnly")}</h3>
            <p>{t("onOriginOnlyHint")}</p>
          </header>
          <ul className="branch-list" aria-label={t("onOriginOnly")}>
            {shownRemote.map(row)}
          </ul>
        </section>
      )}
      {menu && (
        <ActionMenu
          label={t("branchActions").replace("{name}", menu.branch.name)}
          position={menu.position}
          align="end"
          items={menuItems(menu.branch)}
          onClose={() => {
            menu.trigger.focus();
            setMenu(null);
          }}
        />
      )}
      {removing && (
        <ConfirmModal
          title={t("deleteBranchNamed").replace("{name}", removing.name)}
          confirmLabel={t("delete")}
          onClose={() => setRemoving(null)}
          onConfirm={async () => {
            const { name, ref, head, worktree: opened } = removing;
            try {
              const tree = opened
                ? { id: opened }
                : await api<Worktree>(`${base}/open`, send({ name }));
              await api(
                `${base}/cleanup`,
                send({
                  remove_worktree: tree.id,
                  integrated_worktree: integrated,
                  expected_head: head,
                }),
              );
              cleanup.setData(
                (list) => list && list.filter((v) => v.ref !== ref),
              );
              toast.success(t("branchDeleted").replace("{name}", name));
            } catch (e) {
              // The confirmation cannot succeed again: its row explains why once checked again.
              cleanup.reload();
              toast.error(
                t("branchKept")
                  .replace("{name}", name)
                  .replace("{reason}", errorMessage(t, e)),
              );
            }
            await onChanged();
          }}
        >
          <p>
            {t("confirmDeleteBranch").replace("{name}", removing.name)}
            {removing.upstream &&
              ` ${t("remoteBranchKept").replace("{name}", `origin/${removing.upstream}`)}`}
          </p>
        </ConfirmModal>
      )}
    </div>
  );
}
