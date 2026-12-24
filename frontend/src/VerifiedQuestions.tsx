import {
  AlertTriangle,
  Check,
  CircleCheck,
  CircleDashed,
  MessageCircleQuestion,
} from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import AnswerCard, { AnswerRows } from "./AnswerCard";
import { useLanguage, useT } from "./i18n";
import { failureMessage } from "./problems";
import {
  canEditDataset,
  notifyPublishedDatasetsChanged,
  type PublishedDataset,
} from "./publishedDatasets";
import {
  answerQuestion,
  changedAnswer,
  inDoubt,
  STATE_LABELS,
  verifiedDay,
  verifyQuestion,
  type QuestionState,
  type VerifiedQuestion,
} from "./questions";
import { useResource } from "./useApiResource";
import { useAsyncAction } from "./useAsyncAction";
import { fill } from "./variables";

/** The questions someone verified on a dataset, and whether they still have their answer. */
export default function VerifiedQuestions({
  dataset,
  environment,
  opened,
  onCorrect,
}: {
  dataset: PublishedDataset;
  environment: string;
  /** The question that the URL names. */
  opened: string | null;
  /** Ask a question again, to save its new query in place of the previous one. */
  onCorrect?: (question: VerifiedQuestion) => void;
}) {
  const t = useT();
  const { questions } = dataset;
  const [open, setOpen] = useState(opened);
  useWaiting(questions);
  if (!questions.length) return null;
  return (
    <section>
      <h3>
        {t("verifiedQuestions")} <span>{questions.length}</span>
      </h3>
      <ul className="question-list">
        {questions.map((question) => {
          const shown = open === question.question;
          return (
            <li key={question.question}>
              <button
                type="button"
                className="question-row"
                aria-expanded={shown}
                onClick={() => setOpen(shown ? null : question.question)}
              >
                <QuestionLine
                  question={question.question}
                  author={question.author}
                  verified={question.verified}
                  state={question.state}
                  measure={question.measure}
                />
              </button>
              {shown && (
                <VerifiedAnswer
                  // A new check of the question can come with another answer.
                  key={`${dataset.data?.id}:${question.verified}:${question.state}`}
                  dataset={dataset}
                  environment={environment}
                  question={question}
                  scrolled={opened === question.question}
                  onCorrect={onCorrect}
                />
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}

/** While questions wait for their check, ask again, less and less often. */
function useWaiting(questions: VerifiedQuestion[]) {
  const waiting = questions.some(({ state }) => state === "waiting");
  const attempts = useRef(0);
  useEffect(() => {
    if (!waiting) {
      attempts.current = 0;
      return;
    }
    const timer = setTimeout(
      () => {
        attempts.current += 1;
        notifyPublishedDatasetsChanged();
      },
      Math.min(1000 * 2 ** attempts.current, 30_000),
    );
    return () => clearTimeout(timer);
    // Each answer of the server brings a new list.
  }, [waiting, questions]);
}

/** A question, who verified it, and what its last check found. */
export function QuestionLine({
  question,
  author,
  verified,
  state,
  measure,
  status,
}: {
  question: string;
  author?: string;
  verified?: string;
  state?: QuestionState;
  measure?: string;
  /** What to say instead of the state. */
  status?: string;
}) {
  const t = useT();
  const language = useLanguage();
  const doubt = !!state && inDoubt(state);
  const Icon = doubt
    ? AlertTriangle
    : !state || state === "waiting"
      ? CircleDashed
      : CircleCheck;
  const by = verified
    ? fill(t(author ? "questionVerifiedBy" : "questionVerified"), {
        author: author ?? "",
        day: verifiedDay(verified, language),
      })
    : "";
  const found =
    status ??
    (state && fill(t(STATE_LABELS[state]), { measure: measure ?? "" }));
  return (
    <>
      <Icon
        size={14}
        aria-hidden="true"
        className={doubt ? "warn" : Icon === CircleCheck ? "good" : undefined}
      />
      <span>
        {question}
        <small>
          {by}
          {by && found && " · "}
          {found && (
            <span className={doubt ? "question-doubt" : undefined}>
              {found}
            </span>
          )}
        </small>
      </span>
    </>
  );
}

function VerifiedAnswer({
  dataset,
  environment,
  question,
  scrolled,
  onCorrect,
}: {
  dataset: PublishedDataset;
  environment: string;
  question: VerifiedQuestion;
  scrolled: boolean;
  onCorrect?: (question: VerifiedQuestion) => void;
}) {
  const t = useT();
  const { state } = question;
  const editor = canEditDataset(dataset.role);
  // Nothing answers a question whose dataset or measure is gone.
  const answers = !["dataset", "measure_missing", "failed"].includes(state);
  const [attempt, setAttempt] = useState(0);
  const loaded = useResource(
    answers ? `${dataset.id}:${question.question}:${attempt}` : null,
    (signal) => answerQuestion(dataset.id, question.question, signal),
  );
  const accepting = useAsyncAction();
  const [outdated, setOutdated] = useState(false);
  const element = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (scrolled) element.current?.scrollIntoView({ block: "nearest" });
  }, [scrolled, loaded.data]);
  const { answer, reference, same } = loaded.data ?? {};
  const differs = !!reference && same === false;
  const accepts =
    editor && ["changed", "new", "measure_changed"].includes(state);
  const accept = () =>
    accepting.run(async () => {
      try {
        await verifyQuestion(dataset.id, {
          question: question.question,
          answer: answer!,
          closed: question.closed,
          replaces: question.question,
        });
        notifyPublishedDatasetsChanged();
      } catch (error) {
        if (!changedAnswer(error)) throw error;
        // What is on screen is no longer the answer: show the one to accept.
        setOutdated(true);
        setAttempt((value) => value + 1);
      }
    });
  const correct = onCorrect && (inDoubt(state) || state === "new") && (
    <button
      type="button"
      className="button secondary small"
      onClick={() => onCorrect(question)}
    >
      <MessageCircleQuestion size={14} aria-hidden="true" />
      {t("questionCorrect")}
    </button>
  );
  const problems: ReactNode[] = [];
  if (state === "failed" && question.error)
    problems.push(failureMessage(t, question));
  if (loaded.error) problems.push(loaded.error);
  if (accepting.error) problems.push(accepting.error);
  return (
    <div className="question-answer" ref={element}>
      {problems.map((problem, index) => (
        <p className="notice error" role="alert" key={index}>
          {problem}
        </p>
      ))}
      {!answers && correct}
      {loaded.pending && (
        <p className="muted" role="status">
          {t("loading")}
        </p>
      )}
      {answer && (
        <AnswerCard
          answer={answer}
          environment={environment}
          verified
          before={
            <>
              {outdated && (
                <p className="answer-notice" role="status">
                  <AlertTriangle size={13} aria-hidden="true" />
                  <span>{t("error_question_answer_changed")}</span>
                </p>
              )}
              {differs && (
                <AnswerRows
                  answer={answer}
                  rows={reference.rows}
                  label={t("questionBefore")}
                />
              )}
            </>
          }
          nowLabel={differs ? t("questionNow") : undefined}
          actions={
            (accepts || correct) && (
              <span className="answer-choices">
                {correct}
                {accepts && (
                  <button
                    type="button"
                    className="button primary small"
                    disabled={accepting.pending}
                    onClick={() => void accept()}
                  >
                    <Check size={14} aria-hidden="true" />
                    {t("questionAccept")}
                  </button>
                )}
              </span>
            )
          }
        />
      )}
    </div>
  );
}
