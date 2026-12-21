import { expect, it } from "vitest";
import { commitSummary } from "./commitMessages";
import type { Translate, TranslationKey } from "./i18n";
import en from "./locales/en.json";
import fr from "./locales/fr.json";

const english: Translate = (key: TranslationKey) => en[key];
const french: Translate = (key: TranslationKey) => fr[key];

it("says what Duckpad saved in the interface language", () => {
  const cases: [string, string][] = [
    [
      "feat(node): update parameters for Paid orders",
      "Changed the parameters of Paid orders",
    ],
    [
      "feat(template): update SQL for Net amounts",
      "Edited the SQL of Net amounts",
    ],
    ["docs(node): rename High-value orders", "Renamed High-value orders"],
    ["docs(documentation): describe project", "Documented the project"],
    ["docs(node): describe project", "Documented project"],
    ["style(canvas): reposition 4 elements", "Moved 4 elements"],
    ["style(canvas): reposition Orders", "Moved Orders"],
    ["feat(project): update 3 elements (2 node, 1 edge)", "Changed 3 elements"],
    // Long subjects are cut before their closing parenthesis.
    [
      "feat(project): update 120 elements (3 chart, 4 component, 9 node, 2 view, 7 variab",
      "Changed 120 elements",
    ],
    [
      "feat(flow): connect Orders → Paid orders",
      "New link Orders → Paid orders",
    ],
    ["feat(node): add Large refunds", "Added Large refunds"],
    ["chore(merge): merge feature into main", "Merged feature into main"],
    ["feat(project): create Northstar", "Created project Northstar"],
    ["chore(project): normalize declarative files", "Tidied the project files"],
  ];
  for (const [message, said] of cases)
    expect(commitSummary(message, english)).toBe(said);
  expect(
    commitSummary("feat(node): update parameters for Paid orders", french),
  ).toBe("Paramètres de Paid orders modifiés");
});

it("tells where an automatic save came from", () => {
  expect(
    commitSummary("chore(node): resolve edits: remove Orders", english),
  ).toBe("Removed Orders · after a conflict");
  expect(commitSummary("feat(node): import: add Orders", english)).toBe(
    "Added Orders · imported",
  );
  expect(commitSummary("feat(node): add Orders [external]", english)).toBe(
    "Added Orders · edited outside Duckpad",
  );
});

it("keeps the messages people wrote", () => {
  expect(commitSummary("Fix the refund threshold\n\nDetails", english)).toBe(
    "Fix the refund threshold",
  );
  expect(commitSummary("feat: something else entirely", english)).toBe(
    "feat: something else entirely",
  );
});
