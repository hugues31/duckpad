import cronstrue from "cronstrue";
import "cronstrue/locales/de";
import "cronstrue/locales/fr";
import "cronstrue/locales/pt_BR";
import type { Language, Translate, TranslationKey } from "./i18n";

/**
 * Cron expressions as five editable fields, following the server's dialect
 * (`src/duckpad/schedules.py`): `*`, values, ranges, lists, steps, English month
 * and day names, Sunday as 0 or 7, and the `@hourly`…`@yearly` macros. Every
 * expression the server accepts can be edited field by field.
 */
export type FieldKey = "minute" | "hour" | "day" | "month" | "weekday";
export const FIELD_KEYS: FieldKey[] = [
  "minute",
  "hour",
  "day",
  "month",
  "weekday",
];

interface FieldSpec {
  low: number;
  high: number;
  names: string[];
}

export const FIELDS: Record<FieldKey, FieldSpec> = {
  minute: { low: 0, high: 59, names: [] },
  hour: { low: 0, high: 23, names: [] },
  day: { low: 1, high: 31, names: [] },
  month: {
    low: 1,
    high: 12,
    names: [
      "jan",
      "feb",
      "mar",
      "apr",
      "may",
      "jun",
      "jul",
      "aug",
      "sep",
      "oct",
      "nov",
      "dec",
    ],
  },
  // 0 and 7 are both Sunday.
  weekday: {
    low: 0,
    high: 7,
    names: ["sun", "mon", "tue", "wed", "thu", "fri", "sat"],
  },
};

/** One field: any value, a step, a range, or chosen values. */
export type Field =
  | { mode: "every" }
  | { mode: "step"; every: number; start: number }
  | { mode: "range"; from: number; to: number }
  | { mode: "values"; values: number[] };
export type FieldMode = Field["mode"];
export type Fields = Record<FieldKey, Field>;

export const MACROS: Record<string, string> = {
  "@hourly": "0 * * * *",
  "@daily": "0 0 * * *",
  "@midnight": "0 0 * * *",
  "@weekly": "0 0 * * 0",
  "@monthly": "0 0 1 * *",
  "@yearly": "0 0 1 1 *",
  "@annually": "0 0 1 1 *",
};

/** Monday first; cron numbers Sunday 0. */
export const WEEK = [1, 2, 3, 4, 5, 6, 0];

export const PRESETS: { cron: string; label: TranslationKey }[] = [
  { cron: "*/15 * * * *", label: "presetEvery15Minutes" },
  { cron: "0 * * * *", label: "presetHourly" },
  { cron: "0 2 * * *", label: "presetDaily" },
  { cron: "0 8 * * 1-5", label: "presetWeekdays" },
  { cron: "*/15 8-18 * * 1-5", label: "presetOfficeHours" },
  { cron: "0 8 * * 1", label: "presetMonday" },
  { cron: "0 6 1 * *", label: "presetMonthly" },
];

function value(text: string, key: FieldKey) {
  const { names } = FIELDS[key];
  const index = names.indexOf(text.toLowerCase());
  if (index >= 0) return key === "month" ? index + 1 : index;
  return /^\d+$/.test(text) ? Number(text) : null;
}

/** The values a field selects, sorted, or null when the server would refuse it. */
export function expand(text: string, key: FieldKey): number[] | null {
  const { low, high } = FIELDS[key];
  const values = new Set<number>();
  for (const part of text.split(",")) {
    const [base, step, extra] = part.split("/");
    if (extra !== undefined) return null;
    let every = 1;
    if (step !== undefined) {
      if (!/^\d+$/.test(step) || Number(step) === 0) return null;
      every = Number(step);
    }
    let start: number | null;
    let end: number | null;
    if (base === "*") [start, end] = [low, high];
    else if (base.includes("-")) {
      const [first, last, more] = base.split("-");
      if (more !== undefined) return null;
      [start, end] = [value(first, key), value(last, key)];
    } else {
      start = value(base, key);
      end = step !== undefined ? high : start;
    }
    if (start === null || end === null) return null;
    if (start < low || start > high || end < low || end > high || start > end)
      return null;
    for (let item = start; item <= end; item += every)
      values.add(key === "weekday" ? item % 7 : item);
  }
  return [...values].sort((a, b) => a - b);
}

/** How the editor shows a field; its text form keeps the same meaning. */
export function analyse(text: string, key: FieldKey): Field | null {
  const values = expand(text, key);
  if (!values) return null;
  if (text === "*") return { mode: "every" };
  const step = /^(\*|\d+)\/(\d+)$/.exec(text);
  // A step always writes its lowest start as */n, which would make a day field
  // unrestricted: 1/2 on days of the month stays a list of chosen days.
  const restricts =
    (key === "day" || key === "weekday") &&
    step?.[1] !== "*" &&
    Number(step?.[1]) === FIELDS[key].low;
  if (step && !restricts)
    return {
      mode: "step",
      every: Number(step[2]),
      start: step[1] === "*" ? FIELDS[key].low : Number(step[1]),
    };
  const range = /^(\w+)-(\w+)$/.exec(text);
  if (range)
    return {
      mode: "range",
      from: value(range[1], key)!,
      to: value(range[2], key)!,
    };
  return { mode: "values", values };
}

export function parseCron(expression: string): Fields | null {
  const text = MACROS[expression.trim().toLowerCase()] ?? expression.trim();
  const parts = text.split(/\s+/);
  if (parts.length !== 5) return null;
  const fields = {} as Fields;
  for (const [index, key] of FIELD_KEYS.entries()) {
    const field = analyse(parts[index], key);
    if (!field) return null;
    fields[key] = field;
  }
  return fields;
}

/** Runs of three or more values become ranges, as in 1-5 or 0-30. */
function compact(values: number[], key: FieldKey) {
  const { low, high } = FIELDS[key];
  const domain = key === "weekday" ? 7 : high - low + 1;
  if (new Set(values).size >= domain) return "*";
  // A regular series reads as a step: 0,20,40 is */20 and 9,11,13,15,17 is 9-17/2.
  // Days keep a number first: */n would make the day field unrestricted.
  const step = values.length > 1 ? values[1] - values[0] : 0;
  const last = values[values.length - 1];
  if (
    key !== "weekday" &&
    step > 1 &&
    values.length >= (key === "day" ? 5 : 3) &&
    values.every((item, i) => i === 0 || item - values[i - 1] === step)
  ) {
    if (last + step <= high) return `${values[0]}-${last}/${step}`;
    return values[0] === low && key !== "day"
      ? `*/${step}`
      : `${values[0]}/${step}`;
  }
  // Weekdays run Monday to Sunday, so Saturday and Sunday read 6-7.
  const sorted = [
    ...new Set(
      key === "weekday" ? values.map((day) => (day === 0 ? 7 : day)) : values,
    ),
  ].sort((a, b) => a - b);
  const parts: string[] = [];
  for (let i = 0; i < sorted.length; i++) {
    let j = i;
    while (j + 1 < sorted.length && sorted[j + 1] === sorted[j] + 1) j++;
    if (j - i >= 2) parts.push(`${sorted[i]}-${sorted[j]}`);
    else
      parts.push(
        ...sorted
          .slice(i, j + 1)
          .map((item) => (key === "weekday" && item === 7 ? 0 : item))
          .map(String),
      );
    i = j;
  }
  return parts.join(",");
}

export function fieldText(field: Field, key: FieldKey) {
  switch (field.mode) {
    case "every":
      return "*";
    case "step":
      return field.start === FIELDS[key].low
        ? `*/${field.every}`
        : `${field.start}/${field.every}`;
    case "range":
      return `${field.from}-${field.to}`;
    case "values":
      return compact(field.values, key);
  }
}

export const toCron = (fields: Fields) =>
  FIELD_KEYS.map((key) => fieldText(fields[key], key)).join(" ");

/** The values a field selects, Sunday being 0. */
export const fieldValues = (field: Field, key: FieldKey) =>
  expand(fieldText(field, key), key) ?? [];

const LOCALES: Record<Language, string> = {
  en: "en",
  fr: "fr",
  de: "de",
  pt: "pt_BR",
};

/** The schedule in words, or null when the expression is not valid. */
export function describeCron(
  expression: string,
  t: Translate,
  language: Language,
) {
  const text = MACROS[expression.trim().toLowerCase()] ?? expression.trim();
  const fields = parseCron(text);
  if (!fields) return null;
  let description: string;
  try {
    description = cronstrue.toString(text, {
      locale: LOCALES[language],
      use24HourTimeFormat: language !== "en",
      verbose: false,
      throwExceptionOnParseError: true,
    });
  } catch {
    return null;
  }
  // English times read 2:30 AM rather than 02:30 AM.
  if (language === "en")
    description = description.replace(/\b0(\d:\d\d [AP]M)/g, "$1");
  const { minute, hour, day, month, weekday } = fields;
  // Fixed times on every day would otherwise read only "At 02:00".
  if (
    minute.mode === "values" &&
    hour.mode === "values" &&
    day.mode === "every" &&
    month.mode === "every" &&
    weekday.mode === "every"
  )
    description =
      t("everyDayPrefix") +
      description.charAt(0).toLocaleLowerCase(language) +
      description.slice(1);
  return description;
}

/** The schedule in words for a heading or a table cell, else its expression. */
export const scheduleSummary = (
  expression: string,
  t: Translate,
  language: Language,
) => describeCron(expression, t, language) ?? expression;

/** A field value as the editor labels it, such as 05, 14:00, March or Monday. */
export function valueLabel(
  key: FieldKey,
  item: number,
  language: Language,
  width: "short" | "long" = "long",
) {
  if (key === "minute") return String(item).padStart(2, "0");
  if (key === "hour") return `${String(item).padStart(2, "0")}:00`;
  if (key === "day") return String(item);
  if (key === "month")
    return new Intl.DateTimeFormat(language, {
      month: width,
      timeZone: "UTC",
    }).format(new Date(Date.UTC(2026, item - 1, 1)));
  // 4 January 2026 is a Sunday.
  return new Intl.DateTimeFormat(language, {
    weekday: width,
    timeZone: "UTC",
  }).format(new Date(Date.UTC(2026, 0, 4 + (item % 7))));
}
