import { worktreeUrl } from "./navigation";

/**
 * The Flow tab compares two versions, or reviews a merge, when its URL names
 * them; the link can be shared and survives a reload.
 */
const FROM = "compareFrom";
const TO = "compareTo";
const REVIEW = "review";
const INTO = "reviewInto";
/** The reviewed branch, to start the review again once it expired or the heads moved. */
const SOURCE = "reviewSource";
/** The element selected when the comparison opens. */
const CHANGE = "change";

const COMPARISON_PARAMS = [FROM, TO, REVIEW, INTO, SOURCE, CHANGE];

export type ComparisonRoute =
  | {
      kind: "compare";
      /** The reference version; absent, the target's first parent. */
      from: string | null;
      to: string;
      change: string | null;
    }
  | {
      kind: "review";
      id: string;
      into: string;
      source: string | null;
      change: string | null;
    };

export function readComparison(
  params: URLSearchParams,
): ComparisonRoute | null {
  const change = params.get(CHANGE);
  const review = params.get(REVIEW);
  const into = params.get(INTO);
  if (review && into)
    return {
      kind: "review",
      id: review,
      into,
      source: params.get(SOURCE),
      change,
    };
  const to = params.get(TO);
  if (to) return { kind: "compare", from: params.get(FROM), to, change };
  return null;
}

/** Compare `to` with `from`, or with its first parent: what one save, merge or action changed. */
export function compareUrl(
  worktree: string,
  versions: { from?: string | null; to: string; change?: string | null },
  environment?: string,
) {
  return worktreeUrl(worktree, "flow", environment, {
    ...(versions.from ? { [FROM]: versions.from } : {}),
    [TO]: versions.to,
    ...(versions.change ? { [CHANGE]: versions.change } : {}),
  });
}

/** Review a merge proposed into `into`, from the Flow tab of `worktree`. */
export function reviewUrl(
  worktree: string,
  review: { id: string; worktree: string; source_ref: string },
  environment?: string,
) {
  return worktreeUrl(worktree, "flow", environment, {
    [REVIEW]: review.id,
    [INTO]: review.worktree,
    [SOURCE]: review.source_ref,
  });
}

/** The Flow tab's URL without a comparison, keeping its other parameters. */
export function withoutComparison(params: URLSearchParams) {
  const next = new URLSearchParams(params);
  for (const key of COMPARISON_PARAMS) next.delete(key);
  return next;
}
