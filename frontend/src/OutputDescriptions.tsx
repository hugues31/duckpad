import { Pencil } from "lucide-react";
import { useCallback, useRef, useState, type ReactNode } from "react";
import {
  formatOtherProjects,
  type InheritedDescription,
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
  onSaveShared?: (text: string) => Promise<unknown>;
  onUseShared?: () => Promise<unknown>;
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
function InlineText({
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

  const displayedText = shared
    ? shared.resolved.description
    : value || fallback || "";
  const content = renderText ? renderText(displayedText) : displayedText;
  const canEditShared = Boolean(
    shared?.resource.can_edit_shared && shared.onSaveShared,
  );
  const hasFallback = Boolean(
    shared &&
    shared.resolved.origin === "project" &&
    (shared.resolved.shared_description || shared.resolved.database_comment),
  );
  const projectOnlySubtitle = shared
    ? (shared.resolved.shared_description
        ? t("saveScopeReplacesShared")
        : shared.resolved.database_comment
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
        {shared && shared.resolved.origin && (
          <DescriptionOriginLine
            resource={shared.resource}
            resolved={shared.resolved}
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
                    name={`scope-${label}`}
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
                    name={`scope-${label}`}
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
                  <input
                    type="radio"
                    name={`scope-${label}`}
                    checked
                    readOnly
                  />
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
                shared.resolved.shared_description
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
            setScope(canEditShared ? "shared" : "project");
            setDraft(shared ? displayedText : value);
          }}
        >
          <Pencil size={12} />
        </button>
      </div>
      {shared && shared.resolved.origin && (
        <DescriptionOriginLine
          resource={shared.resource}
          resolved={shared.resolved}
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
