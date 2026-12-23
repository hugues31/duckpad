import { useResolvedDocumentation } from "../columnDocumentation";
import DocumentationPanel from "../DocumentationPanel";
import { useWorkspace } from "../shell";
import { useLoadedWorktree } from "../worktree";
import { useWorktreeUndo } from "../useWorktreeUndo";
import { InvalidProject } from "./PageStates";

export default function DocumentationPage() {
  const workspace = useWorkspace();
  const { snapshot, statuses, environment, canEdit, save } =
    useLoadedWorktree();
  useWorktreeUndo();
  const { data: resolved, stale: resolvedStale } = useResolvedDocumentation(
    snapshot,
    environment,
    statuses,
  );
  if (!snapshot.bundle) return <InvalidProject />;
  return (
    <DocumentationPanel
      resolved={resolved}
      resolvedStale={resolvedStale}
      statuses={statuses}
      environment={environment}
      environments={workspace.catalog.environment_details}
      readOnly={!canEdit}
      snapshot={snapshot}
      onSave={(text, base) =>
        save(base, (bundle) => {
          bundle.documentation.project = text;
        })
      }
      onSaveDocumentation={(change) =>
        save(snapshot, (bundle) => change(bundle.documentation))
      }
    />
  );
}
