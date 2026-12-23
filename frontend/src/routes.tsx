import type { ComponentType } from "react";
import { matchRoutes, redirect, type RouteObject } from "react-router";
import {
  APP_AUTHORIZATION_PATH,
  projectSettingsSections,
  settingsSections,
  userSettingsSections,
  userSettingsUrl,
  workspaceTabs,
  type PageHandle,
  type WorkspaceTab,
} from "./navigation";
import CatalogPage from "./pages/CatalogPage";
import JobsPage from "./pages/JobsPage";
import DocumentationPage from "./pages/DocumentationPage";
import FlowPage from "./pages/FlowPage";
import HistoryPage from "./pages/HistoryPage";
import HomePage from "./pages/HomePage";
import InstanceSettingsPage from "./pages/InstanceSettingsPage";
import ProjectSettingsPage from "./pages/ProjectSettingsPage";
import ProjectsPage from "./pages/ProjectsPage";
import RunApprovalPage from "./pages/RunApprovalPage";
import { NotFoundPage } from "./pages/PageStates";
import UserSettingsPage from "./pages/UserSettingsPage";
import VariablesPage from "./pages/VariablesPage";
import WorktreePage, { CodePage } from "./pages/WorktreePage";

const page = (
  path: string,
  handle: PageHandle,
  Component: ComponentType,
): RouteObject => ({ path, handle, Component });

const tabPages: Record<WorkspaceTab, ComponentType> = {
  flow: FlowPage,
  code: CodePage,
  documentation: DocumentationPage,
  variables: VariablesPage,
  history: HistoryPage,
};

/** The pages rendered inside the persistent App layout. */
export const pageRoutes: RouteObject[] = [
  { index: true, handle: { area: "home" }, Component: HomePage },
  page("projects", { area: "projects" }, ProjectsPage),
  page("catalog", { area: "catalog" }, CatalogPage),
  ...userSettingsSections.map(([section]) =>
    page(
      userSettingsUrl(section).slice(1),
      { area: "userSettings", section },
      UserSettingsPage,
    ),
  ),
  {
    path: "instance-settings",
    handle: { area: "instanceSettings" },
    loader: () => redirect("/instance-settings/users"),
  },
  ...settingsSections.map(([slug, section]) =>
    page(
      `instance-settings/${slug}`,
      { area: "instanceSettings", section },
      InstanceSettingsPage,
    ),
  ),
  {
    path: "projects/:projectId/settings",
    loader: ({ params, request }) =>
      redirect(
        `/projects/${params.projectId}/settings/participants${new URL(request.url).search}`,
      ),
  },
  ...projectSettingsSections.map(([section]) =>
    page(
      `projects/:projectId/settings/${section}`,
      { area: "projectSettings", section },
      ProjectSettingsPage,
    ),
  ),
  page("projects/:projectId/jobs", { area: "jobs" }, JobsPage),
  // The tabs of a working branch share its toolbar and code editor.
  {
    Component: WorktreePage,
    children: workspaceTabs.map((tab) =>
      page(
        `worktrees/:worktreeId/${tab}`,
        { area: "pipelines", tab },
        tabPages[tab],
      ),
    ),
  },
  page("run-approvals/:approvalId", { area: "runApproval" }, RunApprovalPage),
  // `App` renders this page outside the workspace, on the sign-in card.
  page(
    APP_AUTHORIZATION_PATH.slice(1),
    { area: "appAuthorization" },
    () => null,
  ),
  page("*", { area: "notFound" }, NotFoundPage),
];

function matchPage(pathname: string) {
  const match = matchRoutes(pageRoutes, pathname)?.at(-1);
  return (
    match && {
      ...(match.route.handle as PageHandle),
      worktreeId: match.params.worktreeId,
    }
  );
}

export function isWorktreePage(pathname: string, worktreeId: string) {
  const match = matchPage(pathname);
  return match?.area === "pipelines" && match.worktreeId === worktreeId;
}

/** Accept only application routes, the non-secret environment selection and app authorization requests. */
export function signInReturn(value: string | null): string | null {
  if (
    !value ||
    !value.startsWith("/") ||
    value.startsWith("//") ||
    value.includes("\\")
  )
    return null;
  const url = new URL(value, window.location.origin);
  if (url.origin !== window.location.origin) return null;
  // An app's authorization request lives in its query, which the server checks again.
  if (url.pathname === APP_AUTHORIZATION_PATH) return url.pathname + url.search;
  const area = matchPage(url.pathname)?.area;
  if (!area || area === "notFound" || area === "home") return null;
  const query = new URLSearchParams();
  const projectPage = area === "projectSettings" || area === "jobs";
  const catalogParams = new Set(["connection", "kind", "schema", "name", "q"]);
  for (const [key, value] of url.searchParams) {
    if (
      (key === "environment" && (area === "pipelines" || projectPage)) ||
      (key === "worktree" && projectPage) ||
      (area === "catalog" && catalogParams.has(key))
    )
      query.set(key, value);
  }
  return url.pathname + (query.size ? `?${query}` : "");
}
