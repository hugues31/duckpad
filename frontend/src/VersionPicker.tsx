import {
  ChevronDown,
  GitBranch,
  GitCommitHorizontal,
  Pencil,
  Search,
  Tag,
} from "lucide-react";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { commitSummary } from "./commitMessages";
import { matchesWords } from "./Combobox";
import type { Branch, GitTag } from "./gitTypes";
import { useLanguage, useT } from "./i18n";
import { relativeTime } from "./relativeTime";
import { useApiResource } from "./useApiResource";
import { useGitHistory } from "./useGitHistory";

interface Choice {
  ref: string;
  label: string;
  detail: string;
  icon: ReactNode;
}

/**
 * One side of a comparison: a branch, a tag or a saved version, found by what
 * people remember of it (its name, message, author or date). A Git reference
 * can still be typed.
 */
export default function VersionPicker({
  base,
  label,
  value,
  shown,
  onChange,
}: {
  /** The worktree's Git API, such as `/worktrees/<id>/git`. */
  base: string;
  /** The accessible name of the picker, such as "Before". */
  label: string;
  value: string;
  /** What the closed picker says of the version chosen. */
  shown: ReactNode;
  onChange: (ref: string) => void;
}) {
  const id = useId();
  const root = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (!open) return;
    const close = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", close);
    return () => document.removeEventListener("pointerdown", close);
  }, [open]);
  return (
    <div className="version-picker" ref={root}>
      <button
        type="button"
        className="version-picker-button"
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={id}
        aria-label={label}
        onClick={() => setOpen(!open)}
      >
        <span className="version-picker-side">{label}</span>
        <span className="version-picker-value">{shown}</span>
        <ChevronDown size={14} aria-hidden="true" />
      </button>
      {open && (
        <div
          className="version-picker-popover"
          id={id}
          role="dialog"
          aria-label={label}
          onKeyDown={(event) => {
            if (event.key === "Escape") {
              event.stopPropagation();
              setOpen(false);
            }
          }}
        >
          <VersionChoices
            base={base}
            value={value}
            onChoose={(ref) => {
              onChange(ref);
              setOpen(false);
            }}
          />
        </div>
      )}
    </div>
  );
}

/** The versions to choose from, loaded when the picker opens. */
function VersionChoices({
  base,
  value,
  onChoose,
}: {
  base: string;
  value: string;
  onChoose: (ref: string) => void;
}) {
  const t = useT();
  const language = useLanguage();
  const [query, setQuery] = useState("");
  const [typed, setTyped] = useState("");
  const branches = useApiResource<Branch[]>(`${base}/branches`);
  const tags = useApiResource<GitTag[]>(`${base}/tags`);
  const history = useGitHistory(`${base}/history`, { limit: 50 });

  const sections: { title: string; choices: Choice[] }[] = [
    {
      title: t("branches"),
      choices: (branches.data || []).map((branch) => ({
        ref: branch.remote ? branch.ref : branch.name,
        label: branch.remote ? `origin/${branch.name}` : branch.name,
        detail: branch.current
          ? t("current")
          : t(branch.remote ? "remoteBranch" : "localBranch"),
        icon: <GitBranch size={14} aria-hidden="true" />,
      })),
    },
    {
      title: t("tags"),
      choices: (tags.data || []).map((tag) => ({
        ref: tag.ref,
        label: tag.name,
        detail:
          tag.message || (tag.date ? relativeTime(tag.date, language) : ""),
        icon: <Tag size={14} aria-hidden="true" />,
      })),
    },
    {
      title: t("savedVersions"),
      choices: [
        {
          ref: "working",
          label: t("workingFiles"),
          detail: t("workingFilesHint"),
          icon: <Pencil size={14} aria-hidden="true" />,
        },
        ...(history.data?.items || []).map((commit) => ({
          ref: commit.commit,
          label: commitSummary(commit.message, t),
          detail: `${commit.author} · ${relativeTime(commit.date, language)} · ${commit.commit.slice(0, 8)}`,
          icon: <GitCommitHorizontal size={14} aria-hidden="true" />,
        })),
      ],
    },
  ];
  const visible = sections
    .map((section) => ({
      ...section,
      choices: query.trim()
        ? section.choices.filter((choice) =>
            matchesWords(
              `${choice.label} ${choice.detail} ${choice.ref}`,
              query,
            ),
          )
        : section.choices,
    }))
    .filter((section) => section.choices.length);
  return (
    <>
      <div className="search">
        <Search size={14} aria-hidden="true" />
        <input
          autoFocus
          value={query}
          aria-label={t("searchVersions")}
          placeholder={t("searchVersions")}
          onChange={(event) => setQuery(event.target.value)}
        />
      </div>
      <div className="version-picker-list">
        {(branches.pending || tags.pending || history.pending) && (
          <p className="muted">{t("loading")}</p>
        )}
        {visible.map((section) => (
          <section key={section.title}>
            <h4>{section.title}</h4>
            {section.choices.map((choice) => (
              <button
                type="button"
                key={choice.ref}
                className={`version-choice${choice.ref === value ? " active" : ""}`}
                aria-pressed={choice.ref === value}
                onClick={() => onChoose(choice.ref)}
              >
                {choice.icon}
                <span>
                  <strong>{choice.label}</strong>
                  {choice.detail && <small>{choice.detail}</small>}
                </span>
              </button>
            ))}
          </section>
        ))}
        {history.data?.next !== null && history.data && !query && (
          <button
            type="button"
            className="button secondary small"
            disabled={history.loadingMore}
            onClick={() => void history.loadMore()}
          >
            {t(history.loadingMore ? "loading" : "loadMore")}
          </button>
        )}
      </div>
      <form
        className="version-picker-reference"
        onSubmit={(event) => {
          event.preventDefault();
          if (typed.trim()) onChoose(typed.trim());
        }}
      >
        <label>
          <small>{t("gitReferenceAdvanced")}</small>
          <input
            value={typed}
            placeholder="HEAD~2, v1.4, 3f2d14e4…"
            onChange={(event) => setTyped(event.target.value)}
          />
        </label>
        <button
          type="submit"
          className="button secondary small"
          disabled={!typed.trim()}
        >
          {t("compareThis")}
        </button>
      </form>
    </>
  );
}
