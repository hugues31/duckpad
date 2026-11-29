import { X } from "lucide-react";
import { useEffect, useState } from "react";
import { withQuery } from "./api";
import {
  fromCron,
  MINUTE_INTERVALS,
  scheduleSummary,
  toCron,
  WEEK,
  WEEKDAYS,
  weekdayName,
  type Frequency,
  type VisualSchedule,
} from "./cronSchedule";
import { useLanguage, useT, type TranslationKey } from "./i18n";
import { type ScenarioSchedule, zonedTime } from "./scenarioTypes";
import Select from "./Select";
import { useApiResource } from "./useApiResource";

export const browserZone = () => {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
};

const timeZones = (() => {
  try {
    return [
      "UTC",
      ...Intl.supportedValuesOf("timeZone").filter((zone) => zone !== "UTC"),
    ];
  } catch {
    return ["UTC"];
  }
})();

const frequencies: [Frequency, TranslationKey][] = [
  ["minutes", "frequencyMinutes"],
  ["hourly", "frequencyHourly"],
  ["daily", "frequencyDaily"],
  ["weekly", "frequencyWeekly"],
  ["monthly", "frequencyMonthly"],
  ["custom", "frequencyCustom"],
];

/** Values kept while switching frequencies, so a time chosen once is not lost. */
interface Values {
  every: number;
  minute: number;
  hour: number;
  days: number[];
  day: number;
}

function valuesOf(schedule: VisualSchedule | null, previous?: Values): Values {
  const base = previous ?? {
    every: 15,
    minute: 0,
    hour: 2,
    days: WEEKDAYS,
    day: 1,
  };
  if (!schedule) return base;
  return {
    every: schedule.kind === "minutes" ? schedule.every : base.every,
    minute: "minute" in schedule ? schedule.minute : base.minute,
    hour: "hour" in schedule ? schedule.hour : base.hour,
    days: schedule.kind === "weekly" ? schedule.days : base.days,
    day: schedule.kind === "monthly" ? schedule.day : base.day,
  };
}

function visual(kind: VisualSchedule["kind"], values: Values): VisualSchedule {
  const { every, minute, hour, days, day } = values;
  switch (kind) {
    case "minutes":
      return { kind, every };
    case "hourly":
      return { kind, minute };
    case "daily":
      return { kind, hour, minute };
    case "weekly":
      return { kind, days, hour, minute };
    case "monthly":
      return { kind, day, hour, minute };
  }
}

function useDebounced<T>(value: T, delay = 400) {
  const [current, setCurrent] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setCurrent(value), delay);
    return () => clearTimeout(timer);
  }, [value, delay]);
  return current;
}

const pad = (value: number) => String(value).padStart(2, "0");

/** One schedule: a frequency with its time and days, or a cron expression. */
export function ScheduleEditor({
  index,
  schedule,
  onChange,
  onRemove,
}: {
  index: number;
  schedule: ScenarioSchedule;
  onChange: (schedule: ScenarioSchedule) => void;
  onRemove: () => void;
}) {
  const t = useT();
  const language = useLanguage();
  const [frequency, setFrequency] = useState<Frequency>(
    () => fromCron(schedule.cron)?.kind ?? "custom",
  );
  const [values, setValues] = useState(() => valuesOf(fromCron(schedule.cron)));
  const cron = useDebounced(schedule.cron.trim());
  const preview = useApiResource<{ next: string[] }>(
    cron
      ? withQuery("/schedule-preview", { cron, timezone: schedule.timezone })
      : null,
  );
  const zones = timeZones.includes(schedule.timezone)
    ? timeZones
    : [schedule.timezone, ...timeZones];
  const number = String(index + 1);
  const apply = (kind: Frequency, next: Values) => {
    setFrequency(kind);
    setValues(next);
    if (kind !== "custom")
      onChange({ ...schedule, cron: toCron(visual(kind, next)) });
  };
  const change = (changes: Partial<Values>) =>
    apply(frequency, { ...values, ...changes });
  const time = (
    <label className="field">
      <span>{t("scheduleAt")}</span>
      <input
        type="time"
        required
        aria-label={t("scheduleTime").replace("{index}", number)}
        value={`${pad(values.hour)}:${pad(values.minute)}`}
        onChange={(event) => {
          const [hour, minute] = event.target.value.split(":").map(Number);
          if (Number.isInteger(hour) && Number.isInteger(minute))
            change({ hour, minute });
        }}
      />
    </label>
  );
  const summary = scheduleSummary(schedule.cron, t, language);
  return (
    <div
      className="schedule-editor"
      role="group"
      aria-label={t("scheduleNumber").replace("{index}", number)}
    >
      <div className="schedule-editor-head">
        <Select
          aria-label={t("scheduleFrequency").replace("{index}", number)}
          value={frequency}
          onChange={(event) => {
            const kind = event.target.value as Frequency;
            // A custom expression that has a visual form seeds the controls.
            apply(
              kind,
              frequency === "custom"
                ? valuesOf(fromCron(schedule.cron), values)
                : values,
            );
          }}
        >
          {frequencies.map(([kind, key]) => (
            <option key={kind} value={kind}>
              {t(key)}
            </option>
          ))}
        </Select>
        <Select
          aria-label={t("scheduleTimeZone")}
          value={schedule.timezone}
          onChange={(event) =>
            onChange({ ...schedule, timezone: event.target.value })
          }
        >
          {zones.map((zone) => (
            <option key={zone} value={zone}>
              {zone}
            </option>
          ))}
        </Select>
        <button
          type="button"
          className="icon"
          aria-label={t("removeSchedule")}
          title={t("removeSchedule")}
          onClick={onRemove}
        >
          <X size={14} />
        </button>
      </div>
      <div className="schedule-editor-fields">
        {frequency === "minutes" && (
          <label className="field">
            <span>{t("scheduleInterval")}</span>
            <Select
              aria-label={t("scheduleInterval")}
              value={String(values.every)}
              onChange={(event) => change({ every: +event.target.value })}
            >
              {MINUTE_INTERVALS.map((every) => (
                <option key={every} value={every}>
                  {t("everyMinutes").replace("{n}", String(every))}
                </option>
              ))}
            </Select>
          </label>
        )}
        {frequency === "hourly" && (
          <label className="field">
            <span>{t("scheduleAtMinute")}</span>
            <input
              type="number"
              min={0}
              max={59}
              required
              value={values.minute}
              onChange={(event) => {
                const minute = Math.trunc(+event.target.value);
                if (minute >= 0 && minute <= 59) change({ minute });
              }}
            />
          </label>
        )}
        {frequency === "weekly" && (
          <div className="field">
            <span id={`schedule-days-${index}`}>{t("scheduleDays")}</span>
            <div
              className="weekday-toggles"
              role="group"
              aria-labelledby={`schedule-days-${index}`}
            >
              {WEEK.map((day) => {
                const on = values.days.includes(day);
                return (
                  <button
                    key={day}
                    type="button"
                    aria-pressed={on}
                    aria-label={weekdayName(day, language)}
                    title={weekdayName(day, language)}
                    // At least one day stays chosen.
                    disabled={on && values.days.length === 1}
                    onClick={() =>
                      change({
                        days: on
                          ? values.days.filter((value) => value !== day)
                          : WEEK.filter(
                              (value) =>
                                value === day || values.days.includes(value),
                            ),
                      })
                    }
                  >
                    {weekdayName(day, language, "short")}
                  </button>
                );
              })}
            </div>
          </div>
        )}
        {frequency === "monthly" && (
          <label className="field">
            <span>{t("scheduleDayOfMonth")}</span>
            <Select
              aria-label={t("scheduleDayOfMonth")}
              value={String(values.day)}
              onChange={(event) => change({ day: +event.target.value })}
            >
              {Array.from({ length: 31 }, (_, i) => i + 1).map((day) => (
                <option key={day} value={day}>
                  {day}
                </option>
              ))}
            </Select>
          </label>
        )}
        {(frequency === "daily" ||
          frequency === "weekly" ||
          frequency === "monthly") &&
          time}
        {frequency === "custom" && (
          <label className="field schedule-cron">
            <span>{t("scheduleCronLabel")}</span>
            <input
              aria-label={t("scheduleCron").replace("{index}", number)}
              required
              maxLength={200}
              spellCheck={false}
              placeholder="30 2 * * 1-5"
              value={schedule.cron}
              onChange={(event) =>
                onChange({ ...schedule, cron: event.target.value })
              }
            />
          </label>
        )}
      </div>
      {frequency === "monthly" && values.day > 28 && (
        <small className="muted">{t("scheduleShortMonths")}</small>
      )}
      {!preview.error && summary !== schedule.cron.trim() && (
        <p className="schedule-summary">
          <strong>{summary}</strong>
          {frequency !== "custom" && (
            <span className="muted">
              {" · "}
              cron <code>{schedule.cron}</code>
            </span>
          )}
        </p>
      )}
      <small
        id={`schedule-preview-${index}`}
        className={preview.error ? "schedule-error" : "muted"}
        aria-live="polite"
      >
        {preview.error
          ? preview.error
          : preview.data
            ? `${t("nextOccurrences")} ${preview.data.next
                .map((item) => zonedTime(item, schedule.timezone))
                .join(" · ")}`
            : frequency === "custom"
              ? t("scheduleSyntax")
              : ""}
      </small>
    </div>
  );
}
