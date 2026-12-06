import { Pencil } from "lucide-react";
import { useRef, useState, type ReactNode } from "react";
import type { InheritedDescription } from "./columnDocumentation";
import { useT } from "./i18n";
import InheritedFrom from "./InheritedFrom";
import type { Documentation } from "./types";
import { useAsyncAction } from "./useAsyncAction";

export type SaveDocumentation = (
  change: (documentation: Documentation) => void,
) => Promise<unknown>;

interface DescriptionProps {
  output: string;
  value: string;
  onSave?: SaveDocumentation;
  renderText?: (text: string) => ReactNode;
}

export function DatasetDescription({
  output,
  onSave,
  ...props
}: DescriptionProps) {
  const t = useT();
  return (
    <InlineText
      {...props}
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
  );
}

export function ColumnDescription({
  output,
  column,
  inherited,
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
        label={`${t("columnDocs")}: ${column}`}
        placeholder={t("addDescription")}
        fallback={inherited?.text}
        onSave={
          onSave &&
          ((text) =>
            onSave((docs) => {
              if (text) ((docs.columns ??= {})[output] ??= {})[column] = text;
              else delete docs.columns?.[output]?.[column];
            }))
        }
      />
      {!props.value && inherited && (
        <InheritedFrom
          origin={inherited}
          link={(name) => linkOrigin(inherited.node, name)}
        />
      )}
    </>
  );
}

/** Text shown at once and edited in place with the pencil, saved in documentation.json. */
function InlineText({
  value,
  label,
  placeholder,
  fallback,
  renderText,
  onSave,
}: {
  value: string;
  label: string;
  placeholder: string;
  fallback?: string;
  renderText?: (text: string) => ReactNode;
  onSave?: (text: string) => Promise<unknown>;
}) {
  const t = useT();
  const [draft, setDraft] = useState<string | null>(null);
  const { pending, error, run } = useAsyncAction();
  // Closing the editor gives the focus back to the pencil that opened it.
  const editing = useRef(false);
  const text = value || fallback || "";
  const content = renderText ? renderText(text) : text;
  if (!onSave) return content;
  if (draft !== null)
    return (
      <form
        className="inline-text editing"
        onSubmit={async (event) => {
          event.preventDefault();
          if (await run(() => onSave(draft.trim()))) setDraft(null);
        }}
      >
        <textarea
          autoFocus
          aria-label={label}
          value={draft}
          placeholder={fallback}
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
        <button className="button primary small" disabled={pending}>
          {pending ? t("saving") : t("save")}
        </button>
        <button
          type="button"
          className="text-button"
          onClick={() => setDraft(null)}
        >
          {t("cancel")}
        </button>
        {error && <span className="notice error small">{error}</span>}
      </form>
    );
  return (
    <div className="inline-text">
      {text ? (
        <div>{content}</div>
      ) : (
        <span className="muted">{placeholder}</span>
      )}
      <button
        ref={(button) => {
          if (button && editing.current) {
            editing.current = false;
            button.focus();
          }
        }}
        type="button"
        className="icon"
        title={`${t("edit")}: ${label}`}
        aria-label={`${t("edit")}: ${label}`}
        onClick={() => {
          editing.current = true;
          setDraft(value);
        }}
      >
        <Pencil size={12} />
      </button>
    </div>
  );
}
