import { describe, expect, it } from "vitest";
import {
  describeCron,
  expand,
  FIELD_KEYS,
  MACROS,
  parseCron,
  PRESETS,
  scheduleSummary,
  toCron,
  type Fields,
} from "./cronSchedule";
import type { Translate } from "./i18n";
import de from "./locales/de.json";
import en from "./locales/en.json";
import fr from "./locales/fr.json";
import pt from "./locales/pt.json";

const english: Translate = (key) => en[key];
const french: Translate = (key) => fr[key];

describe("cron fields", () => {
  it.each([
    "*/15 * * * *",
    "5/20 * * * *",
    "0 * * * *",
    "0 */2 * * *",
    "30 2 * * 1-5",
    "*/15 8-18 * * 1-5",
    "0,30 9-17 * * mon-fri",
    "30 8,17 * * *",
    "0 9 1,15 * *",
    "0 0 1 1,4,7,10 *",
    "0 0 1 */3 *",
    "0 9 13 * 5",
    "0 9 * * 6,0",
    "0 9 * * 6-7",
    "0 9 * * */2",
    "0 9-17/2 * * *",
    "0-30/10,45 * * * *",
    "0 12 * mar-may tue",
    "15 10 10-20 * *",
    "@daily",
    "@weekly",
    "@yearly",
  ])("edits %s field by field without changing its meaning", (expression) => {
    const fields = parseCron(expression);
    expect(fields).not.toBeNull();
    const original = (MACROS[expression] ?? expression).split(/\s+/);
    const written = toCron(fields!).split(" ");
    for (const [index, key] of FIELD_KEYS.entries()) {
      expect(expand(written[index], key)).toEqual(expand(original[index], key));
      // A star keeps day fields unrestricted for Vixie's day OR rule.
      if (key === "day" || key === "weekday")
        expect(written[index].startsWith("*")).toBe(
          original[index].startsWith("*"),
        );
    }
    // What the fields write is stable once read back.
    expect(toCron(parseCron(toCron(fields!))!)).toBe(toCron(fields!));
  });

  it("keeps day fields that start with * unrestricted", () => {
    // Vixie cron combines restricted day fields with OR: */2 must stay a star.
    expect(toCron(parseCron("0 9 13 * */2")!)).toBe("0 9 13 * */2");
    expect(toCron(parseCron("0 9 */2 * 5")!)).toBe("0 9 */2 * 5");
    // A number first keeps them restricted, even from the lowest value.
    expect(toCron(parseCron("0 9 1/2 * 5")!)).toBe("0 9 1/2 * 5");
    expect(toCron(parseCron("0 9 13 * 0/2")!)).toBe("0 9 13 * 2,4,6,0");
  });

  it("writes chosen values compactly, weeks running Monday to Sunday", () => {
    const fields = parseCron("0 9 * * *")!;
    const choose = (key: keyof Fields, values: number[]) =>
      toCron({ ...fields, [key]: { mode: "values", values } });
    expect(choose("weekday", [1, 2, 3, 4, 5])).toBe("0 9 * * 1-5");
    expect(choose("weekday", [6, 0])).toBe("0 9 * * 6,0");
    expect(choose("weekday", [5, 6, 0])).toBe("0 9 * * 5-7");
    expect(choose("weekday", [0, 1, 2, 3, 4, 5, 6])).toBe("0 9 * * *");
    expect(choose("minute", [0, 15, 30, 45])).toBe("*/15 9 * * *");
    expect(choose("minute", [5, 25, 45])).toBe("5/20 9 * * *");
    expect(choose("minute", [0, 10, 20, 45])).toBe("0,10,20,45 9 * * *");
    expect(choose("hour", [9, 11, 13, 15, 17]).split(" ")[1]).toBe("9-17/2");
    expect(choose("month", [1, 4, 7, 10])).toBe("0 9 * */3 *");
    expect(choose("day", [1, 15, 29])).toBe("0 9 1,15,29 * *");
    // Days never become */n, which would change how they combine with weekdays.
    expect(choose("day", [1, 8, 15, 22, 29])).toBe("0 9 1/7 * *");
    expect(choose("day", [1, 2, 3, 15])).toBe("0 9 1-3,15 * *");
  });

  it.each([
    "",
    "* * * *",
    "* * * * * *",
    "60 * * * *",
    "* 24 * * *",
    "* * 0 * *",
    "* * * 13 *",
    "* * * * 8",
    "*/0 * * * *",
    "5-1 * * * *",
    "1/2/3 * * * *",
    "0 9 * * funday",
  ])("refuses %j like the server", (expression) => {
    expect(parseCron(expression)).toBeNull();
    expect(describeCron(expression, english, "en")).toBeNull();
  });

  it("offers quick choices that are valid and already compact", () => {
    for (const preset of PRESETS)
      expect(toCron(parseCron(preset.cron)!)).toBe(preset.cron);
  });
});

describe("schedule descriptions", () => {
  it("describes every expression in the interface language", () => {
    expect(scheduleSummary("*/15 * * * *", french, "fr")).toBe(
      "Toutes les 15 minutes",
    );
    expect(scheduleSummary("*/15 8-18 * * 1-5", english, "en")).toBe(
      "Every 15 minutes, between 8:00 AM and 6:59 PM, Monday through Friday",
    );
    expect(scheduleSummary("30 2 * * 1-5", french, "fr")).toBe(
      "À 02:30, de lundi à vendredi",
    );
    expect(scheduleSummary("0 9 1,15 * *", french, "fr")).toBe(
      "À 09:00, le 1 et 15 du mois",
    );
    expect(scheduleSummary("0 */2 * * *", english, "en")).toBe(
      "On the hour, every 2 hours",
    );
  });

  it("says when fixed times run every day", () => {
    expect(scheduleSummary("0 2 * * *", english, "en")).toBe(
      "Every day at 2:00 AM",
    );
    expect(scheduleSummary("30 8,17 * * *", french, "fr")).toBe(
      "Tous les jours à 08:30 et 17:30",
    );
    expect(scheduleSummary("@daily", (key) => de[key], "de")).toBe(
      "Täglich um 00:00",
    );
    expect(scheduleSummary("0 6 * * *", (key) => pt[key], "pt")).toBe(
      "Todos os dias às 06:00",
    );
  });

  it("shows an invalid expression unchanged", () => {
    expect(scheduleSummary("0 25 * * *", english, "en")).toBe("0 25 * * *");
  });
});
