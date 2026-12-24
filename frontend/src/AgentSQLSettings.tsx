import { api, send } from "./api";
import { useT } from "./i18n";
import SettingsCard from "./SettingsCard";
import { useApiResource } from "./useApiResource";
import { useSettingsForm } from "./useSettingsForm";

type Configuration = { enabled: boolean };

/** Whether agents may write SQL on published datasets, over MCP and in the assistant. */
export default function AgentSQLSettings() {
  const t = useT();
  const settings = useApiResource<Configuration>("/agent-sql");
  const {
    config,
    change,
    pending,
    saved,
    submit,
    error: saveError,
  } = useSettingsForm(settings.data, async (config) => {
    settings.setData(
      await api<Configuration>("/agent-sql", send(config, "PUT")),
    );
  });
  return (
    <SettingsCard
      title={t("agentSql")}
      description={t("agentSqlDescription")}
      error={saveError || settings.error}
      loading={!config}
    >
      {config && (
        <form
          onSubmit={(event) => {
            event.preventDefault();
            void submit();
          }}
        >
          <label className="check-row">
            <input
              type="checkbox"
              checked={config.enabled}
              disabled={pending}
              aria-describedby="agent-sql-hint"
              onChange={(event) => change({ enabled: event.target.checked })}
            />
            {t("agentSqlAllow")}
          </label>
          <p className="muted" id="agent-sql-hint">
            {t("agentSqlHint")}
          </p>
          <button className="button primary" disabled={pending}>
            {t(pending ? "saving" : "saveAgentSql")}
          </button>
          {saved && <p role="status">{t("agentSqlSaved")}</p>}
        </form>
      )}
    </SettingsCard>
  );
}
