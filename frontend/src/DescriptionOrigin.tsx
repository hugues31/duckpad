import { Database, Folder, MessageSquareText, PencilLine } from "lucide-react";
import type { ResolvedText, SharedResourceInfo } from "./columnDocumentation";
import { useT } from "./i18n";

/**
 * Origin line displayed under a table, file or column description on a
 * connection-backed source: database comment, shared description, or project
 * override with a quick action to revert to the shared/database text.
 */
export default function DescriptionOriginLine({
  resource,
  resolved,
  pending,
  onUseFallback,
}: {
  resource: SharedResourceInfo;
  resolved: ResolvedText;
  pending?: boolean;
  onUseFallback?: () => void;
}) {
  const t = useT();
  if (!resolved.origin) return null;
  if (resolved.origin === "database") {
    return (
      <small className="description-origin">
        <MessageSquareText size={12} aria-hidden="true" />
        <span>{t("originDatabaseComment")}</span>
      </small>
    );
  }
  if (resolved.origin === "shared") {
    const Icon = resource.kind === "table" ? Database : Folder;
    return (
      <small className="description-origin">
        <Icon size={12} aria-hidden="true" />
        <span>
          {t("originSharedDescription")} ·{" "}
          <span className="origin-connection">{resource.connection_name}</span>
        </span>
      </small>
    );
  }
  const replacesShared = Boolean(resolved.shared_description);
  const replacesDatabase =
    !replacesShared && Boolean(resolved.database_comment);
  return (
    <small className="description-origin project">
      <PencilLine size={12} aria-hidden="true" />
      <span>
        {t("originProjectWritten")}
        {replacesShared && (
          <>
            {" · "}
            {t("originReplacesShared")}
            {onUseFallback && (
              <>
                {" · "}
                <button
                  type="button"
                  className="text-button"
                  disabled={pending}
                  onClick={onUseFallback}
                >
                  {t("useSharedDescription")}
                </button>
              </>
            )}
          </>
        )}
        {replacesDatabase && (
          <>
            {" · "}
            {t("originReplacesDatabase")}
            {onUseFallback && (
              <>
                {" · "}
                <button
                  type="button"
                  className="text-button"
                  disabled={pending}
                  onClick={onUseFallback}
                >
                  {t("useDatabaseComment")}
                </button>
              </>
            )}
          </>
        )}
      </span>
    </small>
  );
}
