import { lazy, Suspense, useMemo, useState } from "react";
import { useLocation, useNavigate } from "react-router";
import { api, importProjectArchive, send, withQuery } from "./api";
import { translatedError } from "./problems";
import { CombinedResolutionDialog, ConflictDialog } from "./ConflictDialog";
import ConvertNodeDialog from "./ConvertNodeDialog";
import DuckMark from "./DuckMark";
import GitWorkspace from "./GitWorkspace";
import { useT } from "./i18n";
import LibraryDialog from "./LibraryDialog";
import { ConfirmModal, EditorModal, FormModal, Modal } from "./modals";
import { usePageRoute } from "./navigation";
import NewBranchModal from "./NewBranchModal";
import NewProjectModal from "./NewProjectModal";
import { nodeCodeContext, savedProblems } from "./codeContext";
import { compareUrl, publishUrl, reviewUrl } from "./comparisonRoute";
import { resolveNodePath } from "./graph";
import {
  nodeCode,
  nodeGraph,
  nodeSourcePath,
  setNodeCode,
  templateCode,
  templateCodePath,
} from "./nodeCode";
import { partitionRunLabels, PartitionRunSummary } from "./PartitionRunMenu";
import type { PartitionLaunchOptions } from "./partitions";
import SaveState from "./SaveState";
import { useShell } from "./shell";
import { toast } from "./toasts";
import type {
  Bundle,
  ConnectorEditor,
  Environment,
  Snapshot,
  Worktree,
} from "./types";
import { useApiResource } from "./useApiResource";
import { useAutosavedDraft } from "./useAutosavedDraft";
import { useInputColumns } from "./useInputColumns";
import { useSaveShortcut } from "./useSaveShortcut";
import PublicationDialog from "./PublicationDialog";
import ReplacedDatasets from "./ReplacedDatasets";
import { ScopeVariables } from "./VariableFields";
import { useWorktree } from "./worktree";

const CodeEditor = lazy(() => import("./Editor"));

/** What the template editor starts from and says, per language. */
const TEMPLATE_EDITOR = {
  sql: {
    code: `-- @label Custom transform
-- @input source
-- @output result
SELECT * FROM {{ source }};
`,
    create: "newTemplate",
    hint: "newTemplateHint",
    edit: "editTemplate",
  },
  python: {
    code: `import duckpad as dp


class Transform(dp.Node, label="Custom Python transform"):
    def run(self, source: dp.Relation) -> dp.Relation:
        return source
`,
    create: "newPythonTemplate",
    hint: "newPythonTemplateHint",
    edit: "editPythonTemplate",
  },
} as const;

/**
 * The open dialog, as plain data. Its actions are built when it renders, so
 * they always use the current session and working branch.
 */
export type ModalState =
  | { kind: "about" }
  | { kind: "newProject" }
  | ({ kind: "connector" } & ConnectorEditor)
  | WorktreeModal;

/** Dialogs about one working branch; they never act on another one. */
type WorktreeModal = { worktree: string } & (
  | {
      kind: "newBranch";
      /** Start from this saved version. */
      revision?: string;
      /** Start from the latest version of this branch. */
      from?: string;
    }
  | {
      kind: "git";
      mode?: "branches" | "sync";
    }
  | {
      kind: "runConfirmation";
      environment: Environment;
      node?: string;
      options?: PartitionLaunchOptions;
    }
  | {
      kind: "publication";
      node: string;
      port: string;
      label: string;
      /** Show the measures suggested for the dataset, once it is published. */
      onReview?: () => void;
    }
  | { kind: "conflict"; conflict: string }
  | { kind: "combinedResolution"; conflict: string }
  | {
      kind: "template";
      template: string;
      create?: boolean;
      fullNode?: string;
      line?: number;
    }
  | {
      kind: "nodeCode" | "convertNode" | "relinkNode";
      fullNode?: string;
      line?: number;
      node: string;
      parent?: string;
    }
  | { kind: "componentDefinition"; component: string }
  /** Group nodes of the graph at `prefix` into a component. */
  | { kind: "group"; nodes: string[]; parent?: string; prefix: string }
  | { kind: "library" }
);

export default function ModalHost({
  modal,
  onClose,
}: {
  modal: ModalState | null;
  onClose: () => void;
}) {
  const { id, snapshot } = useWorktree();
  if (!modal) return null;
  switch (modal.kind) {
    case "about":
      return <AboutDialog onClose={onClose} />;
    case "newProject":
      return <NewProjectDialog onClose={onClose} />;
    case "connector":
      return <ConnectorDialog {...modal} onClose={onClose} />;
  }
  if (modal.worktree !== id || !snapshot) return null;
  return <WorktreeDialog modal={modal} snapshot={snapshot} onClose={onClose} />;
}

/** Create a project, then open its main branch. */
export function useProjectCreation() {
  const { refreshWorkspace, openWorktree } = useShell();
  const created = async <T,>(request: Promise<T>) => {
    const result = await request;
    await refreshWorkspace();
    return result;
  };
  return {
    createEmpty: async (name: string) =>
      openWorktree(
        (await created(api<Worktree>("/projects", send({ name })))).id,
      ),
    createExample: async (name?: string) =>
      openWorktree(
        (await created(api<Worktree>("/example", send({ name })))).id,
      ),
    importArchive: async (file: File, name: string) => {
      const result = await created(importProjectArchive(file, name));
      return {
        warnings: result.warnings,
        open: () => openWorktree(result.id),
      };
    },
  };
}

function NewProjectDialog({ onClose }: { onClose: () => void }) {
  const creation = useProjectCreation();
  return <NewProjectModal {...creation} onClose={onClose} />;
}

function AboutDialog({ onClose }: { onClose: () => void }) {
  const t = useT();
  const { workspace } = useShell();
  const session = useApiResource<{ version: string }>("/session");
  return (
    <Modal title="Duckpad" onClose={onClose}>
      <div className="modal-content">
        <DuckMark size={48} />
        <p>{t("aboutText")}</p>
        <code>
          DuckDB {workspace?.catalog.duckdb_version || ""} · Duckpad{" "}
          {session.data?.version || session.error}
        </code>
      </div>
    </Modal>
  );
}

function ConnectorDialog({
  title,
  value,
  identity,
  onClose,
}: ConnectorEditor & { onClose: () => void }) {
  const t = useT();
  const { refreshWorkspace } = useShell();
  const save = async (text: string) => {
    const definition = JSON.parse(text);
    const create = definition?.id !== identity;
    try {
      await api(
        withQuery("/catalog/connector", { create }),
        send(definition, "PUT"),
      );
    } catch (error) {
      throw translatedError(t, error);
    }
    await refreshWorkspace();
    // A new definition is listed at the end of its family, often out of view.
    if (create)
      toast.success(
        t("connectorCreated").replace(
          "{name}",
          definition.name ?? definition.id,
        ),
      );
  };
  return (
    <EditorModal
      title={title}
      value={value}
      language="json"
      onClose={onClose}
      onSave={save}
    />
  );
}

function WorktreeDialog({
  modal,
  snapshot,
  onClose,
}: {
  modal: WorktreeModal;
  snapshot: Snapshot;
  onClose: () => void;
}) {
  const t = useT();
  const { openModal, openWorktree } = useShell();
  const { tab } = usePageRoute();
  const { canEdit, environment, gitChanged, runConfirmed } = useWorktree();
  const navigate = useNavigate();
  switch (modal.kind) {
    case "newBranch":
      return (
        <NewBranchDialog
          worktree={modal.worktree}
          branch={snapshot.worktree.branch}
          revision={modal.revision}
          from={modal.from}
          onClose={onClose}
        />
      );
    case "git":
      return (
        <GitWorkspace
          worktree={modal.worktree}
          role={snapshot.worktree.read_only ? "reader" : snapshot.role}
          mode={modal.mode}
          onClose={onClose}
          onChanged={gitChanged}
          onOpen={(id) => openWorktree(id, tab)}
          onNewBranch={(from) =>
            openModal({ kind: "newBranch", worktree: modal.worktree, from })
          }
          onCompare={(from, to) =>
            void navigate(compareUrl(modal.worktree, { from, to }, environment))
          }
          onReview={(review) =>
            void navigate(reviewUrl(modal.worktree, review, environment))
          }
          onPublish={(remote) =>
            void navigate(
              publishUrl(
                modal.worktree,
                { from: remote.remote_head, to: remote.local_head },
                environment,
              ),
            )
          }
        />
      );
    case "runConfirmation":
      return (
        <ConfirmModal
          title={t("confirmRun")}
          confirmLabel={t("confirmAndRun")}
          onConfirm={() =>
            runConfirmed(modal.environment.id, modal.node, modal.options)
          }
          onClose={onClose}
        >
          <div className="row gap">
            <span
              className="env-dot"
              style={{ background: modal.environment.color }}
            />
            <strong>{modal.environment.label}</strong>
            <code>{modal.environment.id}</code>
          </div>
          <p>{t("confirmRunHint")}</p>
          <p>
            {snapshot.bundle?.flow.name || ""} · {snapshot.worktree.branch} ·{" "}
            {modal.node && modal.options?.ancestors
              ? t("ancestorsOf").replace("{node}", modal.node)
              : modal.node ||
                t(
                  modal.options?.partitions
                    ? partitionRunLabels[modal.options.partitions.mode]
                    : modal.options?.reuse === false
                      ? "runEverything"
                      : "runFlow",
                )}
          </p>
          <ReplacedDatasets
            paths={[
              withQuery(`/worktrees/${modal.worktree}/published-datasets`, {
                environment: modal.environment.id,
                node: modal.node,
                ancestors: modal.options?.ancestors,
              }),
            ]}
          />
          <PartitionRunSummary options={modal.options} node={modal.node} />
          <ScopeVariables
            worktree={modal.worktree}
            environment={modal.environment.id}
            node={modal.node}
            ancestors={modal.options?.ancestors}
          />
        </ConfirmModal>
      );
    case "publication":
      return (
        <PublicationDialog
          output={{
            worktree: modal.worktree,
            project: snapshot.worktree.project,
            node: modal.node,
            port: modal.port,
          }}
          label={modal.label}
          onReview={modal.onReview}
          onClose={onClose}
        />
      );
    case "conflict":
    case "combinedResolution": {
      const conflict = snapshot.conflicts.find(
        (item) => item.id === modal.conflict,
      );
      if (!conflict) return null;
      return modal.kind === "conflict" ? (
        <ConflictDialog conflict={conflict} onClose={onClose} />
      ) : (
        <CombinedResolutionDialog conflict={conflict} onClose={onClose} />
      );
    }
    case "convertNode":
    case "relinkNode":
      return (
        <ConvertNodeDialog
          snapshot={snapshot}
          node={modal.node}
          parent={modal.parent}
          relink={modal.kind === "relinkNode"}
          onClose={onClose}
        />
      );
    case "nodeCode": {
      const node =
        snapshot.bundle &&
        nodeGraph(snapshot.bundle, modal.parent).nodes.find(
          (n) => n.id === modal.node,
        );
      if (!node) return null;
      return (
        <RevisionEditor
          snapshot={snapshot}
          fullNode={modal.fullNode || modal.node}
          path={nodeSourcePath(node, modal.parent)}
          revealLine={modal.line}
          title={t(node.template ? "viewNodeCode" : "editNodeCode")}
          language={node.language || "sql"}
          readOnly={!canEdit || !!node.template}
          read={(bundle) => nodeCode(bundle, node, modal.parent)}
          write={(bundle, text) => {
            setNodeCode(bundle, node, text, modal.parent);
          }}
          onClose={onClose}
        />
      );
    }
    case "template": {
      const language = modal.template.endsWith(".py") ? "python" : "sql";
      const text = TEMPLATE_EDITOR[language];
      return (
        <RevisionEditor
          snapshot={snapshot}
          fullNode={modal.fullNode}
          path={templateCodePath(modal.template)}
          revealLine={modal.line}
          title={t(modal.create ? text.create : text.edit)}
          language={language}
          description={t(modal.create ? text.hint : "sharedTemplateHint")}
          readOnly={!canEdit}
          // A new template is created by its first saved edit, and a built-in
          // the project does not hold yet starts from the release's code.
          read={(bundle) =>
            templateCode(bundle, snapshot.builtin_templates, modal.template) ??
            (modal.create ? text.code : "")
          }
          write={(bundle, text) => {
            bundle.templates[modal.template] = text;
          }}
          onClose={onClose}
        />
      );
    }
    case "componentDefinition":
      return (
        <RevisionEditor
          snapshot={snapshot}
          title={t("definition")}
          description={t("sharedTemplateHint")}
          language="json"
          readOnly={!canEdit}
          read={(bundle) =>
            JSON.stringify(bundle.components[modal.component], null, 2)
          }
          write={(bundle, text) => {
            bundle.components[modal.component] = JSON.parse(text);
          }}
          onClose={onClose}
        />
      );
    case "group":
      return <GroupDialog {...modal} onClose={onClose} />;
    case "library":
      return <LibraryDialog snapshot={snapshot} onClose={onClose} />;
  }
}

function NewBranchDialog({
  worktree,
  branch,
  revision,
  from,
  onClose,
}: {
  worktree: string;
  branch: string;
  revision?: string;
  from?: string;
  onClose: () => void;
}) {
  const t = useT();
  const { refreshWorkspace, openWorktree } = useShell();
  const { tab } = usePageRoute();
  const create = async (name: string, startingRevision?: string) => {
    const next = await api<Worktree>(
      `/worktrees/${worktree}/branches`,
      send({ name, revision: startingRevision }),
    ).catch((error) => {
      throw translatedError(t, error);
    });
    await refreshWorkspace();
    openWorktree(next.id, tab);
    toast.success(t("branchCreated"));
  };
  return (
    <NewBranchModal
      worktree={worktree}
      branch={branch}
      revision={revision}
      from={from}
      onClose={onClose}
      submit={create}
    />
  );
}

/**
 * Edit a text of the bundle. Edits are saved after a pause in typing, with
 * Ctrl+S or ⌘S, and when the dialog closes; a failed save keeps it open once.
 */
function RevisionEditor({
  snapshot,
  fullNode,
  path,
  read,
  write,
  title,
  description,
  language,
  readOnly,
  revealLine,
  onClose,
}: {
  snapshot: Snapshot;
  title: string;
  description?: string;
  language?: string;
  readOnly: boolean;
  fullNode?: string;
  /** The project file holding the code, whose saved problems are shown. */
  path?: string;
  revealLine?: number;
  read: (bundle: Bundle) => string;
  write: (bundle: Bundle, text: string) => void;
  onClose: () => void;
}) {
  const t = useT();
  const { save, statuses, environment } = useWorktree();
  const { draft, dirty, pending, update, saveNow, error } = useAutosavedDraft(
    read(snapshot.bundle!),
    snapshot,
    (text: string, base: Snapshot) =>
      save(base, (bundle) => write(bundle, text)),
    {
      readOnly,
      onOrphanedError: toast.error,
    },
  );
  // A second close can dismiss an already reported, unsavable draft.
  const [unsavable, setUnsavable] = useState<string | null>(null);
  useSaveShortcut(saveNow);
  const close = async () => {
    if (unsavable === draft || (await saveNow())) onClose();
    else setUnsavable(draft);
  };
  const diagnostic = fullNode
    ? statuses.nodes[fullNode]?.diagnostic
    : undefined;
  // Code opened from a node knows its inputs and values.
  const code = path && language !== "json";
  const columns = useInputColumns(
    snapshot,
    (code && fullNode) || "",
    environment,
    statuses,
  );
  const located = useMemo(
    () =>
      code && fullNode && snapshot.bundle
        ? resolveNodePath(snapshot.bundle, fullNode)
        : null,
    [code, fullNode, snapshot.bundle],
  );
  const context = useMemo(
    () =>
      !code
        ? undefined
        : located
          ? nodeCodeContext(
              snapshot,
              located.node,
              columns.data,
              environment,
              t,
              statuses.nodes[fullNode!],
            )
          : {
              template: true,
              environment,
              connections: snapshot.connections.map(({ id, name }) => ({
                id,
                name,
              })),
            },
    [code, located, snapshot, columns.data, environment, t, statuses, fullNode],
  );
  const problems = useMemo(
    () => (path ? savedProblems(snapshot, path, draft) : undefined),
    [snapshot, path, draft],
  );
  return (
    <Modal title={title} onClose={close} wide>
      {description && <p className="modal-description">{description}</p>}
      <Suspense fallback={<p>{t("loading")}</p>}>
        <CodeEditor
          value={draft}
          onChange={(text) => update(() => text)}
          language={language}
          readOnly={readOnly}
          height="460px"
          diagnostic={
            diagnostic?.source === read(snapshot.bundle!)
              ? diagnostic
              : undefined
          }
          revealLine={revealLine}
          context={context}
          problems={problems}
        />
      </Suspense>
      {error && <div className="notice error">{error}</div>}
      <footer>
        {!readOnly && (
          <SaveState pending={pending} dirty={dirty} error={error} />
        )}
        <button className="button secondary" onClick={close}>
          {t("close")}
        </button>
      </footer>
    </Modal>
  );
}

function GroupDialog({
  nodes,
  parent,
  prefix,
  onClose,
}: {
  nodes: string[];
  parent?: string;
  prefix: string;
  onClose: () => void;
}) {
  const t = useT();
  const location = useLocation();
  const navigate = useNavigate();
  const { id, commit } = useWorktree();
  const group = async (values: Record<string, string>) => {
    const result = await commit((base) =>
      api<Snapshot & { selected: string }>(
        `/worktrees/${id}/group`,
        send({
          revision: base.revision,
          nodes,
          parent,
          name: values.name,
          parameters: JSON.parse(values.parameters || "{}"),
        }),
      ),
    );
    // Select the new component the way the flow reveals search results.
    const search = new URLSearchParams(location.search);
    search.set("node", prefix + result.selected);
    void navigate({ search: `?${search}` }, { replace: true });
  };
  return (
    <FormModal
      title={t("group")}
      fields={[
        { key: "name", label: t("groupName") },
        {
          key: "parameters",
          label: t("exposedParameters"),
          value: "{}",
          multiline: true,
          required: false,
        },
      ]}
      description={t("exposedHint")}
      onClose={onClose}
      onSubmit={group}
    />
  );
}
