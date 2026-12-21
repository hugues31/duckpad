import { AlertTriangle, GitCompareArrows } from "lucide-react";
import { useLanguage, useT } from "./i18n";
import type { Worktree } from "./worktree";

export default function GitSyncButton({
  remote: { data: state, error, reload },
  onClick,
}: {
  remote: Worktree["gitRemote"];
  onClick: () => void;
}) {
  const t = useT();
  const language = useLanguage();
  const status = state
    ? t(`sync_${state.state}`)
    : error
      ? `${t("sync_unavailable")}: ${error}`
      : t("loading");
  if (!state?.url && !error) return null;
  return (
    <button
      className="button secondary small git-status-button"
      aria-label={t("gitSynchronization")}
      title={`${t("gitSynchronization")} · ${status} · ${t("lastCheck")}: ${state?.checked ? new Date(state.checked).toLocaleString(language) : t("neverChecked")}`}
      onClick={() => {
        if (error) reload();
        onClick();
      }}
    >
      {error ? (
        <AlertTriangle size={15} aria-hidden="true" />
      ) : (
        <GitCompareArrows size={15} />
      )}
      <span>
        {state?.ahead !== null && state?.ahead !== undefined
          ? `↓${state.behind ?? "—"} ↑${state.ahead}`
          : t("gitSynchronization")}
      </span>
    </button>
  );
}
