import { X } from "lucide-react";
import { useEffect, useId, useState } from "react";
import { withQuery } from "./api";
import {
  FIELD_KEYS,
  FIELDS,
  fieldValues,
  parseCron,
  PRESETS,
  scheduleSummary,
  toCron,
  valueLabel,
  WEEK,
  type Field,
  type FieldKey,
  type FieldMode,
  type Fields,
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

const LABELS: Record<FieldKey, TranslationKey> = {
  minute: "fieldMinute",
  hour: "fieldHour",
  day: "fieldDay",
  month: "fieldMonth",
  weekday: "fieldWeekday",
};
const EVERY: Record<FieldKey, TranslationKey> = {
  minute: "everyMinute",
  hour: "everyHour",
  day: "everyDayOfMonth",
  month: "everyMonth",
  weekday: "everyWeekday",
};
const UNITS: Record<FieldKey, TranslationKey> = {
  minute: "unitMinutes",
  hour: "unitHours",
  day: "unitDays",
  month: "unitMonths",
  weekday: "unitDays",
};
const RESETS: Record<FieldKey, TranslationKey> = {
  minute: "stepResetMinute",
  hour: "stepResetHour",
  day: "stepResetDay",
  month: "stepResetMonth",
  weekday: "stepResetWeekday",
};
const MODES: [FieldMode, TranslationKey][] = [
  ["every", "modeEvery"],
  ["step", "modeStep"],
  ["range", "modeRange"],
  ["values", "modeValues"],
];
// Defaults when switching mode without values to carry over.
const STEP: Record<FieldKey, number> = {
  minute: 15,
  hour: 2,
  day: 2,
  month: 3,
  weekday: 2,
};
const RANGE: Record<FieldKey, [number, number]> = {
  minute: [0, 30],
  hour: [8, 18],
  day: [1, 15],
  month: [1, 6],
  weekday: [1, 5],
};
const VALUE: Record<FieldKey, number> = {
  minute: 0,
  hour: 8,
  day: 1,
  month: 1,
  weekday: 1,
};
const DEFAULT = parseCron("0 2 * * *")!;

/** The field in another mode, keeping what it selects where that mode can. */
function switchMode(field: Field, mode: FieldMode, key: FieldKey): Field {
  const values = field.mode === "every" ? [] : fieldValues(field, key);
  if (mode === "every") return { mode };
  if (mode === "step")
    return { mode, every: STEP[key], start: FIELDS[key].low };
  if (mode === "range") {
    if (values.length < 2)
      return { mode, from: RANGE[key][0], to: RANGE[key][1] };
    const ordered =
      key === "weekday" ? values.map((day) => (day === 0 ? 7 : day)) : values;
    return { mode, from: Math.min(...ordered), to: Math.max(...ordered) };
  }
  return { mode, values: values.length ? values : [VALUE[key]] };
}

/** Values offered by a field's pickers, in display order. */
function domain(key: FieldKey) {
  if (key === "weekday") return WEEK;
  const { low, high } = FIELDS[key];
  return Array.from({ length: high - low + 1 }, (_, i) => low + i);
}

function useDebounced<T>(value: T, delay = 400) {
  const [current, setCurrent] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setCurrent(value), delay);
    return () => clearTimeout(timer);
  }, [value, delay]);
  return current;
}

/** One schedule: quick choices, an editor per cron field, and the expression itself. */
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
  const id = useId();
  const number = String(index + 1);
  const [fields, setFields] = useState<Fields>(
    () => parseCron(schedule.cron) ?? DEFAULT,
  );
  const [text, setText] = useState(schedule.cron);
  const cron = useDebounced(schedule.cron.trim());
  const preview = useApiResource<{ next: string[] }>(
    cron
      ? withQuery("/schedule-preview", { cron, timezone: schedule.timezone })
      : null,
  );
  const zones = timeZones.includes(schedule.timezone)
    ? timeZones
    : [schedule.timezone, ...timeZones];
  const edit = (next: Fields) => {
    const expression = toCron(next);
    setFields(next);
    setText(expression);
    onChange({ ...schedule, cron: expression });
  };
  const type = (value: string) => {
    setText(value);
    onChange({ ...schedule, cron: value });
    const parsed = parseCron(value);
    if (parsed) setFields(parsed);
  };
  const valid = !!parseCron(schedule.cron);
  const current = valid ? toCron(parseCron(schedule.cron)!) : null;
  // As on the server, a day field written with a leading * does not restrict days.
  const [, , days, , weekdays] = toCron(fields).split(" ");
  const both = !days.startsWith("*") && !weekdays.startsWith("*");
  return (
    <div
      className="schedule-editor"
      role="group"
      aria-label={t("scheduleNumber").replace("{index}", number)}
    >
      <div className="schedule-head">
        <div className="schedule-title">
          <strong>
            {valid
              ? scheduleSummary(schedule.cron, t, language)
              : t("scheduleInvalid")}
          </strong>
          <small
            className={preview.error ? "schedule-error" : "muted"}
            aria-live="polite"
          >
            {preview.error
              ? preview.error
              : preview.data
                ? `${t("nextOccurrences")} ${preview.data.next
                    .map((item) => zonedTime(item, schedule.timezone, language))
                    .join(" · ")}`
                : " "}
          </small>
        </div>
        <Select
          aria-label={t("scheduleTimeZone")}
          title={t("scheduleTimeZone")}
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
      <div
        className="schedule-presets"
        role="group"
        aria-label={t("scheduleQuickChoices")}
      >
        <span className="muted">{t("scheduleQuickChoices")}</span>
        {PRESETS.map((preset) => (
          <button
            key={preset.cron}
            type="button"
            className="chip-button"
            aria-pressed={current === preset.cron}
            onClick={() => type(preset.cron)}
          >
            {t(preset.label)}
          </button>
        ))}
      </div>
      <div className="schedule-fields">
        {FIELD_KEYS.map((key) => (
          <FieldEditor
            key={key}
            name={`${id}-${key}`}
            fieldKey={key}
            field={fields[key]}
            onChange={(field) => edit({ ...fields, [key]: field })}
          />
        ))}
      </div>
      {both && <p className="schedule-note muted">{t("scheduleDaysEither")}</p>}
      <label className="field schedule-cron">
        <span>{t("scheduleCronLabel")}</span>
        <input
          aria-label={t("scheduleCron").replace("{index}", number)}
          required
          maxLength={200}
          spellCheck={false}
          autoComplete="off"
          value={text}
          onChange={(event) => type(event.target.value)}
        />
        <small className="muted">{t("scheduleSyntax")}</small>
      </label>
    </div>
  );
}

function FieldEditor({
  name,
  fieldKey: key,
  field,
  onChange,
}: {
  name: string;
  fieldKey: FieldKey;
  field: Field;
  onChange: (field: Field) => void;
}) {
  const t = useT();
  const language = useLanguage();
  // Minutes show multiples of 5 until someone needs the others.
  const [allMinutes, setAllMinutes] = useState(false);
  const label = t(LABELS[key]);
  const labelId = `${name}-label`;
  const { low, high } = FIELDS[key];
  const span = key === "weekday" ? 7 : high - low + 1;
  const options = (items: number[]) =>
    items.map((item) => (
      <option key={item} value={item}>
        {valueLabel(key, item, language)}
      </option>
    ));
  let picker: React.ReactNode;
  if (field.mode === "every")
    picker = <span className="muted">{t(EVERY[key])}</span>;
  else if (field.mode === "step")
    picker = (
      <>
        <span>{t("stepEvery")}</span>
        <input
          type="number"
          min={1}
          max={span - 1}
          required
          aria-label={t("stepInterval").replace("{field}", label)}
          value={field.every}
          onChange={(event) => {
            const every = Math.trunc(Number(event.target.value));
            if (every >= 1 && every < span) onChange({ ...field, every });
          }}
        />
        <span>{t(UNITS[key])}</span>
        <span>{t("stepStart")}</span>
        <Select
          aria-label={t("stepStartLabel").replace("{field}", label)}
          value={String(field.start)}
          onChange={(event) =>
            onChange({ ...field, start: Number(event.target.value) })
          }
        >
          {options(
            key === "weekday"
              ? [0, 1, 2, 3, 4, 5, 6]
              : Array.from({ length: span }, (_, i) => low + i),
          )}
        </Select>
        {span % field.every !== 0 && (
          <small className="muted schedule-hint">{t(RESETS[key])}</small>
        )}
      </>
    );
  else if (field.mode === "range") {
    // Sunday opens or closes a week: 0-3 is Sunday to Wednesday, 5-7 Friday to Sunday.
    const ends =
      key === "weekday"
        ? [0, 1, 2, 3, 4, 5, 6, 7]
        : Array.from({ length: span }, (_, i) => low + i);
    const set = (from: number, to: number) =>
      onChange({
        mode: "range",
        from: Math.min(from, to),
        to: Math.max(from, to),
      });
    picker = (
      <>
        <span>{t("rangeFrom")}</span>
        <Select
          aria-label={t("rangeFromLabel").replace("{field}", label)}
          value={String(field.from)}
          onChange={(event) => set(Number(event.target.value), field.to)}
        >
          {options(ends)}
        </Select>
        <span>{t("rangeTo")}</span>
        <Select
          aria-label={t("rangeToLabel").replace("{field}", label)}
          value={String(field.to)}
          onChange={(event) => set(field.from, Number(event.target.value))}
        >
          {options(ends)}
        </Select>
      </>
    );
  } else {
    const chosen = new Set(field.values);
    const fives =
      key === "minute" &&
      !allMinutes &&
      field.values.every((item) => item % 5 === 0);
    picker = (
      <>
        <div
          className={`value-grid value-grid-${key}${fives ? " fives" : ""}`}
          role="group"
          aria-labelledby={labelId}
        >
          {domain(key)
            .filter((item) => !fives || item % 5 === 0)
            .map((item) => {
              const on = chosen.has(item);
              return (
                <button
                  key={item}
                  type="button"
                  aria-pressed={on}
                  aria-label={`${label} ${valueLabel(key, item, language)}`}
                  title={valueLabel(key, item, language)}
                  onClick={() => {
                    // At least one value stays chosen.
                    if (on && chosen.size === 1) return;
                    onChange({
                      mode: "values",
                      values: on
                        ? field.values.filter((value) => value !== item)
                        : [...field.values, item].sort((a, b) => a - b),
                    });
                  }}
                >
                  {key === "hour"
                    ? String(item).padStart(2, "0")
                    : valueLabel(key, item, language, "short")}
                </button>
              );
            })}
        </div>
        {key === "minute" && field.values.every((item) => item % 5 === 0) && (
          <button
            type="button"
            className="text-button schedule-hint"
            aria-expanded={!fives}
            onClick={() => setAllMinutes(fives)}
          >
            {t(fives ? "minutesShowAll" : "minutesShowFives")}
          </button>
        )}
      </>
    );
  }
  return (
    <div className={`schedule-field mode-${field.mode}`}>
      <span className="schedule-field-label" id={labelId}>
        {label}
      </span>
      <div className="segmented" role="radiogroup" aria-labelledby={labelId}>
        {MODES.map(([mode, modeLabel]) => (
          <label key={mode} className={field.mode === mode ? "active" : ""}>
            <input
              type="radio"
              name={name}
              value={mode}
              checked={field.mode === mode}
              onChange={() => onChange(switchMode(field, mode, key))}
            />
            {t(modeLabel)}
          </label>
        ))}
      </div>
      <div className="schedule-field-value">{picker}</div>
    </div>
  );
}
