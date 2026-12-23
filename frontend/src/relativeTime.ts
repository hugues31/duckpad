import { useLanguage, useT } from "./i18n";
import { fill } from "./variables";

const UNITS: [Intl.RelativeTimeFormatUnit, number][] = [
  ["year", 365 * 24 * 3600],
  ["month", 30 * 24 * 3600],
  ["week", 7 * 24 * 3600],
  ["day", 24 * 3600],
  ["hour", 3600],
  ["minute", 60],
];

/** A date relative to now, such as "5 minutes ago", in the given language. */
export function relativeTime(date: string, language: string, now = Date.now()) {
  const format = new Intl.RelativeTimeFormat(language, { numeric: "auto" });
  const seconds = (new Date(date).getTime() - now) / 1000;
  const [unit, size] = UNITS.find(([, size]) => Math.abs(seconds) >= size) || [
    "second",
    0,
  ];
  // Under a minute reads as "now" rather than a count of seconds.
  return format.format(size ? Math.round(seconds / size) : 0, unit);
}

/** A day and a time, such as "today" and "6:00 AM"; other days show their date. */
export function dayAndTime(date: string, language: string, now = new Date()) {
  const value = new Date(date);
  const midnight = (day: Date) =>
    Date.UTC(day.getFullYear(), day.getMonth(), day.getDate());
  const days = (midnight(value) - midnight(now)) / (24 * 3600 * 1000);
  return {
    day:
      days === 0 || days === -1
        ? new Intl.RelativeTimeFormat(language, { numeric: "auto" }).format(
            days,
            "day",
          )
        : new Intl.DateTimeFormat(language, { dateStyle: "medium" }).format(
            value,
          ),
    time: new Intl.DateTimeFormat(language, { timeStyle: "short" }).format(
      value,
    ),
  };
}

/** Writes a date as "today at 6:00 AM" in the interface language. */
export function useDayTime() {
  const t = useT();
  const language = useLanguage();
  return (date: string) => fill(t("dayAtTime"), dayAndTime(date, language));
}
