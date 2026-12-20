import { useEffect, useEffectEvent, useState } from "react";
import { useT } from "./i18n";
import { blockingDialogShown, typingTarget } from "./searchShortcuts";
import { toast } from "./toasts";
import { useLoadedWorktree } from "./worktree";

/**
 * The key of the toasts that report saved changes and their undoing: each one
 * replaces the previous, so undoing a deletion turns its toast into the outcome.
 */
export const HISTORY_TOAST = "history";

/** Undo and redo saved changes, leaving native text editing shortcuts to the focused field. */
export function useWorktreeUndo(enabled = true) {
  const { canEdit, snapshot, undo, redo } = useLoadedWorktree();
  const t = useT();
  const [reverting, setReverting] = useState(0);

  async function revert(direction: "undo" | "redo", change?: string) {
    setReverting((count) => count + 1);
    const options = { key: HISTORY_TOAST };
    try {
      if (direction === "undo") {
        if (await undo(change)) toast.success(t("changeUndone"), options);
        else toast.info(t("nothingToUndo"), options);
      } else if (await redo()) toast.success(t("changeRedone"), options);
      else toast.info(t("nothingToRedo"), options);
    } catch (error) {
      toast.error(error, options);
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
