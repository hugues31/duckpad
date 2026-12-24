import { api, ApiError, send, withQuery } from "./api";
import type { TranslationKey } from "./i18n";
import type { PublishedDataset } from "./publishedDatasets";
import { formatMeasure, type Measure, type Relationship } from "./semantics";
import type { Column, ErrorDetail, Json } from "./types";

/** What a question computes, as agents pass it to `query_catalog`: measures, or one SELECT. */
export interface QuestionQuery {
  sql?: string;
  measures?: string[];
  group_by?: string[];
  filters?: { column: string; op?: string; value?: Json }[];
  period?: { start?: string; end?: string; column?: string };
  order?: [string, "asc" | "desc"][];
  limit?: number;
}

/** A question as semantics.json keeps it: never its answer, which holds data. */
export interface SavedQuestion {
  question: string;
  query: QuestionQuery;
  /** The formulas of its measures when someone verified it. */
  formulas?: Record<string, string>;
  author?: string;
  /** The day someone verified it, such as "2026-12-24". */
  verified?: string;
  /** The period it covers is over: its answer must not change any more. */
  closed?: boolean;
}

export type QuestionState =
  | "same"
  | "changed"
  | "runs"
  | "new"
  | "failed"
  | "waiting"
  | "dataset"
  | "measure_changed"
  | "measure_missing";

/** A verified question as the server sends it, with what its last check found. */
export interface VerifiedQuestion {
  question: string;
  dataset: string;
  query: QuestionQuery;
  /** Only for the members of the project. */
  author: string;
  verified: string;
  closed: boolean;
  state: QuestionState;
  /** The measure that changed or that is gone. */
  measure: string;
  error: string | null;
  error_detail: ErrorDetail | null;
}

/** A computed answer, with all that tells how. */
export interface Answer {
  query: QuestionQuery;
  /** The dataset of the measures; an SQL query only has `datasets`. */
  dataset?: string;
  columns: Column[];
  rows: Json[][];
  truncated: boolean;
  datasets: {
    dataset: string;
    name: string;
    updated: string;
    tests: { state: string; passed: number; warnings: string[] };
  }[];
  measures?: Required<Omit<Measure, "synonyms">>[];
  relationships?: (Relationship & { dataset_name: string })[];
  period?: { column: string; start?: string; end?: string };
  sql: string;
  sql_author: "agent" | "duckpad";
}

/** The rows that someone verified, kept by this instance. */
export interface ReferenceAnswer {
  columns: string[];
  rows: Json[][];
  truncated: boolean;
  by: string;
  at: string;
}

export interface QuestionAnswer {
  question: VerifiedQuestion;
  answer: Answer;
  reference: ReferenceAnswer | null;
  same?: boolean;
}

export type QuestionEvent =
  | { type: "step"; tool: string; dataset: string }
  | {
      type: "done";
      status: "complete" | "stopped" | "error";
      text: string;
      answer: Answer | null;
      error: string;
    };

/** The page of a dataset, on its question block or on one of its verified questions. */
export const questionUrl = (dataset: string, question = "") =>
  `/catalog?${new URLSearchParams({ dataset, question })}`;

const DOUBTS: readonly QuestionState[] = [
  "changed",
  "failed",
  "dataset",
  "measure_changed",
  "measure_missing",
];
/** Whether someone has to look at a question before anyone relies on it. */
export const inDoubt = (state: QuestionState) => DOUBTS.includes(state);

export const STATE_LABELS: Record<QuestionState, TranslationKey> = {
  same: "questionSame",
  changed: "questionChanged",
  runs: "questionRuns",
  new: "questionNew",
  failed: "questionFailed",
  waiting: "questionWaiting",
  dataset: "questionDataset",
  measure_changed: "questionMeasureChanged",
  measure_missing: "questionMeasureMissing",
};

/** The day someone verified a question. The file holds a day, not an instant of a time zone. */
export const verifiedDay = (date: string, language: string) =>
  new Intl.DateTimeFormat(language, {
    dateStyle: "medium",
    timeZone: "UTC",
  }).format(new Date(`${date}T00:00:00Z`));

/** The two ends of a period without what they share, such as "Jul 1" and "Sep 30, 2026". */
export function periodEnds(start: string, end: string, language: string) {
  const format = new Intl.DateTimeFormat(language, {
    dateStyle: "medium",
    timeZone: "UTC",
  });
  return format
    .formatRange(new Date(`${start}T00:00:00Z`), new Date(`${end}T00:00:00Z`))
    .split(/\s*–\s*/);
}

/** The heading of a column: `segment` for `customers.segment`, unless two columns share it. */
export function columnLabel(name: string, names: readonly string[]) {
  const last = (text: string) => text.split(":")[0].split(".").at(-1)!;
  return names.filter((other) => last(other) === last(name)).length > 1
    ? name
    : last(name);
}

/** A group by period as people name it, from its first day: "Jul 2026" rather than "2026-07-01". */
function periodName(day: string, period: string, language: string) {
  const start = new Date(day.slice(0, 10) + "T00:00:00Z");
  if (Number.isNaN(start.getTime())) return day;
  const format = (options: Intl.DateTimeFormatOptions) =>
    new Intl.DateTimeFormat(language, { ...options, timeZone: "UTC" });
  if (period === "year") return format({ year: "numeric" }).format(start);
  const month = format({ month: "short", year: "numeric" });
  if (period === "month") return month.format(start);
  if (period === "quarter") {
    const end = new Date(start);
    end.setUTCMonth(end.getUTCMonth() + 2);
    return month.formatRange(start, end);
  }
  return format({ dateStyle: "medium" }).format(start);
}

const NUMERIC =
  /^(U?(TINY|SMALL|BIG|HUGE)?INT|INTEGER|UINTEGER|DECIMAL|DOUBLE|FLOAT)/i;
const isNumeric = ({ type }: Column) => NUMERIC.test(type);

export interface AnswerColumn {
  name: string;
  label: string;
  numeric: boolean;
  format: (value: Json, language: string) => string;
}

/** How each column of an answer shows: measures as their owners format them. */
export function answerColumns(answer: Answer): AnswerColumn[] {
  const names = answer.columns.map(({ name }) => name);
  return answer.columns.map((column) => {
    const measure = answer.measures?.find(({ name }) => name === column.name);
    const numeric = !!measure || isNumeric(column);
    // A number that is not a measure can be a year or an identifier: only decimals are rounded.
    const style =
      measure?.format ??
      (/^(DECIMAL|DOUBLE|FLOAT)/i.test(column.type) ? "number" : null);
    // Only a query of measures groups by a period, such as `order_date:month`.
    const period = answer.measures && column.name.split(":")[1];
    return {
      name: column.name,
      label: columnLabel(column.name, names),
      numeric,
      format: (value, language) =>
        value === null
          ? "—"
          : style
            ? formatMeasure(value, style, language)
            : typeof value !== "string"
              ? JSON.stringify(value)
              : period
                ? periodName(value, period, language)
                : value,
    };
  });
}

/** The answer of a verified question on the data of now, without a model. */
export const answerQuestion = (
  dataset: string,
  text: string,
  signal?: AbortSignal,
) =>
  api<QuestionAnswer>(
    withQuery(`/published-datasets/${dataset}/question`, { text }),
    { signal },
  );

/** Save a question whose answer an editor has checked, or accept its new answer. */
export const verifyQuestion = (
  dataset: string,
  {
    question,
    answer,
    closed,
    replaces,
  }: { question: string; answer: Answer; closed: boolean; replaces?: string },
) =>
  api<{ dataset: PublishedDataset; waits: boolean }>(
    `/published-datasets/${dataset}/questions`,
    send({
      question,
      query: answer.query,
      answer: {
        columns: answer.columns.map(({ name }) => name),
        rows: answer.rows,
        truncated: answer.truncated,
      },
      closed,
      ...(replaces !== undefined && { replaces }),
    }),
  );

/** The answer computed instead of the one on screen, when the data changed since. */
export function changedAnswer(error: unknown): Answer | null {
  const detail = error instanceof ApiError ? error.detail : null;
  return typeof detail === "object" &&
    detail !== null &&
    (detail as ErrorDetail).code === "question_answer_changed"
    ? (detail as unknown as { answer: Answer }).answer
    : null;
}
