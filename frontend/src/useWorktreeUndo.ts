import { useEffect, useEffectEvent, useState } from "react";
import { useT } from "./i18n";
import { blockingDialogShown, typingTarget } from "./searchShortcuts";
import { useShell } from "./shell";
import { useLoadedWorktree } from "./worktree";

/** Undo and redo saved changes, leaving native text editing shortcuts to the focused field. */
export function useWorktreeUndo(enabled = true) {
  const { canEdit, snapshot, undo, redo } = useLoadedWorktree();
  const { notify } = useShell();
  const t = useT();
  const [reverting, setReverting] = useState(0);

  async function revert(direction: "undo" | "redo", change?: string) {
    setReverting((count) => count + 1);
    try {
      if (direction === "undo")
        notify(t((await undo(change)) ? "changeUndone" : "nothingToUndo"));
      else notify(t((await redo()) ? "changeRedone" : "nothingToRedo"));
    } catch (error) {
      notify((error as Error).message, true);
    } finally {
      setReverting((count) => count - 1);
    }
  }

  const shortcut = useEffectEvent((event: KeyboardEvent) => {
    const key = event.key.toLowerCase();
    if (
      (key !== "z" && key !== "y") ||
      !(event.ctrlKey || event.metaKey) ||
      !enabled ||
      !canEdit ||
      !snapshot.bundle ||
      event.defaultPrevented ||
      event.isComposing ||
      event.altKey ||
      typingTarget(event.target) ||
      blockingDialogShown()
    )
      return;
    event.preventDefault();
    if (!event.repeat)
      void revert(key === "y" || event.shiftKey ? "redo" : "undo");
  });
  useEffect(() => {
    document.addEventListener("keydown", shortcut);
    return () => document.removeEventListener("keydown", shortcut);
  }, []);
  return { revert, reverting };
}
