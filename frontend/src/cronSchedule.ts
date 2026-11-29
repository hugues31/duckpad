import type { Language, Translate } from "./i18n";

/** A schedule the visual editor can show; any other cron expression stays custom. */
export type VisualSchedule =
  | { kind: "minutes"; every: number }
  | { kind: "hourly"; minute: number }
  | { kind: "daily"; hour: number; minute: number }
  | { kind: "weekly"; days: number[]; hour: number; minute: number }
  | { kind: "monthly"; day: number; hour: number; minute: number };

export type Frequency = VisualSchedule["kind"] | "custom";

/** Intervals that divide an hour evenly, so `*\/n` runs at regular times. */
export const MINUTE_INTERVALS = [5, 10, 15, 20, 30];
/** Monday first; cron numbers Sunday 0. */
export const WEEK = [1, 2, 3, 4, 5, 6, 0];
export const WEEKDAYS = [1, 2, 3, 4, 5];

const MACROS: Record<string, string> = {
  "@hourly": "0 * * * *",
  "@daily": "0 0 * * *",
  "@midnight": "0 0 * * *",
  "@weekly": "0 0 * * 0",
  "@monthly": "0 0 1 * *",
};

const integer = (text: string, low: number, high: number) =>
  /^\d{1,2}$/.test(text) && +text >= low && +text <= high ? +text : null;

function weekdays(field: string) {
  const days = new Set<number>();
  for (const part of field.split(",")) {
    const [first, last] = part.split("-");
    const start = integer(first, 0, 7);
    const end = last === undefined ? start : integer(last, 0, 7);
    if (start === null || end === null || start > end) return null;
    for (let day = start; day <= end; day++) days.add(day % 7);
  }
  return WEEK.filter((day) => days.has(day));
}

/** The visual form of a cron expression, or null when only the cron syntax can show it. */
export function fromCron(expression: string): VisualSchedule | null {
  const text = MACROS[expression.trim().toLowerCase()] ?? expression.trim();
  const parts = text.split(/\s+/);
  if (parts.length !== 5) return null;
  const [minutes, hours, day, month, weekday] = parts;
  if (month !== "*") return null;
  const every = /^\*\/(\d+)$/.exec(minutes);
  if (every && hours === "*" && day === "*" && weekday === "*")
    return MINUTE_INTERVALS.includes(+every[1])
      ? { kind: "minutes", every: +every[1] }
      : null;
  const minute = integer(minutes, 0, 59);
  if (minute === null) return null;
  if (hours === "*")
    return day === "*" && weekday === "*" ? { kind: "hourly", minute } : null;
  const hour = integer(hours, 0, 23);
  if (hour === null) return null;
  if (day === "*" && weekday === "*") return { kind: "daily", hour, minute };
  if (day === "*") {
    const days = weekdays(weekday);
    return days?.length ? { kind: "weekly", days, hour, minute } : null;
  }
  const monthDay = integer(day, 1, 31);
  return monthDay !== null && weekday === "*"
    ? { kind: "monthly", day: monthDay, hour, minute }
    : null;
}

/** Ranges keep common choices readable, such as 1-5 for weekdays. */
function weekdayField(days: number[]) {
  const sorted = [...new Set(days)].sort((a, b) => a - b);
  const parts: string[] = [];
  for (let i = 0; i < sorted.length; i++) {
    let j = i;
    while (j + 1 < sorted.length && sorted[j + 1] === sorted[j] + 1) j++;
    parts.push(
      j - i >= 2
        ? `${sorted[i]}-${sorted[j]}`
        : sorted.slice(i, j + 1).join(","),
    );
    i = j;
  }
  return parts.join(",");
}

export function toCron(schedule: VisualSchedule) {
  switch (schedule.kind) {
    case "minutes":
      return `*/${schedule.every} * * * *`;
    case "hourly":
      return `${schedule.minute} * * * *`;
    case "daily":
      return `${schedule.minute} ${schedule.hour} * * *`;
    case "weekly":
      return `${schedule.minute} ${schedule.hour} * * ${weekdayField(schedule.days)}`;
    case "monthly":
      return `${schedule.minute} ${schedule.hour} ${schedule.day} * *`;
  }
}

/** A wall-clock time in the interface language, such as 02:30 or 2:30 AM. */
export function clockTime(hour: number, minute: number, language: Language) {
  return new Intl.DateTimeFormat(language, {
    // English reads 2:30 AM; the other languages use a 24-hour 02:30.
    hour: language === "en" ? "numeric" : "2-digit",
    minute: "2-digit",
    timeZone: "UTC",
  }).format(new Date(Date.UTC(2026, 0, 1, hour, minute)));
}

/** A day of the week, Sunday being 0. */
export function weekdayName(
  day: number,
  language: Language,
  width: "short" | "long" = "long",
) {
  // 4 January 2026 is a Sunday.
  return new Intl.DateTimeFormat(language, {
    weekday: width,
    timeZone: "UTC",
  }).format(new Date(Date.UTC(2026, 0, 4 + day)));
}

const fill = (text: string, values: Record<string, string | number>) =>
  text.replace(/\{(\w+)\}/g, (match, key) =>
    key in values ? String(values[key]) : match,
  );

/** The schedule in words, or the cron expression itself when it has no visual form. */
export function describeCron(
  expression: string,
  t: Translate,
  language: Language,
) {
  const schedule = fromCron(expression);
  if (!schedule) return expression;
  if (schedule.kind === "minutes")
    return fill(t("describeEveryMinutes"), { n: schedule.every });
  if (schedule.kind === "hourly")
    return fill(t("describeHourly"), {
      minute: String(schedule.minute).padStart(2, "0"),
    });
  const time = clockTime(schedule.hour, schedule.minute, language);
  if (schedule.kind === "daily") return fill(t("describeDaily"), { time });
  if (schedule.kind === "monthly")
    return fill(t("describeMonthly"), { day: schedule.day, time });
  if (schedule.days.length === 7) return fill(t("describeDaily"), { time });
  if (weekdayField(schedule.days) === "1-5")
    return fill(t("describeWeekdays"), { time });
  const days = new Intl.ListFormat(language, {
    style: "long",
    type: "conjunction",
  }).format(
    schedule.days.map((day) =>
      weekdayName(day, language, schedule.days.length > 2 ? "short" : "long"),
    ),
  );
  return fill(t("describeWeekly"), { days, time });
}

/** The schedule in words for a heading or a table cell, starting with a capital. */
export function scheduleSummary(
  expression: string,
  t: Translate,
  language: Language,
) {
  const text = describeCron(expression, t, language);
  return text === expression
    ? text
    : text.charAt(0).toLocaleUpperCase(language) + text.slice(1);
}
