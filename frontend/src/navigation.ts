import { useMatches } from "react-router";

export const workspaceTabs = [
  "flow",
  "code",
  "documentation",
  "variables",
  "history",
] as const;
export type WorkspaceTab = (typeof workspaceTabs)[number];
export const userSettingsSections = [
  ["preferences", "preferences"],
  ["password", "password"],
  ["ssh-key", "sshKey"],
  ["api-tokens", "apiTokens"],
  ["authorized-apps", "authorizedApps"],
] as const;
export const userSettingsUrl = (section: string) =>
  `/user-settings${section === "preferences" ? "" : `/${section}`}`;
export const settingsSections = [
  ["users", "usersPermissions"],
  ["sso", "ssoSettings"],
  ["assistant", "assistant"],
  ["git-hosts", "gitHosts"],
  ["environments", "environments"],
  ["notifications", "notifications"],
  ["connections", "connections"],
  ["extensions", "extensions"],
  ["sql-resources", "sqlResources"],
  ["monitoring", "monitoring"],
] as const;
export const projectSettingsSections = [
  ["participants", "participants"],
  ["connections", "connections"],
  ["python", "pythonExecution"],
  ["partitions", "partitions"],
  ["extensions", "extensions"],
  ["general", "generalSettings"],
] as const;
export type Area =
  | "home"
  | "projects"
  | "catalog"
  | "jobs"
  | "pipelines"
  | "instanceSettings"
  | "userSettings"
  | "projectSettings"
  | "appAuthorization"
  | "runApproval"
  | "notFound";
/** The `handle` of each page route, which `routes.tsx` defines. */
export interface PageHandle {
  area: Area;
  tab?: WorkspaceTab;
  section?: string;
}

export function usePageRoute() {
  const match = useMatches().at(-1)!;
  return {
    ...(match.handle as PageHandle),
    worktreeId: match.params.worktreeId,
    projectId: match.params.projectId,
  };
}

export function worktreeUrl(
  id: string,
  tab: WorkspaceTab = "flow",
  environment?: string,
  /** Extra query parameters, such as the node to reveal in the flow. */
  search: Record<string, string> = {},
) {
  const query = new URLSearchParams({
    ...(environment ? { environment } : {}),
    ...search,
  }).toString();
  return `/worktrees/${encodeURIComponent(id)}/${tab}${query ? `?${query}` : ""}`;
}

/** The query parameter of a Code tab URL naming the project file to open. */
export const CODE_FILE_PARAM = "file";

/** The Code tab of a working branch, opened on one project file. */
export const codeFileUrl = (id: string, file: string, environment?: string) =>
  worktreeUrl(id, "code", environment, { [CODE_FILE_PARAM]: file });

export const projectSettingsUrl = (project: string, section?: string) =>
  `/projects/${encodeURIComponent(project)}/settings${section ? `/${section}` : ""}`;

/** Project pages carry branch context without changing their project-wide scope. */
export function projectPageUrl(
  project: string,
  page: string,
  worktree: string,
  environment: string,
) {
  const query = new URLSearchParams({ worktree, environment });
  return `/projects/${encodeURIComponent(project)}/${page}?${query}`;
}

/** The page where editors review a run that an agent asks for. */
export const runApprovalUrl = (id: string) =>
  `/run-approvals/${encodeURIComponent(id)}`;

/** A table, view or storage file targeted by a Catalog URL. */
export interface CatalogResourceRef {
  connection: string;
  kind: "table" | "file";
  schema?: string;
  name: string;
}

/** Open the instance Catalog, optionally focused on one table or file. */
export function catalogUrl(target?: CatalogResourceRef) {
  if (!target) return "/catalog";
  const query = new URLSearchParams({
    connection: target.connection,
    kind: target.kind,
    ...(target.schema ? { schema: target.schema } : {}),
    name: target.name,
  }).toString();
  return `/catalog?${query}`;
}

export const SSO_RETURN_KEY = "duckpad-sign-in-return";

/** The OAuth authorization endpoint, where people allow apps to use the agent tools. */
export const APP_AUTHORIZATION_PATH = "/oauth/authorize";
