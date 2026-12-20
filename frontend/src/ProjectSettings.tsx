import {
  Code2,
  Database,
  Layers,
  Puzzle,
  Settings as SettingsIcon,
  Users,
} from "lucide-react";
import { useCallback, useState } from "react";
import { NavLink, useLocation } from "react-router";
import { api, send } from "./api";
import { useT } from "./i18n";
import { ConfirmModal } from "./modals";
import { projectSettingsSections, projectSettingsUrl } from "./navigation";
import { PartitionSettings } from "./PartitionControls";
import ProjectConnections from "./ProjectConnections";
import ProjectExtensions from "./ProjectExtensions";
import ProjectGeneralSettings from "./ProjectGeneralSettings";
import ProjectParticipants from "./ProjectParticipants";
import ProjectPythonSettings from "./ProjectPythonSettings";
import type { Confirmation, Settings } from "./projectSettingsTypes";
import SettingsLayout from "./SettingsLayout";
import { toast } from "./toasts";
import type { Workspace } from "./types";
import { useApiResource } from "./useApiResource";
import { useAsyncAction } from "./useAsyncAction";
import { useSettingsForm } from "./useSettingsForm";

const sectionIcons = {
  participants: Users,
  connections: Database,
  python: Code2,
  partitions: Layers,
  extensions: Puzzle,
  general: SettingsIcon,
};

const NO_PYTHON = { enabled: false, allow_builds: false };
const NO_CONNECTIONS: string[] = [];
/** Connection grants form a set: their order does not matter. */
const sameConnections = (a: string[], b: string[]) =>
  a.length === b.length && a.every((id) => b.includes(id));

interface ProjectSettingsProps {
  project: string;
  section?: string;
  workspace: Workspace;
  refresh: () => Promise<unknown>;
  onDeleted: () => void;
  onGit?: () => void;
}

/** Keep project metadata in place while each section starts with fresh forms. */
export default function ProjectSettings({
  project,
  section = "participants",
  ...props
}: ProjectSettingsProps) {
  const t = useT();
  const { search } = useLocation();
  const {
    data: settings,
    setData: setSettings,
    error,
  } = useApiResource<Settings>(`/projects/${project}/settings`, {
    refresh: section,
  });
  return (
    <SettingsLayout
      className="project-settings"
      title={t("projectSettings")}
      eyebrow={settings?.project.name || t("project")}
      description={t("projectAccessHint")}
      contentKey={section}
      badge={
        settings && (
          <span className="access-badge active">
            {t(`role_${settings.role}`)}
          </span>
        )
      }
      navigation={projectSettingsSections.map(([slug, label]) => {
        const Icon = sectionIcons[slug];
        return (
          <NavLink
            key={slug}
            to={`${projectSettingsUrl(project, slug)}${search}`}
            end
          >
            <Icon size={18} aria-hidden="true" />
            <span>{t(label)}</span>
          </NavLink>
        );
      })}
    >
      {error && (
        <div className="notice error" role="alert">
          {error}
        </div>
      )}
      <ProjectSettingsSection
        {...props}
        project={project}
        section={section}
        settings={settings}
        setSettings={setSettings}
      />
    </SettingsLayout>
  );
}

/** Project access, runtime policies, branch partitions and general settings. */
function ProjectSettingsSection({
  project,
  section,
  workspace,
  refresh,
  onDeleted,
  onGit,
  settings,
  setSettings,
}: ProjectSettingsProps & {
  settings: Settings | null;
  setSettings: (settings: Settings) => void;
}) {
  const t = useT();
  const [confirmation, setConfirmation] = useState<Confirmation | null>(null);
  const { pending, error, run } = useAsyncAction();
  const read = useCallback(
    () => api<Settings>(`/projects/${project}/settings`),
    [project],
  );
  // Reloads after other changes keep unsaved grants, which guard navigation.
  const grants = useSettingsForm<string[]>(
    settings?.connections ?? NO_CONNECTIONS,
    async (connections) => {
      await api(
        `/projects/${project}/connections`,
        send({ connections }, "PUT"),
      );
      setSettings(await read());
    },
    { equal: sameConnections },
  );
  const python = useSettingsForm(
    settings?.python ?? NO_PYTHON,
    async (policy) => {
      await api(`/projects/${project}/python`, send(policy, "PUT"));
      setSettings(await read());
    },
    {
      equal: (a, b) =>
        a.enabled === b.enabled && a.allow_builds === b.allow_builds,
    },
  );
  const reload = async () => {
    setSettings(await read());
    await refresh();
  };
  const act = (action: () => Promise<unknown>) =>
    run(async () => {
      await action();
      await reload();
    });
  // Section saves publish the settings they wrote; only the workspace refreshes.
  const saveSection = (persist: () => Promise<void>) =>
    void run(async () => {
      await persist();
      await refresh();
    });
  const deleteProject = async () => {
    await api(`/projects/${project}`, { method: "DELETE" });
    // Unsaved grants of a deleted project must not hold back leaving its page.
    grants.discard();
    python.discard();
    await refresh();
    onDeleted();
    toast.success(
      t("projectDeleted").replace("{name}", settings?.project.name ?? project),
    );
  };
  const admin = settings?.role === "admin";
  const instanceAdmin = workspace.user.role === "admin";
  const available =
    settings?.users.filter(
      (u) => !settings.members.some((m) => m.id === u.id),
    ) || [];
  return (
    <>
      {error && (
        <div className="notice error" role="alert">
          {error}
        </div>
      )}
      {section === "partitions" && <PartitionSettings />}
      {section === "extensions" && <ProjectExtensions />}
      {section === "participants" && (
        <ProjectParticipants
          admin={admin}
          act={act}
          project={project}
          available={available}
          pending={pending}
          settings={settings}
          setConfirmation={setConfirmation}
        />
      )}
      {/* Drafts start from the loaded settings, so an early edit cannot drop saved values. */}
      {section === "connections" && settings && (
        <ProjectConnections
          instanceAdmin={instanceAdmin}
          workspace={workspace}
          grants={grants}
          pending={pending}
          onSave={() => saveSection(grants.persist)}
        />
      )}
      {section === "python" && settings && (
        <ProjectPythonSettings
          instanceAdmin={instanceAdmin}
          python={python}
          pending={pending}
          onSave={() => saveSection(python.persist)}
          project={project}
        />
      )}
      {section === "general" && (
        <ProjectGeneralSettings
          onGit={onGit}
          settings={settings}
          admin={admin}
          setConfirmation={setConfirmation}
        />
      )}

      {confirmation && (
        <ConfirmModal
          title={t(
            confirmation.kind === "delete" ? "deleteProject" : "removeAccess",
          )}
          confirmLabel={t("confirm")}
          onClose={() => setConfirmation(null)}
          onConfirm={async () => {
            if (confirmation.kind === "delete") return deleteProject();
            await api(
              `/projects/${project}/members/${confirmation.member.id}`,
              { method: "DELETE" },
            );
            toast.success(
              t("accessRemoved").replace(
                "{name}",
                confirmation.member.username,
              ),
            );
            // The dialog closes on success; the page reports a failed reload.
            void run(reload);
          }}
        >
          <p>
            {t(
              confirmation.kind === "delete"
                ? "confirmDeleteProject"
                : "confirmRemoveAccess",
            )}{" "}
            <strong>
              {confirmation.kind === "remove"
                ? confirmation.member.username
                : settings?.project.name}
            </strong>
          </p>
        </ConfirmModal>
      )}
    </>
  );
}
