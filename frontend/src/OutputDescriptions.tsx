import { Pencil } from "lucide-react";
import { useCallback, useId, useRef, useState, type ReactNode } from "react";
import {
  formatOtherProjects,
  resolveLiveText,
  saveSharedDescriptions,
  type InheritedDescription,
  type ResolvedOutput,
  type ResolvedText,
  type SharedResourceInfo,
} from "./columnDocumentation";
import DescriptionOriginLine from "./DescriptionOrigin";
import { useT } from "./i18n";
import InheritedFrom from "./InheritedFrom";
import { translatedError } from "./problems";
import type { Documentation } from "./types";
import { useAsyncAction } from "./useAsyncAction";

export type SaveDocumentation = (
  change: (documentation: Documentation) => void,
) => Promise<unknown>;

export interface SharedEditContext {
  resource: SharedResourceInfo;
  resolved: ResolvedText;
  projectName: string;
  stale?: boolean;
  onSaveShared?: (text: string) => Promise<unknown>;
  onUseShared?: () => Promise<unknown>;
}

/** Build shared dataset editing callbacks without duplicating save/override cleanup across views. */
export function sharedDatasetEditContext({
  worktree,
  outputKey,
  resolvedOutput,
  projectName,
  hasProjectDescription,
  onSaveDocumentation,
  stale,
}: {
  worktree: string;
  outputKey: string;
  resolvedOutput?: ResolvedOutput;
  projectName: string;
  hasProjectDescription: boolean;
  onSaveDocumentation?: SaveDocumentation;
  stale?: boolean;
}): SharedEditContext | undefined {
  if (!resolvedOutput) return undefined;
  return {
    resource: resolvedOutput.resource,
    resolved: resolvedOutput.dataset,
    projectName,
    stale,
    onSaveShared:
      onSaveDocumentation && resolvedOutput.resource.can_edit_shared
        ? async (text: string) => {
            await saveSharedDescriptions(worktree, resolvedOutput.resource, [
              { target: "resource", column: "", description: text },
            ]);
            if (hasProjectDescription) {
              await onSaveDocumentation((docs) => {
                delete docs.datasets?.[outputKey];
              });
            }
          }
        : undefined,
    onUseShared: onSaveDocumentation
      ? async () => {
          await onSaveDocumentation((docs) => {
            delete docs.datasets?.[outputKey];
          });
        }
      : undefined,
  };
}

/** Save a shared column description and clear any local project override for that column. */
export async function saveSharedColumnDescription({
  worktree,
  resource,
  outputKey,
  sourceColumn,
  outputColumn,
  text,
  hasProjectDescription,
  onSaveDocumentation,
}: {
  worktree: string;
  resource: SharedResourceInfo;
  outputKey: string;
  sourceColumn: string;
  outputColumn: string;
  text: string;
  hasProjectDescription: boolean;
  onSaveDocumentation?: SaveDocumentation;
}) {
  await saveSharedDescriptions(worktree, resource, [
    { target: "column", column: sourceColumn, description: text },
  ]);
  if (hasProjectDescription && onSaveDocumentation) {
    await onSaveDocumentation((docs) => {
      delete docs.columns?.[outputKey]?.[outputColumn];
    });
  }
}

interface DescriptionProps {
  output: string;
  value: string;
  shared?: SharedEditContext;
  onSave?: SaveDocumentation;
  renderText?: (text: string) => ReactNode;
}

export function DatasetDescription({
  output,
  shared,
  onSave,
  ...props
}: DescriptionProps) {
  const t = useT();
  return (
    <div className="dataset-description-body">
      <InlineText
        {...props}
        shared={shared}
        label={t("datasetDocs")}
        placeholder={t("addDatasetDescription")}
        onSave={
          onSave &&
          ((text) =>
            onSave((docs) => {
              if (text) (docs.datasets ??= {})[output] = text;
              else delete docs.datasets?.[output];
            }))
        }
      />
    </div>
  );
}

export function ColumnDescription({
  output,
  column,
  inherited,
  shared,
  linkOrigin,
  onSave,
  ...props
}: DescriptionProps & {
  column: string;
  inherited?: InheritedDescription;
  linkOrigin: (node: string, name: string) => ReactNode;
}) {
  const t = useT();
  return (
    <>
      <InlineText
        {...props}
        shared={shared}
        label={`${t("columnDocs")}: ${column}`}
        placeholder={t("addDescription")}
        fallback={shared ? shared.resolved.description : inherited?.text}
        onSave={
          onSave &&
          ((text) =>
            onSave((docs) => {
              if (text) ((docs.columns ??= {})[output] ??= {})[column] = text;
              else delete docs.columns?.[output]?.[column];
            }))
        }
      />
      {!shared && !props.value && inherited && (
        <InheritedFrom
          origin={inherited}
          link={(name) => linkOrigin(inherited.node, name)}
        />
      )}
    </>
  );
}

/**
 * Text shown at once and edited in place with the pencil. On a connection-backed
 * source, offers saving to every project reading the resource or only this project.
 */
export function InlineText({
  value,
  label,
  placeholder,
  fallback,
  shared,
  renderText,
  onSave,
}: {
  value: string;
  label: string;
  placeholder: string;
  fallback?: string;
  shared?: SharedEditContext;
  renderText?: (text: string) => ReactNode;
  onSave?: (text: string) => Promise<unknown>;
}) {
  const t = useT();
  const scopeName = useId();
  const [draft, setDraft] = useState<string | null>(null);
  const [scope, setScope] = useState<"shared" | "project">("shared");
  const { pending, error, run } = useAsyncAction();
  const revealEditor = useCallback((form: HTMLFormElement | null) => {
    form?.scrollIntoView?.({ block: "nearest" });
  }, []);
  // Closing the editor gives the focus back to the pencil that opened it.
  const editing = useRef(false);
  const focusBack = useCallback((button: HTMLButtonElement | null) => {
    if (button && editing.current) {
      editing.current = false;
      button.focus();
    }
  }, []);

  const effectiveResolved = shared
    ? resolveLiveText(value, shared.resolved, shared.stale)
    : undefined;
  const displayedText = effectiveResolved
    ? effectiveResolved.description
    : value || fallback || "";
  const content = renderText ? renderText(displayedText) : displayedText;
  const canEditShared = Boolean(
    shared?.resource.can_edit_shared && shared.onSaveShared,
  );
  const hasFallback = Boolean(
    effectiveResolved &&
    effectiveResolved.origin === "project" &&
    (effectiveResolved.shared_description ||
      effectiveResolved.database_comment),
  );
  const projectOnlySubtitle =
    shared && effectiveResolved
      ? (effectiveResolved.shared_description
          ? t("saveScopeReplacesShared")
          : effectiveResolved.database_comment
            ? t("saveScopeReplacesDatabase")
            : t("saveScopeProjectOnly")
        ).replace("{project}", shared.projectName)
      : "";

  const runUseShared = () => {
    if (!shared?.onUseShared) return;
    void run(async () => {
      try {
        await shared.onUseShared!();
        setDraft(null);
      } catch (err) {
        throw translatedError(t, err);
      }
    });
  };

  if (!onSave) {
    return (
      <>
        {content}
        {shared && effectiveResolved?.origin && (
          <DescriptionOriginLine
            resource={shared.resource}
            resolved={effectiveResolved}
          />
        )}
      </>
    );
  }

  if (draft !== null) {
    return (
      <form
        ref={revealEditor}
        className="inline-text editing"
        onSubmit={async (event) => {
          event.preventDefault();
          const trimmed = draft.trim();
          const ok = await run(async () => {
            try {
              if (shared && scope === "shared" && shared.onSaveShared) {
                await shared.onSaveShared(trimmed);
              } else {
                await onSave(trimmed);
              }
            } catch (err) {
              throw translatedError(t, err);
            }
          });
          if (ok) setDraft(null);
        }}
      >
        <textarea
          autoFocus
          aria-label={label}
          value={draft}
          placeholder={shared ? placeholder : fallback}
          rows={2}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Escape") {
              // Cancelling the edit consumes the key: the panel stays open.
              event.preventDefault();
              setDraft(null);
            }
            if (event.key === "Enter" && !event.shiftKey) {
              event.preventDefault();
              event.currentTarget.form?.requestSubmit();
            }
          }}
        />
        {shared && (
          <div
            className="description-scope"
            role="radiogroup"
            aria-label={t("saveScopeTitle")}
          >
            <span className="description-scope-title">
              {t("saveScopeTitle")}
            </span>
            {canEditShared ? (
              <>
                <label>
                  <input
                    type="radio"
                    name={scopeName}
                    checked={scope === "shared"}
                    disabled={pending}
                    onChange={() => setScope("shared")}
                  />
                  <span>
                    <b>
                      {t(
                        shared.resource.kind === "table"
                          ? "saveScopeEveryProjectTable"
                          : "saveScopeEveryProjectFile",
                      )}
                    </b>
                    <small>{formatOtherProjects(shared.resource, t)}</small>
                  </span>
                </label>
                <label>
                  <input
                    type="radio"
                    name={scopeName}
                    checked={scope === "project"}
                    disabled={pending}
                    onChange={() => setScope("project")}
                  />
                  <span>
                    <b>{t("saveScopeThisProject")}</b>
                    <small>{projectOnlySubtitle}</small>
                  </span>
                </label>
              </>
            ) : (
              <>
                <label>
                  <input type="radio" name={scopeName} checked readOnly />
                  <span>
                    <b>{t("saveScopeThisProject")}</b>
                    <small>{projectOnlySubtitle}</small>
                  </span>
                </label>
                {shared.resource.edit_reason === "admins_only" && (
                  <small className="scope-reason">
                    {t("sharedDescriptionsAdminOnlyReason").replace(
                      "{connection}",
                      shared.resource.connection_name,
                    )}
                  </small>
                )}
              </>
            )}
          </div>
        )}
        <div className="inline-text-actions">
          <button className="button primary small" disabled={pending}>
            {pending ? t("saving") : t("save")}
          </button>
          {hasFallback && shared?.onUseShared && (
            <button
              type="button"
              className="button secondary small"
              disabled={pending}
              onClick={runUseShared}
            >
              {t(
                effectiveResolved?.shared_description
                  ? "useSharedDescription"
                  : "useDatabaseComment",
              )}
            </button>
          )}
          {shared && <span className="spacer" />}
          <button
            type="button"
            className="text-button"
            onClick={() => setDraft(null)}
          >
            {t("cancel")}
          </button>
        </div>
        {error && <span className="notice error small">{error}</span>}
      </form>
    );
  }

  return (
    <>
      <div className="inline-text">
        {displayedText ? (
          <div>{content}</div>
        ) : (
          <span className="muted">{placeholder}</span>
        )}
        <button
          ref={focusBack}
          type="button"
          className="icon"
          title={`${t("edit")}: ${label}`}
          aria-label={`${t("edit")}: ${label}`}
          onClick={() => {
            editing.current = true;
            // Default to shared scope except when editing an existing project override of a shared text.
            const editingOverride =
              effectiveResolved?.origin === "project" &&
              Boolean(effectiveResolved.shared_description);
            setScope(canEditShared && !editingOverride ? "shared" : "project");
            setDraft(shared ? displayedText : value);
          }}
        >
          <Pencil size={12} />
        </button>
      </div>
      {shared && effectiveResolved?.origin && (
        <DescriptionOriginLine
          resource={shared.resource}
          resolved={effectiveResolved}
          pending={pending}
          onUseFallback={
            hasFallback && shared.onUseShared ? runUseShared : undefined
          }
        />
      )}
      {error && <span className="notice error small">{error}</span>}
    </>
  );
}
