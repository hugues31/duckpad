import type { Translate, TranslationKey } from "./i18n";

/**
 * Duckpad writes commit subjects for Git readers, such as
 * `feat(node): update parameters for Paid orders`. These rules say the same in
 * the interface language; other messages, written by people, stay as written.
 */
const RULES: [RegExp, TranslationKey][] = [
  [/^reposition (\d+) elements$/, "commitRepositionMany"],
  [/^reposition (.+)$/, "commitReposition"],
  [/^rename (.+)$/, "commitRename"],
  [/^update SQL for (.+)$/, "commitSql"],
  [/^update Python for (.+)$/, "commitPython"],
  [/^update parameters for (.+)$/, "commitParameters"],
  [/^update (\d+) elements\b/, "commitUpdateMany"],
  [/^describe (.+)$/, "commitDescribe"],
  [/^connect (.+)$/, "commitConnect"],
  [/^disconnect (.+)$/, "commitDisconnect"],
  [/^rewire (.+)$/, "commitRewire"],
  [/^add (.+)$/, "commitAdd"],
  [/^remove (.+)$/, "commitRemove"],
  [/^update (.+)$/, "commitUpdate"],
];

const FIXED: Record<string, TranslationKey> = {
  "chore(project): normalize declarative files": "commitNormalize",
  "feat(project): apply external agent edit": "commitAgentEdit",
  "docs(schema): remove documentation for removed columns": "commitColumnDocs",
  "chore(templates): remove unchanged built-in template copies":
    "commitBuiltinCopies",
};

/** A commit's subject in the interface language, when Duckpad wrote it. */
export function commitSummary(message: string, t: Translate): string {
  const subject = message.split("\n")[0].trim();
  if (FIXED[subject]) return t(FIXED[subject]);
  const external = subject.endsWith(" [external]");
  const text = external ? subject.slice(0, -" [external]".length) : subject;
  const merge = text.match(/^chore\(merge\): merge (.+) into (.+)$/);
  if (merge)
    return t("commitMerge")
      .replace("{source}", merge[1])
      .replace("{destination}", merge[2]);
  const project = text.match(/^feat\(project\): (create|import) (.+)$/);
  if (project)
    return t(project[1] === "create" ? "commitCreate" : "commitImport").replace(
      "{name}",
      project[2],
    );
  const generated = text.match(
    /^(?:feat|docs|style|chore)\(([a-z]+)\): (resolve edits: |import: )?(.+)$/,
  );
  if (!generated) return subject;
  const [, scope, context, summary] = generated;
  for (const [pattern, key] of RULES) {
    const found = summary.match(pattern);
    if (!found) continue;
    // The project's own documentation is named "project" in the subject.
    const said =
      scope === "documentation" && summary === "describe project"
        ? t("commitDescribeProject")
        : t(key).replace("{name}", found[1]).replace("{count}", found[1]);
    const origin =
      context === "resolve edits: "
        ? t("commitResolved")
        : context === "import: "
          ? t("commitImported")
          : external
            ? t("commitExternal")
            : "";
    return origin ? `${said} · ${origin}` : said;
  }
  return subject;
}
