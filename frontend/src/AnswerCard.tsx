import {
  AlertTriangle,
  CircleCheck,
  CodeXml,
  type LucideIcon,
} from "lucide-react";
import { useId, useState, type ReactNode } from "react";
import { useLanguage, useT, type TranslationKey } from "./i18n";
import MarkdownText from "./MarkdownText";
import {
  answerColumns,
  periodEnds,
  verifiedDay,
  type Answer,
  type QuestionQuery,
} from "./questions";
import { useDayTime } from "./relativeTime";
import type { Json } from "./types";
import { fill } from "./variables";

const OPERATORS: Record<string, string> = {
  "!=": "≠",
  "<=": "≤",
  ">=": "≥",
};

const PERIODS: Record<string, TranslationKey> = {
  day: "questionBy_day",
  week: "questionBy_week",
  month: "questionBy_month",
  quarter: "questionBy_quarter",
  year: "questionBy_year",
};

/** An answer that people can check: its rows, how they were computed, and the SQL that ran. */
export default function AnswerCard({
  answer,
  text = "",
  environment,
  verified = false,
  before,
  nowLabel,
  actions,
}: {
  answer: Answer;
  /** The sentence of the model, if one answered. */
  text?: string;
  /** Where the data of the dataset was computed. */
  environment: string;
  /** Someone checked this query: its SQL is no longer that of a model alone. */
  verified?: boolean;
  /** What stands between the sentence and the rows. */
  before?: ReactNode;
  /** Names the rows when others stand before them. */
  nowLabel?: string;
  actions?: ReactNode;
}) {
  const t = useT();
  const [sqlOpen, setSqlOpen] = useState(false);
  const sqlId = useId();
  return (
    <div className="answer-card">
      {text && (
        <div className="answer-text">
          <MarkdownText headingOffset={3}>{text}</MarkdownText>
        </div>
      )}
      {before}
      <AnswerRows answer={answer} label={nowLabel} />
      <Computation
        answer={answer}
        environment={environment}
        verified={verified}
      />
      {sqlOpen && (
        <pre className="answer-sql" id={sqlId} tabIndex={0}>
          <code>{answer.sql}</code>
        </pre>
      )}
      <div className="answer-actions">
        <button
          type="button"
          className="button secondary small"
          aria-expanded={sqlOpen}
          aria-controls={sqlOpen ? sqlId : undefined}
          onClick={() => setSqlOpen(!sqlOpen)}
        >
          <CodeXml size={14} aria-hidden="true" />
          {t(sqlOpen ? "questionHideSql" : "questionViewSql")}
        </button>
        {actions}
      </div>
    </div>
  );
}

/** The rows of an answer, or of the one verified before it. */
export function AnswerRows({
  answer,
  rows = answer.rows,
  label,
}: {
  answer: Answer;
  rows?: Json[][];
  /** Which answer these rows are, when two are on screen. */
  label?: string;
}) {
  const t = useT();
  const language = useLanguage();
  const columns = answerColumns(answer);
  return (
    <div
      className="answer-rows"
      tabIndex={0}
      role="region"
      aria-label={label ?? t("questionAnswer")}
    >
      <table>
        {label && <caption>{label}</caption>}
        <thead>
          <tr>
            {columns.map(({ name, label, numeric }) => (
              <th
                scope="col"
                key={name}
                title={label === name ? undefined : name}
                className={numeric ? "numeric" : undefined}
              >
                {label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, index) => (
            <tr key={index}>
              {columns.map(({ name, numeric, format }, position) => (
                <td key={name} className={numeric ? "numeric" : undefined}>
                  {format(row[position] ?? null, language)}
                </td>
              ))}
            </tr>
          ))}
          {!rows.length && (
            <tr>
              <td colSpan={columns.length} className="muted">
                {t("questionNoRow")}
              </td>
            </tr>
          )}
        </tbody>
      </table>
      {answer.truncated && rows === answer.rows && (
        <p className="answer-truncated">
          {fill(t("questionTruncated"), {
            rows: rows.length.toLocaleString(language),
          })}
        </p>
      )}
    </div>
  );
}

/** Measures, groups, filters and data: what makes an answer right or wrong. */
function Computation({
  answer,
  environment,
  verified,
}: {
  answer: Answer;
  environment: string;
  verified: boolean;
}) {
  const t = useT();
  const { query, measures, period } = answer;
  const free = answer.sql_author === "agent";
  const Icon: LucideIcon = free && !verified ? AlertTriangle : CircleCheck;
  return (
    <section
      className={`answer-computation${free && !verified ? " free" : ""}`}
    >
      <h4>
        <Icon size={14} aria-hidden="true" />
        {t("questionComputed")}
      </h4>
      <dl>
        {free && (
          <Line label={t("questionQuery")}>
            {t(verified ? "questionSqlVerified" : "questionSqlFree")}
          </Line>
        )}
        {!!measures?.length && (
          <Line label={t("semanticsMeasures")}>
            {measures.map((measure, index) => (
              <span key={measure.name}>
                {index > 0 && ", "}
                <strong>{measure.name}</strong>
                {/* A formula that only names its column says no more than the measure. */}
                {!isPlain(measure.formula) && (
                  <>
                    {" "}
                    = <code>{measure.formula}</code>
                  </>
                )}
              </span>
            ))}
          </Line>
        )}
        {!!query.group_by?.length && (
          <Line label={t("questionSplitBy")}>
            {query.group_by.map((label, index) => (
              <span key={label}>
                {index > 0 && ", "}
                <Column label={label} answer={answer} />
              </span>
            ))}
          </Line>
        )}
        {(period || !!query.filters?.length) && (
          <Line label={t("questionFilter")}>
            {period && <Period period={period} />}
            {query.filters?.map((filter, index) => (
              <span key={index} className="answer-filter">
                <Condition filter={filter} />
              </span>
            ))}
          </Line>
        )}
        <Line label={t("results_data")}>
          <Sources answer={answer} environment={environment} />
        </Line>
      </dl>
    </section>
  );
}

/** Whether a formula is one aggregate of one column, such as `SUM(amount)` or `COUNT(*)`. */
const isPlain = (formula: string) => /^\w+\(\s*(\*|\w+)\s*\)$/.test(formula);

function Line({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div>
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

/** A group: a column of the dataset, or of another one with the columns that join both. */
function Column({ label, answer }: { label: string; answer: Answer }) {
  const t = useT();
  const [path, period] = label.split(":");
  const [relationship, ...rest] = path.split(".");
  const joined =
    rest.length > 0 &&
    answer.relationships?.find(
      ({ name }) => name.toLowerCase() === relationship.toLowerCase(),
    );
  const name = joined ? rest.join(".") : path;
  return (
    <>
      <strong>{name}</strong>
      {period in PERIODS && ` · ${t(PERIODS[period])}`}
      {joined && (
        <>
          {" "}
          {fill(t("questionJoined"), { dataset: joined.dataset_name })}{" "}
          <code>{Object.keys(joined.columns).join(", ")}</code>
        </>
      )}
    </>
  );
}

function Period({ period }: { period: NonNullable<Answer["period"]> }) {
  const t = useT();
  const language = useLanguage();
  const { column, start, end } = period;
  const [first, last] = start && end ? periodEnds(start, end, language) : [];
  return (
    <span className="answer-filter">
      <code>{column}</code>{" "}
      {first
        ? last
          ? fill(t("questionPeriod"), { start: first, end: last })
          : first
        : start
          ? fill(t("questionFrom"), { day: verifiedDay(start, language) })
          : fill(t("questionUntil"), { day: verifiedDay(end!, language) })}
    </span>
  );
}

function Condition({
  filter: { column, op = "=", value },
}: {
  filter: NonNullable<QuestionQuery["filters"]>[number];
}) {
  const t = useT();
  const language = useLanguage();
  const list = (items: Json[]) =>
    new Intl.ListFormat(language, { type: "disjunction" }).format(
      items.map(String),
    );
  const words =
    op === "is_null"
      ? t("questionIsEmpty")
      : op === "is_not_null"
        ? t("questionIsNotEmpty")
        : op === "contains"
          ? fill(t("questionContains"), { value: String(value) })
          : Array.isArray(value)
            ? `${op === "not_in" ? "≠" : "="} ${list(value)}`
            : `${OPERATORS[op] ?? op} ${String(value)}`;
  return (
    <>
      <code>{column}</code> {words}
    </>
  );
}

/** The data each dataset held: the first one in full, others when they tell something else. */
function Sources({
  answer,
  environment,
}: {
  answer: Answer;
  environment: string;
}) {
  const t = useT();
  const language = useLanguage();
  const dayTime = useDayTime();
  const [main, ...others] = [...answer.datasets].sort(
    (a, b) =>
      Number(b.dataset === answer.dataset) -
      Number(a.dataset === answer.dataset),
  );
  if (!main) return null;
  const tests = ({ tests }: Answer["datasets"][number]) =>
    tests.state === "none"
      ? ""
      : " · " +
        fill(t("datasetTests"), {
          passed: tests.passed.toLocaleString(language),
          total: (tests.passed + tests.warnings.length).toLocaleString(
            language,
          ),
        });
  return (
    <>
      <span>
        {environment
          ? fill(t("questionResultOf"), {
              environment,
              when: dayTime(main.updated),
            })
          : fill(t("datasetUpdated"), { when: dayTime(main.updated) })}
        {tests(main)}
      </span>
      {others
        .filter(
          (other) =>
            other.updated !== main.updated || other.tests.warnings.length,
        )
        .map((other) => (
          <span key={other.dataset} className="answer-filter">
            {other.name} ·{" "}
            {fill(t("datasetUpdated"), { when: dayTime(other.updated) })}
            {tests(other)}
          </span>
        ))}
    </>
  );
}
