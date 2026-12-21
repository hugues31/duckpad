import type { Branch } from "./gitTypes";
import { countLabel, type Translate } from "./i18n";
import { relativeTime } from "./relativeTime";

export type ChipTone = "accent" | "success" | "warning" | "danger" | "neutral";

/** One fact about a branch, in words: what it would bring to its base, or how it stands with origin. */
export interface BranchChip {
  kind:
    "merge" | "conflicts" | "merged" | "new" | "unrelated" | "edits" | "sync";
  tone: ChipTone;
  text: string;
}

/** Every version of the branch is in the branch it merges into, after it changed. */
export const isMerged = (branch: Branch) =>
  !!branch.base?.commit && branch.base.ahead === 0 && !branch.untouched;

/** The versions a merge would bring, or 0 when there is nothing to merge. */
export const toMerge = (branch: Branch) =>
  branch.base?.commit && !branch.untouched ? branch.base.ahead || 0 : 0;

/** The main branch: the local branch compared with no other. */
export const mainBranch = (branches: Branch[]) =>
  branches.find((branch) => !branch.remote && branch.base === null);

/**
 * Local branches with the fetched branches no local branch follows: a fetched
 * copy of a local branch is described by that branch's row.
 */
export function listedBranches(branches: Branch[]) {
  const local = branches.filter((branch) => !branch.remote);
  const followed = new Set(
    local.flatMap((branch) => [branch.upstream, branch.name]),
  );
  const remote = branches.filter(
    (branch) =>
      branch.remote && !followed.has(branch.name.replace(/^origin\//, "")),
  );
  return { local, remote };
}

/** How a branch stands with origin, for the local branch a worktree has open. */
function syncChip(branch: Branch, t: Translate): BranchChip | null {
  const text = (() => {
    switch (branch.sync_state) {
      case "new_remote_branch":
        return t("branchNotOnOrigin");
      case "ahead":
        return countLabel(
          t,
          branch.ahead || 0,
          "branchToPushOne",
          "branchToPushMany",
        );
      case "behind":
        return countLabel(
          t,
          branch.behind || 0,
          "branchToPullOne",
          "branchToPullMany",
        );
      case "diverged":
        return t("branchDiverged");
      case "remote_deleted":
        return t("branchDeletedOnOrigin");
      case "unrelated":
        return t("sync_unrelated");
      default:
        return null;
    }
  })();
  if (!text) return null;
  const tone: ChipTone = ["diverged", "remote_deleted", "unrelated"].includes(
    branch.sync_state || "",
  )
    ? "warning"
    : "neutral";
  return { kind: "sync", tone, text };
}

/** What a branch would bring to the branch it merges into, and what needs attention first. */
export function branchChips(branch: Branch, t: Translate): BranchChip[] {
  const chips: BranchChip[] = [];
  const base = branch.base;
  if (base) {
    const into = (text: string) => text.replace("{branch}", base.branch);
    if (!base.commit)
      chips.push({
        kind: "unrelated",
        tone: "danger",
        text: into(t("branchUnrelated")),
      });
    else if (branch.untouched)
      chips.push({ kind: "new", tone: "neutral", text: t("branchUntouched") });
    else if (!base.ahead)
      chips.push({
        kind: "merged",
        tone: "success",
        text: into(t("branchMergedInto")),
      });
    else {
      chips.push({
        kind: "merge",
        tone: "accent",
        text: into(
          countLabel(t, base.ahead, "branchAheadOne", "branchAheadMany"),
        ),
      });
      if (base.conflicts)
        chips.push({
          kind: "conflicts",
          tone: "danger",
          text: into(
            countLabel(
              t,
              base.conflicts,
              "branchConflictOne",
              "branchConflictMany",
            ),
          ),
        });
    }
  }
  if (branch.edit_conflicts)
    chips.push({
      kind: "edits",
      tone: "warning",
      text: t("branchEditConflicts"),
    });
  const sync = !branch.remote && branch.worktree ? syncChip(branch, t) : null;
  if (sync) chips.push(sync);
  return chips;
}

/** Who changed a branch last, and when, in the interface language. */
export const lastChange = (branch: Branch, t: Translate, language: string) =>
  t("branchLastChange")
    .replace("{author}", branch.author)
    .replace("{when}", relativeTime(branch.date, language));
