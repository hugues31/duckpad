import SettingsLayout from "./SettingsLayout";
import { NavLink } from "react-router";
import {
  Activity,
  Bell,
  Blocks,
  Cpu,
  MessageSquare,
  Database,
  GitBranch,
  KeyRound,
  Server,
  Users,
} from "lucide-react";
import { settingsSections } from "./navigation";
import AgentSQLSettings from "./AgentSQLSettings";
import AssistantSettings from "./AssistantSettings";
import UsersPage from "./UsersPage";
import ConnectionsPanel from "./ConnectionsPanel";
import EnvironmentsPanel from "./EnvironmentsPanel";
import ExtensionSettings from "./ExtensionSettings";
import GitHostsSettings from "./GitHostsSettings";
import InstanceMonitoring from "./InstanceMonitoring";
import NotificationSettings from "./NotificationSettings";
import { useT } from "./i18n";
import SQLResourceSettings from "./SQLResourceSettings";
import SSOSettings from "./SSOSettings";
import type { Connection, ConnectorEditor, Workspace } from "./types";

const sectionIcons = {
  monitoring: Activity,
  usersPermissions: Users,
  assistant: MessageSquare,
  ssoSettings: KeyRound,
  gitHosts: GitBranch,
  environments: Server,
  notifications: Bell,
  connections: Database,
  extensions: Blocks,
  sqlResources: Cpu,
};

export default function InstanceSettings({
  section,
  workspace,
  refresh,
  onConnectorEditor,
  onConnectionCreated,
}: {
  section: string;
  workspace: Workspace;
  refresh: () => Promise<void>;
  onConnectorEditor: (editor: ConnectorEditor) => void;
  onConnectionCreated?: (connection: Connection) => Promise<void>;
}) {
  const t = useT();
  return (
    <SettingsLayout
      title={t("instanceSettings")}
      eyebrow={t("instance")}
      description={t("instanceSettingsDescription")}
      contentKey={section}
      navigation={settingsSections.map(([slug, key]) => {
        const Icon = sectionIcons[key];
        return (
          <NavLink
            to={`/instance-settings/${slug}`}
            end
            key={key}
            className={section === key ? "active" : ""}
            aria-current={section === key ? "page" : undefined}
          >
            <Icon size={18} aria-hidden="true" />
            <span>{t(key)}</span>
          </NavLink>
        );
      })}
    >
      {section === "monitoring" && <InstanceMonitoring />}
      {section === "usersPermissions" && <UsersPage refresh={refresh} />}
      {section === "assistant" && (
        <>
          <AssistantSettings />
          <AgentSQLSettings />
        </>
      )}
      {section === "extensions" && <ExtensionSettings />}
      {section === "sqlResources" && <SQLResourceSettings />}
      {section === "ssoSettings" && <SSOSettings />}
      {section === "gitHosts" && <GitHostsSettings />}
      {section === "notifications" && <NotificationSettings />}
      {section === "environments" && (
        <EnvironmentsPanel
          environments={workspace.catalog.environment_details}
          refresh={refresh}
        />
      )}
      {section === "connections" && (
        <ConnectionsPanel
          workspace={workspace}
          refresh={refresh}
          onEditor={onConnectorEditor}
          onCreated={onConnectionCreated}
        />
      )}
    </SettingsLayout>
  );
}
