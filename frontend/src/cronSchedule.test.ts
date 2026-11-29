import { describe, expect, it } from "vitest";
import {
  describeCron,
  fromCron,
  scheduleSummary,
  toCron,
  type VisualSchedule,
} from "./cronSchedule";
import type { Translate } from "./i18n";
import en from "./locales/en.json";
import fr from "./locales/fr.json";

const english: Translate = (key) => en[key];
const french: Translate = (key) => fr[key];

describe("visual schedules", () => {
  it.each<[string, VisualSchedule]>([
    ["*/15 * * * *", { kind: "minutes", every: 15 }],
    ["5 * * * *", { kind: "hourly", minute: 5 }],
    ["30 2 * * *", { kind: "daily", hour: 2, minute: 30 }],
    [
      "30 2 * * 1-5",
      { kind: "weekly", days: [1, 2, 3, 4, 5], hour: 2, minute: 30 },
    ],
    ["0 9 * * 1,3,5", { kind: "weekly", days: [1, 3, 5], hour: 9, minute: 0 }],
    ["0 6 1 * *", { kind: "monthly", day: 1, hour: 6, minute: 0 }],
  ])("round-trips %s", (expression, schedule) => {
    expect(fromCron(expression)).toEqual(schedule);
    expect(toCron(schedule)).toBe(expression);
  });

  it("reads macros, Sunday as 7 and spaced fields", () => {
    expect(fromCron("@daily")).toEqual({ kind: "daily", hour: 0, minute: 0 });
    expect(fromCron(" 0  8 * *  6-7 ")).toEqual({
      kind: "weekly",
      days: [6, 0],
      hour: 8,
      minute: 0,
    });
    expect(
      toCron({ kind: "weekly", days: [0, 6, 1, 2], hour: 8, minute: 0 }),
    ).toBe("0 8 * * 0-2,6");
  });

  it("keeps expressions it cannot show as custom", () => {
    for (const expression of [
      "*/7 * * * *",
      "0 */2 * * *",
      "0 9 * 1-3 *",
      "0 9 13 * 5",
      "0 9 * * mon",
      "61 2 * * *",
      "0 9 * * 5-1",
      "",
      "0 9 * *",
    ])
      expect(fromCron(expression)).toBeNull();
  });
});

describe("schedule descriptions", () => {
  it("describes visual schedules in the interface language", () => {
    expect(scheduleSummary("30 2 * * 1-5", english, "en")).toBe(
      "Monday to Friday at 2:30 AM",
    );
    expect(scheduleSummary("30 2 * * 1-5", french, "fr")).toBe(
      "Du lundi au vendredi à 02:30",
    );
    expect(describeCron("0 18 * * 1,3", french, "fr")).toBe(
      "lundi et mercredi à 18:00",
    );
    expect(describeCron("0 18 * * 1,3,5", english, "en")).toBe(
      "Mon, Wed, and Fri at 6:00 PM",
    );
    expect(scheduleSummary("0 6 1 * *", french, "fr")).toBe(
      "Le 1 de chaque mois à 06:00",
    );
    expect(scheduleSummary("*/15 * * * *", english, "en")).toBe(
      "Every 15 minutes",
    );
    expect(scheduleSummary("5 * * * *", english, "en")).toBe(
      "Every hour at minute 05",
    );
    expect(scheduleSummary("0 7 * * 0-6", english, "en")).toBe(
      "Every day at 7:00 AM",
    );
  });

  it("shows other expressions unchanged", () => {
    expect(scheduleSummary("0 9 * 1-3 *", english, "en")).toBe("0 9 * 1-3 *");
  });
});
