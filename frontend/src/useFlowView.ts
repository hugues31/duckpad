import { useState } from "react";
import { openablePath, type NodeKind, type PathPart } from "./graph";
import type { Cell } from "./lineageGraph";
import type { Bundle } from "./types";

export interface FlowLocation {
  worktree: string;
  environment: string;
  path: PathPart[];
  selected: string | null;
  /** The history entry whose `node` parameter was revealed last. */
  revealed: string;
  /** The result cell whose lineage is explained. */
  cell: Cell | null;
  /** Whether the code of the selected node replaces the inspector. */
  code: boolean;
  /** The palette definition being inspected, without creating an instance. */
  paletteNode: {
    kind: NodeKind;
    id: string;
    /** Opened from the keyboard: focus follows to the details. */
    keyboard?: boolean;
  } | null;
}

/**
 * The opened component, selected node and explained cell of the flow tab.
 * WorktreePage keeps them while other tabs are shown. They reset when another
 * working branch opens, and the explanation when the environment changes.
 * When the opened component disappears from the bundle, the path stops at
 * the last level that still resolves, without the selection inside it.
 */
export function useFlowView(
  worktree: string,
  environment: string,
  bundle: Bundle | null,
) {
  const empty: FlowLocation = {
    worktree,
    environment,
    path: [],
    selected: null,
    revealed: "",
    cell: null,
    code: false,
    paletteNode: null,
  };
  const [view, setView] = useState(empty);
  const path = bundle ? openablePath(bundle, view.path) : view.path;
  if (view.worktree !== worktree) setView(empty);
  else if (view.environment !== environment)
    setView({ ...view, environment, cell: null });
  else if (path !== view.path)
    setView({ ...view, path, selected: null, cell: null });
  return {
    ...view,
    change: (update: Partial<FlowLocation>) =>
      setView((current) => ({ ...current, ...update })),
  };
}

export type FlowView = ReturnType<typeof useFlowView>;
