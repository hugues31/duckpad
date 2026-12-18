import {
  useCallback,
  useEffect,
  useEffectEvent,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  Outlet,
  useBeforeUnload,
  useBlocker,
  useLocation,
  useNavigate,
} from "react-router";
import { Loader2 } from "lucide-react";
import {
  api,
  onSessionExpired,
  retainedConflict,
  send,
  sessionExpired,
  signedIn,
} from "./api";
import AppAuthorization from "./AppAuthorization";
import AssistantChat from "./AssistantChat";
import DuckMark from "./DuckMark";
import ErrorBoundary from "./ErrorBoundary";
import { I18n, useT } from "./i18n";
import LoginPage from "./LoginPage";
import ModalHost, { type ModalState } from "./ModalHost";
import { Modal } from "./modals";
import { PageLoading } from "./pages/PageStates";
import {
  APP_AUTHORIZATION_PATH,
  SSO_RETURN_KEY,
  usePageRoute,
  worktreeUrl,
  type WorkspaceTab,
} from "./navigation";
import { usePreferences, type Preferences } from "./preferences";
import { isWorktreePage, signInReturn } from "./routes";
import InstanceSearch from "./Search";
import { useSearchShortcut } from "./searchShortcuts";
import { ShellContext, type Shell } from "./shell";
import { Toast, useToast } from "./Toast";
import TopBar from "./TopBar";
import ProjectTabs from "./ProjectTabs";
import type { User, Workspace } from "./types";
import { usePolling } from "./usePolling";
import { usePanelVisibility } from "./WorkspacePanels";
import {
  DraftContext,
  useDraftRegistry,
  type DraftRegistry,
  type DraftScope,
} from "./useRevisionDraft";
import { useWorktree, WorktreeProvider } from "./worktree";

const WORKSPACE_INTERVAL = 5000;

/** The persistent layout around every page of `routes.tsx`. */
export default function App() {
  const preferences = usePreferences();
  const drafts = useDraftRegistry();
  const language = useMemo(
    () => ({
      language: preferences.language,
      setLanguage: preferences.setLanguage,
    }),
    [preferences.language, preferences.setLanguage],
  );
  return (
    <I18n.Provider value={language}>
      <DraftContext.Provider value={drafts.register}>
        <ErrorBoundary>
          <Session preferences={preferences} drafts={drafts} />
        </ErrorBoundary>
      </DraftContext.Provider>
    </I18n.Provider>
  );
}

/**
 * Show the sign-in page until the API accepts the session. A session that ends
 * while signed in is renewed over the mounted workspace, which keeps its drafts.
 */
function Session({
  preferences,
  drafts,
}: {
  preferences: Preferences;
  /** Unsaved drafts of the mounted editors. */
  drafts: DraftRegistry;
}) {
  // The signed-in account: undefined until known, null when signed out.
  const [account, setAccount] = useState<User | null>();
  const [expired, setExpired] = useState(false);
  const { pathname } = useLocation();
  const [signInDestination] = useState(() =>
    signInReturn(sessionStorage.getItem(SSO_RETURN_KEY)),
  );
  const signIn = useCallback((user: User) => {
    signedIn();
    setAccount(user);
    setExpired(false);
  }, []);
  const endSession = useCallback(() => {
    setAccount(null);
    setExpired(false);
  }, []);
  useEffect(() => onSessionExpired(() => setExpired(true)), []);
  useEffect(() => {
    api<User>("/session").then(signIn, endSession);
  }, [signIn, endSession]);
  usePageTitle();
  if (account === undefined)
    return (
      <div className="startup">
        <DuckMark size={48} />
        <Loader2 className="spin" />
      </div>
    );
  if (!account)
    return <LoginPage preferences={preferences} onSuccess={signIn} />;
  const renewal = expired && (
    <SessionRenewal
      preferences={preferences}
      username={account.username}
      onSuccess={(user) => {
        if (user.id !== account.id) {
          // Another account must not save the drafts of this one.
          drafts.discard();
          signIn(user);
          return;
        }
        signedIn();
        setExpired(false);
        void drafts.resume();
      }}
    />
  );
  // Apps ask for access outside the workspace, on the sign-in card.
  if (pathname === APP_AUTHORIZATION_PATH)
    return (
      <>
        <AppAuthorization preferences={preferences} onSignOut={endSession} />
        {renewal}
      </>
    );
  return (
    <>
      <SignedIn
        // Signing in with another account starts its own workspace.
        key={account.id}
        preferences={preferences}
        drafts={drafts}
        signInDestination={signInDestination}
        endSession={endSession}
        expired={expired}
      />
      {renewal}
    </>
  );
}

/** The sign-in page over a workspace whose session ended. */
function SessionRenewal({
  preferences,
  username,
  onSuccess,
}: {
  preferences: Preferences;
  username: string;
  onSuccess: (user: User) => void;
}) {
  const t = useT();
  return (
    <div
      className="session-renewal"
      role="dialog"
      aria-modal="true"
      aria-label={t("sessionEnded")}
    >
      <LoginPage
        preferences={preferences}
        onSuccess={onSuccess}
        username={username}
        notice={t("sessionEndedHint")}
      />
    </div>
  );
}

function usePageTitle() {
  const t = useT();
  const { area, tab = "flow" } = usePageRoute();
  const title = t(
    area === "pipelines"
      ? tab
      : area === "home"
        ? "projects"
        : area === "notFound"
          ? "routeNotFound"
          : area,
  );
  useEffect(() => {
    document.title = `${title} · Duckpad`;
  }, [title]);
}

/** The workspace, the open working branch and the dialogs of a session. */
function SignedIn({
  preferences,
  drafts,
  signInDestination,
  endSession,
  expired,
}: {
  preferences: Preferences;
  drafts: DraftRegistry;
  signInDestination: string | null;
  endSession: () => void;
  /** The session ended: the workspace waits, inert, for the user to sign in again. */
  expired: boolean;
}) {
  const { message, notify, dismiss } = useToast();
  const [workspace, setWorkspace] = useState<Workspace | null>(null);
  const [modal, setModal] = useState<ModalState | null>(null);
  const [searchOpen, setSearchOpen] = useState(false);
  const route = usePageRoute();
  const location = useLocation();
  const navigate = useNavigate();
  const worktree = (route.area === "pipelines" && route.worktreeId) || "";
  const tab = route.tab || "flow";
  const environments = workspace?.catalog.environments || [];
  const requestedEnvironment = new URLSearchParams(location.search).get(
    "environment",
  );
  const environment =
    requestedEnvironment && environments.includes(requestedEnvironment)
      ? requestedEnvironment
      : environments[0] || "";
  // Project tabs carry their branch in the URL; other pages return to the
  // last open pipeline. A project page without branch context uses the branch
  // of that project opened last, then main.
  const [lastWorktree, setLastWorktree] = useState("");
  if (worktree && worktree !== lastWorktree) setLastWorktree(worktree);
  const last = workspace?.worktrees.find((w) => w.id === lastWorktree);
  const settingsProject =
    route.area === "projectSettings" || route.area === "jobs"
      ? workspace?.projects.find((p) => p.id === route.projectId)
      : undefined;
  const projectWorktree = (id: string | null) =>
    workspace?.worktrees.find(
      (w) => w.id === id && w.project === settingsProject?.id,
    )?.id;
  const contextWorktree = settingsProject
    ? projectWorktree(new URLSearchParams(location.search).get("worktree")) ||
      projectWorktree(lastWorktree) ||
      settingsProject.main
    : "";
  const pipeline = contextWorktree || last?.id;
  const worktreeSettings =
    route.area === "projectSettings" &&
    ["partitions", "extensions", "python"].includes(route.section || "");
  const openSearch = useCallback(() => setSearchOpen(true), []);
  useSearchShortcut(workspace ? "k" : undefined, openSearch);
  const closeModal = useCallback(() => setModal(null), []);
  const flowPanels = usePanelVisibility();

  const refreshWorkspace = useCallback(async () => {
    const value = await api<Workspace>("/workspace");
    setWorkspace((previous) =>
      JSON.stringify(previous) === JSON.stringify(value) ? previous : value,
    );
    return value;
  }, []);
  useEffect(() => {
    api<Workspace>("/workspace").then(setWorkspace, (e) =>
      notify(e.message, true),
    );
  }, [notify]);
  // Membership and branch changes made elsewhere appear without a reload.
  usePolling(
    useCallback(async () => {
      await refreshWorkspace();
    }, [refreshWorkspace]),
    { interval: WORKSPACE_INTERVAL, delay: WORKSPACE_INTERVAL },
  );
  const unknownEnvironment =
    !!workspace &&
    !!requestedEnvironment &&
    requestedEnvironment !== environment;
  useEffect(() => {
    if (worktree && unknownEnvironment)
      void navigate(worktreeUrl(worktree, tab, environment), {
        replace: true,
      });
  }, [worktree, unknownEnvironment, tab, environment, navigate]);
  // A dialog belongs to the page that opened it.
  const [modalPage, setModalPage] = useState(location.pathname);
  if (location.pathname !== modalPage) {
    setModalPage(location.pathname);
    setModal(null);
  }

  const shell = useMemo<Shell>(
    () => ({
      workspace,
      refreshWorkspace,
      environment,
      preferences,
      drafts,
      flowPanels,
      signInDestination,
      notify,
      openModal: setModal,
      closeModal,
      openWorktree: (id: string, target: WorkspaceTab = "flow") =>
        void navigate(worktreeUrl(id, target, environment)),
      endSession,
    }),
    [
      workspace,
      refreshWorkspace,
      environment,
      preferences,
      drafts,
      flowPanels,
      signInDestination,
      notify,
      closeModal,
      navigate,
      endSession,
    ],
  );
  const [signingOut, setSigningOut] = useState(false);
  const signOut = async () => {
    try {
      await api("/logout", send({}));
      endSession();
    } catch (e) {
      if (sessionExpired(e)) endSession();
      else notify((e as Error).message, true);
    }
  };
  return (
    <ShellContext.Provider value={shell}>
      <WorktreeProvider
        worktree={
          worktree ||
          (worktreeSettings
            ? contextWorktree
            : modal && "worktree" in modal
              ? modal.worktree
              : "")
        }
      >
        <div className="app-shell" inert={expired}>
          <div className="workspace-shell">
            <TopBar
              pipelineUrl={
                pipeline
                  ? worktreeUrl(pipeline, "flow", environment)
                  : "/projects"
              }
              onSearch={openSearch}
              onSignOut={() => setSigningOut(true)}
            />
            {searchOpen && workspace && (
              <InstanceSearch
                currentWorktree={worktree || contextWorktree}
                workspace={workspace}
                environment={environment}
                onClose={() => setSearchOpen(false)}
              />
            )}
            {settingsProject && contextWorktree && (
              <div className="flow-toolbar project-toolbar">
                <ProjectTabs
                  project={settingsProject.id}
                  worktree={contextWorktree}
                  environment={environment}
                />
              </div>
            )}
            {workspace ? <Outlet /> : <PageLoading />}
          </div>
          <AssistantChat />
          <NavigationGuard drafts={drafts} />
          {signingOut && (
            <LeaveGuard
              drafts={drafts}
              hint="signOutHint"
              leave="discardAndSignOut"
              onFinish={(leave) => {
                setSigningOut(false);
                if (leave) void signOut();
              }}
            />
          )}
          <PageFocus ready={!!workspace} />
          <Toast message={message} onDismiss={dismiss} />
          <ModalHost modal={modal} onClose={closeModal} />
        </div>
      </WorktreeProvider>
    </ShellContext.Provider>
  );
}

/** Finish autosaves before navigation; confirm only edits that can still be discarded. */
function NavigationGuard({ drafts }: { drafts: DraftRegistry }) {
  const { area, section } = usePageRoute();
  const { id: worktree, saving } = useWorktree();
  const blocker = useBlocker(({ currentLocation, nextLocation }) => {
    // Router history can advance before an unmounted editor's cleanup runs.
    // Only drafts belonging to the page being left may block a transition.
    const leavesPage = currentLocation.pathname !== nextLocation.pathname;
    if (!isWorktreePage(currentLocation.pathname, worktree)) {
      const changesPartitionContext =
        section === "partitions" &&
        ["worktree", "environment"].some(
          (key) =>
            new URLSearchParams(currentLocation.search).get(key) !==
            new URLSearchParams(nextLocation.search).get(key),
        );
      return (
        (area === "projectSettings" || area === "instanceSettings") &&
        (leavesPage || changesPartitionContext) &&
        (drafts.dirty("page") || saving)
      );
    }
    const leavesWorktree = !isWorktreePage(nextLocation.pathname, worktree);
    return (
      (drafts.dirty("worktree") && leavesWorktree) ||
      ((drafts.dirty("page") || saving) && leavesPage)
    );
  });
  useBeforeUnload(
    useCallback(
      (event: BeforeUnloadEvent) => {
        if (drafts.dirty() || saving) event.preventDefault();
      },
      [drafts, saving],
    ),
  );
  if (blocker.state !== "blocked") return null;
  return (
    <PendingNavigation
      key={blocker.location.key}
      blocker={blocker}
      drafts={drafts}
    />
  );
}

function PendingNavigation({
  blocker,
  drafts,
}: {
  blocker: Extract<ReturnType<typeof useBlocker>, { state: "blocked" }>;
  drafts: DraftRegistry;
}) {
  const navigate = useNavigate();
  const { id: worktree } = useWorktree();
  const finish = useCallback(
    (leave: boolean) => {
      if (!leave) return blocker.reset();
      try {
        blocker.proceed();
      } catch {
        // The router renders blocker changes in a transition. A navigation that
        // completed meanwhile, such as a command selecting what it created,
        // already released this one: replay it rather than proceed.
        void navigate(blocker.location);
      }
    },
    [blocker, navigate],
  );
  return (
    <LeaveGuard
      drafts={drafts}
      scope={
        isWorktreePage(blocker.location.pathname, worktree) ? "page" : undefined
      }
      hint="leavePageHint"
      leave="leavePage"
      onFinish={finish}
    />
  );
}

/**
 * Finish the saves and autosaves of the drafts that leaving closes, then leave,
 * or ask whether to discard what could not be saved.
 */
function LeaveGuard({
  drafts,
  scope,
  hint,
  leave,
  onFinish,
}: {
  drafts: DraftRegistry;
  /** The drafts that leaving closes; all of them by default. */
  scope?: DraftScope;
  hint: "leavePageHint" | "signOutHint";
  leave: "leavePage" | "discardAndSignOut";
  onFinish: (leave: boolean) => void;
}) {
  const t = useT();
  const { flush, saving } = useWorktree();
  const [pending, setPending] = useState(true);
  const [error, setError] = useState<Error | null>(null);
  const finished = useRef(false);
  const finish = useCallback(
    (leave: boolean) => {
      // Discard updates the registry before the route unmounts. Resolve each
      // request to leave only once, even if that update reruns the effect.
      if (finished.current) return;
      finished.current = true;
      onFinish(leave);
    },
    [onFinish],
  );
  const settle = useEffectEvent(async () => {
    // Back can leave a field focused. Finish its blur now, so focusing an
    // error dialog cannot start another save after the failure was reported.
    const blur = () => {
      if (document.activeElement instanceof HTMLElement)
        document.activeElement.blur();
    };
    blur();
    // A tab click can blur a field before the router blocks it. That request
    // cannot be discarded: wait for it, then save any remaining automatic drafts.
    try {
      await flush();
      await drafts.autosave(scope);
      await flush();
    } catch (error) {
      // The user may have resumed typing while the save was pending. Settle
      // that field's blur too, before offering a choice about what remains.
      blur();
      await Promise.resolve();
      await flush().catch(() => undefined);
      throw error;
    }
  });
  useEffect(() => {
    let live = true;
    settle()
      .catch((error: Error) => {
        if (live) setError(error);
      })
      .finally(() => {
        if (live) setPending(false);
      });
    return () => {
      live = false;
    };
  }, []);
  const confirm =
    drafts.requiresConfirmation(scope) || (!!error && drafts.dirty(scope));
  useEffect(() => {
    if (!pending && !saving && !confirm) finish(true);
  }, [pending, saving, confirm, finish]);
  // The toolbar shows Saving while the original page remains mounted.
  // Do not offer to discard a write that has already reached the server.
  if (pending || saving || !confirm) return null;
  return (
    <Modal title={t("unsavedChanges")} onClose={() => finish(false)}>
      {error && (
        <p className="notice error">
          {/* The conflict retained that draft; saving it again would not help. */}
          {retainedConflict(error) ? t("resolveConflictFirst") : error.message}
        </p>
      )}
      <p>{t(hint)}</p>
      <footer>
        <button
          className="button secondary"
          autoFocus
          onClick={() => finish(false)}
        >
          {t("stayOnPage")}
        </button>
        <button
          className="button primary"
          onClick={() => {
            // Discard explicitly even if Back interrupts the route render.
            drafts.discard(scope);
            finish(true);
          }}
        >
          {t(leave)}
        </button>
      </footer>
    </Modal>
  );
}

/** Move the focus to the heading of each newly opened page. */
function PageFocus({ ready }: { ready: boolean }) {
  const { pathname } = useLocation();
  const loaded = !!useWorktree().snapshot;
  useEffect(() => {
    if (!ready) return;
    const frame = requestAnimationFrame(() => {
      // Do not steal focus if the user already reached a control on the new page.
      if (
        document.activeElement !== document.body &&
        !document.activeElement?.closest(".topbar")
      )
        return;
      // Project pages focus their heading rather than the shared tab bar.
      const target = document.querySelector<HTMLElement>(
        "h1, .flow-toolbar:not(.project-toolbar), .empty-state",
      );
      if (target) {
        target.tabIndex = -1;
        // Styles hide the focus ring of these noninteractive targets.
        target.dataset.routeFocus = "";
        target.focus({ preventScroll: true });
      }
    });
    return () => cancelAnimationFrame(frame);
  }, [pathname, ready, loaded]);
  return null;
}
