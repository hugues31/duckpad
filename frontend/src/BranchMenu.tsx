import {
  Check,
  ChevronDown,
  Cloud,
  GitBranch,
  GitBranchPlus,
  Search,
  Settings2,
} from "lucide-react";
import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { moveMenuFocus } from "./ActionMenu";
import { api, send } from "./api";
import { branchChips, lastChange, listedBranches } from "./branchStatus";
import type { Branch } from "./gitTypes";
import { useLanguage, useT } from "./i18n";
import { errorMessage } from "./problems";
import type { Worktree } from "./types";
import { useApiResource } from "./useApiResource";

const ITEMS = "button:not(:disabled)";

/**
 * The open branch, and a menu to switch to another one, create one, or manage
 * them: each branch says in a line where it stands, loaded when the menu opens.
 */
export default function BranchMenu({
  worktree,
  repository,
  branch,
  readOnly,
  worktrees,
  canEdit,
  onOpen,
  onOpened,
  onNewBranch,
  onManage,
}: {
  /** The worktree shown. */
  worktree: string;
  /** A worktree of the project whose Git endpoints list its branches. */
  repository: string | undefined;
  branch: string;
  /** The worktree shows a Job's results rather than a branch. */
  readOnly: boolean;
  /** The project's open branches, listed until the full list loads. */
  worktrees: Worktree[];
  canEdit: boolean;
  onOpen: (worktree: string) => void;
  /** Refresh the workspace after a branch was opened. */
  onOpened: () => Promise<void>;
  onNewBranch: () => void;
  onManage?: () => void;
}) {
  const t = useT();
  const language = useLanguage();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [pending, setPending] = useState(false);
  const [failure, setFailure] = useState("");
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const branches = useApiResource<Branch[]>(
    open && repository ? `/worktrees/${repository}/git/branches` : null,
  );
  const close = (focus = true) => {
    setOpen(false);
    setQuery("");
    setFailure("");
    if (focus) trigger.current?.focus();
  };
  useEffect(() => {
    if (!open) return;
    search.current?.focus();
    const outside = (event: PointerEvent) => {
      if (root.current?.contains(event.target as Node)) return;
      setOpen(false);
      setQuery("");
      setFailure("");
    };
    document.addEventListener("pointerdown", outside);
    return () => document.removeEventListener("pointerdown", outside);
  }, [open]);

  const text = query.trim().toLocaleLowerCase(language);
  const matches = (name: string) =>
    name.toLocaleLowerCase(language).includes(text);
  const { local, remote } = listedBranches(branches.data || []);
  // Until the branches load, the open ones are listed by name.
  const rows: (Branch | Worktree)[] = branches.data
    ? local
    : worktrees.filter((item) => !item.read_only);
  const name = (item: Branch | Worktree) =>
    "name" in item ? item.name : item.branch;

  const choose = async (action: () => Promise<string>) => {
    setPending(true);
    setFailure("");
    try {
      const id = await action();
      close(false);
      onOpen(id);
    } catch (error) {
      setFailure(errorMessage(t, error));
    } finally {
      setPending(false);
    }
  };
  const openBranch = (item: Branch | Worktree) =>
    choose(async () => {
      if (!("name" in item)) return item.id;
      if (item.worktree) return item.worktree;
      const tree = await api<Worktree>(
        `/worktrees/${repository}/git/open`,
        send({ name: item.name }),
      );
      await onOpened();
      return tree.id;
    });
  const openRemote = (item: Branch) =>
    choose(async () => {
      const tree = await api<Worktree>(
        `/worktrees/${repository}/branches`,
        send({ name: item.name.replace(/^origin\//, ""), revision: item.ref }),
      );
      await onOpened();
      return tree.id;
    });
  const status = (item: Branch) => {
    const chips = branchChips(item, t);
    const shown =
      chips[1]?.kind === "conflicts" ? chips.slice(0, 2) : chips.slice(0, 1);
    return (
      <>
        {item.base === null
          ? t("mainBranchPill")
          : lastChange(item, t, language)}
        {shown.map((chip) => (
          <span key={chip.kind}>
            {" · "}
            <span className={`branch-menu-status ${chip.tone}`}>
              {chip.text}
            </span>
          </span>
        ))}
      </>
    );
  };
  const keys = (event: KeyboardEvent) => {
    if (event.key === "Escape") {
      event.preventDefault();
      close();
      return;
    }
    if (event.target === search.current && event.key === "ArrowDown") {
      event.preventDefault();
      panel.current?.querySelector<HTMLElement>(ITEMS)?.focus();
      return;
    }
    if (event.target !== search.current)
      moveMenuFocus(event, [
        ...panel.current!.querySelectorAll<HTMLElement>(ITEMS),
      ]);
  };

  const shown = rows.filter((item) => matches(name(item)));
  const shownRemote = remote.filter((item) => matches(item.name));
  return (
    <div className="branch-picker" ref={root}>
      <button
        ref={trigger}
        type="button"
        className="branch-menu-trigger"
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label={`${t("branch")}: ${readOnly ? t("jobResults") : branch}`}
        data-worktree={worktree}
        title={t("switchBranch")}
        onClick={() => (open ? close() : setOpen(true))}
        onKeyDown={(event) => {
          if (event.key === "ArrowDown" && !open) {
            event.preventDefault();
            setOpen(true);
          }
        }}
      >
        <GitBranch size={14} aria-hidden="true" />
        <span>{readOnly ? t("jobResults") : branch}</span>
        <ChevronDown size={13} aria-hidden="true" />
      </button>
      {open && (
        <div
          ref={panel}
          className="branch-menu"
          role="dialog"
          aria-label={t("branches")}
          aria-busy={branches.pending || pending}
          onKeyDown={keys}
        >
          <label className="branch-menu-search">
            <Search size={14} aria-hidden="true" />
            <input
              ref={search}
              type="search"
              aria-label={t("searchBranches")}
              placeholder={t("searchBranches")}
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
          </label>
          {(failure || branches.error) && (
            <p className="notice error" role="alert">
              {failure || branches.error}
            </p>
          )}
          <div className="branch-menu-list">
            <p className="branch-menu-label" id="branch-menu-local">
              {t("branches")}
            </p>
            <ul aria-labelledby="branch-menu-local">
              {readOnly && (
                <li>
                  <button
                    type="button"
                    className="selected"
                    aria-current="true"
                    onClick={() => close()}
                  >
                    <Check
                      size={14}
                      className="branch-menu-check"
                      aria-hidden="true"
                    />
                    <span>
                      <strong>{t("jobResults")}</strong>
                    </span>
                  </button>
                </li>
              )}
              {shown.map((item) => {
                const current =
                  !readOnly &&
                  ("name" in item
                    ? item.worktree === worktree
                    : item.id === worktree);
                return (
                  <li key={name(item)}>
                    <button
                      type="button"
                      className={current ? "selected" : undefined}
                      aria-current={current || undefined}
                      disabled={
                        pending ||
                        ("name" in item && !item.worktree && !canEdit)
                      }
                      onClick={() =>
                        current ? close() : void openBranch(item)
                      }
                    >
                      <span className="branch-menu-check" aria-hidden="true">
                        {current && <Check size={14} />}
                      </span>
                      <span>
                        <strong>{name(item)}</strong>
                        {"name" in item && <small>{status(item)}</small>}
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
            {!shown.length && !shownRemote.length && (
              <p className="muted branch-menu-empty" role="status">
                {branches.pending ? t("loading") : t("noBranchMatches")}
              </p>
            )}
            {shownRemote.length > 0 && (
              <>
                <p className="branch-menu-label" id="branch-menu-remote">
                  {t("onOriginOnly")}
                </p>
                <ul aria-labelledby="branch-menu-remote">
                  {shownRemote.map((item) => (
                    <li key={item.ref}>
                      <button
                        type="button"
                        disabled={pending || !canEdit}
                        onClick={() => void openRemote(item)}
                      >
                        <span className="branch-menu-check" aria-hidden="true">
                          <Cloud size={13} />
                        </span>
                        <span>
                          <strong>{item.name.replace(/^origin\//, "")}</strong>
                          <small>{t("openToEditHere")}</small>
                        </span>
                      </button>
                    </li>
                  ))}
                </ul>
              </>
            )}
          </div>
          <div className="branch-menu-actions">
            <button
              type="button"
              disabled={!canEdit}
              onClick={() => {
                close(false);
                onNewBranch();
              }}
            >
              <GitBranchPlus size={14} aria-hidden="true" />
              {t("newBranchEllipsis")}
            </button>
            {onManage && (
              <button
                type="button"
                onClick={() => {
                  close(false);
                  onManage();
                }}
              >
                <Settings2 size={14} aria-hidden="true" />
                {t("manageBranches")}
              </button>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
