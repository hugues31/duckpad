import { expect, it } from "vitest";
import {
  branchChips,
  isMerged,
  listedBranches,
  mainBranch,
  toMerge,
} from "./branchStatus";
import type { Branch } from "./gitTypes";
import type { Translate, TranslationKey } from "./i18n";
import en from "./locales/en.json";

const t: Translate = (key: TranslationKey) => en[key];

const branch = (fields: Partial<Branch>): Branch => ({
  ref: `refs/heads/${fields.name}`,
  name: "feature",
  head: "h",
  remote: false,
  current: false,
  worktree: "w",
  state: "clean",
  upstream: null,
  ahead: null,
  behind: null,
  sync_state: null,
  author: "marie",
  date: new Date().toISOString(),
  message: "Change",
  untouched: false,
  edit_conflicts: false,
  base: { branch: "main", commit: "b", ahead: 0, behind: 0, conflicts: 0 },
  ...fields,
});

const texts = (item: Branch) => branchChips(item, t).map((chip) => chip.text);

it("describes what a branch brings to the branch it merges into", () => {
  const ahead = branch({
    base: { branch: "main", commit: "b", ahead: 2, behind: 1, conflicts: 1 },
  });
  expect(texts(ahead)).toEqual([
    "2 versions not in main yet",
    "1 conflict with main",
  ]);
  expect(toMerge(ahead)).toBe(2);
  expect(isMerged(ahead)).toBe(false);
  const merged = branch({});
  expect(texts(merged)).toEqual(["Merged into main"]);
  expect(isMerged(merged)).toBe(true);
  // A branch that never changed has nothing to merge, and was never merged.
  const created = branch({ untouched: true });
  expect(texts(created)).toEqual(["No change yet"]);
  expect(isMerged(created)).toBe(false);
  expect(toMerge(created)).toBe(0);
  // Versions ahead of the base always show up, even if the branch stayed at its start commit.
  const aheadUntouched = branch({
    untouched: true,
    base: { branch: "main", commit: "b", ahead: 1, behind: 0, conflicts: 0 },
  });
  expect(texts(aheadUntouched)).toEqual(["1 version not in main yet"]);
  expect(toMerge(aheadUntouched)).toBe(1);
  const unrelated = branch({
    base: {
      branch: "main",
      commit: null,
      ahead: null,
      behind: null,
      conflicts: null,
    },
  });
  expect(texts(unrelated)).toEqual(["No common history with main"]);
});

it("tells simultaneous saves and the state with origin of an open branch", () => {
  const main = branch({
    name: "main",
    base: null,
    edit_conflicts: true,
    sync_state: "ahead",
    ahead: 3,
  });
  expect(texts(main)).toEqual([
    "Simultaneous saves to choose between",
    "3 versions not on origin yet",
  ]);
  // A closed branch has no worktree to synchronize.
  expect(
    texts(branch({ worktree: null, sync_state: "ahead", ahead: 1 })),
  ).toEqual(["Merged into main"]);
});

it("lists main first and lists a fetched branch only when no local branch follows it", () => {
  const branches = [
    branch({ name: "alpha" }),
    branch({ name: "main", base: null, upstream: "main" }),
    branch({ name: "feature" }),
    branch({
      name: "origin/main",
      remote: true,
      ref: "refs/remotes/origin/main",
    }),
    branch({
      name: "origin/feature",
      remote: true,
      ref: "refs/remotes/origin/feature",
    }),
    branch({
      name: "origin/hotfix",
      remote: true,
      ref: "refs/remotes/origin/hotfix",
    }),
  ];
  const { local, remote } = listedBranches(branches);
  expect(local.map((item) => item.name)).toEqual(["main", "alpha", "feature"]);
  expect(remote.map((item) => item.name)).toEqual(["origin/hotfix"]);
  expect(mainBranch(branches)?.name).toBe("main");
});
